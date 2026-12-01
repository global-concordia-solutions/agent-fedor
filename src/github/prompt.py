"""Review prompt for the Pi backend.

The prompt is the product: it defines *how* Fedor reviews and *how* the report is
shaped — and the owner edits it directly, so it lives in ``prompts/review.md`` as
plain markdown instead of a Python string.

Template placeholders are ``$name`` / ``${name}`` and are expanded with
:class:`string.Template` (``$` is not special elsewhere in markdown, and a literal
dollar is written ``$$``, so the file stays valid markdown for its author).
The review methodology itself is a Pi skill at ``.pi/skills/code-review/SKILL.md``.

Rendering is pure: it never touches the network, so tests and dry runs use the very
same text a live run gets. Procedure and rationale: ``docs/PROMPT.md``.
"""

from __future__ import annotations

from pathlib import Path
from string import Template

PROJECT_DIR = Path(__file__).resolve().parent.parent.parent
PROMPTS_DIR = PROJECT_DIR / "prompts"
TEMPLATE_PATH = PROMPTS_DIR / "review.md"
DRY_RUN_PATH = PROMPTS_DIR / "dry-run.md"
SKILL_PATH = PROJECT_DIR / ".pi/skills/code-review/SKILL.md"


def template_text(path: Path = TEMPLATE_PATH) -> str:
    """Raw template, unexpanded — what the owner edits."""
    return path.read_text(encoding="utf-8")


def render(path: Path, values: dict[str, object]) -> str:
    """Expand ``$placeholders`` in a markdown prompt file."""
    return Template(template_text(path)).substitute(values)


def build_prompt(
    *,
    repo: str,
    pr: int,
    trigger: str,
    clone_path: Path | str,
    base_sha: str = "",
    head_sha: str = "",
    dry_run: bool = False,
) -> str:
    """Render the reviewer prompt for one run.

    ``dry_run`` appends an override that turns the posting workflow into a
    stdout rehearsal — used to compare prompt revisions on a real PR without
    polluting it (see ``docs/PROMPT.md``).
    """
    prompt = render(
        TEMPLATE_PATH,
        {
            "repo": repo,
            "pr": pr,
            "trigger": trigger,
            "clone_path": Path(clone_path).resolve(),
            "base_sha": base_sha or "base",
            "head_sha": head_sha or "head",
            "skill_path": SKILL_PATH,
            "JUST": f"just --justfile {PROJECT_DIR}/justfile --working-directory {PROJECT_DIR}",
            "label_trigger": _label("github_pr_label", "need_review"),
            "label_in_progress": _label("review_in_progress_label", "in_review"),
            "label_need_fix": _label("review_need_fix_label", "need_fix"),
            "label_ready": _label("review_ready_label", "ready_to_merge"),
        },
    )
    if dry_run:
        prompt += "\n" + template_text(DRY_RUN_PATH)
    return prompt


def _label(attr: str, default: str) -> str:
    from .config import settings

    return getattr(settings, attr, default) or default
