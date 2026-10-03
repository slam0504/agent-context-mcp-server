# tests/adapters/test_discovery.py
from pathlib import Path

import pytest

from agent_context.adapters.discovery import RepoRecord, discover_repos, mark_identity_collisions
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


def test_discover_repo_identity_is_the_remote_tagged_normalized_remote(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    records = discover_repos(_scan_root(tmp_path))
    assert records[0].repo_identity == "remote:github.com/acme/repo"


def test_discover_no_remote_repo_identity_matches_repo_project_id_for_path(tmp_path, gitutil):
    # A no-remote repo's identity must be computed by the SAME rule discover_repos() and
    # repo_project_id() both use, so that a path hint (for_path on a file inside the repo)
    # and a repo_identity hint (from discovery) resolve to the identical project_id —
    # neither carries a raw absolute path.
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    overrides = Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={})
    resolver = ProjectResolver(overrides)

    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    discovery_result = resolver.for_repo_identity(records[0].repo_identity)

    path_result = resolver.for_path(repo)

    assert discovery_result.project_id == path_result.project_id
    assert discovery_result.project_id.startswith("repo-local:")
    assert str(repo) not in discovery_result.project_id
    assert str(repo.resolve()) not in discovery_result.project_id


def test_discover_marks_both_clones_ambiguous_when_repo_identity_collides(tmp_path, gitutil):
    # F3 (spec 3.3 「無法唯一判定時標成 ambiguous，不自行選擇」): two independent clones of
    # the SAME remote are two distinct common_dir groups (each has its own .git), so each
    # group's own single-checkout rule would call it "ok" — but both would then generate
    # the identical source_root_id "<kind>:repo:<repo_identity>", silently colliding. Neither
    # clone is "the" main checkout; both must come out ambiguous.
    clone_a = tmp_path / "clone-a"
    clone_b = tmp_path / "clone-b"
    gitutil.init_repo(clone_a)
    gitutil.set_remote(clone_a, "https://github.com/acme/repo.git")
    gitutil.init_repo(clone_b)
    gitutil.set_remote(clone_b, "https://github.com/acme/repo.git")

    records = discover_repos(_scan_root(tmp_path))

    assert len(records) == 2
    assert {r.common_dir for r in records} == {(clone_a / ".git").resolve(), (clone_b / ".git").resolve()}
    assert all(r.status == "ambiguous" for r in records)
    assert all(r.main_checkout is None for r in records)
    assert all(r.repo_identity == "remote:github.com/acme/repo" for r in records)


def test_discover_does_not_mark_unrelated_repos_ambiguous(tmp_path, gitutil):
    # Sanity check alongside the collision test above: two UNRELATED repos (different
    # remotes) under the same scan root must each stay "ok" — the ambiguous-on-collision
    # rule must key strictly on repo_identity, not fire for every multi-repo scan.
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    gitutil.init_repo(repo_a)
    gitutil.set_remote(repo_a, "https://github.com/acme/repo-a.git")
    gitutil.init_repo(repo_b)
    gitutil.set_remote(repo_b, "https://github.com/acme/repo-b.git")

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


def test_mark_identity_collisions_never_reclassifies_a_git_error_record():
    # Wave 4 W2: a git_error record (git rejected the directory) must stay git_error -- it
    # is never "ambiguous". It still counts toward the collision, so an ok record sharing
    # its identity is fail-closed to ambiguous instead of being reported clean.
    shared = "remote:github.com/acme/shared"
    git_error = RepoRecord("git-error:0123456789abcdef", Path("/r/corrupt"), None, "git_error", "pg", ("git-error:0123456789abcdef", shared))
    ok = RepoRecord(shared, Path("/r/ok/.git"), Path("/r/ok"), "ok", "pg", (shared,))
    unrelated = RepoRecord("remote:github.com/acme/other", Path("/r/other/.git"), Path("/r/other"), "ok", "pg", ("remote:github.com/acme/other",))

    marked = mark_identity_collisions([git_error, ok, unrelated])

    assert [r.status for r in marked] == ["git_error", "ambiguous", "ok"]
    assert marked[0] == git_error


def test_discover_marks_ambiguous_when_worktrees_of_one_common_dir_report_different_remotes(tmp_path, gitutil):
    # Wave 4 self-audit (merge keyed on order): with extensions.worktreeConfig a worktree
    # can carry its own remote.origin.url, so checkouts sharing one common_dir can report
    # DIFFERENT normalized remotes. The record's identity used to be whichever checkout
    # sorted first by directory name -- renaming a directory flipped the identity. Two
    # identities for one common_dir cannot be decided uniquely: ambiguous, and the reported
    # identity is chosen from the evidence (lowest), not from directory order.
    for worktree_name in ("a-wt", "z-wt"):
        container = tmp_path / worktree_name / "scan"
        main = container / "main"
        gitutil.init_repo(main)
        gitutil.add_worktree(main, container / worktree_name, "feature")
        gitutil.run_git(["config", "extensions.worktreeConfig", "true"], cwd=main)
        gitutil.run_git(["config", "--worktree", "remote.origin.url", "https://github.com/acme/a.git"], cwd=main)
        gitutil.run_git(["config", "--worktree", "remote.origin.url", "https://github.com/acme/b.git"], cwd=container / worktree_name)

        records = discover_repos(_scan_root(container))

        assert len(records) == 1, worktree_name
        assert records[0].status == "ambiguous", worktree_name
        assert records[0].main_checkout is None
        assert records[0].repo_identity == "remote:github.com/acme/a", worktree_name


# --- Wave 5 V1: every candidate identity takes part in the global collision decision ---

def test_classify_repo_evidence_marks_every_common_dir_sharing_any_candidate_identity_ambiguous():
    # C1 is observed with two remotes (main -> a, worktree -> b); C2 is a separate repo
    # with remote b. Keeping only min(identities) for C1 hid b from the collision pass, so C2
    # stayed "ok" and indexable although b maps to both C1 and C2. Every candidate identity
    # of every common_dir must count, and the result must not depend on input order or
    # scan_root_id naming.
    from itertools import permutations

    from agent_context.adapters.discovery import RepoEvidence, classify_repo_evidence
    from agent_context.ownership.git import GitInfo

    c1, c2 = Path("/r/one/.git"), Path("/r/two/.git")
    c1_main = GitInfo(toplevel=Path("/r/one"), common_dir=c1, is_main_checkout=True, remote="https://github.com/acme/a.git")
    c1_worktree = GitInfo(toplevel=Path("/r/one-wt"), common_dir=c1, is_main_checkout=False, remote="https://github.com/acme/b.git")
    c2_main = GitInfo(toplevel=Path("/r/two"), common_dir=c2, is_main_checkout=True, remote="https://github.com/acme/b.git")
    evidence = [RepoEvidence("x", c1, c1_main), RepoEvidence("y", c1, c1_worktree), RepoEvidence("y", c2, c2_main)]

    outcomes = set()
    for rename in ({"x": "x", "y": "y"}, {"x": "y", "y": "x"}):
        renamed = [RepoEvidence(rename[e.scan_root_id], e.common_dir, e.checkout) for e in evidence]
        results = {tuple(classify_repo_evidence(list(order))) for order in permutations(renamed)}
        assert len(results) == 1
        (records,) = results
        by_dir = {r.common_dir: r for r in records}
        assert len(records) == len(by_dir) == 2
        assert by_dir[c2].status == "ambiguous"
        assert by_dir[c1].status == "ambiguous"
        assert by_dir[c1].main_checkout is None and by_dir[c2].main_checkout is None
        assert by_dir[c1].candidate_identities == ("remote:github.com/acme/a", "remote:github.com/acme/b")
        assert by_dir[c2].candidate_identities == ("remote:github.com/acme/b",)
        outcomes.add(tuple((r.common_dir, r.status, r.repo_identity, r.candidate_identities, r.main_checkout) for r in records))
    assert len(outcomes) == 1


# --- Wave 5 V2: repo identity is a closed tagged union ---

def test_remote_identities_never_collide_with_reserved_local_or_git_error_identities(tmp_path, gitutil):
    # A remote whose normalized form deliberately equals another repo's "repo-local:<hash>"
    # (or a corrupt directory's "git-error:<hash>") used to produce the very same identity
    # string -- and the same project_id via for_repo_identity(). Remote identities now carry
    # their own "remote:" tag.
    import hashlib

    local = tmp_path / "scan" / "local"
    gitutil.init_repo(local)
    local_identity = discover_repos(_scan_root(local))[0].repo_identity
    corrupt = tmp_path / "scan" / "corrupt"
    (corrupt / ".git").mkdir(parents=True)
    git_error_identity = "git-error:" + hashlib.sha256(str(corrupt.resolve()).encode("utf-8")).hexdigest()[:16]
    forged_local = tmp_path / "scan" / "forged-local"
    gitutil.init_repo(forged_local)
    gitutil.set_remote(forged_local, f"https://{local_identity}/.git")
    forged_error = tmp_path / "scan" / "forged-error"
    gitutil.init_repo(forged_error)
    gitutil.set_remote(forged_error, f"https://{git_error_identity}/.git")

    records = {r.common_dir: r for r in discover_repos(_scan_root(tmp_path / "scan"))}

    assert records[(local / ".git").resolve()].repo_identity == local_identity
    assert records[corrupt.resolve()].repo_identity == git_error_identity
    assert records[corrupt.resolve()].status == "git_error"
    assert records[(forged_local / ".git").resolve()].repo_identity == f"remote:{local_identity}"
    assert records[(forged_error / ".git").resolve()].repo_identity == f"remote:{git_error_identity}"
    assert records[(local / ".git").resolve()].status == "ok"
    assert records[(forged_local / ".git").resolve()].status == "ok"
    assert records[(forged_error / ".git").resolve()].status == "ok"
    resolver = ProjectResolver(Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={}))
    assert resolver.for_repo_identity(f"remote:{local_identity}").project_id == f"repo:{local_identity}"
    assert resolver.for_path(local).project_id == local_identity
    assert resolver.for_path(forged_local).project_id == f"repo:{local_identity}"
