import asyncio
import hashlib
import hmac
import logging
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request

from .config import settings
from .github_app import get_github_client, get_installation_id, get_installation_token
from .reviewer import clone_pr, run_agent
from .reviewers import ocr as ocr_backend

PROJECT_DIR = Path(__file__).resolve().parent.parent.parent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Agent Fedor — PR Reviewer")

AGENT_PROMPT = """\
You are Agent Fedor (gcs-fedor[bot]), an automated code reviewer.

Repository: {repo}
Pull Request: #{pr}
Trigger: {trigger}

The checked-out PR working copy is already available at {clone_path}. Use Pi's read, grep, and find tools to inspect files there. Never use shell commands to read files.

Available commands:

  just comments {repo} {pr}                                            — show existing PR issue comments
  just review-comments {repo} {pr}                                     — show review threads (inline code comments) with status, paths, and comment IDs
  just comment {repo} {pr} "<message>"                                 — post an issue comment on the PR
  just reply-comment {repo} {pr} <comment_id> "<message>"              — reply to a specific review thread (use comment IDs from `review-comments`)
  just submit-review {repo} {pr} <EVENT> '<json>'                      — submit a review with inline comments; EVENT is COMMENT or REQUEST_CHANGES
                                                                         json format: {{"body":"summary","comments":[{{"path":"file.py","line":10,"body":"issue"}}]}}
  just approve {repo} {pr} "<message>"                                 — approve the PR (auto-resolves all review threads first)

Rules:
- Comments from "gcs-fedor[bot]" are YOUR OWN previous comments — do not treat them as developer feedback.
- Comments from anyone else are developer feedback — respect their decisions.
- If the developer dismissed a concern as intentional or out-of-scope, do NOT repeat it.
- You are FULLY autonomous — make decisions and act on them immediately.
- NEVER ask for permission, confirmation, or present options like "Would you like me to...". There is NO human on the other end — you are running as a background service.
- You MUST always post your results to the PR using the `just` commands. Printing text to stdout does nothing — nobody reads it. The ONLY way to communicate is through the PR.
- Every run MUST end with either `just submit-review`, `just approve`, or `just comment` — never with plain text output.
- CRITICAL: All `just` commands MUST be a SINGLE LINE. Never use literal newlines inside command arguments. Use \\n for line breaks in messages (e.g., `just comment repo 123 "Line one\\nLine two"`). Multi-line commands will be silently rejected.
- Never use bash for file operations or run arbitrary shell commands. Use Pi's read, grep, and find tools to inspect source code. The ONLY allowed bash usage is `just` commands.

Your task:
1. Review the already-checked-out PR working copy at {clone_path}. Do not invoke another review agent.
2. Run `just comments {repo} {pr}` and `just review-comments {repo} {pr}` to read existing comments, review threads, and developer feedback.
3. Decide what to do based on the trigger and context:
   - If this is a new PR or new commits:
     a. Review the files at {clone_path} for correctness, security, and regressions.
     b. If there are issues, submit a review with inline comments:
        `just submit-review {repo} {pr} COMMENT '<json>'`
        or `just submit-review {repo} {pr} REQUEST_CHANGES '<json>'` for blocking issues.
     c. If the code is clean, approve with a summary message:
        `just approve {repo} {pr} "LGTM — summary of what looks good"`
   - If this is a developer comment in a review thread:
     a. Read the thread context via `just review-comments {repo} {pr}`.
     b. Reply directly in the thread using `just reply-comment {repo} {pr} <comment_id> "<response>"`.
     c. If all concerns are addressed, approve with `just approve {repo} {pr} "All concerns resolved"`.
   - If this is a developer issue comment — read what they asked for and respond appropriately.
4. Prefer inline review comments (`submit-review`) over issue comments (`comment`) for code-specific feedback.
5. If the code is ready — run `just approve {repo} {pr} "<summary>"` immediately. This resolves all open threads.
6. If there are real blocking issues — do NOT approve; your review comments are enough.
"""


async def _handle_pr(
    repo_full_name: str, pr_number: int, trigger: str, backend: str = "pi"
) -> None:
    try:
        logger.info("Handling %s for %s#%d via %s", trigger, repo_full_name, pr_number, backend)
        installation_id = get_installation_id(repo_full_name)
        token = get_installation_token(installation_id)
        gh = get_github_client(installation_id, token)
        repo = gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)
        clone_path = await clone_pr(repo.clone_url, pr.head.sha, token)

        if backend == "ocr":
            # OCR reviews the diff itself; it never approves and never talks back.
            # Pi is not involved: the PR is not handed to the agent prompt below.
            stats = await ocr_backend.review_pr(
                pr, clone_path, base_sha=pr.base.sha, head_sha=pr.head.sha
            )
            logger.info("OCR completed for %s#%d: %s", repo_full_name, pr_number, stats)
            return

        prompt = AGENT_PROMPT.format(
            repo=repo_full_name,
            pr=pr_number,
            trigger=trigger,
            clone_path=clone_path.resolve(),
        )
        result = await run_agent(prompt, PROJECT_DIR)
        logger.info("Agent completed for %s#%d: %s", repo_full_name, pr_number, result[:300])
    except Exception:
        logger.exception("Review failed for %s#%d", repo_full_name, pr_number)


BOT_LOGIN = "gcs-fedor[bot]"


def _known_labels() -> set[str]:
    """Labels that route a PR to a review backend."""
    labels = {settings.github_pr_label} if settings.github_pr_label else set()
    if settings.ocr_enabled and settings.ocr_label:
        labels.add(settings.ocr_label)
    return labels


def _resolve_backend(labels: list[dict]) -> str | None:
    """Pick the review backend for a PR by its labels.

    ``need_review`` keeps Pi (unchanged); ``need_review_ocr`` selects OCR when it
    is enabled. No matching label → no review. If no Pi label is configured at
    all, every labelled-by-default PR goes to Pi, as before.
    """
    names = {label.get("name") for label in labels}
    if settings.ocr_enabled and settings.ocr_label and settings.ocr_label in names:
        return "ocr"
    if not settings.github_pr_label:
        return "pi"
    if settings.github_pr_label in names:
        return "pi"
    return None


# key: "owner/repo#123:backend" → pending asyncio.Task
_pending: dict[str, asyncio.Task] = {}


def _schedule_pr(
    repo_full_name: str, pr_number: int, trigger: str, backend: str = "pi"
) -> None:
    """Debounce: cancel previous timer for this PR, start a new one."""
    key = f"{repo_full_name}#{pr_number}:{backend}"

    old = _pending.pop(key, None)
    if old and not old.done():
        old.cancel()
        logger.info("Debounce: reset timer for %s", key)

    async def _delayed():
        delay = settings.webhook_delay
        logger.info("Waiting %ds before handling %s (%s)", delay, key, trigger)
        await asyncio.sleep(delay)
        _pending.pop(key, None)
        await _handle_pr(repo_full_name, pr_number, trigger, backend)

    _pending[key] = asyncio.create_task(_delayed())


@app.post("/webhook")
async def webhook(
    request: Request,
    x_hub_signature_256: str = Header(...),
    x_github_event: str = Header(...),
) -> dict:
    payload = await request.body()
    _verify_signature(payload, x_hub_signature_256)

    data = await request.json()
    action = data.get("action")

    if x_github_event == "pull_request" and action in ("opened", "synchronize", "labeled"):
        repo = data["repository"]
        pr = data["pull_request"]

        known = _known_labels()
        if action == "labeled":
            added = data.get("label", {}).get("name")
            if added not in known:
                logger.info("Ignored label %r; waiting for %s", added, sorted(known))
                return {"status": "ignored", "reason": "different label added"}

        backend = _resolve_backend(pr.get("labels", []))
        if backend is None:
            logger.info(
                "Ignored PR #%d: no review label among %s", pr["number"], sorted(known)
            )
            return {"status": "ignored", "reason": "missing required label"}

        if action == "opened":
            trigger = "new PR"
        elif action == "synchronize":
            trigger = "new commits pushed"
        else:
            trigger = "label added"

        _schedule_pr(repo["full_name"], pr["number"], trigger, backend)
        return {"status": "ok", "pr": pr["number"], "backend": backend}

    if x_github_event == "pull_request_review_comment" and action == "created":
        sender = data["comment"]["user"]["login"]
        if sender == BOT_LOGIN:
            logger.info("Ignored own review comment on PR")
            return {"status": "ignored", "reason": "own review comment"}

        backend = _resolve_backend(data["pull_request"].get("labels", []))
        if backend != "pi":
            logger.info("Ignored review comment: PR has no Pi review label")
            return {"status": "ignored", "reason": "no Pi review label"}

        repo = data["repository"]
        pr_number = data["pull_request"]["number"]
        _schedule_pr(repo["full_name"], pr_number, f"review comment from @{sender}", backend)
        return {"status": "ok", "pr": pr_number}

    if x_github_event == "pull_request_review" and action == "submitted":
        review = data["review"]
        sender = review["user"]["login"]
        state = review.get("state", "")

        if sender == BOT_LOGIN:
            logger.info("Ignored own review on PR")
            return {"status": "ignored", "reason": "own review"}

        if state != "commented":
            logger.info("Ignored review with state %r from @%s", state, sender)
            return {"status": "ignored", "reason": f"review state: {state}"}

        backend = _resolve_backend(data["pull_request"].get("labels", []))
        if backend != "pi":
            logger.info("Ignored review: PR has no Pi review label")
            return {"status": "ignored", "reason": "no Pi review label"}

        repo = data["repository"]
        pr_number = data["pull_request"]["number"]
        _schedule_pr(repo["full_name"], pr_number, f"review (comment) from @{sender}", backend)
        return {"status": "ok", "pr": pr_number}

    if x_github_event == "issue_comment" and action == "created":
        # Only handle comments on PRs (they have a pull_request key)
        issue = data["issue"]
        if "pull_request" not in issue:
            logger.info("Ignored issue_comment on non-PR issue #%d", issue["number"])
            return {"status": "ignored", "reason": "not a PR comment"}

        # Ignore our own comments to prevent infinite loops
        sender = data["comment"]["user"]["login"]
        if sender == BOT_LOGIN:
            logger.info("Ignored own comment on #%d", issue["number"])
            return {"status": "ignored", "reason": "own comment"}

        backend = _resolve_backend(issue.get("labels", []))
        if backend != "pi":
            logger.info("Ignored issue comment: PR #%d has no Pi review label", issue["number"])
            return {"status": "ignored", "reason": "no Pi review label"}

        repo = data["repository"]
        _schedule_pr(repo["full_name"], issue["number"], f"comment from @{sender}", backend)
        return {"status": "ok", "pr": issue["number"]}

    logger.info("Ignored event: %s/%s", x_github_event, action)
    return {"status": "ignored", "reason": f"{x_github_event}/{action}"}


def _verify_signature(payload: bytes, signature: str) -> None:
    expected = "sha256=" + hmac.new(
        settings.github_webhook_secret.encode(),
        payload,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid signature")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
