"""Unit tests for the OCR backend mapping. No network, no GitHub API."""

from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path

import pytest

from src.github.config import settings
from src.github.reviewers import ocr


def _report(comments: list[dict], **extra) -> str:
    payload = {
        "status": "success",
        "llm": {"provider": "openrouter", "model": "anthropic/claude-sonnet-4.5"},
        "summary": {
            "files_reviewed": 3,
            "comments": len(comments),
            "total_tokens": 1234,
            "elapsed": "12s",
        },
        "comments": comments,
        **extra,
    }
    return json.dumps(payload)


# --- parsing -------------------------------------------------------------


def test_parse_comment_with_lines() -> None:
    report = ocr.parse_report(
        _report(
            [
                {
                    "path": "src/foo.go",
                    "content": "Concurrent map access without a lock.",
                    "start_line": 42,
                    "end_line": 47,
                    "suggestion_code": "mu.Lock()",
                    "severity": "high",
                    "category": "bug",
                }
            ]
        )
    )
    assert report.status == "success"
    assert len(report.comments) == 1
    comment = report.comments[0]
    assert comment.path == "src/foo.go"
    assert comment.start_line == 42
    assert comment.end_line == 47
    assert comment.line == 47
    inline = comment.as_inline()
    assert inline == {
        "path": "src/foo.go",
        "line": 47,
        "side": "RIGHT",
        "body": inline["body"],
    }
    assert "suggestion" in inline["body"]
    assert "mu.Lock()" in inline["body"]
    assert "high" in inline["body"]


def test_parse_file_level_comment_has_no_inline_payload() -> None:
    report = ocr.parse_report(
        _report([{"path": "README.md", "content": "Docs drift from behaviour."}])
    )
    comment = report.comments[0]
    assert comment.line is None
    assert comment.as_inline() is None

    inline, leftovers = ocr.split_comments(report, max_inline=10)
    assert inline == []
    assert leftovers == [comment]

    summary = ocr.build_summary(report, inline, leftovers, head_sha="a" * 40)
    assert ocr.SUMMARY_MARKER in summary
    assert "README.md" in summary
    assert "Docs drift from behaviour." in summary


def test_parse_empty_comments() -> None:
    report = ocr.parse_report(_report([], message="No comments generated. Looks good to me."))
    assert report.comments == []
    inline, leftovers = ocr.split_comments(report, max_inline=10)
    summary = ocr.build_summary(report, inline, leftovers)
    assert "No comments generated" in summary
    assert "0 finding(s)" in summary


def test_parse_tolerates_surrounding_noise() -> None:
    report = ocr.parse_report("[ocr] done\n" + _report([{"path": "a.py", "content": "x", "line": 3}]) + "\nbye")
    assert len(report.comments) == 1
    assert report.comments[0].line == 3


def test_parse_prefers_path_and_strips_dot_slash() -> None:
    report = ocr.parse_report(_report([{"path": "./pkg/a.py", "content": "boom", "start_line": 5}]))
    assert report.comments[0].path == "pkg/a.py"
    assert report.comments[0].line == 5


def test_parse_broken_json_raises() -> None:
    with pytest.raises(ocr.OcrParseError):
        ocr.parse_report('{"status": "success", "comments": [')
    with pytest.raises(ocr.OcrParseError):
        ocr.parse_report("")
    with pytest.raises(ocr.OcrParseError):
        ocr.parse_report("[]")


def test_parse_skips_unusable_entries() -> None:
    report = ocr.parse_report(
        json.dumps(
            {
                "status": "skipped",
                "message": "No supported files changed.",
                "comments": [{}, {"path": "a.py", "content": "  "}, "nonsense"],
            }
        )
    )
    assert report.comments == []
    assert report.status == "skipped"


def test_summary_lists_warnings_and_status() -> None:
    report = ocr.parse_report(
        _report(
            [{"path": "a.py", "content": "issue", "line": 1}],
            warnings=[{"path": "b.py", "error": "sub-agent failed"}],
            status="completed_with_warnings",
        )
    )
    inline, leftovers = ocr.split_comments(report, max_inline=10)
    summary = ocr.build_summary(report, inline, leftovers)
    assert "Warnings" in summary
    assert "sub-agent failed" in summary
    assert "completed_with_warnings" in summary


def test_partial_run_shows_message_and_keeps_findings() -> None:
    report = ocr.parse_report(
        json.dumps(
            {
                "status": "partial",
                "message": "Review partially complete: 1 finding(s); 2 of 3 selected item(s) failed.",
                "summary": {"files_reviewed": 3, "comments": 1, "total_tokens": 10},
                "comments": [{"path": "a.py", "content": "boom", "line": 4}],
            }
        )
    )
    inline, leftovers = ocr.split_comments(report, max_inline=10)
    summary = ocr.build_summary(report, inline, leftovers)
    assert "2 of 3 selected item(s) failed" in summary
    assert "_status: `partial`_" in summary
    assert len(inline) == 1


def test_split_respects_max_inline() -> None:
    comments = [
        {"path": f"f{i}.py", "content": f"issue {i}", "line": i + 1} for i in range(5)
    ]
    report = ocr.parse_report(_report(comments))
    inline, leftovers = ocr.split_comments(report, max_inline=2)
    assert len(inline) == 2
    assert len(leftovers) == 3


# --- subprocess handling -------------------------------------------------


ARGV_OUTPUT = """
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--output" ]; then out="$a"; fi
  prev="$a"
done
"""


def _fake_bin(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-ocr"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch):
    monkeypatch.setattr(settings, "ocr_log_dir", None)
    monkeypatch.setattr(settings, "ocr_llm_token", "secret-token")


def test_run_ocr_reads_output_file(tmp_path, monkeypatch) -> None:
    payload = _report([{"path": "a.py", "content": "x", "line": 2}])
    out = tmp_path / "payload.json"
    out.write_text(payload)
    monkeypatch.setattr(
        settings,
        "ocr_bin",
        _fake_bin(tmp_path, f'{ARGV_OUTPUT}\ncat {out} > "$out"'),
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    report = asyncio.run(ocr.run_ocr(repo, "base", "head"))
    assert len(report.comments) == 1
    assert not (repo / ".ocr-report.json").exists()


def test_run_ocr_falls_back_to_stdout(tmp_path, monkeypatch) -> None:
    payload = json.dumps(
        {"status": "success", "comments": [{"path": "a.py", "content": "x", "line": 2}]}
    )
    monkeypatch.setattr(settings, "ocr_bin", _fake_bin(tmp_path, f"cat <<'EOF'\n{payload}\nEOF"))
    repo = tmp_path / "repo"
    repo.mkdir()
    report = asyncio.run(ocr.run_ocr(repo, "base", "head"))
    assert len(report.comments) == 1


def test_run_ocr_nonzero_exit_raises(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        settings,
        "ocr_bin",
        _fake_bin(tmp_path, 'echo "provider error: 403" >&2; exit 1'),
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(ocr.run_ocr(repo, "base", "head"))
    assert "403" in str(excinfo.value)


def test_run_ocr_timeout_raises(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ocr_bin", _fake_bin(tmp_path, "sleep 30"))
    monkeypatch.setattr(settings, "ocr_timeout", -60)  # wait_for budget becomes 0
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(ocr.run_ocr(repo, "base", "head"))
    assert "timed out" in str(excinfo.value)


def test_command_uses_range_and_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ocr_timeout", 1200)
    monkeypatch.setattr(settings, "ocr_concurrency", 4)
    cmd = ocr.build_command(Path("/clone"), "basesha", "headsha", Path("/clone/.ocr-report.json"))
    assert cmd[0] == settings.ocr_bin
    assert cmd[1] == "review"
    assert cmd[cmd.index("--repo") + 1] == "/clone"
    assert cmd[cmd.index("--from") + 1] == "basesha"
    assert cmd[cmd.index("--to") + 1] == "headsha"
    assert cmd[cmd.index("--format") + 1] == "json"
    assert cmd[cmd.index("--audience") + 1] == "agent"
    assert cmd[cmd.index("--timeout") + 1] == "20"
    assert cmd[cmd.index("--concurrency") + 1] == "4"


def test_env_never_exposes_token_in_command(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ocr_llm_token", "secret-token")
    monkeypatch.setattr(settings, "ocr_https_proxy", "http://127.0.0.1:8888")
    env = ocr._ocr_env()
    cmd = ocr.build_command(Path("/clone"), "b", "h", Path("/o.json"))
    assert env["OCR_LLM_TOKEN"] == "secret-token"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:8888"
    assert all("secret-token" not in part for part in cmd)


# --- posting -------------------------------------------------------------


class _FakePR:
    """Minimal PyGithub PullRequest stand-in for the posting paths."""

    def __init__(self, *, fail_batch: bool = False, fail_inline_lines: set[int] | None = None):
        self.fail_batch = fail_batch
        self.fail_inline_lines = fail_inline_lines or set()
        self.reviews: list[dict] = []
        self.inline: list[dict] = []
        self.issue_comments: list[str] = []
        self.head = type("Head", (), {"sha": "deadbeef"})()
        self.base = type("Base", (), {"repo": type("R", (), {"full_name": "o/r"})()})()
        self.number = 7

    def create_review(self, **kwargs):
        if self.fail_batch:
            raise RuntimeError("422 Unprocessable Entity")
        self.reviews.append(kwargs)

    def create_review_comment(self, **kwargs):
        if kwargs["line"] in self.fail_inline_lines:
            raise RuntimeError("422 line not in diff")
        self.inline.append(kwargs)

    def create_issue_comment(self, body: str):
        self.issue_comments.append(body)


def test_post_report_inline_batch() -> None:
    report = ocr.parse_report(
        _report(
            [
                {"path": "a.py", "content": "one", "line": 3},
                {"path": "b.py", "content": "two", "start_line": 8, "end_line": 9},
                {"path": "c.md", "content": "file-level"},
            ]
        )
    )
    pr = _FakePR()
    stats = ocr.post_report(pr, report, head_sha="deadbeef")
    assert stats == {"inline": 2, "summary_only": 1, "rejected": 0}
    assert len(pr.reviews) == 1
    assert [c["path"] for c in pr.reviews[0]["comments"]] == ["a.py", "b.py"]
    assert ocr.SUMMARY_MARKER in pr.reviews[0]["body"]
    assert "c.md" in pr.reviews[0]["body"]
    assert pr.issue_comments == []


def test_post_report_falls_back_to_single_comments() -> None:
    report = ocr.parse_report(
        _report(
            [
                {"path": "a.py", "content": "one", "line": 3},
                {"path": "b.py", "content": "two", "line": 9},
            ]
        )
    )
    pr = _FakePR(fail_batch=True, fail_inline_lines={9})
    stats = ocr.post_report(pr, report, head_sha="deadbeef")
    assert stats["inline"] == 1
    assert stats["rejected"] == 1
    assert [c["path"] for c in pr.inline] == ["a.py"]
    # summary posted once, plus a note about the rejected finding
    assert len(pr.issue_comments) == 2
    assert "b.py:9" in pr.issue_comments[1]


def test_post_report_without_comments_posts_summary_only() -> None:
    report = ocr.parse_report(_report([], message="No comments generated."))
    pr = _FakePR()
    stats = ocr.post_report(pr, report)
    assert stats == {"inline": 0, "summary_only": 0, "rejected": 0}
    assert pr.reviews == []
    assert len(pr.issue_comments) == 1
    assert "No comments generated." in pr.issue_comments[0]
