"""Label plumbing for the review workflow.

The labels are the state of a PR, so they must exist before a reviewer tries to set
them: GitHub's issue API silently ignores an unknown label, which would leave a PR
with no visible state at all. Every write here is idempotent and best-effort — a
label API hiccup must never turn a posted review into a failed run.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def names(pr) -> set[str]:
    return {label.name for label in pr.get_labels()}


def ensure(repo, name: str) -> None:
    """Create the label on the repository if it is missing. Never raises."""
    if not name:
        return
    try:
        repo.get_label(name)
        return
    except Exception:  # noqa: BLE001 — absent label comes back as 404 UnknownObjectException
        pass
    try:
        repo.create_label(name, "ededed", "agent-fedor review workflow")
        logger.info("Created label %r on %s", name, getattr(repo, "full_name", "?"))
    except Exception:  # noqa: BLE001
        logger.warning("Could not create label %r", name, exc_info=True)


def add(pr, name: str) -> bool:
    """Add a label to the PR. Returns True when the PR changed."""
    if not name:
        return False
    try:
        if name in names(pr):
            logger.info("Label %r already on PR #%s", name, _number(pr))
            return False
        pr.add_to_labels(name)
        logger.info("Added label %r to PR #%s", name, _number(pr))
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Could not add label %r to PR #%s", name, _number(pr), exc_info=True)
        return False


def remove(pr, name: str) -> bool:
    """Take a label off the PR. Returns True when the PR changed."""
    if not name:
        return False
    try:
        if name not in names(pr):
            logger.info("Label %r not on PR #%s", name, _number(pr))
            return False
        pr.remove_from_labels(name)
        logger.info("Removed label %r from PR #%s", name, _number(pr))
        return True
    except Exception:  # noqa: BLE001
        logger.warning("Could not remove label %r from PR #%s", name, _number(pr), exc_info=True)
        return False


def _number(pr) -> str:
    return str(getattr(pr, "number", "?"))
