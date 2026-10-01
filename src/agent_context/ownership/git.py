"""Git repo identity: toplevel, common-dir (for worktree grouping) and normalized remote (spec 3.3, 3.4)."""
from __future__ import annotations

import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SCP_RE = re.compile(r"^(?:[^@/]+@)?([^:/]+):(.+)$")
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^@/]+@)?([^/]+)/(.+)$")


def normalize_remote(url: str) -> str:
    url = url.strip()
    match = _URL_RE.match(url)
    if match:
        host, path = match.group(1), match.group(2)
    else:
        scp_match = _SCP_RE.match(url)
        if scp_match:
            host, path = scp_match.group(1), scp_match.group(2)
        elif "/" in url:
            host, _, path = url.partition("/")
        else:
            host, path = url, ""
    host = host.lower()
    path = path[: -len(".git")] if path.endswith(".git") else path
    path = path.strip("/")
    return f"{host}/{path}" if path else host


@dataclass(frozen=True)
class GitInfo:
    toplevel: Path
    common_dir: Path
    is_main_checkout: bool
    remote: str | None


def git_info(path: Path) -> GitInfo | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    lines = result.stdout.strip().split("\n")
    if len(lines) < 2:
        return None

    # strict=True on all three .resolve() calls in this function (here and below): git
    # already confirmed these paths exist (they came from `git rev-parse`), so this is
    # purely about not silently swallowing a PermissionError from an intermediate path
    # component — Path.resolve()'s non-strict default does exactly that (see
    # agent_context.ownership.slug.canonical_path()'s docstring for the underlying pathlib
    # behavior) and would return a best-effort, possibly wrong, toplevel/common_dir instead
    # of raising. Any OSError here propagates uncaught out of git_info(), to
    # discover_repos()'s existing whole-source-failure contract (no try/except wraps
    # git_info() calls there).
    toplevel = Path(lines[0]).resolve(strict=True)
    common_dir_raw = Path(lines[1])
    # A relative --git-common-dir is relative to the INVOCATION directory (`path`, the `-C`
    # argument above) — NOT to `toplevel` — e.g. invoking from a directory two levels under
    # toplevel yields "../../.git". Making .resolve() strict=True surfaced this: joining
    # against `toplevel` instead of `path` previously produced a nonexistent-but-silently-
    # accepted path (wrong common_dir, and therefore a wrong repo-local identity hash
    # whenever a document lives in a subdirectory of its repo), which strict=True now
    # correctly raises FileNotFoundError on instead of tolerating.
    common_dir = (common_dir_raw if common_dir_raw.is_absolute() else path / common_dir_raw).resolve(strict=True)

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
        is_main_checkout = stat.S_ISDIR(dot_git_mode) and dot_git.resolve(strict=True) == common_dir

    remote_result = subprocess.run(
        ["git", "-C", str(toplevel), "remote", "get-url", "origin"],
        capture_output=True, text=True,
    )
    remote = remote_result.stdout.strip() if remote_result.returncode == 0 and remote_result.stdout.strip() else None

    return GitInfo(toplevel=toplevel, common_dir=common_dir, is_main_checkout=is_main_checkout, remote=remote)
