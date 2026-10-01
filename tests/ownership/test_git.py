from pathlib import Path

import pytest

from agent_context.ownership.git import git_info, normalize_remote


def test_normalize_remote_strips_protocol_and_git_suffix():
    assert normalize_remote("https://github.com/acme/repo.git") == "github.com/acme/repo"


def test_normalize_remote_converts_scp_form():
    assert normalize_remote("git@github.com:acme/repo.git") == "github.com/acme/repo"


def test_normalize_remote_lowercases_host_only():
    assert normalize_remote("https://GitHub.com/Acme/Repo.git") == "github.com/Acme/Repo"


def test_normalize_remote_handles_ssh_scheme_with_user():
    assert normalize_remote("ssh://git@github.com/acme/repo.git") == "github.com/acme/repo"


def test_git_info_none_for_non_repo(tmp_path):
    non_repo = tmp_path / "not-a-repo"
    non_repo.mkdir()
    assert git_info(non_repo) is None


def test_git_info_for_main_checkout(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    info = git_info(repo)
    assert info is not None
    assert info.is_main_checkout is True
    assert info.toplevel == repo.resolve()
    assert info.remote is None


def test_git_info_for_worktree_is_not_main_checkout(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    main_info = git_info(repo)
    wt_info = git_info(worktree)
    assert wt_info is not None
    assert wt_info.is_main_checkout is False
    assert wt_info.common_dir == main_info.common_dir


def test_git_info_common_dir_correct_when_invoked_from_a_nested_dir_of_main_checkout(tmp_path, gitutil):
    # Regression test for the common_dir join bug: a relative `--git-common-dir` is
    # relative to the INVOCATION directory, not toplevel — invoking from two levels under
    # toplevel yields "../../.git". The old code joined against `toplevel` instead of the
    # invocation `path`, silently producing a wrong (and, once .resolve() became strict,
    # nonexistent) common_dir whenever git_info() was called on anything but toplevel
    # itself.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    nested = repo / "src" / "nested"
    nested.mkdir(parents=True)

    info = git_info(nested)

    assert info is not None
    assert info.toplevel == repo.resolve()
    assert info.common_dir == (repo / ".git").resolve()
    assert info.is_main_checkout is True


def test_git_info_common_dir_correct_when_invoked_from_a_nested_dir_inside_a_worktree(tmp_path, gitutil):
    # Companion to the main-checkout test above, for a worktree instead. Empirically (git
    # 2.55.0), `--git-common-dir` for a worktree is always reported as an ABSOLUTE path
    # regardless of invocation depth — so this specific scenario does not, in practice,
    # exercise the relative-join bug (the is_absolute() branch is taken either way) — but
    # it is still real, valuable coverage that a nested invocation inside a worktree
    # resolves to the correct common_dir (the MAIN checkout's .git, not the worktree's own
    # .git file) and the correct (worktree) toplevel.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    nested = worktree / "src" / "nested"
    nested.mkdir(parents=True)

    info = git_info(nested)

    assert info is not None
    assert info.toplevel == worktree.resolve()
    assert info.common_dir == (repo / ".git").resolve()
    assert info.is_main_checkout is False


def test_git_info_reads_remote_url(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    info = git_info(repo)
    assert info is not None
    assert info.remote == "https://github.com/acme/repo.git"


def test_git_info_propagates_oserror_from_dot_git_lstat(tmp_path, gitutil, monkeypatch):
    # dot_git.is_dir() is NOT used (see git_info()'s own comment): on Python 3.14 it
    # catches OSError internally and returns False, so a PermissionError while stat'ing
    # .git would silently misclassify a genuine main checkout as is_main_checkout=False —
    # discover_repos() uses that flag to decide which repo in a common_dir group is the
    # enumerable one, so a wrong False here would silently skip real files with no error.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    dot_git = (repo / ".git").resolve()

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == dot_git:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        git_info(repo)


def test_git_info_propagates_oserror_from_toplevel_realpath_lstat(tmp_path, gitutil, monkeypatch):
    # Path.resolve()'s own default (strict=False) silently swallows a PermissionError from
    # the underlying os.lstat() of a path component (posixpath.realpath's
    # ignored_error = OSError) and returns a best-effort path instead of raising — this is
    # distinct from the dot_git.lstat() test above (a direct Path.lstat() call this module
    # already controls) and proves the toplevel/common_dir .resolve(strict=True) calls
    # actually propagate a real syscall-layer failure, not just a Path.resolve mock.
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        git_info(repo)
