"""The trigger label is the request: a posted review takes it off the PR."""

from __future__ import annotations

import asyncio

import pytest

from src.github import main
from src.github.config import settings


class _Label:
    def __init__(self, name: str) -> None:
        self.name = name


class _RepoRef:
    full_name = "o/r"


class _PR:
    number = 7
    head = type("Head", (), {"sha": "deadbeefcafe"})()
    base = type("Base", (), {"sha": "base", "repo": _RepoRef()})()

    def __init__(self, labels: list[str], *, fail_removal: bool = False) -> None:
        self._labels = [_Label(name) for name in labels]
        self.removed: list[str] = []
        self.fail_removal = fail_removal

    def get_reviews(self):
        return []

    def get_labels(self):
        return list(self._labels)

    def remove_from_labels(self, name: str) -> None:
        if self.fail_removal:
            raise RuntimeError("label API is down")
        self.removed.append(name)
        self._labels = [label for label in self._labels if label.name != name]


class _Repo:
    clone_url = "https://github.com/o/r"

    def __init__(self, pr: _PR) -> None:
        self._pr = pr

    def get_pull(self, _number):
        return self._pr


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
    asyncio.run(main._handle_pr("o/r", 7, "new commits pushed", "pi"))


def test_successful_review_removes_the_trigger_label(monkeypatch) -> None:
    pr = _PR(["need_review", "bug"])
    _run(monkeypatch, pr)
    assert pr.removed == ["need_review"]


def test_failed_review_keeps_the_label(monkeypatch) -> None:
    pr = _PR(["need_review"])
    _run(monkeypatch, pr, agent_fails=True)
    assert pr.removed == []


def test_absent_label_is_not_touched(monkeypatch) -> None:
    pr = _PR(["bug"])
    _run(monkeypatch, pr)
    assert pr.removed == []


def test_label_removal_failure_does_not_break_the_review(monkeypatch) -> None:
    pr = _PR(["need_review"], fail_removal=True)
    _run(monkeypatch, pr)  # must not raise
    assert pr.removed == []


def test_removal_can_be_switched_off(monkeypatch) -> None:
    monkeypatch.setattr(settings, "review_remove_label", False)
    pr = _PR(["need_review"])
    _run(monkeypatch, pr)
    assert pr.removed == []
