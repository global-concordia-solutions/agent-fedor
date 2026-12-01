"""A failed review must leave a mark on the PR, without spending another LLM call."""

from __future__ import annotations

import asyncio

import pytest

from src.github import failure, main
from src.github.config import settings


class _Label:
    def __init__(self, name: str) -> None:
        self.name = name


class _Comment:
    def __init__(self, body: str) -> None:
        self.body = body


class _PR:
    number = 7
    head = type("Head", (), {"sha": "deadbeefcafe"})()
    base = type("Base", (), {"sha": "base"})()

    def __init__(
        self,
        labels: list[str] | None = None,
        *,
        fail_label: bool = False,
        fail_comment: bool = False,
    ) -> None:
        self._labels = [_Label(name) for name in (labels or [])]
        self.comments: list[_Comment] = []
        self.fail_label = fail_label
        self.fail_comment = fail_comment

    def get_labels(self):
        return list(self._labels)

    def add_to_labels(self, name: str) -> None:
        if self.fail_label:
            raise RuntimeError("label API is down")
        self._labels.append(_Label(name))

    def remove_from_labels(self, name: str) -> None:
        if self.fail_label:
            raise RuntimeError("label API is down")
        self._labels = [label for label in self._labels if label.name != name]

    def get_issue_comments(self):
        return list(self.comments)

    def create_issue_comment(self, body: str) -> None:
        if self.fail_comment:
            raise RuntimeError("comment API is down")
        self.comments.append(_Comment(body))


def _label_names(pr: _PR) -> set[str]:
    return {label.name for label in pr.get_labels()}


def test_failure_adds_label_and_one_comment() -> None:
    pr = _PR(["need_review"])
    failure.notify_review_failure(pr)
    assert settings.review_failed_label in _label_names(pr)
    assert "need_review" in _label_names(pr)  # user label kept
    assert len(pr.comments) == 1
    assert failure.FAILURE_MARKER in pr.comments[0].body


def test_repeat_failure_does_not_duplicate_the_comment() -> None:
    pr = _PR()
    failure.notify_review_failure(pr)
    failure.notify_review_failure(pr)
    assert len(pr.comments) == 1
    assert [label.name for label in pr.get_labels()].count(settings.review_failed_label) == 1


def test_label_being_present_is_not_an_error() -> None:
    pr = _PR([settings.review_failed_label])
    failure.notify_review_failure(pr)
    assert _label_names(pr) == {settings.review_failed_label}
    assert len(pr.comments) == 1


def test_comment_is_still_attempted_when_label_api_fails() -> None:
    pr = _PR(fail_label=True)
    failure.notify_review_failure(pr)  # must not raise
    assert len(pr.comments) == 1


def test_label_is_still_attempted_when_comment_api_fails() -> None:
    pr = _PR(fail_comment=True)
    failure.notify_review_failure(pr)  # must not raise
    assert settings.review_failed_label in _label_names(pr)


def test_comment_is_neutral_and_carries_no_secret_or_traceback() -> None:
    body = failure.failure_comment_body()
    assert "sk-or-v1" not in body
    assert "Traceback" not in body
    assert "APPROVED" not in body
    assert settings.review_failed_label in body
    assert settings.github_pr_label in body


def test_success_clears_the_failure_label() -> None:
    pr = _PR([settings.review_failed_label])
    failure.clear_review_failure(pr)
    assert settings.review_failed_label not in _label_names(pr)


def test_clear_is_a_no_op_when_absent_or_broken() -> None:
    failure.clear_review_failure(_PR())  # absent
    failure.clear_review_failure(_PR([settings.review_failed_label], fail_label=True))


# --- the webhook handler must call the helper on a real failure -------------------


class _Repo:
    clone_url = "https://github.com/o/r"
    full_name = "o/r"

    def get_label(self, name):
        raise RuntimeError("404 UnknownObjectException")

    def create_label(self, name, color="", description=""):
        return name

    def __init__(self, pr: _PR) -> None:
        self._pr = pr

    def get_pull(self, _number):
        return self._pr


def _run(monkeypatch, pr: _PR, *, agent_fails: bool = True) -> None:
    class _GH:
        def get_repo(self, _name):
            return _Repo(pr)

    monkeypatch.setattr(main, "get_installation_id", lambda repo: 1)
    monkeypatch.setattr(main, "get_installation_token", lambda iid: "token")
    monkeypatch.setattr(main, "get_github_client", lambda iid, token=None: _GH())

    async def _clone(url, sha, token):
        return "/clone"

    async def _agent(prompt, cwd):
        if agent_fails:
            raise RuntimeError("401 invalid api key sk-or-v1-DEADBEEF")
        return "done"

    monkeypatch.setattr(main, "clone_pr", _clone)
    monkeypatch.setattr(main, "run_agent", _agent)
    asyncio.run(main._handle_pr("o/r", 7, "new commits pushed"))


def test_handler_signals_failure_and_keeps_the_cause_private(monkeypatch) -> None:
    pr = _PR(["need_review"])
    _run(monkeypatch, pr)
    assert settings.review_failed_label in _label_names(pr)
    assert len(pr.comments) == 1
    assert "sk-or-v1-DEADBEEF" not in pr.comments[0].body


def test_handler_failure_marks_the_pr_and_drops_the_in_progress_label(monkeypatch) -> None:
    # The request label was consumed when the run started, so a failure leaves
    # ``review_failed`` alone: the retry recipe is "remove it, re-add need_review".
    pr = _PR(["need_review", settings.review_in_progress_label])
    _run(monkeypatch, pr)
    names = _label_names(pr)
    assert settings.review_failed_label in names
    assert settings.review_in_progress_label not in names


def test_handler_success_clears_failure_label(monkeypatch) -> None:
    pr = _PR(["need_review", settings.review_failed_label])
    pr.get_reviews = lambda: []  # type: ignore[method-assign]
    _run(monkeypatch, pr, agent_fails=False)
    assert settings.review_failed_label not in _label_names(pr)
