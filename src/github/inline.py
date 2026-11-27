"""Inline review comment validation.

GitHub rejects the *whole* batch review when a single comment points at a line
outside the PR diff, so every inline is checked against the changed files and
their hunk ranges first. Comments that cannot be attached are demoted into the
summary as file-level notes instead of being dropped silently.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .text import one_line

# `@@ -old_start,old_count +new_start,new_count @@`; counts default to 1.
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)

# Section heading used when inlines are folded into the review body.
FILE_LEVEL_HEADING = "### Notes (file-level)"


def hunk_ranges(patch: str | None) -> list[tuple[int, int]]:
    """Inclusive line ranges of the new side of a file's diff."""
    ranges: list[tuple[int, int]] = []
    for match in _HUNK_RE.finditer(patch or ""):
        start = int(match.group(1))
        count = int(match.group(2) or "1")
        if count <= 0:
            continue
        ranges.append((start, start + count - 1))
    return ranges


def changed_ranges(files: Iterable[tuple[str, str | None]]) -> dict[str, list[tuple[int, int]]]:
    """Map ``path → hunk ranges`` for every file changed by the PR.

    ``files`` is a sequence of ``(filename, patch)`` pairs (PyGithub's
    ``pr.get_files()``). Files without a patch (binary, too large) map to an
    empty list: they cannot carry an inline comment.
    """
    ranges: dict[str, list[tuple[int, int]]] = {}
    for filename, patch in files:
        if not filename:
            continue
        ranges[clean_path(filename)] = hunk_ranges(patch)
    return ranges


def clean_path(path: str) -> str:
    return (path or "").strip().lstrip("./")


def _line_ok(ranges: dict[str, list[tuple[int, int]]], path: str, line: object) -> bool:
    if not isinstance(line, int) or line <= 0:
        return False
    return any(start <= line <= end for start, end in ranges.get(path, []))


def split_comments(
    comments: Iterable[dict], ranges: dict[str, list[tuple[int, int]]]
) -> tuple[list[dict], list[dict]]:
    """Return ``(attachable, demoted)``.

    A comment on the left side (``side: LEFT``) refers to the old file, whose
    hunks we do not track here — it is passed through untouched.
    """
    valid: list[dict] = []
    demoted: list[dict] = []
    for raw in comments:
        if not isinstance(raw, dict):
            continue
        comment = dict(raw)
        comment["path"] = clean_path(str(comment.get("path") or ""))
        comment.setdefault("side", "RIGHT")
        body = comment.get("body") or ""
        if not body.strip():
            continue
        if comment["side"] == "LEFT" or not ranges:
            valid.append(comment)
            continue
        path = comment["path"]
        line = comment.get("line")
        if path in ranges and _line_ok(ranges, path, line):
            valid.append(comment)
            continue
        comment["reason"] = _demote_reason(ranges, path, line)
        demoted.append(comment)
    return valid, demoted


def _demote_reason(
    ranges: dict[str, list[tuple[int, int]]], path: str, line: object
) -> str:
    if not path:
        return "no path"
    if path not in ranges:
        return "file is not in the PR diff"
    if not isinstance(line, int) or line <= 0:
        return "no line number"
    return f"line {line} is not in the diff hunks"


def append_file_level_notes(body: str, demoted: Iterable[dict]) -> str:
    """Fold demoted inlines into the summary under a file-level heading."""
    items = list(demoted)
    if not items:
        return body
    lines = [body.rstrip(), ""] if body.strip() else []
    lines += [FILE_LEVEL_HEADING, ""]
    for comment in items:
        # No line number: that is exactly why the comment could not be attached.
        location = f"`{comment.get('path') or '(unknown file)'}`"
        lines.append(f"- {location} — {one_line(str(comment.get('body') or ''))}")
    return "\n".join(lines).strip()
