"""Unit tests for the reviewer prompt (no network, no GitHub).

The prompt lives in ``prompts/review.md`` so its owner can edit it without touching
Python; these tests guard the contract that code depends on (placeholders render,
workflow steps and report sections are present, the dry run forbids posting).
"""

from __future__ import annotations

from pathlib import Path

from src.github.prompt import (
    DRY_RUN_PATH,
    SKILL_PATH,
    TEMPLATE_PATH,
    build_prompt,
    render,
    template_text,
)

DEFAULTS = {
    "repo": "acme/widgets",
    "pr": 712,
    "trigger": "new commits pushed",
    "clone_path": "/tmp/agent-fedor-repos/887e8f7d67b3",
    "base_sha": "22043ebadb8b6d80a18882d1148106f917fb7706",
    "head_sha": "887e8f7d67b379d239bafe230c1ac0a1a2925b90",
}


def _prompt(**overrides: object) -> str:
    return build_prompt(**{**DEFAULTS, **overrides})  # type: ignore[arg-type]


def _flat(text: str) -> str:
    """Prompt text with hard-wrapped lines joined, for phrase assertions."""
    return " ".join(text.split())


# --- the prompt is a file the owner edits ---------------------------------


def test_prompt_is_an_editable_markdown_file() -> None:
    assert TEMPLATE_PATH.is_file()
    assert TEMPLATE_PATH.suffix == ".md"
    text = template_text()
    # placeholders live in the file, not in the code
    for placeholder in ("$repo", "$pr", "$trigger", "$clone_path"):
        assert placeholder in text, placeholder


def test_placeholders_are_all_filled() -> None:
    prompt = _prompt()
    assert "$" not in prompt.replace("$(", "").replace("$$", "")
    assert "acme/widgets" in prompt
    assert "#712" in prompt
    assert "new commits pushed" in prompt
    assert DEFAULTS["base_sha"] in prompt
    assert DEFAULTS["head_sha"] in prompt


def test_labels_are_configurable() -> None:
    monkeypatch_free = render(
        TEMPLATE_PATH,
        {
            "repo": "o/r",
            "pr": 1,
            "trigger": "t",
            "clone_path": "/c",
            "base_sha": "b",
            "head_sha": "h",
            "skill_path": SKILL_PATH,
            "JUST": "just --justfile /svc/justfile --working-directory /svc",
            "label_trigger": "need_review",
            "label_in_progress": "in_review",
            "label_need_fix": "need_fix",
            "label_ready": "ready_to_merge",
        },
    )
    flat = _flat(monkeypatch_free)
    assert "label-add o/r 1 in_review" in flat
    assert "label-remove o/r 1 need_review" in flat
    # the default build_prompt uses the configured label names
    flat = _flat(_prompt())
    assert "label-add acme/widgets 712 in_review" in flat
    assert "just --justfile" in flat and "--working-directory" in flat
    assert "need_fix" in flat and "ready_to_merge" in flat


def test_clone_path_is_absolute() -> None:
    prompt = _prompt(clone_path=Path("relative/clone"))
    assert str(Path("relative/clone").resolve()) in prompt
    assert "\nrelative/clone" not in prompt


# --- the workflow the reviewer must follow --------------------------------


def test_prompt_defines_the_label_workflow() -> None:
    prompt = _prompt()
    flat = _flat(prompt)
    assert "FOLLOW THIS WORKFLOW EXACTLY" in prompt
    assert "Remove the label" in flat or "label-remove acme/widgets 712 need_review" in flat
    assert "in_review" in prompt
    assert "need_fix" in prompt
    assert "ready_to_merge" in prompt
    # approval and the ready label are ordered
    assert "approve first, then add" in flat
    # the in-progress label never survives a run
    assert "MUST leave the PR without" in flat


def test_prompt_declares_a_read_only_review() -> None:
    flat = _flat(_prompt())
    assert "MUST NOT modify, commit, or push any code" in flat
    assert "strictly read-only review" in flat
    assert "NEVER edit files" in flat
    assert "NEVER create a new branch" in flat
    # no command can edit code at all
    assert "There is no command that edits code" in flat
    assert "submit-review-file" not in _prompt()


def test_prompt_points_at_the_code_review_skill() -> None:
    flat = _flat(_prompt())
    assert "`code-review` skill" in flat
    assert str(SKILL_PATH) in _prompt()
    assert SKILL_PATH.is_file()


# --- report format --------------------------------------------------------


def test_prompt_defines_severity_grouped_report() -> None:
    prompt = _prompt()
    for needle in ("## Verdict", "## Blocking", "## Major", "## Minor", "## Nitpick"):
        assert f"\n{needle}\n" in prompt, needle
    flat = _flat(prompt)
    assert "## Remaining concerns" in prompt
    # every issue carries an actionable fix
    assert "**Fix:**" in prompt
    assert "Every issue needs a concrete `Fix:`" in flat
    # Russian discussion keeps the same sections with Russian headings
    assert "## Вердикт" in prompt
    assert "## Блокирующее" in prompt
    assert "## Остаётся решить" in prompt


def test_prompt_posts_the_summary_from_a_file() -> None:
    prompt = _prompt()
    assert "HOW TO POST THE SUMMARY" in prompt
    assert "{clone_path}/.fedor/review.md".replace("{clone_path}", DEFAULTS["clone_path"]) in prompt
    flat = _flat(prompt)
    assert "Never pass a review body as a command argument" in flat
    assert "comment-file acme/widgets 712" in prompt


def test_prompt_forbids_literal_escapes() -> None:
    flat = _flat(_prompt())
    assert "Do NOT write literal `\\n` or `\\t`" in flat


def test_prompt_keeps_existing_rules() -> None:
    prompt = _prompt()
    flat = _flat(prompt)
    assert "gcs-fedor[bot]" in prompt
    assert "You are FULLY autonomous" in prompt
    assert "SINGLE LINE" in prompt
    assert "approve acme/widgets 712" in prompt


# --- dry run --------------------------------------------------------------


def test_dry_run_forbids_posting() -> None:
    prompt = _prompt(dry_run=True)
    assert prompt.rstrip().endswith(template_text(DRY_RUN_PATH).rstrip())
    assert "DRY RUN — DO NOT POST" in prompt
    assert "do not post" in prompt
    for command in ("label-add", "label-remove", "comment-file", "approve"):
        assert command in prompt


def test_default_prompt_has_no_dry_run_notice() -> None:
    assert "DRY RUN — DO NOT POST" not in _prompt()


def test_prompt_stays_compact() -> None:
    # The prompt is sent on every run; keep it well under a few thousand tokens.
    # It carries the absolute justfile prefix, so the limit has to allow for it.
    assert len(_prompt()) < 13_000


def test_prompt_scopes_the_review_to_the_diff() -> None:
    """A repository-wide walk turned 10-minute reviews into timeouts."""
    flat = _flat(_prompt())
    assert "SCOPE: THE DIFF, NOT THE REPOSITORY" in flat or "SCOPE: THE DIFF" in flat
    # an explicit budget, so the agent stops exploring and writes the report
    assert "Your budget is 40 tool calls" in flat
    # the forbidden behaviours are named, not implied
    assert "walking the whole repository" in flat
    assert "`grep -rn` over the entire repo" in flat
    assert "re-reading a file you already read" in flat
    assert "exploring /" in flat or "exploring the service" in _prompt().lower()
    # a class that needs repo-wide knowledge is skipped explicitly, not chased
    assert "out of scope for this diff" in flat
