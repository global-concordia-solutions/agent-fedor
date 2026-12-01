"""Failure signal for a review that could not be completed (task 032).

When the Pi review crashes (provider out of balance, timeout, clone failure) the
webhook already answered 200, so GitHub never retries and the PR would just stay
silent. Here the PR gets a ``review_failed`` label and one plain-language comment
— no extra LLM call, no provider cost.

Two rules drive the design:

* **Nothing from the exception reaches the PR.** Provider errors can contain keys,
  URLs with auth or fragments of the diff; the public comment is fixed text and
  the cause stays in the service journal.
* **One broken step must not hide the other.** Label and comment are worst-effort
  on their own: if GitHub rejects the label, the comment is still attempted and
  vice versa.
"""

from __future__ import annotations

import logging

from . import labels
from .config import settings

logger = logging.getLogger(__name__)

# Hidden marker used to keep repeat webhooks from spamming the same PR.
FAILURE_MARKER = "<!-- agent-fedor-review-failed -->"


def failure_comment_body() -> str:
    """Neutral, secret-free explanation with the retry recipe."""
    label = settings.review_failed_label
    trigger = settings.github_pr_label
    return "\n".join(
        [
            FAILURE_MARKER,
            "⚠️ **Review не выполнен.** Агент ревью завершился с ошибкой — возможно, "
            "временная проблема провайдера или закончился баланс API.",
            "",
            f"Проверьте/пополните баланс провайдера, удалите метку `{label}` "
            f"и заново поставьте `{trigger}`, чтобы повторить ревью.",
            "",
            "_Подробности остаются в журнале сервиса и сюда не попадают._",
        ]
    )


def notify_review_failure(pr, repo=None) -> None:
    """Mark the PR as failed and leave one deduplicated comment. Never raises.

    The in-progress label is dropped as well: the run is over, so leaving it would
    tell everyone that a reviewer is still working on the PR.
    """
    if repo is not None:
        labels.ensure(repo, settings.review_failed_label)
    labels.remove(pr, settings.review_in_progress_label)
    _add_failure_label(pr)
    _post_failure_comment(pr)


def clear_review_failure(pr) -> None:
    """Take the failure label off a PR whose review has just succeeded."""
    labels.remove(pr, settings.review_failed_label)


def _add_failure_label(pr) -> None:
    labels.add(pr, settings.review_failed_label)


def _post_failure_comment(pr) -> None:
    try:
        for comment in pr.get_issue_comments():
            if FAILURE_MARKER in (getattr(comment, "body", "") or ""):
                logger.info(
                    "Failure comment already present on PR #%s; not repeating", _number(pr)
                )
                return
        pr.create_issue_comment(failure_comment_body())
        logger.info("Posted failure comment on PR #%s", _number(pr))
    except Exception:  # noqa: BLE001
        logger.warning(
            "Could not post failure comment on PR #%s", _number(pr), exc_info=True
        )


def _number(pr) -> str:
    return str(getattr(pr, "number", "?"))
