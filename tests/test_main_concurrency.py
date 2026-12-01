"""One PR is reviewed by at most one run at a time.

Two runs on the same PR share a clone directory (``<CLONE_DIR>/<head_sha>``): the
second one deletes the tree the first is still reading, so the guard below is a
correctness requirement, not an optimisation (seen live on shelter#1193).
"""

from __future__ import annotations

import asyncio

from src.github import main
from src.github.config import settings


async def _drain() -> None:
    """Await every scheduled task until nothing is left."""
    while main._pending or main._running:
        tasks = [t for t in (*main._pending.values(), *main._running.values()) if not t.done()]
        if not tasks:
            break
        await asyncio.gather(*tasks, return_exceptions=True)


async def _twice(pr: int, first: str, second: str) -> None:
    main._schedule_pr("o/r", pr, first)
    await _drain()
    main._schedule_pr("o/r", pr, second)
    await _drain()


async def _two_prs() -> None:
    main._schedule_pr("o/r", 7, "label added")
    main._schedule_pr("o/r", 8, "label added")
    await _drain()


def test_a_second_trigger_while_a_review_runs_is_skipped(monkeypatch) -> None:
    started: list[int] = []
    release = asyncio.Event()

    async def _handle(repo, pr, trigger):
        started.append(pr)
        await release.wait()

    monkeypatch.setattr(main, "_handle_pr", _handle)
    monkeypatch.setattr(settings, "webhook_delay", 0)

    async def _scenario() -> None:
        main._schedule_pr("o/r", 7, "label added")
        await asyncio.sleep(0.01)  # first run is in progress, blocked on release
        main._schedule_pr("o/r", 7, "new commits pushed")
        await asyncio.sleep(0.01)
        assert started == [7], "the second trigger must not start a second run"
        assert "o/r#7" in main._running
        release.set()
        await asyncio.gather(*main._running.values(), return_exceptions=True)

    asyncio.run(_scenario())
    assert main._running == {}


def test_a_new_trigger_after_the_run_finished_starts_again(monkeypatch) -> None:
    started: list[str] = []

    async def _handle(repo, pr, trigger):
        started.append(trigger)

    monkeypatch.setattr(main, "_handle_pr", _handle)
    monkeypatch.setattr(settings, "webhook_delay", 0)

    asyncio.run(_twice(7, "label added", "new commits pushed"))

    assert started == ["label added", "new commits pushed"]


def test_different_prs_run_concurrently(monkeypatch) -> None:
    started: list[int] = []

    async def _handle(repo, pr, trigger):
        started.append(pr)
        await asyncio.sleep(0)

    monkeypatch.setattr(main, "_handle_pr", _handle)
    monkeypatch.setattr(settings, "webhook_delay", 0)

    asyncio.run(_two_prs())

    assert sorted(started) == [7, 8]
