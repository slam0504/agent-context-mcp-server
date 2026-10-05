# tests/adapters/test_discovery.py
from pathlib import Path

import pytest

from agent_context.adapters.discovery import discover_repos
from agent_context.config.models import Overrides, ScanRoot
from agent_context.ownership.resolver import ProjectResolver


def _scan_root(path: Path, max_depth: int = 5, exclude_dirs=()) -> ScanRoot:
    return ScanRoot(scan_root_id="pg", path=path, max_depth=max_depth, exclude_dirs=tuple(exclude_dirs), follow_symlinks=False)


def test_discover_finds_a_single_repo_as_ok(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == repo.resolve()
    assert records[0].scan_root_id == "pg"


def test_discover_groups_main_checkout_and_worktree_together(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == repo.resolve()


def test_discover_marks_ambiguous_when_only_worktree_is_scanned(tmp_path, gitutil):
    repo = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(repo)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    records = discover_repos(_scan_root(scanned_root))
    assert len(records) == 1
    assert records[0].status == "ambiguous"
    assert records[0].main_checkout is None


def test_discover_skips_excluded_directory_names(tmp_path, gitutil):
    repo = tmp_path / "node_modules" / "some-pkg"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path, exclude_dirs=["node_modules"]))
    assert records == []


def test_discover_does_not_follow_symlinked_directories(tmp_path, gitutil):
    real_repo_root = tmp_path / "elsewhere"
    real_repo_root.mkdir()
    repo = real_repo_root / "repo-a"
    gitutil.init_repo(repo)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    (scanned_root / "link").symlink_to(real_repo_root)
    records = discover_repos(_scan_root(scanned_root))
    assert records == []


def test_discover_respects_max_depth(tmp_path, gitutil):
    repo = tmp_path / "a" / "b" / "c" / "repo-a"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path, max_depth=1))
    assert records == []


def test_discover_returns_empty_list_when_no_repos_found(tmp_path):
    (tmp_path / "plain-dir").mkdir()
    assert discover_repos(_scan_root(tmp_path)) == []


def test_discover_repo_identity_is_the_repo_local_hash_of_the_canonical_common_dir(tmp_path, gitutil):
    # Spec v3.3: a configured remote plays no part in the identity.
    import hashlib

    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    records = discover_repos(_scan_root(tmp_path))
    common_dir = (repo / ".git").resolve()
    assert records[0].repo_identity == "repo-local:" + hashlib.sha256(str(common_dir).encode("utf-8")).hexdigest()[:16]


def test_discover_repo_identity_matches_repo_project_id_for_path(tmp_path, gitutil):
    # A repo's identity must be computed by the SAME rule discover_repos() and
    # repo_project_id() both use, so that a path hint (for_path on a file inside the repo)
    # and a repo_identity hint (from discovery) resolve to the identical project_id —
    # neither carries a raw absolute path.
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    overrides = Overrides(documents={}, claude_slug_aliases={})
    resolver = ProjectResolver(overrides)

    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    discovery_result = resolver.for_repo_identity(records[0].repo_identity)

    path_result = resolver.for_path(repo)

    assert discovery_result.project_id == path_result.project_id
    assert discovery_result.project_id.startswith("repo-local:")
    assert str(repo) not in discovery_result.project_id
    assert str(repo.resolve()) not in discovery_result.project_id


def test_discover_does_not_mark_unrelated_repos_ambiguous(tmp_path, gitutil):
    # Two unrelated repos under the same scan root must each stay "ok".
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    gitutil.init_repo(repo_a)
    gitutil.init_repo(repo_b)

    records = discover_repos(_scan_root(tmp_path))

    assert len(records) == 2
    assert all(r.status == "ok" for r in records)


def test_discover_records_git_error_instead_of_silently_dropping_directory(tmp_path):
    # M5: a directory with a `.git` marker that git itself rejects (safe.directory /
    # dubious ownership, a corrupt repo, ...) used to be silently skipped — discover_repos()
    # returned an empty list, indistinguishable from "nothing here", and in Plan 2 a
    # disappearance from discovery must not be treated as a deletion. A `.git` FILE (the
    # worktree-pointer-file format) pointing at a nonexistent gitdir reconstructs this:
    # the marker exists, but `git rev-parse` fails inside it.
    candidate = tmp_path / "broken-repo"
    candidate.mkdir()
    (candidate / ".git").write_text("gitdir: /nonexistent/gitdir/elsewhere\n", encoding="utf-8")

    records = discover_repos(_scan_root(tmp_path))

    assert len(records) == 1
    assert records[0].status == "git_error"
    assert records[0].main_checkout is None


def test_discover_detects_when_scan_root_itself_is_a_repo(tmp_path, gitutil):
    gitutil.init_repo(tmp_path)
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == tmp_path.resolve()


def test_discover_propagates_oserror_for_a_nested_unreadable_directory(tmp_path, gitutil, monkeypatch):
    # Same contract as safe_walk(): spec 3.8 treats enumeration failure as a whole-source
    # failure no matter where in the tree it happens. A single unreadable nested directory
    # must fail discover_repos() entirely, not be silently skipped while repos found
    # elsewhere under the same scan root are reported as a complete, clean result.
    gitutil.init_repo(tmp_path / "repo-a")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    gitutil.init_repo(blocked / "repo-b")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_a_blocked_entry_lstat(tmp_path, gitutil, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify entries, same reasoning as
    # safe_walk(): on Python 3.14 both catch OSError internally and return False, so a
    # PermissionError from the underlying lstat() while classifying "blocked" would,
    # under the old boolean-query code, be silently absorbed as "not a directory" —
    # discover_repos() would just skip it with no error. Monkeypatching Path.lstat directly
    # exercises that swallow path.
    gitutil.init_repo(tmp_path / "repo-a")
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_the_git_marker_stat(tmp_path, monkeypatch):
    # The `.git` marker check (_has_git_marker) uses .stat() directly instead of
    # Path.exists(), for the same reason: .exists() catches OSError internally and returns
    # False, which would silently treat a permission-denied `.git` marker as "not a repo"
    # instead of surfacing the failure. FileNotFoundError still means "not a repo" (the
    # normal case); any other OSError must propagate.
    candidate = tmp_path / "maybe-repo"
    candidate.mkdir()
    git_marker = candidate / ".git"

    real_stat = Path.stat

    def _flaky_stat(self, *args, **kwargs):
        if self == git_marker:
            raise PermissionError("simulated permission error")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _flaky_stat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_git_info_toplevel_realpath_lstat(tmp_path, gitutil, monkeypatch):
    # discover_repos() has no try/except around its git_info() calls, so git_info()'s own
    # OSError (from its now strict=True .resolve() calls — see ownership/git.py) already
    # propagates per the whole-source-failure contract. This proves it at the syscall layer:
    # Path.resolve()'s non-strict default would otherwise silently swallow a PermissionError
    # from the underlying os.lstat() of the toplevel path and return a best-effort
    # (possibly wrong) toplevel instead of raising — the reviewer's probe showed this
    # concretely corrupts repo-local identity hashing, not just a theoretical risk.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved, so a repo directly under
    # tmp_path has the SAME raw and canonical path string — a patch keyed on that string
    # would also intercept an unrelated, already-unguarded call (e.g. _has_git_marker's
    # .stat()), masking whether this test actually exercises git_info()'s .resolve(). The
    # scan_root itself is made a symlink to a real repo directory instead (git normalizes
    # symlinks in `git rev-parse --show-toplevel`'s OUTPUT — verified empirically — so
    # git_info()'s `toplevel` is already the canonical string by the time .resolve() runs
    # on it), reconstructing a genuine raw(link)-vs-canonical(real_target) discrepancy.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    gitutil.init_repo(real_target)
    link = tmp_path / "link"
    link.symlink_to(real_target)
    repo_canonical = real_target.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(link))


# --- Wave 7 (spec v3.3): identity is the local common_dir only ---

def test_two_independent_clones_of_the_same_remote_are_two_ok_repos_with_different_identities(tmp_path, gitutil):
    for name in ("clone-a", "clone-b"):
        gitutil.init_repo(tmp_path / name)
        gitutil.set_remote(tmp_path / name, "https://github.com/acme/repo.git")

    records = discover_repos(_scan_root(tmp_path))

    assert sorted(r.status for r in records) == ["ok", "ok"]
    assert len({r.repo_identity for r in records}) == 2
    assert all(r.repo_identity.startswith("repo-local:") for r in records)


def test_injected_repo_local_hash_collision_fails_loudly_listing_both_locations(tmp_path, gitutil, monkeypatch):
    from agent_context.ownership import identity as identity_module

    gitutil.init_repo(tmp_path / "one")
    gitutil.init_repo(tmp_path / "two")
    monkeypatch.setattr(identity_module, "_path_hash", lambda path: "0123456789abcdef")

    with pytest.raises(identity_module.RepoIdentityCollisionError) as excinfo:
        discover_repos(_scan_root(tmp_path))

    message = str(excinfo.value)
    assert str((tmp_path / "one" / ".git").resolve()) in message
    assert str((tmp_path / "two" / ".git").resolve()) in message

# --- Plan 2a Task 0 (plan2a prerequisites item 1): main checkout's own scan root ---

def test_classify_repo_evidence_picks_the_scan_root_that_saw_the_main_checkout(tmp_path, gitutil):
    # Regression for the documented bug: the old rule picked the LOWEST scan_root_id among
    # ALL observers. Naming the main-checkout observer "z-main" (lexically after
    # "a-worktree") proves this is no longer "pick the smaller name" by coincidence.
    main_dir = tmp_path / "main_area"
    main_dir.mkdir()
    repo = main_dir / "repo-a"
    gitutil.init_repo(repo)
    worktree_dir = tmp_path / "worktree_area"
    worktree_dir.mkdir()
    worktree = worktree_dir / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")

    z_main = ScanRoot(scan_root_id="z-main", path=main_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    a_worktree = ScanRoot(scan_root_id="a-worktree", path=worktree_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    from agent_context.adapters.discovery import classify_repo_evidence, observe_repos

    evidence = observe_repos(z_main) + observe_repos(a_worktree)
    records = classify_repo_evidence(evidence)

    assert len(records) == 1
    record = records[0]
    assert record.status == "ok"
    assert record.scan_root_id == "z-main"
    assert record.main_checkout_relative == "repo-a"


def test_classify_repo_evidence_scan_root_selection_is_order_and_naming_independent(tmp_path, gitutil):
    main_dir = tmp_path / "main_area"
    main_dir.mkdir()
    repo = main_dir / "repo-a"
    gitutil.init_repo(repo)
    worktree_dir = tmp_path / "worktree_area"
    worktree_dir.mkdir()
    worktree = worktree_dir / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")

    main_scan_root = ScanRoot(scan_root_id="alpha-main", path=main_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    worktree_scan_root = ScanRoot(scan_root_id="zulu-worktree", path=worktree_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    from agent_context.adapters.discovery import classify_repo_evidence, observe_repos

    main_evidence = observe_repos(main_scan_root)
    worktree_evidence = observe_repos(worktree_scan_root)

    forward = classify_repo_evidence(main_evidence + worktree_evidence)
    reversed_order = classify_repo_evidence(worktree_evidence + main_evidence)

    assert len(forward) == 1 and len(reversed_order) == 1
    assert forward[0].scan_root_id == reversed_order[0].scan_root_id == "alpha-main"
    assert forward[0].main_checkout_relative == reversed_order[0].main_checkout_relative == "repo-a"


def test_classify_repo_evidence_main_checkout_relative_is_dot_when_scan_root_itself_is_the_repo(tmp_path, gitutil):
    gitutil.init_repo(tmp_path)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    records = discover_repos(scan_root)

    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout_relative == "."


def test_classify_repo_evidence_main_checkout_relative_is_none_for_ambiguous(tmp_path, gitutil):
    main_elsewhere = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(main_elsewhere)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(main_elsewhere, worktree, "feature")
    ambiguous_records = discover_repos(_scan_root(scanned_root))
    assert ambiguous_records[0].status == "ambiguous"
    assert ambiguous_records[0].main_checkout_relative is None


def test_classify_repo_evidence_main_checkout_relative_is_none_for_git_error(tmp_path):
    broken = tmp_path / "broken-repo"
    broken.mkdir()
    (broken / ".git").write_text("gitdir: /nonexistent/gitdir/elsewhere\n", encoding="utf-8")
    git_error_records = discover_repos(_scan_root(tmp_path))
    assert git_error_records[0].status == "git_error"
    assert git_error_records[0].main_checkout_relative is None
