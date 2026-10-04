"""Git facts used only to tell worktrees from the main checkout: toplevel and canonical
common-dir (spec 3.3). No remote is ever read: repo identity is local (ownership.identity)."""
from __future__ import annotations

import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agent_context.ownership.slug import canonical_path


@dataclass(frozen=True)
class GitInfo:
    toplevel: Path
    common_dir: Path
    is_main_checkout: bool


def git_info(path: Path) -> GitInfo | None:
    try:
        # --path-format=absolute: both paths come back absolute, so a relative
        # --git-common-dir never has to be joined onto the caller's own (possibly
        # differently spelled) path.
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    lines = result.stdout.strip().split("\n")
    if len(lines) < 2:
        return None

    # canonical_path(strict=True) (agent_context.ownership.slug), the same canonicalizer
    # every other path identity uses: resolve symlinks without silently swallowing an
    # OSError, then take each component's on-disk spelling (wave 8 Y1) -- on a
    # case-insensitive filesystem `Repo` and `repo` are one repo and must yield one
    # toplevel, one common_dir, one is_main_checkout and therefore one identity. Any OSError
    # propagates out of git_info(), to discover_repos()'s whole-source-failure contract.
    toplevel = canonical_path(Path(lines[0]), strict=True)
    common_dir = canonical_path(Path(lines[1]), strict=True)

    dot_git = toplevel / ".git"
    # dot_git.is_dir() is deliberately NOT used: on Python 3.14 it catches OSError
    # internally and returns False, so a PermissionError while stat'ing .git would silently
    # misclassify a genuine main checkout as a non-main one — this function's caller
    # (discover_repos()) uses is_main_checkout to decide which repo in a common_dir group is
    # "the" enumerable checkout, so a wrong False here would silently skip real files with
    # no error, not just misreport a flag. FileNotFoundError (dot_git missing, e.g. a race)
    # falls back to is_main_checkout=False, same as the old is_dir()'s result for a missing
    # path; any other OSError propagates, matching discover_repos()'s whole-source-failure
    # contract for every other stat call in its enumeration path.
    try:
        dot_git_mode = dot_git.lstat().st_mode
    except FileNotFoundError:
        is_main_checkout = False
    else:
        is_main_checkout = stat.S_ISDIR(dot_git_mode) and canonical_path(dot_git, strict=True) == common_dir

    return GitInfo(toplevel=toplevel, common_dir=common_dir, is_main_checkout=is_main_checkout)
