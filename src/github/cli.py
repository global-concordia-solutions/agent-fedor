import argparse
import json
import logging
import os
import sys

from . import labels, post
from .config import settings
from .github_app import get_github_client, get_installation_id, get_installation_token
from .graphql import get_review_threads, resolve_all_threads

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _get_client(repo: str):
    installation_id = get_installation_id(repo)
    return get_github_client(installation_id), installation_id


def cmd_comment(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    post.post_comment(pr, args.message)


def cmd_comment_file(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    post.post_comment(pr, post.load_text_file(args.path))


def cmd_review(args: argparse.Namespace) -> None:
    if os.environ.get("AGENT_FEDOR_INNER") == "1":
        raise RuntimeError("Nested `just review` is disabled inside the review agent")

    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)

    print(f"PR #{pr.number}: {pr.title}")
    print(f"Base: {pr.base.sha}  Head: {pr.head.sha}")
    print("\nCommits:")
    for commit in pr.get_commits():
        message = commit.commit.message.splitlines()[0]
        print(f"- {commit.sha[:12]} {message}")

    print("\nChanged files:")
    for file in pr.get_files():
        print(f"\n--- {file.filename} ({file.status}) ---")
        print(file.patch or "[diff unavailable from GitHub API]")


def cmd_comments(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    for c in pr.get_issue_comments():
        print(f"--- {c.user.login} ({c.created_at}) ---")
        print(c.body)
        print()


def cmd_approve(args: argparse.Namespace) -> None:
    gh, installation_id = _get_client(args.repo)
    pr = gh.get_repo(args.repo).get_pull(args.pr)

    # Check before resolving threads: a duplicate approval must have no side effects.
    if not _force(args):
        skip = post.already_reviewed(pr, pr.head.sha, states=post.APPROVED_STATES)
        if skip:
            logger.info(skip)
            return

    token = get_installation_token(installation_id)
    owner, repo_name = args.repo.split("/")
    resolved = resolve_all_threads(token, owner, repo_name, args.pr)
    if resolved:
        logger.info("Resolved %d threads before approving", resolved)

    post.approve(pr, args.message, force=True)


def cmd_label_add(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    labels.ensure(repo, args.label)
    labels.add(pr, args.label)


def cmd_label_remove(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    labels.remove(pr, args.label)


def cmd_reply_comment(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    post.reply_comment(pr, args.comment_id, args.message)


def cmd_review_comments(args: argparse.Namespace) -> None:
    _, installation_id = _get_client(args.repo)
    token = get_installation_token(installation_id)
    owner, repo_name = args.repo.split("/")

    threads = get_review_threads(token, owner, repo_name, args.pr)
    if not threads:
        print("No review threads found.")
        return

    for t in threads:
        status = "RESOLVED" if t.is_resolved else "UNRESOLVED"
        outdated = " (outdated)" if t.is_outdated else ""
        line_info = f":{t.line}" if t.line else ""
        print(f"=== {status}{outdated} {t.path}{line_info} ===")
        print(f"    Thread ID: {t.id}")
        for c in t.comments:
            print(f"  [{c.database_id}] @{c.author}:")
            for line in c.body.splitlines():
                print(f"    {line}")
        print()


def _force(args: argparse.Namespace) -> bool:
    """Skip the same-commit guard when the flag is set or the guard is off."""
    return bool(getattr(args, "force", False)) or not settings.review_skip_same_sha


def _submit(pr, event: str, review: dict, force: bool) -> None:
    stats = post.submit_review(pr, event, review, force=force)
    if "skipped" not in stats:
        logger.info(
            "Review posted: %d inline, %d demoted to summary, %d rejected",
            stats["inline"], stats["demoted"], stats["rejected"],
        )


def cmd_submit_review(args: argparse.Namespace) -> None:
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    _submit(pr, args.event, json.loads(args.review_json), _force(args))


def cmd_submit_review_file(args: argparse.Namespace) -> None:
    review = post.load_review_file(args.path)
    gh, _ = _get_client(args.repo)
    repo = gh.get_repo(args.repo)
    pr = repo.get_pull(args.pr)
    _submit(pr, args.event, review, _force(args))


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent Fedor CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_comment = sub.add_parser("comment", help="Post a comment on a PR")
    p_comment.add_argument("repo", help="Repository full name (owner/repo)")
    p_comment.add_argument("pr", type=int, help="PR number")
    p_comment.add_argument("message", help="Comment text")

    p_review = sub.add_parser("review", help="Print a PR's commits and diff (no agent)")
    p_review.add_argument("repo", help="Repository full name (owner/repo)")
    p_review.add_argument("pr", type=int, help="PR number")

    p_comments = sub.add_parser("comments", help="Show PR issue comments")
    p_comments.add_argument("repo", help="Repository full name (owner/repo)")
    p_comments.add_argument("pr", type=int, help="PR number")

    p_approve = sub.add_parser("approve", help="Approve a PR (resolves all threads first)")
    p_approve.add_argument("repo", help="Repository full name (owner/repo)")
    p_approve.add_argument("pr", type=int, help="PR number")
    p_approve.add_argument("message", nargs="?", default="", help="Optional approval message")
    p_approve.add_argument("--force", action="store_true", help="Approve even if this commit is already approved")

    p_label_add = sub.add_parser("label-add", help="Add a label to a PR (idempotent)")
    p_label_add.add_argument("repo", help="Repository full name (owner/repo)")
    p_label_add.add_argument("pr", type=int, help="PR number")
    p_label_add.add_argument("label", help="Label name")

    p_label_remove = sub.add_parser("label-remove", help="Remove a label from a PR (idempotent)")
    p_label_remove.add_argument("repo", help="Repository full name (owner/repo)")
    p_label_remove.add_argument("pr", type=int, help="PR number")
    p_label_remove.add_argument("label", help="Label name")

    p_reply = sub.add_parser("reply-comment", help="Reply to a review comment")
    p_reply.add_argument("repo", help="Repository full name (owner/repo)")
    p_reply.add_argument("pr", type=int, help="PR number")
    p_reply.add_argument("comment_id", type=int, help="Review comment database ID")
    p_reply.add_argument("message", help="Reply text")

    p_review_comments = sub.add_parser("review-comments", help="Show review threads")
    p_review_comments.add_argument("repo", help="Repository full name (owner/repo)")
    p_review_comments.add_argument("pr", type=int, help="PR number")

    p_submit = sub.add_parser("submit-review", help="Submit a review with inline comments")
    p_submit.add_argument("repo", help="Repository full name (owner/repo)")
    p_submit.add_argument("pr", type=int, help="PR number")
    p_submit.add_argument("event", choices=["COMMENT", "REQUEST_CHANGES"], help="Review event type")
    p_submit.add_argument("review_json", help='JSON: {"body": "...", "comments": [{"path": "...", "line": N, "body": "..."}]}')
    p_submit.add_argument("--force", action="store_true", help="Post even if the bot already reviewed this commit")

    p_submit_file = sub.add_parser("submit-review-file", help="Submit a review from a JSON file")
    p_submit_file.add_argument("repo", help="Repository full name (owner/repo)")
    p_submit_file.add_argument("pr", type=int, help="PR number")
    p_submit_file.add_argument("event", choices=["COMMENT", "REQUEST_CHANGES"], help="Review event type")
    p_submit_file.add_argument("path", help="Path to a JSON file with body and comments")
    p_submit_file.add_argument("--force", action="store_true", help="Post even if the bot already reviewed this commit")

    p_comment_file = sub.add_parser("comment-file", help="Post a comment read from a file")
    p_comment_file.add_argument("repo", help="Repository full name (owner/repo)")
    p_comment_file.add_argument("pr", type=int, help="PR number")
    p_comment_file.add_argument("path", help="Path to a text file with the comment body")

    args = parser.parse_args()
    commands = {
        "comment": cmd_comment,
        "review": cmd_review,
        "comments": cmd_comments,
        "approve": cmd_approve,
        "reply-comment": cmd_reply_comment,
        "label-add": cmd_label_add,
        "label-remove": cmd_label_remove,
        "review-comments": cmd_review_comments,
        "submit-review": cmd_submit_review,
        "submit-review-file": cmd_submit_review_file,
        "comment-file": cmd_comment_file,
    }
    try:
        commands[args.command](args)
    except Exception:
        logger.exception("Command failed")
        sys.exit(1)


if __name__ == "__main__":
    main()
