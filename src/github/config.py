import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Settings:
    github_app_id: int = field(
        default_factory=lambda: int(os.environ.get("GITHUB_APP_ID", "2822626"))
    )
    github_private_key_path: Path = field(
        default_factory=lambda: Path(
            os.environ.get("GITHUB_PRIVATE_KEY_PATH", "./gcs-fedor.pem")
        )
    )
    github_webhook_secret: str = field(
        default_factory=lambda: os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    )
    agent_command: str = field(
        default_factory=lambda: os.environ.get(
            "CLAUDE_COMMAND", os.environ.get("AGENT_COMMAND", "pi")
        )
    )
    agent_timeout: int = field(
        default_factory=lambda: int(os.environ.get("AGENT_TIMEOUT", "600"))
    )
    clone_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("CLONE_DIR", "/tmp/agent-fedor-repos")
        )
    )
    dummy_mode: bool = field(
        default_factory=lambda: os.environ.get("DUMMY_MODE", "").lower() in ("1", "true", "yes")
    )
    webhook_delay: int = field(
        default_factory=lambda: int(os.environ.get("WEBHOOK_DELAY", "300"))
    )
    github_pr_label: str = field(
        default_factory=lambda: os.environ.get("GITHUB_PR_LABEL", "need_review")
    )
    # The account whose comments are ours: own reviews do not count as feedback
    # and are used to detect "already reviewed this commit" (task 031).
    bot_login: str = field(
        default_factory=lambda: os.environ.get("BOT_LOGIN", "gcs-fedor[bot]")
    )
    # Do not post a second review on a commit the bot has already reviewed.
    review_skip_same_sha: bool = field(
        default_factory=lambda: os.environ.get("REVIEW_SKIP_SAME_SHA", "1").lower()
        in ("1", "true", "yes")
    )
    # Drop the trigger label (``need_review``) once a review has been posted, so the
    # label means "waiting for review" instead of "reviewed long ago". A later push
    # does not re-review by itself: the label has to be added again.
    review_remove_label: bool = field(
        default_factory=lambda: os.environ.get("REVIEW_REMOVE_LABEL", "1").lower()
        in ("1", "true", "yes")
    )
    # Label put on a PR whose review could not be completed (task 032). It never
    # triggers a review itself; removing it and re-adding the trigger label does.
    review_failed_label: str = field(
        default_factory=lambda: os.environ.get("REVIEW_FAILED_LABEL", "review_failed")
    )

    # --- OCR backend (Open Code Review), see docs/DEPLOY.md «OCR-режим» ---
    ocr_enabled: bool = field(
        default_factory=lambda: os.environ.get("OCR_ENABLED", "").lower()
        in ("1", "true", "yes")
    )
    ocr_bin: str = field(
        default_factory=lambda: os.environ.get("OCR_BIN", "ocr")
    )
    ocr_label: str = field(
        default_factory=lambda: os.environ.get("OCR_LABEL", "need_review_ocr")
    )
    ocr_llm_url: str = field(
        default_factory=lambda: os.environ.get("OCR_LLM_URL", "")
    )
    ocr_llm_model: str = field(
        default_factory=lambda: os.environ.get("OCR_LLM_MODEL", "")
    )
    # Reuses the provider key already present for Pi, so the secret is never
    # duplicated across files/machines.
    ocr_llm_token: str = field(
        default_factory=lambda: os.environ.get("OCR_LLM_TOKEN", "")
        or os.environ.get("OPENROUTER_API_KEY", "")
    )
    ocr_llm_protocol: str = field(
        default_factory=lambda: os.environ.get("OCR_LLM_PROTOCOL", "")
    )
    ocr_llm_timeout: int = field(
        default_factory=lambda: int(os.environ.get("OCR_LLM_TIMEOUT", "300"))
    )
    ocr_https_proxy: str = field(
        default_factory=lambda: os.environ.get("OCR_HTTPS_PROXY", "")
    )
    ocr_timeout: int = field(
        default_factory=lambda: int(os.environ.get("OCR_REVIEW_TIMEOUT", "1200"))
    )
    ocr_concurrency: int = field(
        default_factory=lambda: int(os.environ.get("OCR_CONCURRENCY", "8"))
    )
    ocr_max_comments: int = field(
        default_factory=lambda: int(os.environ.get("OCR_MAX_COMMENTS", "40"))
    )
    # Raw report + stderr per run, for provider post-mortems; unset = disabled.
    ocr_log_dir: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["OCR_LOG_DIR"]) if os.environ.get("OCR_LOG_DIR") else None
        )
    )

    @property
    def github_private_key(self) -> str:
        return self.github_private_key_path.read_text()


settings = Settings()
