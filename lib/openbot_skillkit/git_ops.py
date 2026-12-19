"""Safe, scoped Git helpers for repository-backed skills. Stdlib only."""

from __future__ import annotations

import os
import subprocess
import urllib.parse
from collections.abc import Sequence
from pathlib import Path


class GitError(RuntimeError):
    """A git command failed or refused to proceed on unsafe repository state."""


def _run_git(
    repo_dir: Path,
    args: Sequence[str],
    *,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=timeout,
        check=False,
    )


def git_remote_url(
    repo_dir: Path,
    remote: str = "origin",
    *,
    timeout: int = 10,
) -> str | None:
    """Return the configured URL for ``remote`` in ``repo_dir``, or ``None`` if unavailable."""
    if not remote or remote.startswith("-"):
        return None
    try:
        proc = _run_git(repo_dir, ["remote", "get-url", remote], timeout=timeout)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    url = proc.stdout.strip()
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if parts.scheme.lower() in ("http", "https") and parts.username is not None:
        netloc = parts.hostname or ""
        if parts.port is not None:
            netloc += f":{parts.port}"
        url = urllib.parse.urlunsplit(
            (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
        )
    return url or None


def git_pull_ff(repo_dir: Path, *, timeout: int = 30) -> str:
    """Fast-forward pull ``repo_dir`` only when its working tree is completely clean."""
    status = _run_git(repo_dir, ["status", "--porcelain"], timeout=timeout)
    if status.returncode != 0:
        raise GitError(f"git status failed in {repo_dir}: {status.stderr.strip()}")
    if status.stdout.strip():
        raise GitError(f"repository {repo_dir} has uncommitted changes; pull aborted")
    pull = _run_git(repo_dir, ["pull", "--ff-only"], timeout=timeout)
    if pull.returncode != 0:
        raise GitError(f"git pull --ff-only failed: {pull.stderr.strip() or pull.stdout.strip()}")
    return pull.stdout.strip() or "already up to date"


def check_clean_staged_index(
    repo_dir: Path,
    allowed_prefixes: list[str],
    *,
    timeout: int = 30,
) -> None:
    """Abort if git index has staged changes outside ``allowed_prefixes``."""
    pre_staged = _run_git(
        repo_dir,
        ["-c", "core.quotepath=false", "diff", "--cached", "--name-only"],
        timeout=timeout,
    )
    if pre_staged.returncode != 0:
        raise GitError(f"git diff --cached failed: {pre_staged.stderr.strip()}")
    staged_lines = [ln.strip() for ln in pre_staged.stdout.splitlines() if ln.strip()]
    unrelated = [
        ln
        for ln in staged_lines
        if not any(ln == p or ln.startswith(p.rstrip("/") + "/") for p in allowed_prefixes)
    ]
    if unrelated:
        raise GitError(
            "repository has unrelated staged files in index; commit aborted: "
            + ", ".join(unrelated[:5])
        )


def git_commit_paths(
    repo_dir: Path,
    rel_paths: list[str],
    message: str,
    *,
    git_name: str = "",
    git_email: str = "",
    trailers: Sequence[str] = (),
    timeout: int = 30,
) -> str:
    """Stage and commit only ``rel_paths`` using optional per-commit identity and trailers."""
    if not rel_paths:
        return "no files to commit"
    check_clean_staged_index(repo_dir, rel_paths, timeout=timeout)

    add = _run_git(repo_dir, ["add", "--all", "--", *rel_paths], timeout=timeout)
    if add.returncode != 0:
        raise GitError(f"git add failed: {add.stderr.strip()}")
    diff = _run_git(repo_dir, ["diff", "--cached", "--quiet", "--", *rel_paths], timeout=timeout)
    if diff.returncode == 0:
        return "no change to commit"

    cleaned_trailers = [raw.strip() for raw in trailers if raw.strip()]
    full_message = message.rstrip()
    if cleaned_trailers:
        full_message = f"{full_message}\n\n" + "\n".join(cleaned_trailers)

    args: list[str] = []
    if git_name:
        args.extend(["-c", f"user.name={git_name}"])
    if git_email:
        args.extend(["-c", f"user.email={git_email}"])
    args.extend(["commit", "-m", full_message, "--", *rel_paths])
    commit = _run_git(repo_dir, args, timeout=timeout)
    if commit.returncode != 0:
        raise GitError(f"git commit failed: {commit.stderr.strip() or commit.stdout.strip()}")
    rev = _run_git(repo_dir, ["rev-parse", "--short", "HEAD"], timeout=timeout)
    return rev.stdout.strip() or "committed"
