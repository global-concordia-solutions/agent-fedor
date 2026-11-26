import asyncio
import logging
import shutil
from pathlib import Path

from .config import settings

logger = logging.getLogger(__name__)


async def run_review(clone_url: str, head_sha: str, token: str) -> str:
    if settings.dummy_mode:
        logger.info("Dummy mode enabled, skipping real review")
        return "Ponnggg"

    settings.clone_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = settings.clone_dir / head_sha[:12]
    if repo_dir.exists():
        shutil.rmtree(repo_dir)

    authenticated_url = clone_url.replace(
        "https://", f"https://x-access-token:{token}@"
    )
    await _clone_repo(authenticated_url, head_sha, repo_dir)
    prompt = (
        "Review the checked-out repository for correctness, security, and regressions. "
        "Return a concise review with actionable findings; do not modify files."
    )
    return await run_agent(prompt, repo_dir)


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
        raise RuntimeError(f"git clone failed: {stderr.decode()}")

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
    proc = await asyncio.create_subprocess_exec(
        settings.agent_command,
        "-p",
        prompt,
        "--mode",
        "text",
        "--tools",
        "read,grep,find,ls,bash",
        "--no-session",
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=settings.agent_timeout
        )
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"Agent timed out after {settings.agent_timeout} seconds")

    if stderr:
        logger.warning("Agent stderr: %s", stderr.decode(errors="replace"))
    if proc.returncode != 0:
        logger.error("Agent failed with code %d", proc.returncode)
        raise RuntimeError(f"Agent command failed with exit code {proc.returncode}")

    return stdout.decode(errors="replace")
