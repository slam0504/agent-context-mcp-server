"""Equivalence between a from-scratch rebuild and an incremental update
(reconcile or index --paths) after one scripted change, for every ingest_fingerprint
component (spec 3.7, 7 items) plus the path-hint and multi-source-overlap cases spec 8.2
calls out by name. Each step compares canonical_dump() of the incrementally-updated DB
against a FRESH rebuild (into a separate, disposable DB) of the exact same source trees.
"""
from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    DocumentOverride,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, Lifecycle, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


def _approved_policy(**overrides):
    base = dict(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, *, label="main", roots=(), scan_roots=(), discovered_sources=(), overrides=None, approved_policy=None):
    policies = {
        "approved_memory": approved_policy or _approved_policy(), "superpowers_docs": _superpowers_policy(),
        "codex_rollout_summaries": _codex_policy(),
    }
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / f"state-{label}", db_path=tmp_path / f"state-{label}" / "index.db",
    )
    return AppConfig(policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}), local=local)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump(db_path: Path) -> dict:
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _assert_matches_fresh_rebuild(config: AppConfig, tmp_path: Path, step_label: str) -> None:
    """The equivalence oracle: rebuild the SAME source trees from scratch into a brand
    new, disposable DB, and require its canonical_dump() to equal the incrementally
    updated one byte-for-byte (dict-for-dict -- canonical_dump() already returns
    deterministically ordered lists)."""
    control = dataclasses.replace(
        config, local=dataclasses.replace(config.local, state_dir=tmp_path / f"control-{step_label}", db_path=tmp_path / f"control-{step_label}" / "index.db")
    )
    result = sync.rebuild(control)
    assert result.outcome in ("succeeded", "completed_with_errors"), (step_label, result)
    assert _dump(config.local.db_path) == _dump(control.local.db_path), step_label


def test_equivalence_add_modify_delete_move(tmp_path):
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "initial")

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")  # add
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "add")

    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")  # modify
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "modify")

    (tmp_path / "approved" / "b.md").unlink()  # delete
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "delete")

    (tmp_path / "approved" / "a.md").rename(tmp_path / "approved" / "a-renamed.md")  # move = delete+add
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "move")


def test_equivalence_slug_alias_change(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-alias")

    config_with_alias = _config(
        tmp_path, scan_roots=[scan_root], discovered_sources=discovered,
        overrides=Overrides(documents={}, claude_slug_aliases={"myproject": "repo-a"}),
    )
    assert sync.reconcile(config_with_alias).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_with_alias, tmp_path, "after-alias")


def test_equivalence_policy_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-policy")

    changed_config = _config(tmp_path, roots=[root], approved_policy=_approved_policy(default_scope=Scope.PROJECT))
    assert sync.reconcile(changed_config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(changed_config, tmp_path, "after-policy")


def test_equivalence_override_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-override")

    override = DocumentOverride(source_root_id="approved-memory", relative_path="a.md", authority=Authority.APPROVED, lifecycle=Lifecycle.ACTIVE, scope=None, retrieval_policy=None)
    overridden_config = _config(tmp_path, roots=[root], overrides=Overrides(documents={("approved-memory", "a.md"): override}, claude_slug_aliases={}))
    assert sync.reconcile(overridden_config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(overridden_config, tmp_path, "after-override")


def test_equivalence_chunk_max_chars_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", ("---\nname: a\n---\n" + "word " * 500 + "\n").encode())
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-chunkchars")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "DEFAULT_CHUNK_MAX_CHARS", fingerprint_module.DEFAULT_CHUNK_MAX_CHARS // 2)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-chunkchars")


def test_equivalence_chunker_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-chunkver")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "CHUNKER_VERSION", fingerprint_module.CHUNKER_VERSION + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-chunkver")


def test_equivalence_adapter_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-adapterver")

    from agent_context.adapters import ADAPTERS

    adapter = ADAPTERS["approved_memory"]
    monkeypatch.setattr(adapter, "version", adapter.version + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-adapterver")


def test_equivalence_parser_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-parserver")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "FRONTMATTER_PARSER_VERSION", fingerprint_module.FRONTMATTER_PARSER_VERSION + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-parserver")


def test_equivalence_root_canonical_flag_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-canonical")

    non_canonical_root = dataclasses.replace(root, canonical=False)
    config_flipped = _config(tmp_path, roots=[non_canonical_root])
    assert sync.reconcile(config_flipped).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_flipped, tmp_path, "after-canonical")


def test_equivalence_repo_vanishes_cleanly(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-repo-vanish")

    shutil.rmtree(repo)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-repo-vanish")


def test_equivalence_static_root_removed_from_config(tmp_path):
    root_a = SourceRoot(source_root_id="a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(tmp_path / "a" / "x.md", b"---\nname: x\n---\nBody.\n")
    _write(tmp_path / "b" / "y.md", b"---\nname: y\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-root-removed")

    config_without_b = _config(tmp_path, roots=[root_a])
    assert sync.reconcile(config_without_b).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_without_b, tmp_path, "after-root-removed")


def _config_with_one_ingest_error(tmp_path):
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    assert sync.rebuild(config).outcome == "completed_with_errors"
    _assert_matches_fresh_rebuild(config, tmp_path, "error-initial")
    (tmp_path / "approved" / "bad.md").unlink()
    return config


def test_equivalence_reconcile_drops_the_ingest_error_of_a_vanished_file(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "error-reconcile")


def test_equivalence_index_paths_drops_the_ingest_error_of_a_vanished_file(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    assert sync.index_paths(config, [tmp_path / "approved" / "bad.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "error-index-paths")


def test_equivalence_index_identities_drops_the_ingest_error_of_a_vanished_file(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    assert sync.index_identities(config, [("approved-memory", "bad.md")]).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "error-index-identities")


def test_equivalence_static_root_without_documents_removed_from_config(tmp_path):
    root_a = SourceRoot(source_root_id="a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(tmp_path / "a" / "x.md", b"---\nname: x\n---\nBody.\n")
    (tmp_path / "b").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"

    config_without_b = _config(tmp_path, roots=[root_a])
    assert sync.reconcile(config_without_b).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_without_b, tmp_path, "empty-root-removed")


def _config_with_unchanged_failing_file(tmp_path):
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    assert sync.rebuild(config).outcome == "completed_with_errors"
    return config


def test_equivalence_reconcile_keeps_an_unchanged_failing_file(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    for step in ("first", "second"):
        assert sync.reconcile(config).outcome == "completed_with_errors"
        _assert_matches_fresh_rebuild(config, tmp_path, f"failing-reconcile-{step}")


def test_equivalence_index_paths_keeps_an_unchanged_failing_file(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    assert sync.index_paths(config, [tmp_path / "approved" / "bad.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "failing-index-paths")


def test_equivalence_index_identities_keeps_an_unchanged_failing_file(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    assert sync.index_identities(config, [("approved-memory", "bad.md")]).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "failing-index-identities")


def test_equivalence_failing_file_changes_state_across_reconciles(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    bad = tmp_path / "approved" / "bad.md"

    _write(bad, b"---\nname: bad\n---\nBroken at another place \xff\xfe bytes.\n")
    assert sync.reconcile(config).outcome == "completed_with_errors"
    _assert_matches_fresh_rebuild(config, tmp_path, "failing-changed-message")

    _write(bad, b"---\nname: bad\n---\nFixed.\n")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "failing-fixed")

    _write(bad, b"---\nname: bad\n---\nBroken again \xff\xfe bytes.\n")
    assert sync.reconcile(config).outcome == "completed_with_errors"
    _assert_matches_fresh_rebuild(config, tmp_path, "failing-again")


# ---------------------------------------------------------------------------
# Path-hint equivalence scenarios (spec 8.2)
# ---------------------------------------------------------------------------


def _write_codex_rollout(path: Path, cwd: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"thread_id: t1\ncwd: {cwd}\ngit_branch: main\n\n{body}\n", encoding="utf-8")


def test_equivalence_path_hint_cwd_goes_from_missing_to_a_directory(tmp_path):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "project-a"
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-missing")

    target_cwd.mkdir()
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-now-a-directory")


def test_equivalence_path_hint_cwd_goes_from_directory_to_git_repo(tmp_path, gitutil):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "project-a"
    target_cwd.mkdir()
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-directory")

    gitutil.init_repo(target_cwd)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-now-a-repo")


def test_equivalence_path_hint_identity_changes_outside_any_scan_root(tmp_path, gitutil):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "somewhere-else"
    gitutil.init_repo(target_cwd)
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-repo-one")

    shutil.rmtree(target_cwd)
    gitutil.init_repo(target_cwd)  # a DIFFERENT repo identity at the same path
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-repo-two")


def test_equivalence_path_hint_two_clean_reconciles_in_a_row_do_not_rewrite(tmp_path):
    # spec 8.2's explicit regression case: evidence containing a known absolute path
    # (the cwd, which lives under a configured scan root so path_normalizer() actually
    # tokenizes it in ownership_evidence) must settle after one reconcile -- a second,
    # back-to-back reconcile with nothing changed must write 0 documents and leave
    # index_generation untouched.
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    project_cwd = tmp_path / "scan" / "project-a"
    project_cwd.mkdir(parents=True)
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(project_cwd), "Summary referencing an absolute path.")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    gen_after_rebuild = first.index_generation

    once = sync.reconcile(config)
    assert once.documents_written == 0
    assert once.index_generation == gen_after_rebuild

    twice = sync.reconcile(config)
    assert twice.documents_written == 0
    assert twice.index_generation == gen_after_rebuild


# ---------------------------------------------------------------------------
# Multi-source-overlap equivalence (index --paths vs. rebuild)
# ---------------------------------------------------------------------------


def _recursive_approved_policy():
    return _approved_policy(include_globs=("**/*.md",))


def test_equivalence_index_paths_equal_static_roots(tmp_path):
    shared = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-initial")

    _write(shared / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.index_paths(config, [shared / "b.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-added")

    (shared / "a.md").unlink()
    assert sync.index_paths(config, [shared / "a.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-deleted")


def test_equivalence_index_paths_nested_roots(tmp_path):
    outer_dir = tmp_path / "outer"
    inner_dir = outer_dir / "inner"
    outer_root = SourceRoot(source_root_id="outer", kind="approved_memory", path=outer_dir, canonical=True, required=True)
    inner_root = SourceRoot(source_root_id="inner", kind="approved_memory", path=inner_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[outer_root, inner_root], approved_policy=_recursive_approved_policy())
    _write(outer_dir / "top.md", b"---\nname: top\n---\nBody.\n")
    _write(inner_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-initial")

    _write(inner_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.index_paths(config, [inner_dir / "b.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-added")

    (inner_dir / "a.md").unlink()
    assert sync.index_paths(config, [inner_dir / "a.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-deleted")


def test_equivalence_index_paths_static_root_overlapping_discovered_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered, approved_policy=_recursive_approved_policy())
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-initial")

    # The new file goes into the SAME directory p.md already lives in (not a brand new
    # subdirectory): build_slug_index() indexes DIRECTORIES under the scan root, so a new
    # subdirectory would itself change the slug index topology (and the ownership_fingerprint
    # of any document whose claude_slug maps to it), which only a full reconcile (not
    # index --paths, by design -- spec 6.2's "完整性由reconciliation保證") propagates to
    # OTHER documents. Keeping this step inside an existing directory isolates the thing
    # index --paths actually promises: equivalence for the one path it was given.
    new_file = repo / "docs" / "superpowers" / "plans" / "s.md"
    _write(new_file, b"---\nname: s\n---\nBody.\n")
    assert sync.index_paths(config, [new_file], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-added")

    new_file.unlink()
    assert sync.index_paths(config, [new_file], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-deleted")
