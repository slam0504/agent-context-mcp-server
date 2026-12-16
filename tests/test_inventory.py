import json
import os
from pathlib import Path

import pytest

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.inventory import report_to_json, report_to_markdown, run_inventory
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=(), overrides=None):
    policies = {"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()}
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


def test_adapters_registry_keys_match_known_kinds():
    # The config loader validates roots[].kind / discovered_sources[].kind against
    # KNOWN_KINDS (Task 4) instead of importing agent_context.adapters directly, to avoid
    # Task 4 depending on Tasks 7-10's adapter modules. This test is the single place that
    # proves the two sets never drift apart.
    from agent_context.adapters import ADAPTERS
    from agent_context.config.models import KNOWN_KINDS

    assert set(ADAPTERS.keys()) == set(KNOWN_KINDS)


def test_run_inventory_counts_files_and_valid_fields(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert len(report.sources) == 1
    source = report.sources[0]
    assert source.file_count == 2
    assert source.fields["name"].files_with_valid_frontmatter_field == 2
    assert source.fields["verified_on"].files_with_valid_frontmatter_field == 1
    assert source.enumeration_error is None


def test_run_inventory_records_enumeration_error_for_missing_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].enumeration_error is not None
    assert report.sources[0].file_count == 0


def test_run_inventory_honors_required_false_for_a_missing_directory_root(tmp_path):
    # F5: "required" was parsed since Task 4 but never honored by any kind. A directory
    # root marked required=False that has not been created yet must be zero files, no
    # enumeration_error — not the same whole-source failure a required root gets.
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=False)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].enumeration_error is None
    assert report.sources[0].file_count == 0


def test_run_inventory_honors_required_true_for_a_missing_codex_raw_memories_file_root(tmp_path):
    # F5: the single-file root kind (codex_raw_memories) used to report a missing root as
    # a clean empty success unconditionally. With required=True (the default), it must now
    # be an enumeration_error like every other required root.
    policy = SourceKindPolicy(
        source_kind="codex_raw_memories", authority_ceiling=Authority.UNKNOWN, default_authority=Authority.UNKNOWN,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*",), exclude_globs=(), status_map={}, max_file_bytes=4_000_000, chunked=True,
    )
    root = SourceRoot(source_root_id="codex-raw", kind="codex_raw_memories", path=tmp_path / "raw_memories.md", canonical=False, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"codex_raw_memories": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    assert report.sources[0].enumeration_error is not None
    assert report.sources[0].file_count == 0


def test_run_inventory_honors_required_false_for_a_missing_codex_raw_memories_file_root(tmp_path):
    policy = SourceKindPolicy(
        source_kind="codex_raw_memories", authority_ceiling=Authority.UNKNOWN, default_authority=Authority.UNKNOWN,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*",), exclude_globs=(), status_map={}, max_file_bytes=4_000_000, chunked=True,
    )
    root = SourceRoot(source_root_id="codex-raw", kind="codex_raw_memories", path=tmp_path / "raw_memories.md", canonical=False, required=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"codex_raw_memories": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    assert report.sources[0].enumeration_error is None
    assert report.sources[0].file_count == 0


def test_run_inventory_records_ingest_error_for_non_utf8_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    source = report.sources[0]
    # file_count is the number of ENUMERATED physical files (spec 2.8), including ones
    # that later fail decode/parse; parsed_file_count only counts successful parses.
    assert source.file_count == 2
    assert source.parsed_file_count == 1
    assert len(source.ingest_errors) == 1
    assert source.ingest_errors[0].error_kind == "utf8_decode"


def test_run_inventory_handles_unicode_and_space_filenames(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "中文 筆記 with space.md", b"---\nname: note\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].file_count == 1
    assert report.sources[0].ingest_errors == ()


def test_run_inventory_total_bytes_uses_actual_read_bytes_not_stale_enumerate_size(tmp_path, write_bytes_file, monkeypatch):
    # M8: total_bytes used to sum snap.file.size — the enumerate()-time stat — which can be
    # stale if the file changed between enumerate() and read_snapshot() (the same TOCTOU
    # window read_snapshot() itself defends against). It must reflect the bytes actually
    # read and hashed (len(snap.data)) instead, which is also correct for chunked sources
    # that are always read in full regardless of the enumerate-time size.
    from agent_context.adapters import ADAPTERS
    from agent_context.adapters.base import SourceFile

    path = write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nShort body.\n")
    actual_size = path.stat().st_size
    stale_file = SourceFile(
        source_root_id="approved-memory", relative_path="a.md",
        source_path=path, canonical_path=path, size=actual_size + 500, mtime_ns=path.stat().st_mtime_ns,
    )
    monkeypatch.setattr(ADAPTERS["approved_memory"], "enumerate", lambda ctx, root_path: iter([stale_file]))

    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].total_bytes == actual_size


def test_run_inventory_computes_effective_policy_counts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].effective_policy_counts == {"auto-body": 1}


def test_run_inventory_discovers_repo_scoped_superpowers_docs(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n\n- [x] done\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert len(report.sources) == 1
    assert report.sources[0].file_count == 1
    assert report.sources[0].source_root_id.startswith("superpowers_docs:")
    assert len(report.repos) == 1
    assert report.repos[0].status == "ok"


def test_run_inventory_dedupes_same_repo_found_via_overlapping_scan_roots(tmp_path, gitutil, write_bytes_file):
    # F3: the SAME physical repo (same canonical common_dir) reachable via two overlapping
    # scan_roots (e.g. one scanning the parent directory, one scanning the repo directly)
    # is ONE repo, not a collision — it must produce exactly one SourceInventory row for
    # this kind, not two with the identical generated source_root_id.
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n")
    outer_scan_root = ScanRoot(scan_root_id="outer", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    inner_scan_root = ScanRoot(scan_root_id="inner", path=repo, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="outer"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="inner"),
    ]
    config = _config(tmp_path, scan_roots=[outer_scan_root, inner_scan_root], discovered_sources=discovered)

    report = run_inventory(config)

    superpowers_sources = [s for s in report.sources if s.kind == "superpowers_docs"]
    assert len(superpowers_sources) == 1
    assert superpowers_sources[0].file_count == 1


# --- Wave 2 item 1: global (cross-scan-root) repo identity / source id uniqueness ---

def _assert_unique_source_root_ids(report):
    ids = [s.source_root_id for s in report.sources]
    assert len(ids) == len(set(ids)), f"duplicate source_root_id(s): {ids}"


def _assert_unique_repo_common_dirs(report):
    dirs = [r.common_dir for r in report.repos]
    assert len(dirs) == len(set(dirs)), f"duplicate common_dir(s): {dirs}"


def test_run_inventory_two_clones_are_two_ok_sources_whichever_scan_roots_see_them(tmp_path, gitutil):
    # Spec v3.3: independent clones have different common_dirs, so different repo-local
    # identities; a shared remote no longer makes them ambiguous. Whether one scan root sees
    # both, each clone is its own scan root, or the roots overlap, and in either listing
    # order, the result is the same: two ok repos, two ok source rows.
    clone_a = tmp_path / "clone-a"
    clone_b = tmp_path / "clone-b"
    for clone in (clone_a, clone_b):
        gitutil.init_repo(clone)
        gitutil.set_remote(clone, "https://github.com/acme/repo.git")
    outer = ScanRoot(scan_root_id="outer", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root_a = ScanRoot(scan_root_id="a", path=clone_a, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root_b = ScanRoot(scan_root_id="b", path=clone_b, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    results = []
    for roots in ([outer], [root_a, root_b], [outer, root_b], [root_b, outer]):
        discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id=r.scan_root_id) for r in roots]
        report = run_inventory(_config(tmp_path, scan_roots=roots, discovered_sources=discovered))
        _assert_unique_source_root_ids(report)
        _assert_unique_repo_common_dirs(report)
        assert sorted(r.status for r in report.repos) == ["ok", "ok"]
        assert len(report.sources) == 2
        assert all(s.enumeration_error is None for s in report.sources)
        results.append(sorted(s.source_root_id for s in report.sources))
    assert all(r == results[0] for r in results)


def test_run_inventory_merges_main_and_worktree_observations_by_evidence_independent_of_scan_root_naming(tmp_path, gitutil):
    # Wave 3 R2: the same repo observed from a scan root that sees the MAIN checkout (that
    # scan root alone reports "ok") and from a scan root that sees only a WORKTREE (that
    # scan root alone reports "ambiguous", since it finds zero main checkouts) used to be
    # resolved by picking whichever record sorted first by scan_root_id — a coincidence of
    # alphabetical naming, not evidence. Renaming the scan roots so the "ambiguous" one
    # sorts first flips the result. The correct, naming-independent answer is: a main
    # checkout WAS observed somewhere for this common_dir, so the repo is "ok" with it,
    # regardless of which scan_root_id reported what.
    main_checkout = tmp_path / "elsewhere" / "repo-a"
    gitutil.init_repo(main_checkout)
    worktree_container = tmp_path / "scanned"
    worktree_container.mkdir()
    worktree = worktree_container / "repo-a-wt"
    gitutil.add_worktree(main_checkout, worktree, "feature")

    for main_id, worktree_id in (("a-main", "z-worktree"), ("z-main", "a-worktree")):
        main_scan_root = ScanRoot(scan_root_id=main_id, path=tmp_path / "elsewhere", max_depth=5, exclude_dirs=(), follow_symlinks=False)
        worktree_scan_root = ScanRoot(scan_root_id=worktree_id, path=worktree_container, max_depth=5, exclude_dirs=(), follow_symlinks=False)
        discovered = [
            DiscoveredSource(kind="superpowers_docs", scan_root_id=main_id),
            DiscoveredSource(kind="superpowers_docs", scan_root_id=worktree_id),
        ]
        config = _config(tmp_path, scan_roots=[main_scan_root, worktree_scan_root], discovered_sources=discovered)

        report = run_inventory(config)

        superpowers_sources = [s for s in report.sources if s.kind == "superpowers_docs"]
        assert len(superpowers_sources) == 1, f"naming {main_id}/{worktree_id}: {superpowers_sources}"
        assert superpowers_sources[0].enumeration_error is None, f"naming {main_id}/{worktree_id}: expected ok, got {superpowers_sources[0].enumeration_error}"
        matching_repos = [r for r in report.repos if r.common_dir == (main_checkout / ".git").resolve()]
        assert len(matching_repos) == 1
        assert matching_repos[0].status == "ok"
        assert matching_repos[0].main_checkout == main_checkout.resolve()


def _report_without_timestamp(report):
    return (report.sources, report.repos, report.slug_index_errors)


def test_run_inventory_overlapping_scan_roots_see_one_corrupt_repo_as_exactly_one_git_error_row(tmp_path):
    # Wave 4 W2 (regression from wave 3 R2): an outer scan root and an inner scan root that
    # IS the corrupt repo (empty .git/ directory, which git rejects) both observe the same
    # directory. The merge used to pass every git_error observation through unmerged, so
    # two records shared one common_dir, and the identity-collision pass then flipped both
    # to "ambiguous". One canonical common_dir must give exactly one row, still git_error,
    # identical however the scan roots are named or listed.
    corrupt = tmp_path / "corrupt"
    (corrupt / ".git").mkdir(parents=True)

    reports = []
    for outer_id, inner_id in (("outer", "inner"), ("inner", "outer")):
        outer = ScanRoot(scan_root_id=outer_id, path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
        inner = ScanRoot(scan_root_id=inner_id, path=corrupt, max_depth=5, exclude_dirs=(), follow_symlinks=False)
        for discovered in (
            [DiscoveredSource(kind="superpowers_docs", scan_root_id=outer_id), DiscoveredSource(kind="superpowers_docs", scan_root_id=inner_id)],
            [DiscoveredSource(kind="superpowers_docs", scan_root_id=inner_id), DiscoveredSource(kind="superpowers_docs", scan_root_id=outer_id)],
        ):
            report = run_inventory(_config(tmp_path, scan_roots=[outer, inner], discovered_sources=discovered))
            assert len(report.repos) == 1, report.repos
            assert report.repos[0].status == "git_error"
            assert report.repos[0].common_dir == corrupt.resolve()
            assert len(report.sources) == 1
            assert "git rejected this directory" in report.sources[0].enumeration_error
            _assert_unique_source_root_ids(report)
            reports.append(_report_without_timestamp(report))
    assert all(r == reports[0] for r in reports)


def test_run_inventory_corrupt_repo_seen_through_a_symlinked_scan_root_spelling_is_one_row(tmp_path):
    # Wave 4 W2, same class: a git_error record's common_dir used to be the RAW candidate
    # path, so the same corrupt directory reached through two spellings (a scan root
    # configured via a symlink, another via the real path) was two "different" repos --
    # two rows, two identities. Its common_dir is now the canonical (resolved) path, the
    # same canonicalization git_info() already applies to every non-error record.
    workspace = tmp_path / "ws"
    corrupt = workspace / "corrupt"
    (corrupt / ".git").mkdir(parents=True)
    link = tmp_path / "ws-link"
    link.symlink_to(workspace, target_is_directory=True)
    via_link = ScanRoot(scan_root_id="via-link", path=link, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    direct = ScanRoot(scan_root_id="direct", path=corrupt, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="via-link"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="direct"),
    ]

    report = run_inventory(_config(tmp_path, scan_roots=[via_link, direct], discovered_sources=discovered))

    assert [(r.status, r.common_dir) for r in report.repos] == [("git_error", corrupt.resolve())]
    assert len(report.sources) == 1
    _assert_unique_repo_common_dirs(report)


def test_classify_repo_evidence_is_one_record_per_common_dir_for_every_evidence_mix():
    # One record per common_dir whatever the evidence, and a function of the evidence SET
    # only: no dependence on input order or on scan_root_id naming (beyond the informational
    # lowest scan_root_id). A git rejection anywhere keeps that common_dir git_error (never
    # ok, never ambiguous); a common_dir seen only through worktrees is ambiguous.
    import hashlib
    from itertools import permutations

    from agent_context.adapters.discovery import RepoEvidence, classify_repo_evidence
    from agent_context.ownership.git import GitInfo

    corrupt = Path("/r/corrupt")
    shared = Path("/r/shared/.git")
    two = Path("/r/two/.git")
    three = Path("/r/three/.git")
    shared_main = GitInfo(toplevel=Path("/r/shared"), common_dir=shared, is_main_checkout=True)
    two_main = GitInfo(toplevel=Path("/r/two"), common_dir=two, is_main_checkout=True)
    two_worktree = GitInfo(toplevel=Path("/r/two-wt"), common_dir=two, is_main_checkout=False)
    three_worktree = GitInfo(toplevel=Path("/r/three-wt"), common_dir=three, is_main_checkout=False)
    evidence = [
        RepoEvidence("x", corrupt, None),
        RepoEvidence("y", corrupt, None),
        RepoEvidence("x", shared, None),
        RepoEvidence("y", shared, shared_main),
        RepoEvidence("x", two, two_main),
        RepoEvidence("y", two, two_worktree),
        RepoEvidence("x", three, three_worktree),
    ]

    results = {tuple(classify_repo_evidence(list(order))) for order in permutations(evidence)}

    assert len(results) == 1
    (records,) = results
    by_dir = {r.common_dir: r for r in records}
    assert len(records) == len(by_dir) == 4

    def digest(path):
        return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]

    assert (by_dir[corrupt].status, by_dir[corrupt].repo_identity, by_dir[corrupt].scan_root_id) == ("git_error", f"git-error:{digest(corrupt)}", "x")
    assert (by_dir[shared].status, by_dir[shared].main_checkout) == ("git_error", None)
    assert (by_dir[two].status, by_dir[two].main_checkout, by_dir[two].repo_identity) == ("ok", Path("/r/two"), f"repo-local:{digest(two)}")
    assert (by_dir[three].status, by_dir[three].main_checkout) == ("ambiguous", None)


def test_run_inventory_marks_ambiguous_repo_with_enumeration_error_not_clean_empty(tmp_path, gitutil):
    # F4: an ambiguous repo (no unique main checkout) must NOT look like a clean, complete
    # enumeration that just happens to have zero files — Plan 2's "don't delete on
    # enumeration_error" contract keys on exactly this field.
    main_elsewhere = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(main_elsewhere)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(main_elsewhere, worktree, "feature")
    scan_root = ScanRoot(scan_root_id="pg", path=scanned_root, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert len(report.repos) == 1
    assert report.repos[0].status == "ambiguous"
    assert len(report.sources) == 1
    assert report.sources[0].file_count == 0
    assert report.sources[0].enumeration_error is not None
    assert "ambiguous" in report.sources[0].enumeration_error


def test_run_inventory_marks_ambiguous_remember_notes_repo_with_enumeration_error(tmp_path, gitutil):
    # Ledger Task 9 minor: the same F4 contract, exercised through RememberNotesAdapter
    # (not just SuperpowersDocsAdapter) to prove the fix is in run_inventory(), not adapter-
    # specific.
    remember_policy = SourceKindPolicy(
        source_kind="remember_notes", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=(".remember/now.md",), exclude_globs=(), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    main_elsewhere = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(main_elsewhere)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(main_elsewhere, worktree, "feature")
    scan_root = ScanRoot(scan_root_id="pg", path=scanned_root, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(), scan_roots=(scan_root,), discovered_sources=(DiscoveredSource(kind="remember_notes", scan_root_id="pg"),),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"remember_notes": remember_policy}, overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    assert len(report.sources) == 1
    assert report.sources[0].enumeration_error is not None
    assert "ambiguous" in report.sources[0].enumeration_error


def test_run_inventory_reports_enumeration_error_for_missing_scan_root_path(tmp_path):
    # The scan_root_id reference itself is valid (config validation already rejects a
    # dangling discovered_sources.scan_root_id at load time); this is the scan root's PATH
    # not existing on disk at run time. Must surface as an enumeration_error on the source,
    # not crash run_inventory() and not silently report zero sources.
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert len(report.sources) == 1
    assert report.sources[0].enumeration_error is not None
    assert report.sources[0].source_root_id == "superpowers_docs:scan-root-error:pg"


def test_run_inventory_scan_root_error_row_id_does_not_collide_with_a_repo_identity(tmp_path, gitutil, write_bytes_file):
    # Wave 3 R1 / wave 4 W1: a scan-root error row and a repo row carry different fixed tags
    # right after "{kind}:" ("scan-root-error:" vs "repo:"), so no scan_root_id can forge a
    # repo row id -- not even one equal to the repo's identity, or one that spells out
    # "repo:" plus the identity.
    from agent_context.adapters.discovery import discover_repos

    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "a.md", b"# A\n")
    (record,) = discover_repos(ScanRoot(scan_root_id="probe", path=repo, max_depth=1, exclude_dirs=(), follow_symlinks=False))
    identity = record.repo_identity

    good_scan_root = ScanRoot(scan_root_id="good", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    forged_ids = [identity, f"repo:{identity}"]
    failing = [ScanRoot(scan_root_id=i, path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False) for i in forged_ids]
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id=r.scan_root_id) for r in [good_scan_root, *failing]]

    report = run_inventory(_config(tmp_path, scan_roots=[good_scan_root, *failing], discovered_sources=discovered))

    _assert_unique_source_root_ids(report)
    rows = {s.source_root_id: s for s in report.sources}
    assert set(rows) == {
        f"superpowers_docs:repo:{identity}",
        f"superpowers_docs:scan-root-error:{identity}",
        f"superpowers_docs:scan-root-error:repo:{identity}",
    }
    assert rows[f"superpowers_docs:repo:{identity}"].enumeration_error is None
    assert rows[f"superpowers_docs:repo:{identity}"].file_count == 1


def test_known_kinds_contain_no_colon_so_generated_id_tags_are_positionally_fixed():
    # The W1 disjointness argument (see agent_context.adapters.discovery's id builders)
    # relies on the text before the FIRST ":" of a generated id always being exactly the
    # kind, so the tag that follows is always found at the same position.
    from agent_context.config.models import KNOWN_KINDS

    assert all(":" not in kind for kind in KNOWN_KINDS)


def test_run_inventory_fails_loud_when_two_rows_share_a_source_root_id(tmp_path, gitutil, monkeypatch):
    # Wave 4 W1 defense in depth: even if a future change to an id builder reintroduced a
    # collision, run_inventory() must never return a report with two rows sharing one
    # source_root_id as if it were a success. Inject the collision by making the
    # scan-root-error builder emit the repo row's exact id.
    import agent_context.inventory as inventory_module
    import agent_context.pipeline as pipeline_module
    from agent_context.adapters.discovery import repo_source_root_id

    from agent_context.adapters.discovery import discover_repos

    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    (record,) = discover_repos(ScanRoot(scan_root_id="probe", path=repo, max_depth=1, exclude_dirs=(), follow_symlinks=False))
    good_scan_root = ScanRoot(scan_root_id="good", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    failing_scan_root = ScanRoot(scan_root_id="bad", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="good"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="bad"),
    ]
    config = _config(tmp_path, scan_roots=[good_scan_root, failing_scan_root], discovered_sources=discovered)
    monkeypatch.setattr(
        pipeline_module, "scan_root_error_source_root_id",
        lambda kind, scan_root_id: repo_source_root_id(kind, record.repo_identity),
    )

    with pytest.raises(inventory_module.DuplicateSourceRootIdError) as excinfo:
        run_inventory(config)

    assert f"superpowers_docs:repo:{record.repo_identity}" in str(excinfo.value)


def test_run_inventory_nested_permission_error_fails_only_that_source(tmp_path, write_bytes_file, monkeypatch):
    write_bytes_file(tmp_path / "blocked_root" / "blocked" / "inner.md", b"---\nname: x\n---\nBody.\n")
    write_bytes_file(tmp_path / "clean_root" / "a.md", b"---\nname: a\n---\nBody.\n")
    blocked_dir = tmp_path / "blocked_root" / "blocked"

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked_dir:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    blocked_root = SourceRoot(source_root_id="blocked-root", kind="approved_memory", path=tmp_path / "blocked_root", canonical=False, required=True)
    clean_root = SourceRoot(source_root_id="clean-root", kind="approved_memory", path=tmp_path / "clean_root", canonical=False, required=True)
    config = _config(tmp_path, roots=[blocked_root, clean_root])

    report = run_inventory(config)

    by_id = {src.source_root_id: src for src in report.sources}
    assert by_id["blocked-root"].enumeration_error is not None
    assert by_id["clean-root"].enumeration_error is None
    assert by_id["clean-root"].file_count == 1


def test_run_inventory_surfaces_slug_index_errors(tmp_path, monkeypatch):
    # build_slug_index() runs independently of discovered_sources/roots (it's keyed off
    # config.local.scan_roots alone), so a scan_root with a nested unreadable directory and
    # NO roots/discovered_sources isolates slug_index_errors from enumeration_error — this
    # failure has nowhere else to surface except the report-level field.
    (tmp_path / "good").mkdir()
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])

    report = run_inventory(config)

    assert len(report.slug_index_errors) == 1
    assert report.slug_index_errors[0].scan_root_id == "pg"
    assert "simulated permission error" in report.slug_index_errors[0].message


def test_run_inventory_reports_resolved_ownership_count_for_repo_identity_hint(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert report.sources[0].ownership_counts == {"resolved": 1}


def test_run_inventory_reports_unknown_ownership_count_for_orphan_auto_memory_slug(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "auto-memory" / "orphan-slug" / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    assert report.sources[0].ownership_counts == {"unknown": 1}


def test_run_inventory_completes_with_ownership_unknown_and_manual_only_when_indexed_dir_becomes_unreadable(
    tmp_path, write_bytes_file, monkeypatch
):
    # The race this guards: build_slug_index() successfully indexes a directory, but by the
    # time a later document's ownership gets resolved against that same directory (now via
    # directory_project_id()'s strict canonicalization), it has become unreadable. This must
    # NOT abort run_inventory() for the whole source — ProjectResolver's public methods fail
    # closed into "unknown" per spec 3.4/7.5, which in turn makes PolicyResolver's existing
    # ownership_cap.unknown rule cap this project-scoped document to manual-only.
    #
    # The os.lstat block is armed only AFTER build_slug_index() has already run (wrapping
    # inventory.build_slug_index to arm a flag post-indexing) — otherwise the directory
    # would never get indexed in the first place, and this would test "orphan slug" (already
    # covered above) instead of "indexed, then became unreadable".
    import os

    import agent_context.pipeline as pipeline_module
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)

    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="pg", path=project_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    real_build_slug_index = pipeline_module.build_slug_index
    real_lstat = os.lstat
    armed = {"on": False}

    def _flaky_lstat(path, *args, **kwargs):
        if armed["on"] and os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    def _build_slug_index_then_arm(scan_roots):
        index = real_build_slug_index(scan_roots)
        armed["on"] = True
        return index

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    monkeypatch.setattr(pipeline_module, "build_slug_index", _build_slug_index_then_arm)

    report = run_inventory(config)

    source = report.sources[0]
    assert source.enumeration_error is None
    assert source.file_count == 1
    assert source.ownership_counts == {"unknown": 1}
    assert source.effective_policy_counts == {"manual-only": 1}


def test_run_inventory_ownership_unknown_and_manual_only_when_a_resolved_alias_coexists_with_a_resolution_error(
    tmp_path, write_bytes_file, monkeypatch
):
    # Distinct from the test above: this specifically exercises merge()'s fail-open bug —
    # a claude_slug_alias override gives a VALID, resolvable claim alongside the
    # resolution_error from the indexed directory becoming unreadable. Before the fix,
    # merge() only looked at claims with a project_id, so the alias alone would make this
    # document look "resolved" (and therefore get the full auto-hint policy, not
    # manual-only) even though the forward-match directory's identity was never confirmed.
    import os

    import agent_context.pipeline as pipeline_module
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)

    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="pg", path=project_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={slug: "alias-project"}),
        local=local,
    )

    real_build_slug_index = pipeline_module.build_slug_index
    real_lstat = os.lstat
    armed = {"on": False}

    def _flaky_lstat(path, *args, **kwargs):
        if armed["on"] and os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    def _build_slug_index_then_arm(scan_roots):
        index = real_build_slug_index(scan_roots)
        armed["on"] = True
        return index

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    monkeypatch.setattr(pipeline_module, "build_slug_index", _build_slug_index_then_arm)

    report = run_inventory(config)

    source = report.sources[0]
    assert source.enumeration_error is None
    assert source.file_count == 1
    assert source.ownership_counts == {"unknown": 1}
    assert source.effective_policy_counts == {"manual-only": 1}


def test_report_to_json_round_trips_source_root_id(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    assert parsed["sources"][0]["source_root_id"] == "approved-memory"


def test_report_to_json_includes_parsed_file_count(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    source = parsed["sources"][0]
    assert source["file_count"] == 2
    assert source["parsed_file_count"] == 1


def test_report_to_json_includes_slug_index_errors(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    assert len(parsed["slug_index_errors"]) == 1
    assert parsed["slug_index_errors"][0]["scan_root_id"] == "pg"


def test_report_to_markdown_contains_source_root_id_and_policy_counts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "approved-memory" in markdown
    assert "auto-body" in markdown


def test_report_to_markdown_contains_ownership_section(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Ownership" in markdown
    assert "resolved: 1" in markdown


def test_report_to_markdown_contains_slug_index_errors_section(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Slug index errors" in markdown
    assert "[pg]" in markdown
    assert "simulated permission error" in markdown


def test_report_to_markdown_contains_field_counts_and_ingest_errors(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Field counts" in markdown
    assert "| name |" in markdown
    assert "## Ingest errors" in markdown
    assert "utf8_decode" in markdown
    assert "approved-memory:bad.md" in markdown
    # Sources table: file_count (enumerated, before chunking) vs parsed_file_count
    # (successfully parsed) must both be visible and distinguishable.
    sources_section = markdown.split("## Sources", 1)[1].split("##", 1)[0]
    assert "parsed_file_count" in sources_section
    source_row = next(line for line in sources_section.splitlines() if "approved-memory" in line)
    cells = [cell.strip() for cell in source_row.strip().strip("|").split("|")]
    assert cells[2] == "2"  # file_count
    assert cells[3] == "1"  # parsed_file_count


def test_run_inventory_counts_lifecycle_with_disallowed_value_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["lifecycle"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    # "lifecycle" is flagged by BOTH _classify_field (field-counts layer) AND
    # PolicyResolver._frontmatter_lifecycle() (resolved.quality_issues layer) for the same
    # document — one bad field in one file must still yield exactly 1 in quality, not 2.
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_two_different_bad_fields_in_one_file_as_two(tmp_path, write_bytes_file):
    # "lifecycle" overlaps between _classify_field and PolicyResolver (see the test above);
    # "status" does not (PolicyResolver never resolves a "status" dimension). One bad
    # lifecycle (deduplicated to 1) plus one bad status (status_map={} means every status
    # value is invalid, per test_run_inventory_counts_status_as_invalid_when_status_map_is_empty)
    # in the SAME file are two DIFFERENT fields, so the generic (field, kind) dedup key must
    # keep them separate: total enum_invalid must be 2, not collapsed to 1.
    write_bytes_file(
        tmp_path / "approved" / "a.md",
        b"---\nname: a\nlifecycle: definitely-not-a-real-value\nstatus: invented\n---\nBody.\n",
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 2


def test_run_inventory_counts_same_bad_field_in_two_files_as_two(tmp_path, write_bytes_file):
    # The dedup key set is per-document, not per-source: the SAME bad field (lifecycle) in
    # TWO different files must still contribute 2 to quality, one from each file's own
    # independent dedup — the merge must never accidentally dedup ACROSS documents.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 2


def test_quality_issue_key_distinguishes_two_unknown_policy_signals_but_merges_same_field_and_kind():
    # No current adapter rule set can actually produce more than one "unknown_policy_signal"
    # issue in a single real document (the skeleton's only effect="policy" rule,
    # explicit_stale_marker_v1, is whitelisted — see _ALLOWED_POLICY_SIGNALS), so this tests
    # _quality_issue_key directly rather than through run_inventory(): it is the exact
    # mechanism _accumulate_inventory uses to decide "same problem, dedup" vs "different
    # problem, count separately", and this is the only way to exercise the
    # "two distinct unknown policy signals must not collapse" case.
    from agent_context.inventory import _quality_issue_key
    from agent_context.metadata.frontmatter import QualityIssue

    signal_a = QualityIssue(field=None, kind="unknown_policy_signal", detail="unrecognized policy-effect signal: foo.v1")
    signal_b = QualityIssue(field=None, kind="unknown_policy_signal", detail="unrecognized policy-effect signal: bar.v1")
    assert _quality_issue_key(signal_a) != _quality_issue_key(signal_b)

    lifecycle_from_resolver = QualityIssue(field="lifecycle", kind="enum_invalid", detail="lifecycle='bogus' is not valid")
    assert _quality_issue_key(lifecycle_from_resolver) == ("lifecycle", "enum_invalid")


def test_run_inventory_quality_counts_include_resolver_level_issues(tmp_path, write_bytes_file):
    # "scope: not-a-real-scope" is a type-correct string but not a valid Scope value — this
    # is caught by PolicyResolver.resolve() (enum_invalid), not by frontmatter parsing, so
    # it only shows up in resolved.quality_issues, not fm.issues.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nscope: not-a-real-scope\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_quality_classifies_list_lifecycle_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    # "lifecycle" is tracked by BOTH inventory._classify_field AND PolicyResolver (via
    # resolved.quality_issues) — classify_enum_value() must give the SAME answer in both
    # layers (a non-string raw value is "type_error", never "enum_invalid"), and the
    # (field, kind) dedup must still collapse the two layers' agreeing reports into one.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: [active]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_authority_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    # "authority" is NOT a field inventory._classify_field tracks at all — this exercises
    # classify_enum_value() purely through PolicyResolver.resolve()'s resolved.quality_issues
    # path (_resolve_dimension), proving the shared classifier fixes the dimensions that
    # have no inventory-side counterpart to (accidentally) agree with.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nauthority: [approved]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_scope_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nscope: [global]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_retrieval_policy_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nretrieval_policy: [auto-body]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_counts_memory_type_with_disallowed_value_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\ntype: invented-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["type"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_status_against_policy_status_map(tmp_path, write_bytes_file):
    # This test uses a policy with a real status_map entry so "approved" (a key) and
    # "made-up-status" (not a key) produce different, meaningful results; see
    # test_run_inventory_counts_status_as_invalid_when_status_map_is_empty below for the
    # status_map={} case (every status value is invalid — no bypass).
    from agent_context.config.models import StatusMapping

    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\nstatus: approved\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"---\nname: b\nstatus: made-up-status\n---\nBody.\n")
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(),
        status_map={"approved": StatusMapping(review_state="approved", lifecycle=None)},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    counts = report.sources[0].fields["status"]
    assert counts.files_with_valid_frontmatter_field == 1
    assert counts.files_with_invalid_frontmatter_field == 1


def test_run_inventory_counts_status_as_invalid_when_status_map_is_empty(tmp_path, write_bytes_file):
    # status_map={} (_approved_policy()'s default) means this source kind declares no
    # statuses at all — spec 2.5's "status 的合法值來自 status_map" then means NO value is a
    # key of an empty map, so every status value must count as invalid. A status_map={}
    # bypass that counted any status as valid would make this check meaningless for every
    # kind that hasn't populated status_map yet.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nstatus: invented\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["status"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_verified_on_invalid_date_string_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: definitely-not-a-date\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["verified_on"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("invalid_date") == 1


def test_run_inventory_file_count_includes_failed_parses_separately_from_parsed_file_count(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    source = report.sources[0]
    assert source.file_count == 2
    assert source.parsed_file_count == 1
    assert len(source.ingest_errors) == 1


def test_run_inventory_metadata_type_text_occurrence_recognizes_nested_yaml(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nmetadata:\n  type: feedback\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.files_with_valid_frontmatter_field == 1


def test_run_inventory_metadata_type_text_occurrence_recognizes_literal_dotted_form(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nSee metadata.type for details.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.occurrence_count == 1


def test_run_inventory_metadata_type_text_occurrence_counts_both_forms_without_double_counting(tmp_path, write_bytes_file):
    write_bytes_file(
        tmp_path / "approved" / "a.md",
        b"---\nname: a\nmetadata:\n  type: feedback\n---\nSee metadata.type for details.\n",
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.occurrence_count == 2


# --- Wave 7 (spec v3.3): local repo identity only ---

def test_main_checkout_and_two_worktrees_share_one_repo_local_identity_across_every_entry_point(tmp_path, gitutil, write_bytes_file):
    from agent_context.adapters.artifacts import SuperpowersDocsAdapter
    from agent_context.adapters.base import AdapterContext, read_snapshot
    from agent_context.ownership.resolver import ProjectResolver, directory_project_id
    from agent_context.ownership.slug import SlugDirectoryIndex, claude_slug

    container = tmp_path / "scan"
    main = container / "main"
    gitutil.init_repo(main)
    gitutil.set_remote(main, "https://github.com/acme/repo.git")
    worktrees = [container / "wt1", container / "wt2"]
    for i, worktree in enumerate(worktrees):
        gitutil.add_worktree(main, worktree, f"feature-{i}")
    write_bytes_file(main / "docs" / "superpowers" / "plans" / "a.md", b"# A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=container, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    report = run_inventory(_config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")]))

    (repo,) = report.repos
    assert repo.status == "ok"
    identity = repo.repo_identity
    assert identity.startswith("repo-local:")
    (row,) = report.sources
    assert row.source_root_id == f"superpowers_docs:repo:{identity}"
    assert row.ownership_counts == {"resolved": 1}

    checkouts = [main, *worktrees]
    index = SlugDirectoryIndex(dirs_by_slug={claude_slug(d.resolve()): (d.resolve(),) for d in checkouts})
    resolver = ProjectResolver(Overrides(documents={}, claude_slug_aliases={}), slug_index=index)
    ctx = AdapterContext(root=None, repo=repo, policy=_superpowers_policy())
    (source_file,) = SuperpowersDocsAdapter().enumerate(ctx, repo.main_checkout)
    doc = SuperpowersDocsAdapter().parse(read_snapshot(source_file, repo.main_checkout, max_bytes=10**6, chunked=False), ctx)

    seen = {resolver.resolve_hints(doc.ownership_hints).project_id}
    for checkout in checkouts:
        seen.add(resolver.for_path(checkout).project_id)
        seen.add(directory_project_id(checkout))
        seen.add(resolver.for_claude_slug(claude_slug(checkout.resolve())).project_id)
        assert identity in resolver.session_context(checkout).project_ids
    assert seen == {identity}


def test_git_failure_is_a_separate_git_error_source_and_recovery_has_no_duplicate_sources(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "scan" / "repo"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "a.md", b"# A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")])

    healthy = run_inventory(config)
    (ok_row,) = healthy.sources
    assert ok_row.enumeration_error is None and ok_row.file_count == 1

    head = repo / ".git" / "HEAD"
    saved = head.read_bytes()
    head.unlink()  # git no longer recognizes the directory
    broken = run_inventory(config)
    (error_row,) = broken.sources
    assert [r.status for r in broken.repos] == ["git_error"]
    assert error_row.source_root_id.startswith("superpowers_docs:repo:git-error:")
    assert error_row.source_root_id != ok_row.source_root_id
    # Non-success, never a clean empty enumeration: Plan 2 must not delete the old source.
    assert error_row.enumeration_error is not None
    assert error_row.file_count == 0

    head.write_bytes(saved)
    recovered = run_inventory(config)
    assert [s.source_root_id for s in recovered.sources] == [ok_row.source_root_id]
    assert recovered.sources[0].enumeration_error is None and recovered.sources[0].file_count == 1


def test_source_root_ids_use_fixed_tags_and_there_is_one_row_per_repo(tmp_path, gitutil):
    import re

    for name in ("clone-a", "clone-b"):
        gitutil.init_repo(tmp_path / "scan" / name)
        gitutil.set_remote(tmp_path / "scan" / name, "https://github.com/acme/repo.git")
    (tmp_path / "scan" / "corrupt" / ".git").mkdir(parents=True)
    good = ScanRoot(scan_root_id="pg", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    bad = ScanRoot(scan_root_id="gone", path=tmp_path / "missing", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="pg"), DiscoveredSource(kind="superpowers_docs", scan_root_id="gone")]

    report = run_inventory(_config(tmp_path, scan_roots=[good, bad], discovered_sources=discovered))

    _assert_unique_source_root_ids(report)
    ids = sorted(s.source_root_id for s in report.sources)
    assert len(ids) == len(report.repos) + 1  # one row per RepoRecord, plus the scan-root error row
    assert sum(bool(re.fullmatch(r"superpowers_docs:repo:repo-local:[0-9a-f]{16}", i)) for i in ids) == 2
    assert sum(bool(re.fullmatch(r"superpowers_docs:repo:git-error:[0-9a-f]{16}", i)) for i in ids) == 1
    assert "superpowers_docs:scan-root-error:gone" in ids
    assert sorted(r.status for r in report.repos) == ["git_error", "ok", "ok"]


# --- Wave 8 Y1: path spelling must not change identity ---

def _second_spelling(tmp_path, real_dir):
    """Another path to the same directory. On a case-insensitive filesystem (macOS APFS by
    default) that is the swapped-case spelling; on a case-sensitive one, where a case
    variant is simply a different (missing) directory, a symlink alias stands in, so the
    same contract -- same filesystem identity, same identity -- is still exercised."""
    variant = real_dir.with_name(real_dir.name.swapcase())
    if variant.exists() and os.path.samefile(variant, real_dir):
        return variant
    link = tmp_path / "spelling-alias"
    link.symlink_to(real_dir, target_is_directory=True)
    return link


def test_same_repo_entered_through_two_spellings_yields_one_identity_and_one_source(tmp_path, gitutil):
    from agent_context.adapters.discovery import discover_repos
    from agent_context.ownership.git import git_info
    from agent_context.ownership.identity import identity_for_git_info

    repo = tmp_path / "scan" / "Repo"
    gitutil.init_repo(repo)
    other = _second_spelling(tmp_path, repo)

    first, second = git_info(repo), git_info(other)
    assert (first.toplevel, first.common_dir, first.is_main_checkout) == (second.toplevel, second.common_dir, second.is_main_checkout)
    assert first.is_main_checkout is True
    assert identity_for_git_info(first) == identity_for_git_info(second)

    roots = [
        ScanRoot(scan_root_id="as-created", path=repo, max_depth=1, exclude_dirs=(), follow_symlinks=False),
        ScanRoot(scan_root_id="other-spelling", path=other, max_depth=1, exclude_dirs=(), follow_symlinks=False),
    ]
    assert discover_repos(roots[0]) == [r.__class__(**{**r.__dict__, "scan_root_id": "as-created"}) for r in discover_repos(roots[1])]
    report = run_inventory(_config(
        tmp_path, scan_roots=roots,
        discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id=r.scan_root_id) for r in roots],
    ))
    assert [r.status for r in report.repos] == ["ok"]
    assert len(report.sources) == 1 and report.sources[0].enumeration_error is None


def test_non_git_directory_and_slugs_do_not_depend_on_path_spelling(tmp_path):
    from agent_context.ownership.resolver import ProjectResolver, directory_project_id
    from agent_context.ownership.slug import ancestor_slugs, canonical_path

    plain = tmp_path / "Plain"
    plain.mkdir()
    other = _second_spelling(tmp_path, plain)

    assert canonical_path(other, strict=True) == canonical_path(plain, strict=True)
    assert directory_project_id(other) == directory_project_id(plain)
    assert ancestor_slugs(other) == ancestor_slugs(plain)
    resolver = ProjectResolver(Overrides(documents={}, claude_slug_aliases={}))
    assert resolver.session_context(other).project_ids == resolver.session_context(plain).project_ids


def test_moved_project_memories_old_slug_resolves_current_slug_conflicts_and_is_manual_only(tmp_path, gitutil, write_bytes_file):
    # Spec 3.4 (wave 8 Y2) end to end, with the slug index run_inventory() builds itself:
    # a memory under the OLD slug (path gone) resolves through its alias and keeps the
    # kind's auto-hint; a memory under the CURRENT slug forward-matches the existing repo
    # (repo-local:<hash>) while its alias says "asurada" -> conflict -> manual-only.
    from agent_context.ownership.slug import claude_slug

    playground = tmp_path / "playground"
    current = playground / "project" / "asurada"
    gitutil.init_repo(current)
    old_slug = claude_slug(playground.resolve() / "asurada")
    current_slug = claude_slug(current.resolve())
    memories = tmp_path / "claude-projects"
    write_bytes_file(memories / old_slug / "memory" / "old.md", b"---\nname: old\n---\nBody.\n")
    write_bytes_file(memories / current_slug / "memory" / "now.md", b"---\nname: now\n---\nBody.\n")
    policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    local = LocalConfig(
        roots=(SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=memories),),
        scan_roots=(ScanRoot(scan_root_id="pg", path=playground, max_depth=3, exclude_dirs=(), follow_symlinks=False),),
        discovered_sources=(), wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": policy},
        overrides=Overrides(documents={}, claude_slug_aliases={old_slug: "asurada", current_slug: "asurada"}),
        local=local,
    )

    report = run_inventory(config)

    (source,) = report.sources
    assert source.ownership_counts == {"resolved": 1, "conflict": 1}
    assert source.effective_policy_counts == {"auto-hint": 1, "manual-only": 1}
