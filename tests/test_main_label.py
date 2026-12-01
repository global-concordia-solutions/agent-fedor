"""The labels are the state of a PR: claimed before the run, released by the agent."""

from __future__ import annotations

import asyncio

import pytest

from src.github import main
from src.github.config import settings


class _Label:
    def __init__(self, name: str) -> None:
        self.name = name


class _PR:
    number = 7
    head = type("Head", (), {"sha": "deadbeefcafe"})()
    base = type("Base", (), {"sha": "base"})()

    def __init__(self, labels: list[str], *, fail_removal: bool = False) -> None:
        self._labels = [_Label(name) for name in labels]
        self.calls: list[str] = []
        self.fail_removal = fail_removal

    def get_reviews(self):
        return []

    def get_issue_comments(self):
        return []

    def create_issue_comment(self, body: str) -> None:
        self.calls.append(f"comment:{body[:20]}")

    def get_labels(self):
        return list(self._labels)

    def add_to_labels(self, name: str) -> None:
        self.calls.append(f"+{name}")
        self._labels.append(_Label(name))

    def remove_from_labels(self, name: str) -> None:
        if self.fail_removal:
            raise RuntimeError("label API is down")
        self.calls.append(f"-{name}")
        self._labels = [label for label in self._labels if label.name != name]


class _Repo:
    clone_url = "https://github.com/o/r"
    full_name = "o/r"

    def __init__(self, pr: _PR) -> None:
        self._pr = pr

    def get_pull(self, _number):
        return self._pr

    def get_label(self, name):
        raise RuntimeError("404 UnknownObjectException")

    def create_label(self, name, color="", description=""):
        return _Label(name)


def _run(monkeypatch, pr: _PR, *, agent_fails: bool = False) -> None:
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
            raise RuntimeError("provider returned 402")
        return "done"

    monkeypatch.setattr(main, "clone_pr", _clone)
    monkeypatch.setattr(main, "run_agent", _agent)
    asyncio.run(main._handle_pr("o/r", 7, "new commits pushed"))


def test_running_review_takes_the_trigger_label_and_marks_the_pr(monkeypatch) -> None:
    pr = _PR(["need_review", "bug"])
    _run(monkeypatch, pr)
    assert pr.calls == ["-need_review", "+in_review"]


def test_pr_without_the_trigger_label_is_still_marked(monkeypatch) -> None:
    # A developer comment or a re-run on a labelled PR still shows "in review".
    pr = _PR(["bug"])
    _run(monkeypatch, pr)
    assert pr.calls == ["+in_review"]


def test_claiming_can_be_switched_off(monkeypatch) -> None:
    monkeypatch.setattr(settings, "review_remove_label", False)
    pr = _PR(["need_review"])
    _run(monkeypatch, pr)
    assert pr.calls == []


def test_failed_review_leaves_no_in_progress_label(monkeypatch) -> None:
    pr = _PR(["need_review"])
    _run(monkeypatch, pr, agent_fails=True)
    assert "-in_review" in pr.calls
    assert "+review_failed" in pr.calls


def test_label_removal_failure_does_not_break_the_review(monkeypatch) -> None:
    pr = _PR(["need_review"], fail_removal=True)
    _run(monkeypatch, pr)  # must not raise
    # failed removals only log; the review still runs and the run is still marked
    assert pr.calls == ["+in_review"]
