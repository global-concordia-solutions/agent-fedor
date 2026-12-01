set dotenv-load

# Run the server
start:
    uv run uvicorn src.github.main:app --host 0.0.0.0 --port 8000

# Run with auto-reload during development
dev:
    uv run uvicorn src.github.main:app --reload

# Install dependencies
install:
    uv sync

# Post a comment on a PR: just comment owner/repo 123 "message"
comment repo pr message:
    uv run python -m src.github.cli comment {{repo}} {{pr}} "{{message}}"

# Post a comment from a file (real line breaks, no shell escaping): just comment-file owner/repo 123 path
comment-file repo pr path:
    uv run python -m src.github.cli comment-file {{repo}} {{pr}} {{path}}

# Show PR comments: just comments owner/repo 123
comments repo pr:
    uv run python -m src.github.cli comments {{repo}} {{pr}}

# Show review threads: just review-comments owner/repo 123
review-comments repo pr:
    uv run python -m src.github.cli review-comments {{repo}} {{pr}}

# Reply to a review comment: just reply-comment owner/repo 123 456 "message" (IDs come from review-comments)
reply-comment repo pr comment_id message:
    uv run python -m src.github.cli reply-comment {{repo}} {{pr}} {{comment_id}} "{{message}}"

# Approve a PR (resolves all review threads first): just approve owner/repo 123 "optional message"
approve repo pr message="":
    uv run python -m src.github.cli approve {{repo}} {{pr}} "{{message}}"

# Add/remove a label — the review workflow state: just label-add owner/repo 123 need_fix
label-add repo pr label:
    uv run python -m src.github.cli label-add {{repo}} {{pr}} {{label}}

label-remove repo pr label:
    uv run python -m src.github.cli label-remove {{repo}} {{pr}} {{label}}

# Print a PR's commit list and diff for inspection: just review owner/repo 123
review repo pr:
    uv run python -m src.github.cli review {{repo}} {{pr}}

# Render the review prompt for a PR without posting (see docs/PROMPT.md): just prompt owner/repo 123
prompt repo pr:
    uv run python -c "from src.github.prompt import build_prompt; print(build_prompt(repo='{{repo}}', pr={{pr}}, trigger='manual', clone_path='.', dry_run=True))"
