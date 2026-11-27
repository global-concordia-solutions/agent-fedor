"""The review agent must be able to write its review file (task 031)."""

from __future__ import annotations

from src.github.reviewer import AGENT_TOOLS


def test_agent_has_the_write_tool() -> None:
    tools = AGENT_TOOLS.split(",")
    assert "write" in tools
    assert {"read", "grep", "find", "ls", "bash"} <= set(tools)
