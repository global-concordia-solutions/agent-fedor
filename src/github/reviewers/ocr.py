"""OCR (Open Code Review) backend.

Wraps the ``ocr`` CLI (https://github.com/alibaba/open-code-review) and turns
its JSON report into GitHub review comments. OCR runs as an independent process
against the already-cloned PR working copy; nothing here touches the Pi flow.

Routing (which backend reviews a PR) lives in ``src/github/main.py``: the
``need_review`` label keeps Pi, ``need_review_ocr`` selects this module.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import settings

logger = logging.getLogger(__name__)

# Hidden marker so a human (and we) can tell OCR comments apart from Pi's.
SUMMARY_MARKER = "<!-- ocr-review -->"

MAX_BODY_CHARS = 60_000


@dataclass
class OcrComment:
    path: str
    content: str
    start_line: int | None = None
    end_line: int | None = None
    severity: str = ""
    category: str = ""
    suggestion: str = ""

    @property
    def line(self) -> int | None:
        """Last line of the finding — GitHub anchors a review comment there."""
        return self.end_line or self.start_line

    def as_inline(self) -> dict | None:
        """GitHub inline review comment payload, or None if the finding has no line."""
        if not self.path or not self.line:
            return None
        body = self.format_body()
        return {"path": self.path, "line": self.line, "side": "RIGHT", "body": body}

    def format_body(self) -> str:
        badge = " — ".join(part for part in (self.severity, self.category) if part)
        head = f"**OCR{f' ({badge})' if badge else ''}**"
        lines = [head, "", self.content]
        if self.start_line and self.end_line and self.start_line != self.end_line:
            lines[0] = f"{head} `{self.path}:{self.start_line}-{self.end_line}`"
        if self.suggestion:
            lines += ["", "```suggestion", self.suggestion, "```"]
        return "\n".join(lines)[:MAX_BODY_CHARS]


@dataclass
class OcrReport:
    status: str = ""
    comments: list[OcrComment] = field(default_factory=list)
    message: str = ""
    warnings: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    llm: dict = field(default_factory=dict)
    raw: str = ""


class OcrParseError(ValueError):
    """The CLI output was not a parseable OCR JSON report."""


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            number = int(stripped)
            return number if number > 0 else None
    return None


def _coerce_comment(item: object) -> OcrComment | None:
    if not isinstance(item, dict):
        return None
    path = item.get("path") or item.get("file") or item.get("filename") or ""
    content = item.get("content") or item.get("body") or item.get("message") or ""
    if not isinstance(path, str) or not isinstance(content, str):
        return None
    if not content.strip():
        return None
    return OcrComment(
        path=path.strip().lstrip("./"),
        content=content.strip(),
        start_line=_as_int(item.get("start_line") or item.get("startLine")),
        end_line=_as_int(item.get("end_line") or item.get("endLine") or item.get("line")),
        severity=str(item.get("severity") or ""),
        category=str(item.get("category") or ""),
        suggestion=str(item.get("suggestion_code") or ""),
    )


def parse_report(raw: str) -> OcrReport:
    """Parse ``ocr review --format json --audience agent`` output.

    Tolerates stray stdout noise around the JSON document and missing optional
    fields, but raises :class:`OcrParseError` for anything unusable.
    """
    text = (raw or "").strip()
    if not text:
        raise OcrParseError("empty OCR output")

    data: object | None = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                raise OcrParseError(f"invalid OCR JSON: {exc}") from exc
        else:
            raise OcrParseError("OCR output contains no JSON document") from None

    if not isinstance(data, dict):
        raise OcrParseError("OCR report is not a JSON object")

    comments = [c for c in (_coerce_comment(item) for item in data.get("comments") or []) if c]
    report = OcrReport(
        status=str(data.get("status") or ""),
        comments=comments,
        message=str(data.get("message") or ""),
        warnings=[w for w in (data.get("warnings") or []) if isinstance(w, dict)],
        summary=data.get("summary") if isinstance(data.get("summary"), dict) else {},
        llm=data.get("llm") if isinstance(data.get("llm"), dict) else {},
        raw=text,
    )
    return report


def split_comments(
    report: OcrReport, max_inline: int = 40
) -> tuple[list[OcrComment], list[OcrComment]]:
    """Split findings into (inline-able, summary-only).

    Findings without a line (or past ``max_inline``) cannot be attached to a diff
    line and are reported in the summary instead of being dropped.
    """
    inline: list[OcrComment] = []
    leftovers: list[OcrComment] = []
    for comment in report.comments:
        if comment.as_inline() is not None and len(inline) < max_inline:
            inline.append(comment)
        else:
            leftovers.append(comment)
    return inline, leftovers


def build_summary(
    report: OcrReport,
    inline: list[OcrComment],
    leftovers: list[OcrComment],
    *,
    head_sha: str = "",
) -> str:
    """Compose the review body: counts, run stats, warnings, file-level findings."""
    summary = report.summary
    total = len(report.comments)
    lines = [SUMMARY_MARKER, "## Open Code Review"]

    model = report.llm.get("model")
    stats: list[str] = []
    if model:
        stats.append(f"model `{model}`")
    if summary.get("files_reviewed") is not None:
        stats.append(f"{summary['files_reviewed']} file(s) reviewed")
    stats.append(f"{total} finding(s)")
    if summary.get("total_tokens") is not None:
        stats.append(f"{summary['total_tokens']} tokens")
    if summary.get("elapsed"):
        stats.append(f"{summary['elapsed']} elapsed")
    if head_sha:
        stats.append(f"commit `{head_sha[:12]}`")
    lines += ["", " · ".join(stats)]

    if total == 0:
        lines += ["", report.message or "No issues found."]
    elif inline:
        lines += ["", f"{len(inline)} finding(s) posted inline below."]

    # A partial/failed run still posts what it found — say so explicitly.
    if report.message and total and report.status not in ("success", "complete", ""):
        lines += ["", f"> {report.message}"]

    if leftovers:
        lines += ["", "### Findings without a diff line", ""]
        for comment in leftovers:
            location = comment.path or "(unknown file)"
            if comment.line:
                location += f":{comment.line}"
            lines.append(f"- `{location}` — {_one_line(comment.content)}")

    if report.warnings:
        lines += ["", "### Warnings", ""]
        for warning in report.warnings[:10]:
            lines.append(f"- {_one_line(json.dumps(warning, ensure_ascii=False))}")

    if report.status and report.status not in ("success", "complete"):
        lines += ["", f"_status: `{report.status}`_"]

    return "\n".join(lines)[:MAX_BODY_CHARS]


def _one_line(text: str, limit: int = 300) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _ocr_env() -> dict[str, str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env["OCR_NO_UPDATE"] = "1"
    if settings.ocr_llm_url:
        env["OCR_LLM_URL"] = settings.ocr_llm_url
    if settings.ocr_llm_model:
        env["OCR_LLM_MODEL"] = settings.ocr_llm_model
    if settings.ocr_llm_protocol:
        env["OCR_LLM_PROTOCOL"] = settings.ocr_llm_protocol
    if settings.ocr_llm_timeout:
        env["OCR_LLM_TIMEOUT"] = str(settings.ocr_llm_timeout)
    if settings.ocr_llm_token:
        env["OCR_LLM_TOKEN"] = settings.ocr_llm_token
    if settings.ocr_https_proxy:
        env["HTTPS_PROXY"] = settings.ocr_https_proxy
        env["HTTP_PROXY"] = settings.ocr_https_proxy
        env["https_proxy"] = settings.ocr_https_proxy
        env["http_proxy"] = settings.ocr_https_proxy
    return env


def build_command(repo_dir: Path, base_sha: str, head_sha: str, output: Path) -> list[str]:
    minutes = max(1, math.ceil(settings.ocr_timeout / 60))
    cmd = [
        settings.ocr_bin,
        "review",
        "--repo",
        str(repo_dir),
        "--from",
        base_sha,
        "--to",
        head_sha,
        "--format",
        "json",
        "--audience",
        "agent",
        "--output",
        str(output),
        "--timeout",
        str(minutes),
    ]
    if settings.ocr_concurrency:
        cmd += ["--concurrency", str(settings.ocr_concurrency)]
    return cmd


async def run_ocr(repo_dir: Path, base_sha: str, head_sha: str) -> OcrReport:
    """Run the OCR CLI on a cloned PR and return the parsed report."""
    output = repo_dir / ".ocr-report.json"
    output.unlink(missing_ok=True)
    cmd = build_command(repo_dir, base_sha, head_sha, output)

    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(repo_dir),
        env=_ocr_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(), timeout=settings.ocr_timeout + 60
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(
            f"ocr review timed out after {settings.ocr_timeout + 60}s"
        ) from None
    elapsed = time.monotonic() - started

    stdout = stdout_b.decode(errors="replace")
    stderr = stderr_b.decode(errors="replace")

    logger.info(
        "ocr review finished in %.1fs, exit=%s, stdout=%dB, stderr=%dB",
        elapsed,
        proc.returncode,
        len(stdout),
        len(stderr),
    )
    if stderr.strip():
        logger.info("ocr stderr tail:\n%s", stderr[-3000:])

    raw = ""
    if output.exists():
        raw = output.read_text(errors="replace")
        output.unlink(missing_ok=True)
    if not raw.strip():
        raw = stdout

    # Keep what OCR actually produced, not just stdout (the report goes to a file).
    _save_artifacts(head_sha, raw, stderr)

    try:
        return parse_report(raw)
    except OcrParseError:
        if proc.returncode != 0:
            raise RuntimeError(
                f"ocr review failed (exit {proc.returncode}): {stderr[-2000:]}"
            ) from None
        raise


def _save_artifacts(head_sha: str, stdout: str, stderr: str) -> None:
    """Keep the raw report/err log for post-mortems. Never fails the review."""
    log_dir = settings.ocr_log_dir
    if log_dir is None:
        return
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        prefix = f"{stamp}-{head_sha[:12] or 'unknown'}"
        (log_dir / f"{prefix}.json").write_text(stdout)
        (log_dir / f"{prefix}.stderr.log").write_text(stderr)
    except OSError:
        logger.debug("Could not write OCR artifacts to %s", log_dir, exc_info=True)


def post_report(pr, report: OcrReport, *, head_sha: str = "") -> dict:
    """Publish a report on a PR: one review with inline comments, plus summary.

    Falls back to posting comments one by one when the batch review is rejected
    (GitHub 422s the whole review if a single line is outside the diff), and
    folds the findings that still failed into the summary body.
    """
    inline, leftovers = split_comments(report, settings.ocr_max_comments)
    payloads = [p for p in (c.as_inline() for c in inline) if p]
    body = build_summary(report, inline, leftovers, head_sha=head_sha)

    posted = 0
    failed: list[str] = []
    if payloads:
        try:
            pr.create_review(event="COMMENT", body=body, comments=payloads)
            posted = len(payloads)
        except Exception as exc:  # noqa: BLE001 — provider/API specifics vary
            logger.warning("Batch OCR review rejected (%s); posting individually", exc)
            for payload in payloads:
                try:
                    pr.create_review_comment(
                        body=payload["body"],
                        commit=pr.head.sha,
                        path=payload["path"],
                        line=payload["line"],
                        side="RIGHT",
                    )
                    posted += 1
                except Exception as exc2:  # noqa: BLE001
                    logger.warning(
                        "Inline OCR comment failed on %s:%s (%s)",
                        payload["path"],
                        payload["line"],
                        exc2,
                    )
                    failed.append(f"`{payload['path']}:{payload['line']}`")
            if posted:
                pr.create_issue_comment(build_summary(report, inline, leftovers, head_sha=head_sha))
    else:
        pr.create_issue_comment(body)

    if failed:
        suffix = "\n\n".join(failed[:20])
        try:
            pr.create_issue_comment(
                f"{SUMMARY_MARKER}\nAdditional findings that GitHub could not attach "
                f"to a diff line: {suffix}"
            )
        except Exception:  # noqa: BLE001
            logger.warning("Could not post OCR fallback summary", exc_info=True)

    logger.info(
        "OCR review posted on %s#%d: %d inline, %d summary-only, %d rejected",
        pr.base.repo.full_name,
        pr.number,
        posted,
        len(leftovers),
        len(failed),
    )
    return {"inline": posted, "summary_only": len(leftovers), "rejected": len(failed)}


async def review_pr(pr, clone_dir: Path, base_sha: str, head_sha: str) -> dict:
    """Run OCR on a cloned PR and post the result. Used by the webhook handler."""
    report = await run_ocr(clone_dir, base_sha, head_sha)
    logger.info(
        "OCR report for %s#%d: status=%s comments=%d warnings=%d",
        pr.base.repo.full_name,
        pr.number,
        report.status or "unknown",
        len(report.comments),
        len(report.warnings),
    )
    return post_report(pr, report, head_sha=head_sha)
