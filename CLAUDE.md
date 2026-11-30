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

# Run the unit tests (no network: OCR mapping, parsing, text sanitizer, inline
# validation, posting fallbacks, same-SHA skip, prompt)
uv run --group dev pytest -q
```

## Architecture

The app follows a simple webhook-to-review pipeline:

1. **`src/github/main.py`** — FastAPI app with two endpoints: `POST /webhook` (GitHub events) and `GET /health`. Verifies HMAC-SHA256 signatures, filters pull-request and comment events by the configured label, and dispatches reviews as background tasks.

2. **`src/github/github_app.py`** — GitHub App authentication. Generates RS256 JWTs from the app's private key, exchanges them for per-installation access tokens via GitHub API.

3. **`src/github/reviewer.py`** — Clones the PR branch (authenticated via `x-access-token`) and runs the configured headless agent (`pi -p`) with a review prompt. The webhook handler prepares the clone before starting Pi. Supports `dummy_mode` for testing without real reviews.

4. **`src/github/prompt.py`** — the review prompt itself (`build_prompt()`): investigation checklist (callers, consumers, seven defect classes with an explicit verdict each), self-check/dedup rules and the strict markdown report format (`## Verdict` / `## Blockers` / `## Checked` / …). The agent writes the review to `{clone_path}/.fedor/review.json` and posts it with `just submit-review-file`, never as a quoted argument. `dry_run=True` appends a no-posting notice for rehearsal runs. Why and how to change it: `docs/PROMPT.md`.

5. **`src/github/text.py` / `inline.py` / `post.py`** — the posting pipeline shared by the CLI: `normalize_body()` turns literal `\n`/`\t` into real whitespace (and logs how many), `inline.py` validates every inline against the PR's changed files and hunk ranges (invalid ones are folded into the summary under `### Notes (file-level)` instead of failing the batch), and `post.py` posts review/approve/comment/reply with a one-by-one fallback plus the same-head-SHA skip (`REVIEW_SKIP_SAME_SHA=1`).

6. **`src/github/reviewers/ocr.py`** — optional second backend: runs the `ocr` CLI (alibaba/open-code-review) on the same clone, parses its JSON report and posts one review with inline comments (never approves). Selected by the `need_review_ocr` label when `OCR_ENABLED=1`; `need_review` still goes to Pi. See `docs/DEPLOY.md` → «OCR-режим».

7. **`src/github/failure.py`** — failure signal for a review that never finished (task 032): adds `review_failed` and one fixed-text comment (no exception text, no extra LLM call), deduplicates by hidden marker, and clears the label on the next successful review. Each GitHub call is guarded separately.

8. **`src/github/config.py`** — Dataclass-based settings loaded from environment variables. Singleton `settings` instance used throughout.

**Flow:** GitHub webhook → signature check → background task → get installation token → clone PR → run Pi **or** OCR (by PR label) → post review/comment on PR.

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
- `BOT_LOGIN` — the bot account whose reviews count as our own, defaults to `gcs-fedor[bot]`
- OCR backend (off unless `OCR_ENABLED=1`): `OCR_BIN`, `OCR_LABEL` (default `need_review_ocr`), `OCR_LLM_URL`, `OCR_LLM_MODEL`, `OCR_LLM_TOKEN`, `OCR_LLM_PROTOCOL`, `OCR_LLM_TIMEOUT`, `OCR_HTTPS_PROXY`, `OCR_REVIEW_TIMEOUT`, `OCR_CONCURRENCY`, `OCR_MAX_COMMENTS`, `OCR_LOG_DIR` — see `docs/DEPLOY.md`
