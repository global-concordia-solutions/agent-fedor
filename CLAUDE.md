# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Agent Fedor is a GitHub App webhook server that automatically reviews pull requests using a headless Pi agent. Built with Python 3.12+ and FastAPI.

## Commands

```bash
# Install dependencies
uv sync

# Run the server
uv run uvicorn src.github.main:app --host 0.0.0.0 --port 8000

# Run with auto-reload during development
uv run uvicorn src.github.main:app --reload

# Run the unit tests (no network: parsing, text sanitizer, inline validation,
# posting fallbacks, same-SHA skip, label handling, prompt)
uv run --group dev pytest -q
```

## Architecture

The app follows a simple webhook-to-review pipeline:

1. **`src/github/main.py`** — FastAPI app with two endpoints: `POST /webhook` (GitHub events) and `GET /health`. Verifies HMAC-SHA256 signatures, filters pull-request and comment events by the configured label, and dispatches reviews as background tasks.

2. **`src/github/github_app.py`** — GitHub App authentication. Generates RS256 JWTs from the app's private key, exchanges them for per-installation access tokens via GitHub API.

3. **`src/github/reviewer.py`** — Clones the PR branch (authenticated via `x-access-token`) and runs the configured headless agent (`pi -p`) with a review prompt. The webhook handler prepares the clone before starting Pi. Supports `dummy_mode` for testing without real reviews.

4. **`prompts/review.md` + `src/github/prompt.py`** — the review prompt is a markdown file the owner edits directly; `build_prompt()` only expands `$placeholders` (`string.Template`) and appends `prompts/dry-run.md` for rehearsals. The prompt drives the label workflow (`need_review` → `in_review`, then `need_fix` or `ready_to_merge` + approval) and requires a severity-grouped report written to `{clone_path}/.fedor/review.md` and posted with `just comment-file` — the review is read-only, there is no command that edits code. The investigation methodology lives in the `code-review` skill at `.pi/skills/code-review/SKILL.md`. Why and how to change it: `docs/PROMPT.md`.

5. **`src/github/text.py` / `inline.py` / `post.py`** — the posting pipeline shared by the CLI: `normalize_body()` turns literal `\n`/`\t` into real whitespace (and logs how many), `inline.py` validates every inline against the PR's changed files and hunk ranges (invalid ones are folded into the summary under `### Notes (file-level)` instead of failing the batch), and `post.py` posts review/approve/comment/reply with a one-by-one fallback plus the same-head-SHA skip (`REVIEW_SKIP_SAME_SHA=1`).

6. **`src/github/failure.py`** — failure signal for a review that never finished (task 032): adds `review_failed` and one fixed-text comment (no exception text, no extra LLM call), deduplicates by hidden marker, and clears the label on the next successful review. Each GitHub call is guarded separately.

7. **`src/github/config.py`** — Dataclass-based settings loaded from environment variables. Singleton `settings` instance used throughout.

**Flow:** GitHub webhook → signature check → background task → get installation token → clone PR → run Pi → post review/comment on PR.

## Configuration

Environment variables (see `.env.example`):
- `GITHUB_WEBHOOK_SECRET` (required) — webhook signature verification
- `GITHUB_APP_ID` — defaults to 2822626
- `GITHUB_PRIVATE_KEY_PATH` — path to `.pem` file, defaults to `./gcs-fedor.pem`
- `AGENT_COMMAND` — agent CLI binary, defaults to `pi`; legacy `CLAUDE_COMMAND` overrides it when set
- `AGENT_TIMEOUT` — agent timeout in seconds, defaults to `600`
- `CLONE_DIR` — temp directory for cloned repos
- `DUMMY_MODE` — set `true`/`1`/`yes` to skip real reviews (returns stub response)
- `GITHUB_PR_LABEL` — defaults to `need_review`
- `REVIEW_SKIP_SAME_SHA` — on by default: do not post a second review on an already reviewed head SHA
- `REVIEW_REMOVE_LABEL` — on by default: the trigger label (`need_review`) is taken off the PR after a posted review, so it means "waiting for review". Consequence: a later push does not re-review until the label is added again
- `REVIEW_FAILED_LABEL` — defaults to `review_failed`: put on a PR whose review crashed. Paired with one secret-free comment (marker-deduplicated); it never triggers a review itself
- Workflow labels the reviewer toggles itself: `REVIEW_IN_PROGRESS_LABEL` (default `in_review`), `REVIEW_NEED_FIX_LABEL` (default `need_fix`), `REVIEW_READY_LABEL` (default `ready_to_merge`). The service creates them and claims the PR (`need_review` off, `in_review` on) before the agent starts; the agent sets the outcome label after posting its review
- `REVIEW_MAX_CONCURRENT` — how many PRs are reviewed at once (default 2). Extra PRs are queued and start as a slot frees; a PR that is already queued or running is never started twice
- `BOT_LOGIN` — the bot account whose reviews count as our own, defaults to `gcs-fedor[bot]`
- `ROUTERAI_API_TOKEN` — provider key for Pi (RouterAI); read from the environment by `models.json` (`"apiKey": "$ROUTERAI_API_TOKEN"`), never written to a config file
