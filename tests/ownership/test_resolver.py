import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import threading
import time

import pytest

from agent_context.config.models import Overrides
from agent_context.ownership.git import git_info
from agent_context.ownership.resolver import (
    OwnershipClaim,
    OwnershipHint,
    ProjectResolver,
    directory_project_id,
    repo_project_id,
)
from agent_context.ownership.slug import SlugDirectoryIndex, claude_slug


def _overrides(claude_slug_aliases=None):
    return Overrides(documents={}, claude_slug_aliases=claude_slug_aliases or {})


def test_for_claude_slug_resolves_to_the_single_matching_directory(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "resolved"
    assert result.project_id == directory_project_id(project_dir.resolve())


def test_for_claude_slug_orphan_slug_with_no_matching_directory_is_unknown():
    resolver = ProjectResolver(_overrides(), slug_index=SlugDirectoryIndex(dirs_by_slug={}))
    result = resolver.for_claude_slug("-Users-eason-tseng-playground-gone")
    assert result.status == "unknown"
    assert result.project_id is None


def test_for_claude_slug_alias_wins_even_when_no_directory_exists():
    resolver = ProjectResolver(
        _overrides(claude_slug_aliases={"-Users-eason-tseng-playground-moved": "asurada"}),
        slug_index=SlugDirectoryIndex(dirs_by_slug={}),
    )
    result = resolver.for_claude_slug("-Users-eason-tseng-playground-moved")
    assert result.status == "resolved"
    assert result.project_id == "asurada"


def test_for_claude_slug_two_directories_sharing_a_slug_is_conflict(tmp_path):
    dir_a = tmp_path / "a_b"
    dir_b = tmp_path / "a-b"
    dir_a.mkdir()
    dir_b.mkdir()
    shared_slug = claude_slug(dir_a.resolve())
    assert shared_slug == claude_slug(dir_b.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={shared_slug: (dir_a.resolve(), dir_b.resolve())})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    result = resolver.for_claude_slug(shared_slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 2


def test_for_claude_slug_alias_and_single_matching_dir_agree_is_resolved(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    expected_id = directory_project_id(project_dir.resolve())
    # The alias intentionally points at the SAME project_id the forward match would produce.
    overrides = _overrides(claude_slug_aliases={slug: expected_id})
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "resolved"
    assert result.project_id == expected_id
    assert len(result.claims) == 2


def test_for_claude_slug_alias_and_single_matching_dir_disagree_is_conflict(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    overrides = _overrides(claude_slug_aliases={slug: "some-other-project"})
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 2


def test_for_claude_slug_alias_with_multiple_dirs_is_conflict_regardless(tmp_path):
    dir_a = tmp_path / "a_b"
    dir_b = tmp_path / "a-b"
    dir_a.mkdir()
    dir_b.mkdir()
    shared_slug = claude_slug(dir_a.resolve())
    # Even though the alias happens to match ONE of the two directories' project id, the
    # other directory's forward-match evidence still disagrees, so this must stay a conflict.
    alias_target = directory_project_id(dir_a.resolve())
    overrides = _overrides(claude_slug_aliases={shared_slug: alias_target})
    index = SlugDirectoryIndex(dirs_by_slug={shared_slug: (dir_a.resolve(), dir_b.resolve())})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(shared_slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 3


def test_for_path_resolves_a_non_git_directory_to_the_same_id_as_directory_project_id(tmp_path):
    # M2: for_path() on an existing non-git directory used to return "unknown", diverging
    # from session_context()/for_claude_slug() — both of which give the SAME directory
    # "dir:<hash>" via directory_project_id(). A Codex rollout whose header cwd is a non-git
    # directory could then never match a session rooted in that same directory.
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(tmp_path)
    assert result.status == "resolved"
    assert result.project_id == directory_project_id(tmp_path.resolve())


def test_for_path_unknown_when_path_does_not_exist(tmp_path):
    missing = tmp_path / "does-not-exist"
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(missing)
    assert result.status == "unknown"
    assert result.project_id is None


def test_for_path_on_non_git_ancestor_matches_session_context_for_a_descendant_cwd(tmp_path):
    # Spec 3.4 step 1 / M2's exact scenario: a Codex rollout's header cwd is a non-git
    # directory that is an ANCESTOR of the actual session cwd. for_path() on that ancestor
    # must produce an id that session_context() for the descendant cwd also contains —
    # otherwise the rollout can never be attributed to that session.
    non_git_root = tmp_path / "non-git-root"
    sub_dir = non_git_root / "sub"
    sub_dir.mkdir(parents=True)
    resolver = ProjectResolver(_overrides())

    ancestor_result = resolver.for_path(non_git_root)
    session = resolver.session_context(sub_dir)

    assert ancestor_result.status == "resolved"
    assert ancestor_result.project_id in session.project_ids


def test_for_path_resolves_hashed_repo_local_id(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(repo)
    assert result.status == "resolved"
    assert result.project_id is not None
    assert result.project_id.startswith("repo-local:")
    assert "/" not in result.project_id.removeprefix("repo-local:")


def test_repo_project_id_is_a_sha256_hash_not_a_path(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    info = git_info(repo)
    project_id = repo_project_id(info)
    expected_digest = hashlib.sha256(str(info.common_dir).encode("utf-8")).hexdigest()[:16]
    assert project_id == f"repo-local:{expected_digest}"
    assert str(info.common_dir) not in project_id


def test_directory_project_id_uses_git_identity_inside_a_repo(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    project_id = directory_project_id(repo)
    assert project_id == repo_project_id(git_info(repo))
    assert project_id.startswith("repo-local:")


def test_directory_project_id_hashes_plain_directories(tmp_path):
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    project_id = directory_project_id(plain_dir)
    expected_digest = hashlib.sha256(str(plain_dir.resolve()).encode("utf-8")).hexdigest()[:16]
    assert project_id == f"dir:{expected_digest}"


def test_for_repo_identity_resolves_a_repo_local_identity_to_itself():
    resolver = ProjectResolver(_overrides())
    result = resolver.for_repo_identity("repo-local:abcdef0123456789")
    assert result.status == "resolved"
    assert result.project_id == "repo-local:abcdef0123456789"


def test_merge_resolves_when_all_claims_agree():
    resolver = ProjectResolver(_overrides())
    claims = (
        OwnershipClaim(rule="a", project_id="asurada", evidence="x"),
        OwnershipClaim(rule="b", project_id="asurada", evidence="y"),
    )
    result = resolver.merge(claims)
    assert result.status == "resolved"
    assert result.project_id == "asurada"


def test_merge_conflict_when_claims_disagree():
    resolver = ProjectResolver(_overrides())
    claims = (
        OwnershipClaim(rule="a", project_id="asurada", evidence="x"),
        OwnershipClaim(rule="b", project_id="other-project", evidence="y"),
    )
    result = resolver.merge(claims)
    assert result.status == "conflict"
    assert result.project_id is None


def test_merge_unknown_when_all_claims_are_none():
    resolver = ProjectResolver(_overrides())
    claims = (OwnershipClaim(rule="a", project_id=None, evidence="x"),)
    result = resolver.merge(claims)
    assert result.status == "unknown"
    assert result.project_id is None


def test_resolve_hints_returns_none_for_empty_hints():
    resolver = ProjectResolver(_overrides())
    assert resolver.resolve_hints(()) is None


def test_resolve_hints_dispatches_path_hint_through_for_path(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    resolver = ProjectResolver(_overrides())
    hint = OwnershipHint(kind="path", value=str(repo), evidence="header cwd")
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.status == "resolved"
    assert result.project_id == directory_project_id(repo)


def test_resolve_hints_dispatches_repo_identity_hint():
    resolver = ProjectResolver(_overrides())
    hint = OwnershipHint(kind="repo_identity", value="repo-local:0123456789abcdef", evidence="repo-local:0123456789abcdef")
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.project_id == "repo-local:0123456789abcdef"


def test_resolve_hints_dispatches_claude_slug_hint(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)
    hint = OwnershipHint(kind="claude_slug", value=slug, evidence=slug)
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.status == "resolved"
    assert result.project_id == directory_project_id(project_dir.resolve())


def test_session_context_includes_ancestor_dir_ids_and_matches_a_slug_anchored_directory(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    sub_dir = repo / "src"
    sub_dir.mkdir()
    resolver = ProjectResolver(_overrides())

    context = resolver.session_context(sub_dir)

    assert context.trusted is True
    assert context.error is None
    assert directory_project_id(repo) in context.project_ids


def test_session_context_includes_slug_alias_target(tmp_path):
    cwd = tmp_path / "playground" / "asurada"
    cwd.mkdir(parents=True)
    slug = claude_slug(cwd.resolve())
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "asurada"}))

    context = resolver.session_context(cwd)

    assert context.trusted is True
    assert "asurada" in context.project_ids


def test_session_context_for_unrelated_cwd_excludes_other_projects_id(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    unrelated_cwd = tmp_path / "playground" / "unrelated-project"
    unrelated_cwd.mkdir(parents=True)
    resolver = ProjectResolver(_overrides())

    context = resolver.session_context(unrelated_cwd)

    assert context.trusted is True
    assert directory_project_id(repo) not in context.project_ids


def test_memory_slug_dir_as_git_repo_matches_cwd_in_a_subdirectory(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    sub_dir = repo / "src" / "nested"
    sub_dir.mkdir(parents=True)
    slug = claude_slug(repo.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (repo.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    memory_ownership = resolver.for_claude_slug(slug)
    session = resolver.session_context(sub_dir)

    assert memory_ownership.status == "resolved"
    assert session.trusted is True
    assert memory_ownership.project_id in session.project_ids


def test_session_context_fails_closed_when_cwd_canonical_lstat_denied(tmp_path, monkeypatch):
    # pytest's tmp_path is already fully symlink-resolved, so a cwd placed directly under
    # it has the SAME raw and canonical path string — a patch keyed on that string could
    # also intercept an unrelated, already-unguarded call. An explicit symlinked ancestor
    # (mirroring macOS's real /tmp -> /private/tmp shape) reconstructs a genuine
    # raw(cwd_raw)-vs-canonical(cwd_real) discrepancy: _self_and_ancestor_dirs(cwd_raw)'s
    # strict canonical_path() only reaches the blocked canonical path after resolving the
    # `link` -> `real` symlink, matching the reviewer's probe exactly.
    import os

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    cwd_real = real / "project"
    cwd_real.mkdir()
    canonical = cwd_real.resolve()
    slug = claude_slug(canonical)
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "expected-project"}))

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    context = resolver.session_context(link / "project")

    assert context.trusted is False
    assert context.project_ids == frozenset()
    assert context.error is not None
    assert "expected-project" not in context.project_ids


def test_for_path_returns_unknown_with_resolution_error_claim_when_git_toplevel_lstat_denied(tmp_path, gitutil, monkeypatch):
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()
    resolver = ProjectResolver(_overrides())

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_path(repo)

    assert result.status == "unknown"
    assert result.project_id is None
    assert len(result.claims) == 1
    assert result.claims[0].rule == "resolution_error"


def test_for_claude_slug_returns_unknown_when_the_single_indexed_dir_becomes_unreadable(tmp_path, monkeypatch):
    import os

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_canonical,)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_for_claude_slug_resolution_error_takes_precedence_over_a_resolved_alias(tmp_path, monkeypatch):
    # The fail-open bug this guards: merge() used to only look at claims WITH a project_id,
    # so a resolution_error claim (project_id=None) never voted — the alias claim alone
    # would win and the whole call would look "resolved", hiding that the forward-match
    # directory's identity could never actually be confirmed.
    import os

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_canonical,)})
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "alias-project"}), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "claude_slug_alias" and c.project_id == "alias-project" for c in result.claims)
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_for_claude_slug_resolution_error_takes_precedence_when_one_of_two_matching_dirs_fails(tmp_path, monkeypatch):
    # Same precedence rule, but the competing valid claim is another matching directory
    # (not an alias) — merge() must not let the directory that DID resolve outvote the
    # sibling that didn't.
    import os

    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    error_dir = tmp_path / "error"
    error_dir.mkdir()
    ok_canonical = ok_dir.resolve()
    error_canonical = error_dir.resolve()
    slug = "shared-slug"
    index = SlugDirectoryIndex(dirs_by_slug={slug: (ok_canonical, error_canonical)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(error_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "claude_slug_forward_match" for c in result.claims)
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_resolve_hints_resolution_error_from_path_hint_takes_precedence_over_a_resolved_repo_identity_hint(tmp_path, gitutil, monkeypatch):
    # repo must be a REAL git checkout: for_path() on a non-repo directory returns
    # "unknown" with NO claims at all (not a resolution_error claim), since git_info()
    # returns None via the subprocess "not a git repository" path long before ever reaching
    # the .resolve(strict=True) calls this test means to block.
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()
    resolver = ProjectResolver(_overrides())

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    hints = (
        OwnershipHint(kind="path", value=str(repo), evidence="path hint"),
        OwnershipHint(kind="repo_identity", value="repo-local:deadbeefdeadbeef", evidence="repo identity hint"),
    )
    result = resolver.resolve_hints(hints)

    assert result is not None
    assert result.status == "unknown"
    assert result.project_id is None


def test_session_context_alias_lookup_does_not_perform_a_further_filesystem_resolve(tmp_path, monkeypatch):
    # Regression test for the "alias re-resolved outside the fail-closed boundary" bug:
    # canonicalizing cwd (inside _self_and_ancestor_dirs) and directory_project_id()'s own
    # re-resolution of that SAME already-canonical path are the only two filesystem touches
    # for this target — the alias lookup (claude_slug(d) on the already-resolved `d`) must
    # never trigger a THIRD, separate resolve. A symlinked ancestor is needed (pytest's
    # tmp_path is already fully resolved) so the canonical form is distinguishable from the
    # raw cwd_raw path passed in.
    import os

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    cwd_real = real_dir / "project"
    cwd_real.mkdir()
    cwd_raw = link / "project"
    canonical = cwd_real.resolve()
    slug = claude_slug(canonical)
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "alias-project"}))

    # Counted at the canonicalization boundary (canonical_path), not per os.lstat: since
    # wave 8 one canonicalization itself stats a path more than once (resolve, then the
    # on-disk spelling check), so raw lstat counts no longer measure "how many times was
    # this path resolved".
    from agent_context.ownership import resolver as resolver_module

    real_canonical_path = resolver_module.canonical_path
    hits = {"count": 0}

    def _counting_canonical_path(path, *args, **kwargs):
        if os.fspath(path) in (str(canonical), str(cwd_raw)):
            hits["count"] += 1
            if hits["count"] >= 3:
                raise PermissionError("simulated permission error on the 3rd touch")
        return real_canonical_path(path, *args, **kwargs)

    monkeypatch.setattr(resolver_module, "canonical_path", _counting_canonical_path)
    context = resolver.session_context(cwd_raw)

    assert hits["count"] <= 2
    assert context.trusted is True
    assert context.error is None
    assert "alias-project" in context.project_ids


def test_session_context_fails_closed_when_a_later_ancestor_project_id_lookup_fails(tmp_path, monkeypatch):
    # The previous version of this test injected the fault directly into
    # canonical_path(cwd, strict=True)'s own lstat walk — before ANY directory_project_id()
    # call happens — so it never actually proved "partial context accumulated, then the
    # NEXT ancestor's lookup fails -> everything cleared"; it only proved cwd's own
    # canonicalization fails closed, which a buggy per-ancestor-catch implementation would
    # also pass. This version injects at the directory_project_id() call boundary itself:
    # the nearest dir (cwd) succeeds, the next ancestor raises, and the whole context must
    # still collapse to empty/untrusted — not a partial set containing the first result.
    import agent_context.ownership.resolver as resolver_module

    cwd = tmp_path / "a" / "b"
    cwd.mkdir(parents=True)
    resolver = ProjectResolver(_overrides())

    real_directory_project_id = resolver_module.directory_project_id
    calls: list[Path] = []

    def _flaky_directory_project_id(d):
        calls.append(d)
        if len(calls) == 1:
            return real_directory_project_id(d)
        raise OSError("simulated ancestor resolution failure")

    monkeypatch.setattr(resolver_module, "directory_project_id", _flaky_directory_project_id)
    context = resolver.session_context(cwd)

    assert len(calls) >= 2
    assert context.trusted is False
    assert context.project_ids == frozenset()
    assert context.error is not None


# --- One project_id per repo from every entry point (spec v3.3) ---


@pytest.mark.parametrize(
    "identity",
    ["github.com/acme/repo", "remote:github.com/acme/repo", "bogus:0123456789abcdef", "repo-local:ABCDEF0123456789", "repo-local:abc", "git-error:0123456789abcdef", ""],
)
def test_for_repo_identity_fails_closed_for_anything_but_a_repo_local_identity(identity):
    # A git-error, unknown or malformed identity never resolves: unknown + resolution_error.
    result = ProjectResolver(_overrides()).for_repo_identity(identity)
    assert result.status == "unknown"
    assert result.project_id is None
    assert [c.rule for c in result.claims] == ["resolution_error"]


@pytest.mark.parametrize("remote", [None, "https://github.com/acme/repo.git"])
def test_project_id_is_identical_from_git_info_and_from_the_discovered_repo_identity(tmp_path, gitutil, remote):
    # A configured remote changes nothing (spec v3.3).
    from agent_context.adapters.discovery import discover_repos
    from agent_context.config.models import ScanRoot

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    if remote is not None:
        gitutil.set_remote(repo, remote)
    resolver = ProjectResolver(_overrides())
    (record,) = discover_repos(ScanRoot(scan_root_id="pg", path=repo, max_depth=1, exclude_dirs=(), follow_symlinks=False))

    from_git_info = repo_project_id(git_info(repo))
    from_path = resolver.for_path(repo).project_id
    from_record = resolver.for_repo_identity(record.repo_identity).project_id

    assert from_git_info == from_path == from_record == record.repo_identity
    assert from_record.startswith("repo-local:")


# --- Wave 7 (spec v3.3) ---

def test_old_and_current_slug_aliases_with_the_production_slug_index(tmp_path, gitutil):
    # Spec 3.4 (v3.3, wave 8 Y2). The project moved from playground/asurada (old path, no
    # longer on disk) to playground/project/asurada (current path, a Git repo); both slugs
    # are aliased to "asurada". The slug index is the REAL one run_inventory() builds from
    # the scan roots -- a resolver without an index only ever sees the alias claim and so
    # hides the conflict below.
    from agent_context.config.models import ScanRoot
    from agent_context.ownership.slug import build_slug_index

    playground = tmp_path / "playground"
    current = playground / "project" / "asurada"
    gitutil.init_repo(current)
    old_slug = claude_slug(playground.resolve() / "asurada")
    current_slug = claude_slug(current.resolve())
    assert old_slug != current_slug
    index = build_slug_index([ScanRoot(scan_root_id="pg", path=playground, max_depth=3, exclude_dirs=(), follow_symlinks=False)])
    resolver = ProjectResolver(_overrides(claude_slug_aliases={old_slug: "asurada", current_slug: "asurada"}), slug_index=index)
    repo_id = resolver.for_path(current).project_id

    old = resolver.for_claude_slug(old_slug)
    assert (old.status, old.project_id) == ("resolved", "asurada")

    now = resolver.for_claude_slug(current_slug)
    assert (now.status, now.project_id) == ("conflict", None)
    assert {(c.rule, c.project_id) for c in now.claims} == {("claude_slug_alias", "asurada"), ("claude_slug_forward_match", repo_id)}

    context = resolver.session_context(current)
    assert context.trusted is True
    assert repo_id.startswith("repo-local:")
    assert {repo_id, "asurada"} <= context.project_ids
    assert repo_id != "asurada"


def test_claude_slug_alias_change_changes_the_ownership_resolver_fingerprint():
    from agent_context.ownership.resolver import ownership_resolver_fingerprint

    def fingerprint(aliases):
        return ownership_resolver_fingerprint(Overrides(documents={}, claude_slug_aliases=aliases))

    none = fingerprint({})
    first = fingerprint({"-a": "asurada", "-b": "other"})
    assert fingerprint({"-b": "other", "-a": "asurada"}) == first
    assert len({none, first, fingerprint({"-a": "asurada"}), fingerprint({"-a": "asurada", "-b": "changed"})}) == 4
    assert ProjectResolver(Overrides(documents={}, claude_slug_aliases={"-a": "asurada", "-b": "other"})).fingerprint_for_slug(None) == first


# --- Wave 9 Z1: an unverifiable spelling never becomes a trusted identity ---

def _search_only_case_variant(tmp_path):
    """Outer/Plain plus a second path to it: the swapped-case spelling on a
    case-insensitive filesystem, a symlinked parent on a case-sensitive one."""
    outer = tmp_path / "Outer"
    plain = outer / "Plain"
    plain.mkdir(parents=True)
    variant = tmp_path / "oUTER" / "pLAIN"
    if not variant.exists():
        (tmp_path / "outer-alias").symlink_to(outer, target_is_directory=True)
        variant = tmp_path / "outer-alias" / "Plain"
    return outer, plain, variant


def test_search_only_directories_never_yield_two_different_trusted_identities(tmp_path):
    outer, plain, variant = _search_only_case_variant(tmp_path)
    resolver = ProjectResolver(_overrides())
    outer.chmod(0o100)
    plain.chmod(0o100)
    try:
        stored = resolver.session_context(plain)
        other = resolver.session_context(variant)
        stored_path = resolver.for_path(plain)
        other_path = resolver.for_path(variant)
    finally:
        plain.chmod(0o755)
        outer.chmod(0o755)

    import os

    from agent_context.ownership import slug as slug_module

    if slug_module._F_GETPATH is not None and hasattr(os, "O_SEARCH"):
        # macOS: O_SEARCH + F_GETPATH proves the stored spelling even without read access.
        assert stored.trusted and other.trusted
        assert stored_path.status == other_path.status == "resolved"
    if stored.trusted and other.trusted:
        assert stored.project_ids == other.project_ids
    if stored_path.status == other_path.status == "resolved":
        assert stored_path.project_id == other_path.project_id


def test_strict_canonicalization_fails_closed_when_the_spelling_cannot_be_proven(tmp_path, monkeypatch):
    # Kernel fast path disabled and the parent not listable: the stored spelling cannot be
    # proven, so strict canonicalization raises (never returns the caller's spelling) and
    # every identity boundary fails closed.
    import pytest as _pytest

    from agent_context.ownership import slug as slug_module
    from agent_context.ownership.slug import ancestor_slugs, canonical_path

    outer, plain, variant = _search_only_case_variant(tmp_path)
    resolver = ProjectResolver(_overrides())
    monkeypatch.setattr(slug_module, "_F_GETPATH", None)
    outer.chmod(0o100)
    plain.chmod(0o100)
    try:
        for path in (plain, variant):
            with _pytest.raises(OSError):
                canonical_path(path, strict=True)
            with _pytest.raises(OSError):
                directory_project_id(path)
            context = resolver.session_context(path)
            assert (context.trusted, context.project_ids) == (False, frozenset())
            result = resolver.for_path(path)
            assert result.status == "unknown"
            assert [c.rule for c in result.claims] == ["resolution_error"]
            assert ancestor_slugs(path)  # best-effort string derivation still works
    finally:
        plain.chmod(0o755)
        outer.chmod(0o755)


def test_slug_topology_change_changes_the_ownership_resolver_fingerprint(tmp_path):
    from agent_context.ownership.resolver import ownership_resolver_fingerprint

    # spec 3.7 item 5's second half: the fingerprint reflects the topology of the
    # document's OWN slug only (each directory's string and resolved identity),
    # independent of the claude_project_slug alias set already covered above -- a repo
    # appearing under a scan root changes ownership resolution for its slug even with zero
    # alias changes, while a different slug's directories never matter.
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    overrides = Overrides(documents={}, claude_slug_aliases={})

    def fingerprint(dirs_by_slug, slug):
        return ProjectResolver(overrides, SlugDirectoryIndex(dirs_by_slug=dirs_by_slug)).fingerprint_for_slug(slug)

    fp_empty = fingerprint({}, "slug-a")
    fp_one_dir = fingerprint({"slug-a": (tmp_path / "a",)}, "slug-a")
    fp_one_dir_different_target = fingerprint({"slug-a": (tmp_path / "b",)}, "slug-a")
    assert len({fp_empty, fp_one_dir, fp_one_dir_different_target}) == 3

    # Another slug's directories are not part of this slug's fingerprint ...
    assert fingerprint({"slug-a": (tmp_path / "a",), "slug-z": (tmp_path / "b",)}, "slug-a") == fp_one_dir
    # ... and a document with no slug has an empty topology, whatever the index holds.
    assert fingerprint({"slug-a": (tmp_path / "a",)}, None) == fingerprint({}, None)
    assert fingerprint({}, None) == ownership_resolver_fingerprint(overrides)
    # The directory order inside the index does not matter.
    assert fingerprint({"slug-a": (tmp_path / "a", tmp_path / "b")}, "slug-a") == fingerprint({"slug-a": (tmp_path / "b", tmp_path / "a")}, "slug-a")


def test_a_slug_less_fingerprint_resolves_no_directory_and_a_slug_fingerprint_resolves_only_its_own(tmp_path, monkeypatch):
    import agent_context.ownership.resolver as resolver_module

    own, other = tmp_path / "own", tmp_path / "other"
    own.mkdir()
    other.mkdir()
    calls = []
    monkeypatch.setattr(resolver_module, "directory_project_id", lambda d: calls.append(d) or "dir:x")
    resolver = ProjectResolver(_overrides(), SlugDirectoryIndex(dirs_by_slug={"own": (own,), "other": (other,)}))

    resolver.fingerprint_for_slug(None)
    assert calls == []
    resolver.fingerprint_for_slug("own")
    resolver.fingerprint_for_slug("own")
    assert calls == [own]


def test_project_resolver_resolves_each_slug_directory_once_and_fingerprint_matches_ownership(tmp_path, monkeypatch):
    # fingerprint's slug-index-topology component and for_claude_slug() must resolve each
    # directory only once per resolver instance (shared via ProjectResolver's cache): if
    # the underlying resolution were non-deterministic across calls (e.g. a directory's
    # identity flaps), calling it twice could make the fingerprint describe a DIFFERENT
    # ownership than what for_claude_slug() actually returned for the same slug in the
    # same resolver -- the fingerprint would stop characterizing the ownership it is
    # supposed to invalidate on.
    import agent_context.ownership.resolver as resolver_module

    d = tmp_path / "proj"
    d.mkdir()
    index = SlugDirectoryIndex(dirs_by_slug={"myslug": (d,)})
    overrides = Overrides(documents={}, claude_slug_aliases={})

    calls: list[Path] = []
    counter = {"n": 0}

    def _fake_directory_project_id(path):
        calls.append(path)
        counter["n"] += 1
        return f"dir:{counter['n']:04x}"

    monkeypatch.setattr(resolver_module, "directory_project_id", _fake_directory_project_id)

    resolver = ProjectResolver(overrides, index)
    fp = resolver.fingerprint_for_slug("myslug")
    result = resolver.for_claude_slug("myslug")

    assert len(calls) == 1, f"underlying resolver called {len(calls)} times for the same directory, expected 1"

    expected_payload = json.dumps(
        {
            "version": resolver_module.OWNERSHIP_RESOLVER_VERSION,
            "claude_project_slug": [],
            "slug_topology": [[str(d), "resolved", result.project_id]],
        },
        sort_keys=True, ensure_ascii=False,
    )
    expected_fp = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()
    assert fp == expected_fp, "fingerprint's topology must bake in the same project_id for_claude_slug() returned"


def test_two_resolvers_with_different_errors_for_the_same_directory_get_different_fingerprints(tmp_path, monkeypatch):
    # Two independent ProjectResolver instances (e.g. two separate runs) can see the SAME
    # directory fail to resolve for two DIFFERENT reasons (a flaky filesystem error, a
    # transient git error, ...). _slug_index_topology() must carry the exact message
    # for_claude_slug() writes into OwnershipClaim.evidence (and from there into the
    # persisted documents.ownership_evidence / ingest_errors.message row), not a
    # collapsed [slug, "error", None] -- otherwise the fingerprint would be identical for
    # both resolvers even though the persisted evidence differs. A content-stable
    # incremental reconcile (same ingest_fingerprint) would then keep the stale evidence
    # while a full rebuild overwrites it with the new evidence, breaking canonical_dump()
    # equivalence between rebuild and reconcile.
    import agent_context.ownership.resolver as resolver_module

    d = tmp_path / "proj"
    d.mkdir()
    index = SlugDirectoryIndex(dirs_by_slug={"myslug": (d,)})
    overrides = Overrides(documents={}, claude_slug_aliases={})

    def _raising(message):
        def _fake(path):
            raise OSError(message)
        return _fake

    monkeypatch.setattr(resolver_module, "directory_project_id", _raising("first failure reading proj"))
    resolver_a = ProjectResolver(overrides, index)
    fp_a = resolver_a.fingerprint_for_slug("myslug")
    result_a = resolver_a.for_claude_slug("myslug")

    monkeypatch.setattr(resolver_module, "directory_project_id", _raising("second failure reading proj"))
    resolver_b = ProjectResolver(overrides, index)
    fp_b = resolver_b.fingerprint_for_slug("myslug")
    result_b = resolver_b.for_claude_slug("myslug")

    error_claim_a = next(c for c in result_a.claims if c.rule == "resolution_error")
    error_claim_b = next(c for c in result_b.claims if c.rule == "resolution_error")
    assert error_claim_a.evidence == "first failure reading proj"
    assert error_claim_b.evidence == "second failure reading proj"

    assert fp_a != fp_b, "different underlying resolution errors must not fingerprint identically"

    def expected_fingerprint(error):
        payload = json.dumps(
            {
                "version": resolver_module.OWNERSHIP_RESOLVER_VERSION,
                "claude_project_slug": [],
                "slug_topology": [[str(d), "error", error]],
            },
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    assert fp_a == expected_fingerprint(error_claim_a.evidence)
    assert fp_b == expected_fingerprint(error_claim_b.evidence)


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_ACP35_S02_1_session_context_resolves_ancestors_in_parallel_up_to_three_workers_and_skips_pool_on_single_dir(
    tmp_path, monkeypatch
):
    import agent_context.ownership.resolver as resolver_module

    _record_data_source(
        "ACP35_S02_1",
        "tests.ownership.test_resolver::test_ACP35_S02_1_session_context_resolves_ancestors_in_parallel_up_to_three_workers_and_skips_pool_on_single_dir",
        "fake",
        "4-level directory tree and symlinked alias directory under tmp_path with thread-barrier probe on directory_project_id",
    )

    deep_cwd = tmp_path / "a" / "b" / "c" / "d"
    deep_cwd.mkdir(parents=True)
    ancestors = resolver_module._self_and_ancestor_dirs(deep_cwd)
    assert len(ancestors) >= 4

    real_directory_project_id = resolver_module.directory_project_id
    alias_target = ancestors[1]
    alias_slug = claude_slug(alias_target)
    expected_project_ids = frozenset(
        {real_directory_project_id(d) for d in ancestors} | {"alias-proj-s02"}
    )

    resolver = ProjectResolver(_overrides(claude_slug_aliases={alias_slug: "alias-proj-s02"}))

    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=0.4)
    in_flight = 0
    max_concurrent = 0
    call_count = 0
    worker_thread_ids: set[int] = set()
    worker_threads: set[threading.Thread] = set()

    def _probing_directory_project_id(d: Path) -> str:
        nonlocal in_flight, max_concurrent, call_count
        with lock:
            call_count += 1
            my_call = call_count
            in_flight += 1
            if in_flight > max_concurrent:
                max_concurrent = in_flight
            worker_thread_ids.add(threading.get_ident())
            worker_threads.add(threading.current_thread())
        try:
            if my_call <= 2:
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
            return real_directory_project_id(d)
        finally:
            with lock:
                in_flight -= 1

    caller_thread = threading.current_thread()
    with monkeypatch.context() as mp:
        mp.setattr(resolver_module, "directory_project_id", _probing_directory_project_id)
        ctx = resolver.session_context(deep_cwd)

    # AC-ASSERT: ACP35_S02_1 multi-ancestor session_context runs 2..3 concurrent workers, leaves no orphan threads, and skips pool for <=1 dir
    assert 2 <= max_concurrent <= 3
    assert len(worker_thread_ids) <= 3
    assert ctx.trusted is True
    assert ctx.error is None
    assert ctx.project_ids == expected_project_ids
    assert [t for t in worker_threads if t is not caller_thread and t.is_alive()] == []

    # Single-dir path (len(dirs) <= 1) must not create a ThreadPoolExecutor.
    single_dir = tmp_path / "single"
    single_dir.mkdir()
    single_resolver = ProjectResolver(_overrides())
    expected_single = frozenset({real_directory_project_id(single_dir.resolve())})

    def _forbid_pool(*args, **kwargs):
        raise AssertionError("ThreadPoolExecutor must not be instantiated when len(dirs) <= 1")

    with monkeypatch.context() as mp:
        mp.setattr(resolver_module, "_self_and_ancestor_dirs", lambda _cwd: [single_dir.resolve()])
        mp.setattr(concurrent.futures, "ThreadPoolExecutor", _forbid_pool)
        if hasattr(resolver_module, "ThreadPoolExecutor"):
            mp.setattr(resolver_module, "ThreadPoolExecutor", _forbid_pool)
        single_ctx = single_resolver.session_context(single_dir)

    assert single_ctx.trusted is True
    assert single_ctx.error is None
    assert single_ctx.project_ids == expected_single

    # Alias lookup must remain pure in-memory and never trigger extra canonical_path calls (>2).
    real_dir = tmp_path / "real_target"
    real_dir.mkdir()
    link_dir = tmp_path / "link_target"
    link_dir.symlink_to(real_dir)
    cwd_real = real_dir / "proj"
    cwd_real.mkdir()
    cwd_raw = link_dir / "proj"
    canonical = cwd_real.resolve()
    alias_resolver = ProjectResolver(_overrides(claude_slug_aliases={claude_slug(canonical): "alias-only-mem"}))

    real_canonical_path = resolver_module.canonical_path
    hits_lock = threading.Lock()
    hits = {"count": 0}

    def _counting_canonical_path(path, *args, **kwargs):
        if os.fspath(path) in (str(canonical), str(cwd_raw)):
            with hits_lock:
                hits["count"] += 1
        return real_canonical_path(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(resolver_module, "canonical_path", _counting_canonical_path)
        alias_ctx = alias_resolver.session_context(cwd_raw)

    assert hits["count"] <= 2
    assert alias_ctx.trusted is True
    assert "alias-only-mem" in alias_ctx.project_ids


def test_ACP35_S02_2_parallel_session_context_fails_closed_across_concurrent_ancestor_error(
    tmp_path, monkeypatch
):
    import agent_context.ownership.resolver as resolver_module

    _record_data_source(
        "ACP35_S02_2",
        "tests.ownership.test_resolver::test_ACP35_S02_2_parallel_session_context_fails_closed_across_concurrent_ancestor_error",
        "fake",
        "5-dir ancestor chain under tmp_path injecting PermissionError at first, middle, and last positions with 2-party barrier",
    )

    chain_dirs: list[Path] = []
    cur = tmp_path / "l0" / "l1" / "l2" / "l3" / "l4"
    cur.mkdir(parents=True)
    for _ in range(5):
        chain_dirs.append(cur.resolve())
        cur = cur.parent

    real_directory_project_id = resolver_module.directory_project_id
    resolver = ProjectResolver(_overrides())

    cases = [
        (0, 1),  # first fails while second succeeds concurrently
        (2, 0),  # middle fails while first succeeds concurrently
        (4, 3),  # last fails while fourth succeeds concurrently
    ]

    for error_idx, succeed_idx in cases:
        fail_dir = chain_dirs[error_idx]
        succeed_dir = chain_dirs[succeed_idx]

        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=0.3)
        in_flight = 0
        concurrent_overlap = False

        def _faulty_directory_project_id(d: Path) -> str:
            nonlocal in_flight, concurrent_overlap
            with lock:
                in_flight += 1
                if in_flight >= 2:
                    concurrent_overlap = True
            try:
                if d == fail_dir:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                    raise PermissionError("blocked ancestor")
                if d == succeed_dir:
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        pass
                    # Keep succeeding worker briefly in-flight after fail_dir raises to verify convergence.
                    time.sleep(0.02)
                return real_directory_project_id(d)
            finally:
                with lock:
                    in_flight -= 1

        with monkeypatch.context() as mp:
            mp.setattr(resolver_module, "_self_and_ancestor_dirs", lambda _cwd: list(chain_dirs))
            mp.setattr(resolver_module, "directory_project_id", _faulty_directory_project_id)
            ctx = resolver.session_context(chain_dirs[0])

        # AC-ASSERT: ACP35_S02_2 concurrent ancestor OSError converges all workers and fails closed with empty project_ids and trusted=False
        assert concurrent_overlap is True
        assert in_flight == 0
        assert ctx.trusted is False
        assert ctx.project_ids == frozenset()
        assert ctx.error is not None
        assert "blocked ancestor" in ctx.error
