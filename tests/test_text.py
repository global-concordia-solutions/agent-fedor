"""Unit tests for text hygiene: the ``\\n`` sanitizer and the loose JSON reader."""

from __future__ import annotations

import json

from src.github.text import loads_loose, normalize_body, one_line


# --- normalize_body: literal escapes --------------------------------------


def test_literal_newline_becomes_real_line_break() -> None:
    text, stats = normalize_body("**Verdict:** LGTM\\n\\n**Checked:** tests")
    assert text == "**Verdict:** LGTM\n\n**Checked:** tests"
    assert stats.escapes == 2
    assert stats.changed


def test_literal_crlf_and_tab() -> None:
    text, stats = normalize_body("a\\r\\nb\\tc")
    assert text == "a\nb\tc"
    assert stats.escapes == 2


def test_clean_body_is_untouched() -> None:
    original = "## Verdict\n\nCOMMENT — because.\n\n- one\n- two"
    text, stats = normalize_body(original)
    assert text == original
    assert not stats.changed


def test_code_fences_and_inline_code_keep_their_backslashes() -> None:
    original = 'Run `printf "a\\nb"`:\n\n```sh\nprintf "a\\nb"\n```\n'
    text, stats = normalize_body(original)
    assert 'printf "a\\nb"' in text
    assert stats.escapes == 0


def test_blank_line_runs_collapse_to_two() -> None:
    text, stats = normalize_body("a\n\n\n\n\n\nb")  # 5 blank lines in a row
    assert text == "a\n\n\nb"  # ... collapsed to 2
    assert stats.blank_lines == 3


def test_trailing_spaces_are_stripped() -> None:
    text, stats = normalize_body("- item   \n- item2\t\n")
    assert text == "- item\n- item2"
    assert stats.trailing_spaces == 2


def test_empty_body_is_safe() -> None:
    text, stats = normalize_body("")
    assert text == ""
    assert not stats.changed


def test_stats_describe_is_informative() -> None:
    _, stats = normalize_body("a\\nb\n\n\n\nc   ")
    described = stats.describe()
    assert "1 escape(s)" in described
    assert "1 blank-line run(s)" in described


def test_one_line_flattens_and_truncates() -> None:
    assert one_line("a\n  b   c") == "a b c"
    assert one_line("x" * 20, limit=5) == "xxxx…"


# --- loads_loose: hand-written JSON files ---------------------------------


def test_loose_json_with_raw_newlines_in_strings() -> None:
    raw = '{"body": "## Verdict\n\nLGTM — fine.",\n "comments": [{"path": "a.py", "line": 3, "body": "one\ntwo"}]}'
    data = loads_loose(raw)
    assert data["body"] == "## Verdict\n\nLGTM — fine."
    assert data["comments"][0]["body"] == "one\ntwo"


def test_strict_json_is_parsed_as_is() -> None:
    data = loads_loose(json.dumps({"body": "a\nb", "comments": []}))
    assert data == {"body": "a\nb", "comments": []}


def test_double_escaped_newlines_survive_as_literal_text() -> None:
    # What the model used to produce: a JSON string with a literal backslash-n.
    data = loads_loose('{"body": "line one\\\\nline two"}')
    assert data["body"] == "line one\\nline two"
    # ... and the sanitizer then turns it into a real line break.
    normalized, stats = normalize_body(data["body"])
    assert normalized == "line one\nline two"
    assert stats.escapes == 1


def test_escaped_quotes_stay_quotes() -> None:
    data = loads_loose('{"body": "he said \\"ok\\"\nnext"}')
    assert data["body"] == 'he said "ok"\nnext'
