import asyncio
import hashlib
import hmac
import logging
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request

from .config import settings
from .github_app import get_github_client, get_installation_id, get_installation_token
from . import failure, post
from .prompt import build_prompt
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

# Triggers that ask for a fresh review of the current commit. A developer comment
# or review on the same commit must still reach the agent (it replies in-thread).
REVIEW_TRIGGERS = ("new PR", "new commits pushed", "label added")


async def _handle_pr(
    repo_full_name: str, pr_number: int, trigger: str, backend: str = "pi"
) -> None:
    pr = None
    try:
        logger.info("Handling %s for %s#%d via %s", trigger, repo_full_name, pr_number, backend)
        installation_id = get_installation_id(repo_full_name)
        token = get_installation_token(installation_id)
        gh = get_github_client(installation_id, token)
        repo = gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)

        if backend == "pi" and trigger in REVIEW_TRIGGERS and settings.review_skip_same_sha:
            skip = post.already_reviewed(pr, pr.head.sha)
            if skip:
                # Same commit already reviewed: do not clone, do not spend a run.
                logger.info("%s for %s#%d — %s", skip, repo_full_name, pr_number, trigger)
                return

        clone_path = await clone_pr(repo.clone_url, pr.head.sha, token)

        if backend == "ocr":
            # OCR reviews the diff itself; it never approves and never talks back.
            # Pi is not involved: the PR is not handed to the agent prompt below.
            stats = await ocr_backend.review_pr(
                pr, clone_path, base_sha=pr.base.sha, head_sha=pr.head.sha
            )
            logger.info("OCR completed for %s#%d: %s", repo_full_name, pr_number, stats)
            return

        prompt = build_prompt(
            repo=repo_full_name,
            pr=pr_number,
            trigger=trigger,
            clone_path=clone_path,
            base_sha=pr.base.sha,
            head_sha=pr.head.sha,
        )
        result = await run_agent(prompt, PROJECT_DIR)
        logger.info("Agent completed for %s#%d: %s", repo_full_name, pr_number, result[:300])
        failure.clear_review_failure(pr)
        _release_trigger_label(pr, backend)
    except Exception:
        # The webhook already answered 200, so GitHub will not retry: tell the PR
        # itself that the review did not happen (task 032), then keep the cause in
        # the journal only. OCR keeps its own reporting.
        logger.exception("Review failed for %s#%d", repo_full_name, pr_number)
        if backend == "pi" and pr is not None:
            failure.notify_review_failure(pr)


def _release_trigger_label(pr, backend: str) -> None:
    """Drop the label that asked for this review once the review is posted.

    The label is the request: leaving it on the PR would make a reviewed PR look
    like it is still waiting. Removal is best-effort — a failed label update must
    not turn a good review into a failure.
    """
    if not settings.review_remove_label:
        return
    label = settings.ocr_label if backend == "ocr" else settings.github_pr_label
    if not label:
        return
    try:
        if label in {item.name for item in pr.get_labels()}:
            pr.remove_from_labels(label)
            logger.info(
                "Removed label %r from PR #%s", label, getattr(pr, "number", "?")
            )
    except Exception:  # noqa: BLE001
        logger.warning(
            "Could not remove label %r from PR #%s", label, getattr(pr, "number", "?"),
            exc_info=True,
        )


BOT_LOGIN = settings.bot_login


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
