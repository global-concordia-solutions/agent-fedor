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
    # Pi thinking level for the review agent. Measured on a real PR: "medium" spent
    # 91% of its output on reasoning at ~8s per turn, and even "off" still sent the
    # provider's default effort (89% reasoning). The provider is told to stop
    # reasoning inside models.json (``reasoning_effort: none``); this level only
    # decides what Pi asks for. See docs/PROMPT.md → «Скорость ревью».
    agent_thinking: str = field(
        default_factory=lambda: os.environ.get("AGENT_THINKING", "off")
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
    # --- Workflow labels the reviewer sets itself (task 034) ---
    # "A reviewer is working on this PR right now"; removed when the review is posted.
    review_in_progress_label: str = field(
        default_factory=lambda: os.environ.get("REVIEW_IN_PROGRESS_LABEL", "in_review")
    )
    # "The author has code changes to make"; set instead of an approval.
    review_need_fix_label: str = field(
        default_factory=lambda: os.environ.get("REVIEW_NEED_FIX_LABEL", "need_fix")
    )
    # "Reviewed and approved"; set together with the approval.
    review_ready_label: str = field(
        default_factory=lambda: os.environ.get("REVIEW_READY_LABEL", "ready_to_merge")
    )
    # How many PRs are reviewed at the same time. Each run is one Pi process plus a git
    # clone, and a review takes minutes: without a cap a burst of labels would start
    # every PR at once and starve the container. Extra PRs wait instead of running.
    review_max_concurrent: int = field(
        default_factory=lambda: int(os.environ.get("REVIEW_MAX_CONCURRENT", "2"))
    )

    @property
    def workflow_labels(self) -> tuple[str, ...]:
        """Labels the reviewer creates and toggles itself."""
        return tuple(
            label
            for label in (
                self.review_in_progress_label,
                self.review_need_fix_label,
                self.review_ready_label,
                self.review_failed_label,
            )
            if label
        )

    @property
    def github_private_key(self) -> str:
        return self.github_private_key_path.read_text()


settings = Settings()
