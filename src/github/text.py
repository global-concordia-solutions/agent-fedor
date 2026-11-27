"""Text hygiene for everything Fedor posts.

Two problems this module exists for (task 031):

1. Models asked for a single-line command argument escape newlines as ``\\n``.
   Inside a JSON string ``\\n`` (backslash + n) is a *literal* two characters,
   not a line break, so GitHub renders one unreadable paragraph. The prompt now
   posts reviews from a file, and :func:`normalize_body` is the safety net: it
   turns literal escape sequences back into real whitespace and reports how many
   it had to fix, so the logs show when the model slipped again.
2. A JSON file written by hand naturally contains raw line breaks inside string
   values, which strict JSON forbids. :func:`loads_loose` repairs those instead
   of rejecting the file — the agent should not have to think about escaping.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

# Fenced code blocks and inline code spans are left alone: a shell snippet like
# `printf "a\nb"` is content, not a formatting mistake.
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_ESCAPE_RE = re.compile(r"\\r\\n|\\n|\\t")

_ESCAPES = {"\\r\\n": "\n", "\\n": "\n", "\\t": "\t"}


@dataclass
class NormalizationStats:
    """What :func:`normalize_body` changed — logged to spot escaping regressions."""

    escapes: int = 0
    blank_lines: int = 0
    trailing_spaces: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.escapes or self.blank_lines or self.trailing_spaces)

    def describe(self) -> str:
        return (
            f"{self.escapes} escape(s), {self.blank_lines} blank-line run(s), "
            f"{self.trailing_spaces} trailing-space line(s)"
        )


def normalize_body(text: str) -> tuple[str, NormalizationStats]:
    """Make a posting body readable markdown.

    * literal ``\\r\\n`` / ``\\n`` / ``\\t`` → real newline / tab;
    * runs of 3+ blank lines → one blank line (markdown paragraph break);
    * trailing spaces stripped line by line.

    Returns the cleaned text plus counters describing what was replaced.
    """
    stats = NormalizationStats()
    if not text:
        return text, stats

    text = _normalize_prose_outside_code(text, stats)

    raw_lines = text.split("\n")
    lines = [line.rstrip() for line in raw_lines]
    stats.trailing_spaces = sum(1 for old, new in zip(raw_lines, lines) if old != new)

    collapsed: list[str] = []
    blanks = 0
    for line in lines:
        if line:
            blanks = 0
            collapsed.append(line)
            continue
        blanks += 1
        if blanks > 2:
            stats.blank_lines += 1
            continue
        collapsed.append(line)

    return "\n".join(collapsed).strip("\n"), stats


def _normalize_prose_outside_code(text: str, stats: NormalizationStats) -> str:
    parts: list[str] = []
    pos = 0
    for fence in _FENCE_RE.finditer(text):
        parts.append(_normalize_prose(text[pos : fence.start()], stats))
        parts.append(fence.group(0))
        pos = fence.end()
    parts.append(_normalize_prose(text[pos:], stats))
    return "".join(parts)


def _normalize_prose(text: str, stats: NormalizationStats) -> str:
    def _replace(match: re.Match[str]) -> str:
        stats.escapes += 1
        return _ESCAPES[match.group(0)]

    parts: list[str] = []
    pos = 0
    for span in _INLINE_CODE_RE.finditer(text):
        parts.append(_ESCAPE_RE.sub(_replace, text[pos : span.start()]))
        parts.append(span.group(0))
        pos = span.end()
    parts.append(_ESCAPE_RE.sub(_replace, text[pos:]))
    return "".join(parts)


def loads_loose(text: str) -> Any:
    """Parse JSON, tolerating raw line breaks inside string values.

    Strict JSON is tried first. If it fails, control characters that appear
    inside string literals are escaped and the parse is retried — the common
    hand-written-file mistake, and the one the prompt asks the agent to make.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return json.loads(_escape_raw_control_chars(text))


def _escape_raw_control_chars(text: str) -> str:
    out: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            elif char == "\n":
                out.append("\\n")
                continue
            elif char == "\r":
                out.append("\\r")
                continue
            elif char == "\t":
                out.append("\\t")
                continue
        elif char == '"':
            in_string = True
        out.append(char)
    return "".join(out)


def one_line(text: str, limit: int = 300) -> str:
    """Flatten text to a single line for list items in a summary."""
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
