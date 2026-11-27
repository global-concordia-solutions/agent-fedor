"""Posting pipeline for the Pi backend (review, approve, comment, reply).

Everything the review agent publishes goes through here, not straight into the
CLI commands, so the three safety nets of task 031 apply to every posting:

* :func:`normalize_body` — literal ``\\n`` never reaches GitHub;
* inline validation — a comment outside the diff is demoted into the summary
  instead of failing the whole batch review;
* same-SHA skip — the bot does not re-review a commit it already reviewed.

The functions take a PyGithub ``PullRequest``, so tests feed them fakes.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from . import inline as inline_mod
from .config import settings
from .text import loads_loose, normalize_body

logger = logging.getLogger(__name__)

# Review states that mean "the bot already said something about this commit".
_DONE_STATES = ("APPROVED", "COMMENTED")
# Approving again only makes noise when the commit is already approved.
APPROVED_STATES = ("APPROVED",)


class ReviewFileError(ValueError):
    """The review file is unreadable or is not a JSON object."""


def load_review_file(path: str | Path) -> dict[str, Any]:
    """Read a review payload written by the agent (loose JSON, see ``text.py``)."""
    file = Path(path).expanduser()
    try:
        raw = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReviewFileError(f"cannot read review file {file}: {exc}") from exc
    try:
        data = loads_loose(raw)
    except ValueError as exc:
        raise ReviewFileError(f"review file {file} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ReviewFileError(f"review file {file} must contain a JSON object")
    return data


def load_text_file(path: str | Path) -> str:
    """Read a message body written by the agent."""
    file = Path(path).expanduser()
    try:
        return file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReviewFileError(f"cannot read message file {file}: {exc}") from exc


def already_reviewed(
    pr, head_sha: str, *, states: tuple[str, ...] = _DONE_STATES, bot_login: str | None = None
) -> str | None:
    """Return a log line when the bot already reviewed this commit, else None."""
    login = bot_login or settings.bot_login
    try:
        reviews = list(pr.get_reviews())
    except Exception:  # noqa: BLE001 — never block a review on a listing hiccup
        logger.warning("Could not list reviews of %s#%s", _slug(pr), getattr(pr, "number", "?"))
        return None
    for review in reviews:
        user = getattr(review, "user", None)
        user_login = getattr(user, "login", None)
        state = (getattr(review, "state", "") or "").upper()
        if user_login != login or state not in states:
            continue
        if getattr(review, "commit_id", None) != head_sha:
            continue
        return (
            f"skip: already reviewed {head_sha[:12]} "
            f"({state.lower()} review {getattr(review, 'id', '?')})"
        )
    return None


def file_ranges(pr) -> dict[str, list[tuple[int, int]]]:
    """Hunk ranges of every changed file, fetched from GitHub."""
    try:
        files = pr.get_files()
    except Exception:  # noqa: BLE001
        logger.warning("Could not list PR files; skipping inline validation", exc_info=True)
        return {}
    return inline_mod.changed_ranges((f.filename, getattr(f, "patch", None)) for f in files)


def prepare_review(
    review: dict[str, Any], ranges: dict[str, list[tuple[int, int]]]
) -> tuple[str, list[dict], list[dict], bool]:
    """Normalize the body and split inlines into attachable and demoted ones.

    Returns ``(body, valid, demoted, normalized)``.
    """
    body, stats = normalize_body(str(review.get("body") or ""))
    if stats.changed:
        logger.info("Normalized review body (%s)", stats.describe())

    comments: list[dict] = []
    for raw in review.get("comments") or []:
        if not isinstance(raw, dict):
            continue
        cleaned, cstats = normalize_body(str(raw.get("body") or ""))
        if cstats.changed:
            logger.info(
                "Normalized inline comment on %s:%s (%s)",
                raw.get("path"),
                raw.get("line"),
                cstats.describe(),
            )
        comments.append({**raw, "body": cleaned})

    valid, demoted = inline_mod.split_comments(comments, ranges)
    if demoted:
        logger.info(
            "Moved %d inline comment(s) into the review summary: %s",
            len(demoted),
            ", ".join(f"{c.get('path')}:{c.get('line')} ({c.get('reason')})" for c in demoted),
        )
        body = inline_mod.append_file_level_notes(body, demoted)
    return body, valid, demoted, stats.changed


def submit_review(
    pr,
    event: str,
    review: dict[str, Any],
    *,
    ranges: dict[str, list[tuple[int, int]]] | None = None,
    force: bool = False,
    bot_login: str | None = None,
) -> dict[str, Any]:
    """Post one review, with normalization, inline validation and a fallback."""
    head_sha = pr.head.sha
    if not force:
        skip = already_reviewed(pr, head_sha, bot_login=bot_login)
        if skip:
            logger.info(skip)
            return {"skipped": skip, "inline": 0, "demoted": 0, "rejected": 0}

    checked = ranges if ranges is not None else file_ranges(pr)
    body, valid, demoted, _ = prepare_review(review, checked)

    if not valid:
        if not body.strip():
            logger.warning("Nothing to post on %s#%s: empty review", _slug(pr), pr.number)
            return {"inline": 0, "demoted": len(demoted), "rejected": 0}
        pr.create_review(event=event, body=body)
        logger.info("Submitted %s review on %s#%s (summary only)", event, _slug(pr), pr.number)
        return {"inline": 0, "demoted": len(demoted), "rejected": 0}

    posted = 0
    rejected: list[dict] = []
    try:
        pr.create_review(event=event, body=body, comments=valid)
        posted = len(valid)
        logger.info(
            "Submitted %s review on %s#%s: %d inline, %d demoted",
            event, _slug(pr), pr.number, posted, len(demoted),
        )
        return {"inline": posted, "demoted": len(demoted), "rejected": 0}
    except Exception as exc:  # noqa: BLE001 — GitHub 422s the whole batch
        logger.warning("Batch review rejected (%s); posting inlines one by one", exc)

    for comment in valid:
        try:
            pr.create_review_comment(
                body=comment["body"],
                commit=head_sha,
                path=comment["path"],
                line=comment["line"],
                side=comment.get("side", "RIGHT"),
            )
            posted += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Inline comment failed on %s:%s (%s)",
                comment["path"], comment["line"], exc,
            )
            comment["reason"] = str(exc)
            rejected.append(comment)

    # The batch failed, so the summary was never published: say it in an issue
    # comment, together with the findings GitHub refused to attach.
    body = inline_mod.append_file_level_notes(body, rejected)
    try:
        pr.create_issue_comment(body)
    except Exception:  # noqa: BLE001
        logger.warning("Could not post the review summary", exc_info=True)

    logger.info(
        "Review on %s#%s posted individually: %d inline, %d rejected",
        _slug(pr), pr.number, posted, len(rejected),
    )
    return {"inline": posted, "demoted": len(demoted), "rejected": len(rejected)}


def post_comment(pr, body: str) -> dict[str, Any]:
    """Post an issue comment with the body normalized."""
    text, stats = normalize_body(body)
    if stats.changed:
        logger.info("Normalized comment body (%s)", stats.describe())
    pr.create_issue_comment(text)
    logger.info("Commented on %s#%s", _slug(pr), pr.number)
    return {"normalized": stats.changed}


def reply_comment(pr, comment_id: int, body: str) -> dict[str, Any]:
    """Reply inside a review thread with the body normalized."""
    text, stats = normalize_body(body)
    if stats.changed:
        logger.info("Normalized reply body (%s)", stats.describe())
    pr.create_review_comment_reply(comment_id, text)
    logger.info("Replied to comment %d on %s#%s", comment_id, _slug(pr), pr.number)
    return {"normalized": stats.changed}


def approve(pr, message: str = "", *, force: bool = False, bot_login: str | None = None):
    """Approve the PR unless this commit is already approved by the bot."""
    head_sha = pr.head.sha
    if not force:
        skip = already_reviewed(pr, head_sha, states=APPROVED_STATES, bot_login=bot_login)
        if skip:
            logger.info(skip)
            return {"skipped": skip}

    text, stats = normalize_body(message or "")
    if stats.changed:
        logger.info("Normalized approval message (%s)", stats.describe())

    kwargs: dict[str, Any] = {"event": "APPROVE"}
    if text.strip():
        kwargs["body"] = text
    pr.create_review(**kwargs)
    logger.info("Approved %s#%s", _slug(pr), pr.number)
    return {"approved": True}


def _slug(pr) -> str:
    try:
        return pr.base.repo.full_name
    except Exception:  # noqa: BLE001
        return "?"
