"""The webhook handler must not spend a run (or a clone) on an already reviewed commit."""

from __future__ import annotations

import asyncio

from src.github import main


class _User:
    def __init__(self, login: str) -> None:
        self.login = login


class _Review:
    def __init__(self, login: str, state: str, commit_id: str) -> None:
        self.user = _User(login)
        self.state = state
        self.commit_id = commit_id
        self.id = 5


class _PR:
    number = 7
    head = type("Head", (), {"sha": "deadbeefcafe"})()
    base = type("Base", (), {"sha": "base"})()

    def __init__(self, reviews: list[_Review]) -> None:
        self._reviews = reviews

    def get_reviews(self):
        return self._reviews


class _Repo:
    clone_url = "https://github.com/o/r"

    def __init__(self, pr: _PR) -> None:
        self._pr = pr

    def get_pull(self, _number):
        return self._pr


def _run(monkeypatch, pr: _PR, trigger: str) -> list[str]:
    events: list[str] = []
    monkeypatch.setattr(main, "get_installation_id", lambda repo: 1)
    monkeypatch.setattr(main, "get_installation_token", lambda iid: "token")
    monkeypatch.setattr(main, "get_github_client", lambda iid, token=None: object())
    monkeypatch.setattr(main, "PROJECT_DIR", main.PROJECT_DIR)

    class _GH:
        def get_repo(self, name):
            return _Repo(pr)

    monkeypatch.setattr(main, "get_github_client", lambda iid, token=None: _GH())

    async def _clone(url, sha, token):
        events.append("clone")
        return "/clone"

    async def _agent(prompt, cwd):
        events.append("agent")
        return "done"

    monkeypatch.setattr(main, "clone_pr", _clone)
    monkeypatch.setattr(main, "run_agent", _agent)
    asyncio.run(main._handle_pr("o/r", 7, trigger, "pi"))
    return events


def test_already_reviewed_commit_is_skipped_before_the_clone(monkeypatch) -> None:
    pr = _PR([_Review("gcs-fedor[bot]", "COMMENTED", "deadbeefcafe")])
    assert _run(monkeypatch, pr, "new commits pushed") == []


def test_label_added_on_the_same_commit_is_skipped(monkeypatch) -> None:
    pr = _PR([_Review("gcs-fedor[bot]", "APPROVED", "deadbeefcafe")])
    assert _run(monkeypatch, pr, "label added") == []


def test_developer_comment_on_the_same_commit_still_runs(monkeypatch) -> None:
    pr = _PR([_Review("gcs-fedor[bot]", "COMMENTED", "deadbeefcafe")])
    assert _run(monkeypatch, pr, "review comment from @dev") == ["clone", "agent"]


def test_new_commit_after_the_previous_review_runs(monkeypatch) -> None:
    pr = _PR([_Review("gcs-fedor[bot]", "COMMENTED", "0" * 40)])
    assert _run(monkeypatch, pr, "new commits pushed") == ["clone", "agent"]
