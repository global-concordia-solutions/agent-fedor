import asyncio
import hashlib
import hmac
import logging
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request

from .config import settings
from .github_app import get_github_client, get_installation_id, get_installation_token
from . import failure, labels, post
from .prompt import build_prompt
from .reviewer import clone_pr, run_agent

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


async def _handle_pr(repo_full_name: str, pr_number: int, trigger: str) -> None:
    pr = None
    repo = None
    try:
        logger.info("Handling %s for %s#%d", trigger, repo_full_name, pr_number)
        installation_id = get_installation_id(repo_full_name)
        token = get_installation_token(installation_id)
        gh = get_github_client(installation_id, token)
        repo = gh.get_repo(repo_full_name)
        pr = repo.get_pull(pr_number)

        if trigger in REVIEW_TRIGGERS and settings.review_skip_same_sha:
            skip = post.already_reviewed(pr, pr.head.sha)
            if skip:
                # Same commit already reviewed: do not clone, do not spend a run.
                logger.info("%s for %s#%d — %s", skip, repo_full_name, pr_number, trigger)
                return

        # The label is the request, so it is taken off before the review starts: from
        # now on the PR says "a reviewer is working on it" and never looks queued
        # twice. The reviewer sets the outcome label itself (task 034), so nothing is
        # released after the run.
        _claim(pr, repo)

        clone_path = await clone_pr(repo.clone_url, pr.head.sha, token)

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
    except Exception:
        # The webhook already answered 200, so GitHub will not retry: tell the PR
        # itself that the review did not happen (task 032), then keep the cause in
        # the journal only.
        logger.exception("Review failed for %s#%d", repo_full_name, pr_number)
        if pr is not None:
            failure.notify_review_failure(pr, repo)


def _claim(pr, repo) -> None:
    """Move the PR from "waiting for review" to "in review".

    Best-effort on purpose: a label API hiccup must not stop a review that is
    otherwise ready to run.
    """
    if not settings.review_remove_label:
        return
    for label in settings.workflow_labels:
        labels.ensure(repo, label)
    if settings.github_pr_label:
        labels.remove(pr, settings.github_pr_label)
    labels.add(pr, settings.review_in_progress_label)


BOT_LOGIN = settings.bot_login


def _known_labels() -> set[str]:
    """Labels that ask for a review."""
    return {settings.github_pr_label} if settings.github_pr_label else set()


def _wants_review(labels: list[dict]) -> bool:
    """Whether the PR carries the label that asks for a review.

    If no label is configured at all, every PR event goes to the reviewer, as
    before the label became mandatory.
    """
    if not settings.github_pr_label:
        return True
    return settings.github_pr_label in {label.get("name") for label in labels}


# Pending debounce timers, the run queue and the runs in progress live apart so that
# "where is my PR?" is answerable from the journal: a PR with the trigger label still
# on it is queued, a PR with ``in_review`` is actually being reviewed.
_pending: dict[str, asyncio.Task] = {}
# key -> trigger, in arrival order. A PR appears once however many webhooks it sends.
_queue: dict[str, str] = {}
# key -> the run in progress. Two runs on one PR share the same clone directory
# (``<CLONE_DIR>/<head_sha>``) and the second one deletes it under the first, so a PR
# is never reviewed twice at the same time (seen on shelter#1193).
_running: dict[str, asyncio.Task] = {}


def _schedule_pr(repo_full_name: str, pr_number: int, trigger: str) -> None:
    """Debounce: reset the timer for this PR, then enqueue it when the timer fires.

    A burst of webhooks for one PR collapses into a single queued run; how many of
    them actually run at once is bounded by ``REVIEW_MAX_CONCURRENT`` (see ``_pump``).
    """
    key = f"{repo_full_name}#{pr_number}"

    old = _pending.pop(key, None)
    if old and not old.done():
        old.cancel()
        logger.info("Debounce: reset timer for %s", key)

    async def _delayed():
        delay = settings.webhook_delay
        logger.info("Waiting %ds before handling %s (%s)", delay, key, trigger)
        await asyncio.sleep(delay)
        _pending.pop(key, None)
        _enqueue(key, repo_full_name, pr_number, trigger)

    _pending[key] = asyncio.create_task(_delayed())


def _enqueue(key: str, repo_full_name: str, pr_number: int, trigger: str) -> None:
    """Put a PR in line. Idempotent: a queued or running PR keeps its place."""
    if key in _running:
        logger.info("Skip %s (%s): a review is already running", key, trigger)
        return
    if key in _queue:
        logger.info("Already queued: %s (%s)", key, trigger)
        return
    _queue[key] = trigger
    logger.info(
        "Queued %s (%s); %d running, %d waiting", key, trigger, len(_running), len(_queue)
    )
    _pump()


def _pump() -> None:
    """Start queued PRs while there is capacity.

    ``REVIEW_MAX_CONCURRENT`` gates *how many run at once*, not how many are accepted:
    a burst of labels queues up and each PR starts as a slot frees.
    """
    limit = max(1, settings.review_max_concurrent)
    while _queue and len(_running) < limit:
        key = next(iter(_queue))
        trigger = _queue.pop(key)
        repo_full_name, pr_number = key.rsplit("#", 1)
        task = asyncio.create_task(_handle_pr(repo_full_name, int(pr_number), trigger))
        _running[key] = task
        task.add_done_callback(lambda t, k=key: _finished(k, t))


def _finished(key: str, task: asyncio.Task) -> None:
    if _running.get(key) is task:
        _running.pop(key, None)
    if task.cancelled():
        logger.info("Run for %s was cancelled", key)
    elif task.exception() is not None:
        logger.error("Run for %s crashed: %s", key, task.exception())
    _pump()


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

        if not _wants_review(pr.get("labels", [])):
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

        _schedule_pr(repo["full_name"], pr["number"], trigger)
        return {"status": "ok", "pr": pr["number"]}

    if x_github_event == "pull_request_review_comment" and action == "created":
        sender = data["comment"]["user"]["login"]
        if sender == BOT_LOGIN:
            logger.info("Ignored own review comment on PR")
            return {"status": "ignored", "reason": "own review comment"}

        if not _wants_review(data["pull_request"].get("labels", [])):
            logger.info("Ignored review comment: PR has no review label")
            return {"status": "ignored", "reason": "no review label"}

        repo = data["repository"]
        pr_number = data["pull_request"]["number"]
        _schedule_pr(repo["full_name"], pr_number, f"review comment from @{sender}")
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

        if not _wants_review(data["pull_request"].get("labels", [])):
            logger.info("Ignored review: PR has no review label")
            return {"status": "ignored", "reason": "no review label"}

        repo = data["repository"]
        pr_number = data["pull_request"]["number"]
        _schedule_pr(repo["full_name"], pr_number, f"review (comment) from @{sender}")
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

        if not _wants_review(issue.get("labels", [])):
            logger.info("Ignored issue comment: PR #%d has no review label", issue["number"])
            return {"status": "ignored", "reason": "no review label"}

        repo = data["repository"]
        _schedule_pr(repo["full_name"], issue["number"], f"comment from @{sender}")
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
