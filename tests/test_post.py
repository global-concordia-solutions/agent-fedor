"""Unit tests for inline validation and the posting pipeline. No network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.github import inline, post

PATCH = """@@ -1,4 +1,5 @@
 context
-old line
+new line
+added line
 more context
@@ -30,3 +31,3 @@
 a
-b
+c
 d
"""


# --- hunk ranges ----------------------------------------------------------


def test_hunk_ranges_of_multiple_hunks() -> None:
    assert inline.hunk_ranges(PATCH) == [(1, 5), (31, 33)]


def test_hunk_range_defaults_to_one_line() -> None:
    assert inline.hunk_ranges("@@ -7 +7 @@\n-x\n+y") == [(7, 7)]


def test_hunk_ranges_ignore_binary_files() -> None:
    assert inline.hunk_ranges(None) == []
    assert inline.hunk_ranges("") == []


def test_changed_ranges_maps_paths() -> None:
    ranges = inline.changed_ranges([("src/app.py", PATCH), ("./docs/x.md", None)])
    assert set(ranges) == {"src/app.py", "docs/x.md"}
    assert ranges["docs/x.md"] == []


# --- split_comments -------------------------------------------------------


def _comments(*items: dict) -> list[dict]:
    return [dict(item) for item in items]


RANGES = {"src/app.py": [(1, 5), (31, 33)]}


def test_inline_inside_a_hunk_is_kept() -> None:
    valid, demoted = inline.split_comments(
        _comments({"path": "src/app.py", "line": 3, "body": "boom"}), RANGES
    )
    assert demoted == []
    assert valid == [{"path": "src/app.py", "line": 3, "side": "RIGHT", "body": "boom"}]


def test_inline_outside_the_hunk_is_demoted() -> None:
    valid, demoted = inline.split_comments(
        _comments({"path": "src/app.py", "line": 20, "body": "boom"}), RANGES
    )
    assert valid == []
    assert demoted[0]["reason"] == "line 20 is not in the diff hunks"


def test_inline_on_an_unchanged_file_is_demoted() -> None:
    valid, demoted = inline.split_comments(
        _comments({"path": "README.md", "line": 1, "body": "docs"}), RANGES
    )
    assert valid == []
    assert demoted[0]["reason"] == "file is not in the PR diff"


def test_inline_without_a_line_is_demoted() -> None:
    _, demoted = inline.split_comments(
        _comments({"path": "src/app.py", "body": "no line"}), RANGES
    )
    assert demoted[0]["reason"] == "no line number"


def test_left_side_comments_are_passed_through() -> None:
    valid, demoted = inline.split_comments(
        _comments({"path": "src/app.py", "line": 2, "side": "LEFT", "body": "old"}), RANGES
    )
    assert demoted == []
    assert valid[0]["side"] == "LEFT"


def test_empty_and_malformed_comments_are_dropped() -> None:
    valid, demoted = inline.split_comments(
        [{"path": "src/app.py", "line": 2, "body": "  "}, "nonsense", {}], RANGES
    )
    assert valid == []
    assert demoted == []


def test_paths_are_normalized() -> None:
    valid, _ = inline.split_comments(
        _comments({"path": "./src/app.py", "line": 2, "body": "x"}), RANGES
    )
    assert valid[0]["path"] == "src/app.py"


# --- file-level notes -----------------------------------------------------


def test_append_file_level_notes_is_a_markdown_section() -> None:
    body = inline.append_file_level_notes(
        "## Verdict\n\nCOMMENT — two findings.",
        [{"path": "README.md", "body": "docs drift"}],
    )
    assert body.startswith("## Verdict")
    assert "### Notes (file-level)" in body
    assert "- `README.md` — docs drift" in body


def test_append_file_level_notes_without_items_is_a_noop() -> None:
    assert inline.append_file_level_notes("body", []) == "body"


# --- fake PyGithub objects ------------------------------------------------


class _User:
    def __init__(self, login: str) -> None:
        self.login = login


class _Review:
    def __init__(self, login: str, state: str, commit_id: str, review_id: int = 1) -> None:
        self.user = _User(login)
        self.state = state
        self.commit_id = commit_id
        self.id = review_id


class _File:
    def __init__(self, filename: str, patch: str | None) -> None:
        self.filename = filename
        self.patch = patch


class _Head:
    def __init__(self, sha: str) -> None:
        self.sha = sha


class _FakePR:
    def __init__(
        self,
        *,
        head_sha: str = "deadbeefcafe",
        reviews: list[_Review] | None = None,
        files: list[_File] | None = None,
        fail_batch: bool = False,
        fail_inline_lines: set[int] | None = None,
    ) -> None:
        self.head = _Head(head_sha)
        self.number = 7
        self._reviews = reviews or []
        self._files = files if files is not None else [_File("src/app.py", PATCH)]
        self.fail_batch = fail_batch
        self.fail_inline_lines = fail_inline_lines or set()
        self.reviews: list[dict] = []
        self.inline: list[dict] = []
        self.issue_comments: list[str] = []
        self.replies: list[tuple] = []

    @property
    def base(self):
        repo = type("Repo", (), {"full_name": "o/r"})()
        return type("Base", (), {"repo": repo})()

    def get_reviews(self):
        return self._reviews

    def get_files(self):
        return self._files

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

    def create_review_comment_reply(self, comment_id: int, body: str):
        self.replies.append((comment_id, body))


REVIEW = {
    "body": "## Verdict\\n\\nCOMMENT — one bug.\\n\\n## Blockers\\n\\n- `src/app.py:3` — boom.",
    "comments": [
        {"path": "src/app.py", "line": 3, "body": "[blocker] boom\\n\\nfix it"},
        {"path": "README.md", "line": 12, "body": "[minor] docs drift"},
    ],
}


# --- submit_review --------------------------------------------------------


def test_submit_review_normalizes_body_and_inlines() -> None:
    pr = _FakePR()
    stats = post.submit_review(pr, "COMMENT", REVIEW)
    assert stats == {"inline": 1, "demoted": 1, "rejected": 0}
    assert len(pr.reviews) == 1
    body = pr.reviews[0]["body"]
    assert "## Verdict\n\nCOMMENT — one bug." in body
    assert "### Notes (file-level)" in body
    assert "`README.md` — [minor] docs drift" in body
    assert pr.reviews[0]["event"] == "COMMENT"
    assert pr.reviews[0]["comments"] == [
        {"path": "src/app.py", "line": 3, "side": "RIGHT", "body": "[blocker] boom\n\nfix it"}
    ]


def test_submit_review_falls_back_to_single_comments() -> None:
    pr = _FakePR(fail_batch=True, fail_inline_lines={3})
    stats = post.submit_review(pr, "COMMENT", REVIEW)
    assert stats["inline"] == 0
    assert stats["rejected"] == 1
    assert pr.reviews == []
    # the summary still lands, with the rejected finding folded in
    assert len(pr.issue_comments) == 1
    assert "src/app.py:3" in pr.issue_comments[0]


def test_submit_review_posts_summary_only_when_no_inlines() -> None:
    pr = _FakePR(files=[_File("other.py", PATCH)])
    stats = post.submit_review(pr, "COMMENT", REVIEW)
    assert stats["inline"] == 0
    assert stats["demoted"] == 2
    assert pr.reviews[0]["body"].count("### Notes (file-level)") == 1
    assert "comments" not in pr.reviews[0]


def test_submit_review_skips_same_commit() -> None:
    pr = _FakePR(reviews=[_Review("gcs-fedor[bot]", "COMMENTED", "deadbeefcafe")])
    stats = post.submit_review(pr, "COMMENT", REVIEW, bot_login="gcs-fedor[bot]")
    assert stats["skipped"] == "skip: already reviewed deadbeefcafe (commented review 1)"
    assert pr.reviews == []
    assert pr.issue_comments == []


def test_submit_review_respects_dismissed_and_foreign_reviews() -> None:
    pr = _FakePR(
        reviews=[
            _Review("gcs-fedor[bot]", "DISMISSED", "deadbeefcafe"),
            _Review("someone", "APPROVED", "deadbeefcafe"),
            _Review("gcs-fedor[bot]", "APPROVED", "othe" + "r" * 36),
        ]
    )
    stats = post.submit_review(pr, "COMMENT", REVIEW, bot_login="gcs-fedor[bot]")
    assert "skipped" not in stats
    assert len(pr.reviews) == 1


def test_submit_review_force_bypasses_the_skip() -> None:
    pr = _FakePR(reviews=[_Review("gcs-fedor[bot]", "APPROVED", "deadbeefcafe")])
    stats = post.submit_review(pr, "COMMENT", REVIEW, force=True, bot_login="gcs-fedor[bot]")
    assert "skipped" not in stats
    assert len(pr.reviews) == 1


def test_submit_review_skips_when_already_approved_on_head() -> None:
    # No LGTM spam: an approved commit is not reviewed again.
    pr = _FakePR(reviews=[_Review("gcs-fedor[bot]", "APPROVED", "deadbeefcafe")])
    stats = post.submit_review(pr, "COMMENT", REVIEW, bot_login="gcs-fedor[bot]")
    assert "skipped" in stats


# --- approve / comment / reply --------------------------------------------


def test_approve_normalizes_message() -> None:
    pr = _FakePR()
    post.approve(pr, "LGTM — nice\\n\\nAll threads resolved.", bot_login="gcs-fedor[bot]")
    assert pr.reviews[0]["event"] == "APPROVE"
    assert pr.reviews[0]["body"] == "LGTM — nice\n\nAll threads resolved."


def test_approve_without_message_has_no_body() -> None:
    pr = _FakePR()
    post.approve(pr, "", bot_login="gcs-fedor[bot]")
    assert pr.reviews == [{"event": "APPROVE"}]


def test_approve_is_skipped_only_when_already_approved() -> None:
    commented = _FakePR(reviews=[_Review("gcs-fedor[bot]", "COMMENTED", "deadbeefcafe")])
    assert "approved" in post.approve(commented, "", bot_login="gcs-fedor[bot]")

    approved = _FakePR(reviews=[_Review("gcs-fedor[bot]", "APPROVED", "deadbeefcafe")])
    assert "skipped" in post.approve(approved, "", bot_login="gcs-fedor[bot]")
    assert approved.reviews == []


def test_comment_and_reply_are_normalized() -> None:
    pr = _FakePR()
    post.post_comment(pr, "line one\\nline two")
    post.reply_comment(pr, 42, "thanks\\nfixed")
    assert pr.issue_comments == ["line one\nline two"]
    assert pr.replies == [(42, "thanks\nfixed")]


# --- review file ----------------------------------------------------------


def test_load_review_file_accepts_raw_newlines(tmp_path: Path) -> None:
    file = tmp_path / "review.json"
    file.write_text(
        '{"body": "## Verdict\n\nLGTM.", "comments": [{"path": "a.py", "line": 1, "body": "x"}]}',
        encoding="utf-8",
    )
    review = post.load_review_file(file)
    assert review["body"] == "## Verdict\n\nLGTM."
    assert review["comments"][0]["path"] == "a.py"


def test_load_review_file_rejects_non_object(tmp_path: Path) -> None:
    file = tmp_path / "review.json"
    file.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(post.ReviewFileError):
        post.load_review_file(file)


def test_load_review_file_reports_missing_file(tmp_path: Path) -> None:
    with pytest.raises(post.ReviewFileError) as excinfo:
        post.load_review_file(tmp_path / "nope.json")
    assert "cannot read review file" in str(excinfo.value)


def test_load_review_file_reports_broken_json(tmp_path: Path) -> None:
    file = tmp_path / "review.json"
    file.write_text('{"body": ', encoding="utf-8")
    with pytest.raises(post.ReviewFileError) as excinfo:
        post.load_review_file(file)
    assert "not valid JSON" in str(excinfo.value)


def test_review_roundtrip_from_file_posts_readable_markdown(tmp_path: Path) -> None:
    # End-to-end shape of the new flow: file → normalized body → review.
    file = tmp_path / "review.json"
    file.write_text(
        json.dumps(
            {
                "body": "## Verdict\n\nCOMMENT — one bug.\n\n\n\n## Checked\n\n- tests: n/a   ",
                "comments": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    pr = _FakePR()
    stats = post.submit_review(pr, "COMMENT", post.load_review_file(file))
    assert stats["inline"] == 0
    body = pr.reviews[0]["body"]
    assert "\n\n\n\n" not in body
    assert body.endswith("- tests: n/a")
