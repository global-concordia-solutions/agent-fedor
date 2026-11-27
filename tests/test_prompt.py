"""Unit tests for the reviewer prompt (no network, no GitHub)."""

from __future__ import annotations

from pathlib import Path

from src.github.prompt import DRY_RUN_NOTICE, PROMPT_TEMPLATE, build_prompt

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


# --- the investigation checklist -----------------------------------------


def test_prompt_says_to_look_beyond_the_diff() -> None:
    prompt = _prompt()
    assert "HOW TO INVESTIGATE" in prompt
    # callers of changed symbols, consumers of changed contracts
    assert "grep the whole repo" in prompt
    assert "All consumers of changed contracts" in prompt
    assert "Whole places, not hunks" in prompt


def test_prompt_lists_all_defect_classes() -> None:
    prompt = _prompt()
    for needle in (
        "Build & packaging",
        "Processes & resources",
        "Concurrency:",
        "Security:",
        "Errors & boundaries",
        "Behavior regressions",
        "Tests:",
    ):
        assert needle in prompt, needle


def test_prompt_requires_verdict_per_class_and_verification() -> None:
    prompt = _prompt()
    assert "explicit verdict" in prompt
    assert "`checked`" in prompt
    assert "`not applicable`" in prompt
    # no unproven hypotheses in the report
    assert "drop anything you cannot prove" in prompt
    # deduplication against existing discussion
    assert "just review-comments" in prompt


# --- report format --------------------------------------------------------


def test_prompt_defines_report_template() -> None:
    prompt = _flat(_prompt())
    for needle in (
        "**Verdict:** BLOCK / COMMENT / LGTM",
        "**Blockers** (REQUEST_CHANGES)",
        "**Notes**",
        "**Checked:** packaging, processes/ports, concurrency, security, errors",
        "**Liked:**",
    ):
        assert needle in prompt, needle


def test_prompt_defines_inline_comment_rules() -> None:
    flat = _flat(_prompt())
    assert "`blocker` / `major` / `minor`" in flat
    assert "what is wrong → why it matters → the minimal fix" in flat
    assert 'never write "overall this looks fine"' in flat
    assert "language of the PR discussion" in flat


def test_prompt_keeps_existing_rules() -> None:
    prompt = _prompt()
    assert "gcs-fedor[bot]" in prompt
    assert "You are FULLY autonomous" in prompt
    assert "SINGLE LINE" in prompt
    assert "just submit-review acme/widgets 712" in prompt
    assert "just approve acme/widgets 712" in prompt


# --- rendering ------------------------------------------------------------


def test_every_placeholder_is_filled() -> None:
    prompt = _prompt()
    for leftover in ("{repo}", "{pr}", "{trigger}", "{clone_path}", "{base_sha}", "{head_sha}"):
        assert leftover not in prompt, leftover
    assert "acme/widgets" in prompt
    assert "#712" in prompt
    assert "new commits pushed" in prompt
    assert DEFAULTS["base_sha"] in prompt
    assert DEFAULTS["head_sha"] in prompt


def test_clone_path_is_absolute() -> None:
    prompt = _prompt(clone_path=Path("relative/clone"))
    assert str(Path("relative/clone").resolve()) in prompt
    assert "\nrelative/clone" not in prompt


def test_summary_template_placeholder_survives_formatting() -> None:
    # The submit-review JSON example is doubled-braced in the template; after
    # rendering it must be valid single-braced JSON example.
    prompt = _prompt()
    assert PROMPT_TEMPLATE.count("{{") == 2
    assert '"comments":[{"path":"file.py","line":10,"body":"issue"}]' in prompt


# --- dry run --------------------------------------------------------------


def test_dry_run_forbids_posting() -> None:
    prompt = _prompt(dry_run=True)
    assert prompt.endswith(DRY_RUN_NOTICE)
    assert "DRY RUN — DO NOT POST" in prompt
    assert "do not post" in prompt


def test_default_prompt_has_no_dry_run_notice() -> None:
    assert DRY_RUN_NOTICE not in _prompt()


def test_prompt_stays_compact() -> None:
    # The prompt is sent on every run; keep it well under a few thousand tokens.
    assert len(_prompt()) < 12_000
