"""index_marker_paths_locked: the incremental core plus a per-path verdict (C2). A marker is
completed only when the core positively says so; everything else is unresolved and stays."""
from __future__ import annotations

import shutil
from dataclasses import replace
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
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.slug import canonical_path
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _approved_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path: Path, *, label: str = "main", roots=(), scan_roots=(), discovered_sources=()) -> AppConfig:
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources),
        wake=WakeSettings(), state_dir=tmp_path / f"state-{label}", db_path=tmp_path / f"state-{label}" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )


def _root(tmp_path: Path, source_root_id: str = "approved-memory", dirname: str = "approved") -> SourceRoot:
    return SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / dirname, canonical=True, required=True)


def _write(path: Path, text: str = "Body.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {path.stem}\n---\n{text}", encoding="utf-8")
    return path


def _dump(config: AppConfig) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _run(config: AppConfig, paths: list[Path]) -> sync.MarkerPathsResult:
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        return sync.index_marker_paths_locked(config, lease, paths)


def _assert_partition(result: sync.MarkerPathsResult, paths: list[Path]) -> None:
    assert result.completed_paths | result.unresolved_paths == frozenset(paths)
    assert result.completed_paths & result.unresolved_paths == frozenset()


def _canonical(path: Path) -> Path:
    return canonical_path(path, strict=False)


def _scan_config(tmp_path: Path, scan_dirname: str = "scan") -> AppConfig:
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / scan_dirname, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    return _config(
        tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")],
    )


def test_marker_paths_do_the_same_work_as_index_paths(tmp_path):
    root = _root(tmp_path)
    config_a = _config(tmp_path, label="a", roots=[root])
    config_b = _config(tmp_path, label="b", roots=[root])
    _write(tmp_path / "approved" / "keep.md")
    _write(tmp_path / "approved" / "change.md", "Old.\n")
    _write(tmp_path / "approved" / "gone.md")
    for config in (config_a, config_b):
        assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "change.md", "New.\n")
    _write(tmp_path / "approved" / "added.md")
    (tmp_path / "approved" / "gone.md").unlink()
    paths = [_canonical(tmp_path / "approved" / name) for name in ("keep.md", "change.md", "gone.md", "added.md")]

    with WriterLock(config_a.local.state_dir / "writer.lock") as lease:
        baseline = sync.index_paths_locked(config_a, lease, paths, cwd=tmp_path)
    marker = _run(config_b, paths)

    assert marker.result == baseline
    assert baseline.documents_written == 3 and baseline.documents_deleted == 1
    assert _dump(config_b) == _dump(config_a)
    assert marker.completed_paths == frozenset(paths)
    assert marker.unresolved_paths == frozenset()
    assert marker.claims[paths[1]] == frozenset({("approved-memory", "change.md")})
    _assert_partition(marker, paths)


def test_an_existing_file_outside_the_whitelist_is_completed(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    excluded = tmp_path / "approved" / "excluded.py"
    excluded.write_text("print('not a document')\n", encoding="utf-8")
    assert sync.rebuild(config).outcome == "succeeded"
    paths = [_canonical(excluded)]

    result = _run(config, paths)

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset(paths)
    assert result.unresolved_paths == frozenset()


def test_a_path_outside_every_root_is_completed_with_no_identity(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    outside = _canonical(tmp_path / "elsewhere" / "x.md")

    result = _run(config, [outside])

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset({outside})
    assert result.claims[outside] == frozenset()


def test_a_path_under_a_scan_root_whose_discovery_failed_is_unresolved(tmp_path):
    _write(tmp_path / "approved" / "a.md")
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "missing-scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    assert sync.rebuild(_config(tmp_path, roots=[_root(tmp_path)])).outcome == "succeeded"
    config = _config(tmp_path, roots=[_root(tmp_path)], scan_roots=[broken])
    under_broken = _canonical(tmp_path / "missing-scan") / "proj" / "note.md"
    healthy = _canonical(tmp_path / "approved" / "a.md")

    result = _run(config, [under_broken, healthy])

    assert result.result.outcome == "partial"
    assert result.unresolved_paths == frozenset({under_broken})
    assert result.completed_paths == frozenset({healthy})
    _assert_partition(result, [under_broken, healthy])


def _worktree_only_scan(tmp_path: Path, gitutil) -> tuple[AppConfig, Path]:
    main = tmp_path / "elsewhere" / "main-repo"
    gitutil.init_repo(main)
    worktree = tmp_path / "scan" / "wt"
    (tmp_path / "scan").mkdir(parents=True, exist_ok=True)
    gitutil.add_worktree(main, worktree, "feature")
    _write(worktree / "docs" / "superpowers" / "plans" / "p.md")
    return _scan_config(tmp_path), worktree


def _git_error_scan(tmp_path: Path, gitutil) -> tuple[AppConfig, Path]:
    repo = tmp_path / "scan" / "broken-repo"
    gitutil.init_repo(repo)
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    return _scan_config(tmp_path), repo


@pytest.mark.parametrize("kind", ["ambiguous", "git_error"])
def test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed(tmp_path, gitutil, kind):
    config, bad_repo = (_worktree_only_scan if kind == "ambiguous" else _git_error_scan)(tmp_path, gitutil)
    healthy_repo = tmp_path / "scan" / "healthy-repo"
    gitutil.init_repo(healthy_repo)
    _write(tmp_path / "approved" / "a.md")
    # The index only has to exist and be ours; a rebuild over the bad scan root would not be clean.
    assert sync.rebuild(_config(tmp_path, roots=[_root(tmp_path)])).outcome == "succeeded"
    config = replace(config, local=replace(config.local, roots=(_root(tmp_path),)))
    under_bad = _canonical(bad_repo) / "docs" / "superpowers" / "plans" / "p.md"
    unrelated = _canonical(tmp_path / "scan" / "healthy-repo") / "notes.txt"
    plain_dir_file = _canonical(tmp_path / "scan") / "loose.txt"

    result = _run(config, [under_bad, unrelated, plain_dir_file])

    assert result.unresolved_paths == frozenset({under_bad})
    assert result.completed_paths == frozenset({unrelated, plain_dir_file})
    assert result.result.outcome == "partial"
    _assert_partition(result, [under_bad, unrelated, plain_dir_file])


def test_two_overlapping_roots_one_of_which_cannot_be_listed_leave_the_marker_unresolved(tmp_path):
    outer = _root(tmp_path, "outer", "approved")
    nested = _root(tmp_path, "nested", "approved/nested")
    config = _config(tmp_path, roots=[outer, nested])
    _write(tmp_path / "approved" / "a.md")
    _write(tmp_path / "approved" / "nested" / "x.md")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved" / "nested")
    path = _canonical(tmp_path / "approved") / "nested" / "x.md"

    result = _run(config, [path])

    assert result.result.outcome == "partial"
    assert result.unresolved_paths == frozenset({path})
    assert result.completed_paths == frozenset()
    assert result.claims[path] == frozenset({("outer", "nested/x.md"), ("nested", "x.md")})


def test_a_failed_transaction_completes_nothing(tmp_path, monkeypatch):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", "Old.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", "New.\n")
    paths = [_canonical(tmp_path / "approved" / "a.md"), _canonical(tmp_path / "elsewhere" / "z.md")]

    def boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", boom)

    result = _run(config, paths)

    assert result.result.outcome == "failed"
    assert result.result.reason_code == "transaction_failed"
    assert result.completed_paths == frozenset()
    assert result.unresolved_paths == frozenset(paths)


def test_without_an_index_nothing_is_completed(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    paths = [_canonical(tmp_path / "approved" / "a.md")]

    result = _run(config, paths)

    assert (result.result.outcome, result.result.reason_code) == ("deferred", "no_index")
    assert result.completed_paths == frozenset()
    assert result.unresolved_paths == frozenset(paths)


def test_an_empty_input_succeeds_with_nothing_to_report(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    assert sync.rebuild(config).outcome == "succeeded"

    result = _run(config, [])

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset() == result.unresolved_paths


def test_a_relative_path_is_refused(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        with pytest.raises(ValueError, match="absolute"):
            sync.index_marker_paths_locked(config, lease, [Path("approved/a.md")])


def _repoint(link: Path, target: Path) -> None:
    link.unlink()
    link.symlink_to(target, target_is_directory=True)


def test_a_symlinked_root_re_pointed_during_enumeration_leaves_the_original_identity_unresolved(tmp_path, monkeypatch):
    """The verdict must come from the classification the core ran with: re-classifying after
    the core would see the root at its new place, find the marker under no source and call it
    a settled non-document."""
    first, second = tmp_path / "first", tmp_path / "second"
    _write(first / "docs" / "a.md")
    _write(second / "docs" / "other.md")
    link = tmp_path / "link"
    link.symlink_to(first, target_is_directory=True)  # an ancestor of the root: the adapter refuses a symlinked root itself
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=link / "docs", canonical=True, required=True)])
    assert sync.rebuild(config).outcome == "succeeded"
    before = _dump(config)
    path = _canonical(first / "docs" / "a.md")
    real_enumerate = sync.enumerate_source

    def repoint_then_fail(plan):
        _repoint(link, second)
        return replace(real_enumerate(plan), files=(), error="simulated enumeration failure")

    monkeypatch.setattr(sync, "enumerate_source", repoint_then_fail)

    result = _run(config, [path])

    assert result.result.outcome == "partial"
    assert result.result.failed_sources == ("approved-memory",)
    assert result.claims[path] == frozenset({("approved-memory", "a.md")})
    assert result.unresolved_paths == frozenset({path})
    assert result.completed_paths == frozenset()
    assert _dump(config) == before
