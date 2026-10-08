"""spec 3.7 item 5: a document's ownership fingerprint covers only ITS OWN claude_slug's
topology (every slug-index directory for that slug, canonical directory string included),
not the whole slug index -- the whole-index version needed a git call per scan-root
directory (about 20,000 on real data, ~505 s per run).

These tests go through the public fingerprint_for()/ingest_document()/sync entry points so
they pin behavior, not the resolver's internal shape.
"""
from __future__ import annotations

import dataclasses
import shutil
from collections import Counter
from pathlib import Path

import pytest

import agent_context.ownership.resolver as resolver_module
from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.fingerprint import fingerprint_for
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.slug import claude_slug
from agent_context.pipeline import enumerate_source, ingest_document, plan_run
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

_DOC = b"---\nname: m\n---\nBody.\n"


def _auto_memory_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )


def _approved_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path: Path, *, label: str = "main", with_approved: bool = False, aliases=None) -> AppConfig:
    roots = [SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)]
    if with_approved:
        roots.append(SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True))
    (tmp_path / "scan").mkdir(exist_ok=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=tuple(roots), scan_roots=(scan_root,), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / f"state-{label}", db_path=tmp_path / f"state-{label}" / "index.db",
    )
    return AppConfig(
        policies={"claude_auto_memory": _auto_memory_policy(), "approved_memory": _approved_policy()},
        overrides=Overrides(documents={}, claude_slug_aliases=aliases or {}), local=local,
    )


def _slug(tmp_path: Path, name: str) -> str:
    return claude_slug((tmp_path / "scan" / name).resolve())


def _write_memory(tmp_path: Path, slug: str, name: str = "m.md") -> None:
    path = tmp_path / "auto-memory" / slug / "memory" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_DOC)


def _mkdirs(tmp_path: Path, *names: str) -> None:
    for name in names:
        (tmp_path / "scan" / name).mkdir(parents=True, exist_ok=True)


def _fingerprints(config: AppConfig) -> dict[str, str]:
    run = plan_run(config)
    plan = next(s for s in run.sources if s.kind == "claude_auto_memory")
    return {f.relative_path: fingerprint_for(plan, f, run, config) for f in enumerate_source(plan).files}


def _record_directory_resolutions(monkeypatch) -> list[Path]:
    calls: list[Path] = []
    real = resolver_module.directory_project_id

    def spy(d):
        calls.append(d)
        return real(d)

    monkeypatch.setattr(resolver_module, "directory_project_id", spy)
    return calls


def test_unrelated_slug_directories_appearing_or_vanishing_do_not_change_a_documents_fingerprint(tmp_path, gitutil):
    _mkdirs(tmp_path, "proj-a", "unrelated-gone")
    slug = _slug(tmp_path, "proj-a")
    _write_memory(tmp_path, slug)
    config = _config(tmp_path)
    before = _fingerprints(config)

    shutil.rmtree(tmp_path / "scan" / "unrelated-gone")
    _mkdirs(tmp_path, "unrelated-new")
    gitutil.init_repo(tmp_path / "scan" / "unrelated-git")

    assert _fingerprints(config) == before


def test_own_slug_directory_appearing_vanishing_or_changing_identity_changes_the_fingerprint(tmp_path, gitutil):
    slug = _slug(tmp_path, "proj-a")
    _write_memory(tmp_path, slug)
    config = _config(tmp_path)
    absent = _fingerprints(config)

    _mkdirs(tmp_path, "proj-a")
    plain_dir = _fingerprints(config)
    assert plain_dir != absent, "a directory appearing for the document's own slug must change the fingerprint"

    gitutil.init_repo(tmp_path / "scan" / "proj-a")
    git_repo = _fingerprints(config)
    assert git_repo != plain_dir, "the directory's identity changing must change the fingerprint"

    shutil.rmtree(tmp_path / "scan" / "proj-a")
    assert _fingerprints(config) == absent, "a directory vanishing returns to the no-directory fingerprint"


def test_own_slug_directory_resolution_error_content_changes_the_fingerprint(tmp_path, monkeypatch):
    _mkdirs(tmp_path, "proj-a")
    _write_memory(tmp_path, _slug(tmp_path, "proj-a"))
    config = _config(tmp_path)

    def failing(message):
        def _fake(path):
            raise OSError(message)
        return _fake

    monkeypatch.setattr(resolver_module, "directory_project_id", failing("first failure"))
    first = _fingerprints(config)
    assert _fingerprints(config) == first
    monkeypatch.setattr(resolver_module, "directory_project_id", failing("second failure"))
    assert _fingerprints(config) != first


def test_own_slug_moving_to_another_directory_with_the_same_project_id_changes_the_fingerprint(tmp_path, monkeypatch):
    # "proj_a" and "proj-a" share one slug. Both resolve to the same project id, so only
    # the canonical directory string (which lands in the persisted ownership evidence)
    # tells them apart.
    monkeypatch.setattr(resolver_module, "directory_project_id", lambda d: "dir:shared-identity")
    slug = _slug(tmp_path, "proj-a")
    assert slug == _slug(tmp_path, "proj_a")
    _write_memory(tmp_path, slug)
    config = _config(tmp_path)

    _mkdirs(tmp_path, "proj-a")
    with_dash = _fingerprints(config)
    shutil.rmtree(tmp_path / "scan" / "proj-a")
    _mkdirs(tmp_path, "proj_a")

    assert _fingerprints(config) != with_dash


def test_reconcile_after_the_own_slug_moves_to_another_same_identity_directory_equals_a_fresh_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(resolver_module, "directory_project_id", lambda d: "dir:shared-identity")
    slug = _slug(tmp_path, "proj-a")
    _write_memory(tmp_path, slug)
    _mkdirs(tmp_path, "proj-a")
    config = _config(tmp_path)
    assert sync.rebuild(config).outcome == "succeeded"

    shutil.rmtree(tmp_path / "scan" / "proj-a")
    _mkdirs(tmp_path, "proj_a")
    assert sync.reconcile(config).outcome == "succeeded"

    control = dataclasses.replace(
        config, local=dataclasses.replace(config.local, state_dir=tmp_path / "state-control", db_path=tmp_path / "state-control" / "index.db")
    )
    assert sync.rebuild(control).outcome == "succeeded"

    def dump(db_path):
        conn = schema.open_reader(db_path)
        try:
            return canonical_dump(conn)
        finally:
            conn.close()

    assert dump(config.local.db_path) == dump(control.local.db_path)


def test_only_directories_of_referenced_slugs_are_resolved_and_each_only_once_per_run(tmp_path, monkeypatch):
    for i in range(40):
        _mkdirs(tmp_path, f"noise-{i:02d}")
    _mkdirs(tmp_path, "proj-a", "proj_a", "proj-b")
    slug_a, slug_b = _slug(tmp_path, "proj-a"), _slug(tmp_path, "proj-b")
    for name in ("one.md", "two.md", "three.md"):
        _write_memory(tmp_path, slug_a, name)
    _write_memory(tmp_path, slug_b, "four.md")
    _write_memory(tmp_path, "-no-such-directory-anywhere", "five.md")
    config = _config(tmp_path)
    referenced = sorted(str(tmp_path.resolve() / "scan" / n) for n in ("proj-a", "proj_a", "proj-b"))

    calls = _record_directory_resolutions(monkeypatch)
    run = plan_run(config)
    plan = next(s for s in run.sources if s.kind == "claude_auto_memory")
    files = enumerate_source(plan).files
    assert len(files) == 5
    for f in files:
        fingerprint_for(plan, f, run, config)
        ingest_document(run, plan, f, config)

    assert Counter(str(d) for d in calls) == Counter(referenced), "each referenced directory exactly once; no unrelated directory"


def test_rebuild_resolves_only_referenced_slug_directories(tmp_path, monkeypatch):
    for i in range(40):
        _mkdirs(tmp_path, f"noise-{i:02d}")
    _mkdirs(tmp_path, "proj-a")
    _write_memory(tmp_path, _slug(tmp_path, "proj-a"))
    config = _config(tmp_path)

    calls = _record_directory_resolutions(monkeypatch)
    assert sync.rebuild(config).outcome == "succeeded"

    assert [str(d) for d in calls] == [str(tmp_path.resolve() / "scan" / "proj-a")]


def test_a_kind_without_a_claude_slug_has_an_empty_topology_and_resolves_no_slug_directory(tmp_path, monkeypatch):
    for i in range(40):
        _mkdirs(tmp_path, f"noise-{i:02d}")
    (tmp_path / "approved").mkdir()
    (tmp_path / "approved" / "a.md").write_bytes(_DOC)
    config = _config(tmp_path, with_approved=True)

    calls = _record_directory_resolutions(monkeypatch)

    def approved_fingerprints():
        run = plan_run(config)
        plan = next(s for s in run.sources if s.kind == "approved_memory")
        files = enumerate_source(plan).files
        assert len(files) == 1
        ingest_document(run, plan, files[0], config)
        return fingerprint_for(plan, files[0], run, config)

    before = approved_fingerprints()
    _mkdirs(tmp_path, "brand-new-dir")
    shutil.rmtree(tmp_path / "scan" / "noise-00")

    assert approved_fingerprints() == before
    assert calls == []


def test_alias_change_still_changes_a_documents_fingerprint(tmp_path):
    _mkdirs(tmp_path, "proj-a")
    slug = _slug(tmp_path, "proj-a")
    _write_memory(tmp_path, slug)

    assert _fingerprints(_config(tmp_path)) != _fingerprints(_config(tmp_path, aliases={"-some-other-slug": "x"}))
