"""Shared pytest fixtures for agent-context tests."""
from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings


# A slow or busy machine must not fail a property test: too_slow and the per-example deadline measure the machine,
# not the code. Everything else (max_examples, the database, the seed behaviour) stays at Hypothesis' default.
settings.register_profile("agent-context", deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.load_profile("agent-context")


@pytest.fixture
def write_bytes_file() -> Callable[[Path, bytes], Path]:
    """Return a callable that writes exact bytes to a path, creating parent dirs as needed.

    Tests use this instead of `Path.write_text()` so that CRLF, BOM and
    non-UTF-8 byte sequences reach disk unmodified. Exposed as a fixture
    (not a plain importable function) because the project has no
    `tests/__init__.py`, so cross-file `from conftest import ...` is not
    reliable under pytest's rootless test collection.
    """

    def _write(path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    return _write


def git_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Agent Context Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Agent Context Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    return env


def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=git_env(),
        capture_output=True, text=True, check=True,
    )


def init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    run_git(["init", "--initial-branch=main"], cwd=path)
    run_git(["commit", "--allow-empty", "-m", "init"], cwd=path)


def add_worktree(repo_path: Path, worktree_path: Path, branch: str) -> None:
    run_git(["worktree", "add", "-b", branch, str(worktree_path)], cwd=repo_path)


def set_remote(repo_path: Path, url: str) -> None:
    run_git(["remote", "add", "origin", url], cwd=repo_path)


@dataclass(frozen=True)
class GitTestHelpers:
    init_repo: Callable[[Path], None]
    add_worktree: Callable[[Path, Path, str], None]
    set_remote: Callable[[Path, str], None]
    run_git: Callable[[list[str], Path], subprocess.CompletedProcess[str]]


@pytest.fixture
def gitutil() -> GitTestHelpers:
    return GitTestHelpers(init_repo=init_git_repo, add_worktree=add_worktree, set_remote=set_remote, run_git=run_git)
