import asyncio
import logging
import os
import shutil
import time
from collections import deque
from pathlib import Path

from .config import settings

logger = logging.getLogger(__name__)

# `write` is required: the review is posted from a JSON file (task 031), never
# squeezed into a command argument.
AGENT_TOOLS = "read,grep,find,ls,write,bash"


async def clone_pr(clone_url: str, head_sha: str, token: str) -> Path:
    settings.clone_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = settings.clone_dir / head_sha[:12]
    if repo_dir.exists():
        shutil.rmtree(repo_dir)

    authenticated_url = clone_url.replace(
        "https://", f"https://x-access-token:{token}@"
    )
    await _clone_repo(authenticated_url, head_sha, repo_dir)
    return repo_dir


async def _clone_repo(url: str, sha: str, dest: Path) -> None:
    # Clone without checking out, then checkout the exact commit
    proc = await asyncio.create_subprocess_exec(
        "git",
        "clone",
        "--no-checkout",
        url,
        str(dest),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        safe_stderr = stderr.decode(errors="replace").replace(url, "<authenticated repository URL>")
        raise RuntimeError(f"git clone failed: {safe_stderr}")

    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(dest),
        "checkout",
        sha,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"git checkout {sha} failed: {stderr.decode()}")


async def run_agent(prompt: str, cwd: Path) -> str:
    if os.environ.get("AGENT_FEDOR_INNER") == "1":
        raise RuntimeError("Refusing nested agent invocation (AGENT_FEDOR_INNER=1)")

    env = os.environ.copy()
    env["AGENT_FEDOR_INNER"] = "1"
    proc = await asyncio.create_subprocess_exec(
        settings.agent_command,
        "-p",
        prompt,
        "--mode",
        "text",
        "--tools",
        AGENT_TOOLS,
        "--no-session",
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_tail: deque[str] = deque(maxlen=30)
    stderr_tail: deque[str] = deque(maxlen=30)
    stdout_output: list[str] = []

    async def capture(
        stream: asyncio.StreamReader,
        tail: deque[str],
        output: list[str] | None = None,
    ) -> None:
        async for raw in stream:
            text = raw.decode(errors="replace")
            tail.append(text.rstrip()[-1000:])
            if output is not None:
                output.append(text)

    assert proc.stdout and proc.stderr
    readers = [
        asyncio.create_task(capture(proc.stdout, stdout_tail, stdout_output)),
        asyncio.create_task(capture(proc.stderr, stderr_tail)),
    ]
    started = time.monotonic()
    try:
        await asyncio.wait_for(proc.wait(), timeout=settings.agent_timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        await asyncio.gather(*readers)
        duration = time.monotonic() - started
        _log_agent_tail("stdout", stdout_tail)
        _log_agent_tail("stderr", stderr_tail)
        logger.error("Agent timed out after %.1fs", duration)
        raise RuntimeError(
            f"Agent timed out after {settings.agent_timeout} seconds; "
            f"stdout tail: {_tail_text(stdout_tail)}; stderr tail: {_tail_text(stderr_tail)}"
        )

    await asyncio.gather(*readers)
    duration = time.monotonic() - started
    _log_agent_tail("stdout", stdout_tail)
    _log_agent_tail("stderr", stderr_tail)
    logger.info("Agent process finished in %.1fs with exit code %d", duration, proc.returncode)
    if proc.returncode != 0:
        raise RuntimeError(f"Agent command failed with exit code {proc.returncode}")

    return "".join(stdout_output)


def _tail_text(lines: deque[str]) -> str:
    return "\n".join(lines)[-4000:] or "<empty>"


def _log_agent_tail(name: str, lines: deque[str]) -> None:
    logger.info("Agent %s tail:\n%s", name, _tail_text(lines))
