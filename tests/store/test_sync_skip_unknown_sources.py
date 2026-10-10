"""reconcile_locked(skip_unknown_sources=True) and the requested_sources reporting of both
full-scope cores: a stored source-scoped request can outlive its sources. Without the flags the
Plan 2a behaviour (config_error) is unchanged. An id counts as gone only when discovery and
ownership finished; otherwise it is unresolved and nothing is dropped (spec 3.3, fail closed)."""
from __future__ import annotations

import shutil
from pathlib import Path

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
from agent_context.pipeline import plan_run
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _config(tmp_path: Path) -> AppConfig:
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    roots = tuple(
        SourceRoot(source_root_id=name, kind="approved_memory", path=tmp_path / name, canonical=True, required=True)
        for name in ("alpha", "beta")
    )
    local = LocalConfig(
        roots=roots, scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {path.stem}\n---\n{text}\n", encoding="utf-8")


def _built(tmp_path: Path) -> AppConfig:
    config = _config(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "Old a.")
    _write(tmp_path / "beta" / "b.md", "Old b.")
    assert sync.rebuild(config).outcome == "succeeded"
    return config


def _reconcile(config: AppConfig, **kwargs) -> sync.RunResult:
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        return sync.reconcile_locked(config, lease, **kwargs)


def _dump(config: AppConfig) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _generation(config: AppConfig) -> int:
    conn = schema.open_reader(config.local.db_path)
    try:
        return schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()


def _texts(config: AppConfig) -> dict[str, str]:
    return {doc["relative_path"]: doc["summary"] for doc in _dump(config)["documents"]}


def test_the_default_still_fails_with_config_error_for_an_unknown_source(tmp_path):
    config = _built(tmp_path)
    before = _generation(config)

    result = _reconcile(config, sources=["alpha", "ghost"])

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "ghost" in result.message and result.skipped_sources == ()
    assert _generation(config) == before


def test_unknown_sources_are_skipped_and_reported_while_the_known_ones_run(tmp_path):
    config = _built(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    _write(tmp_path / "beta" / "b.md", "New b.")

    result = _reconcile(config, sources=["alpha", "zzz", "ghost", "ghost"], skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.reason_code is None
    assert result.skipped_sources == ("ghost", "zzz")
    assert result.documents_written == 1 and result.clean is False
    texts = _texts(config)
    assert "New a" in texts["a.md"] and "Old b" in texts["b.md"], "only the known source was reconciled"


def test_when_no_requested_source_is_known_nothing_is_reconciled_and_the_generation_does_not_move(tmp_path):
    config = _built(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    before_dump, before_generation = _dump(config), _generation(config)

    result = _reconcile(config, sources=["ghost"], skip_unknown_sources=True)

    assert result.outcome == "succeeded"
    assert result.skipped_sources == ("ghost",)
    assert (result.documents_written, result.documents_deleted, result.ingest_errors) == (0, 0, 0)
    assert result.clean is False and result.index_generation == before_generation
    assert "ghost" in result.message
    assert _dump(config) == before_dump and _generation(config) == before_generation


def test_nothing_is_skipped_when_every_requested_source_is_known(tmp_path):
    config = _built(tmp_path)

    result = _reconcile(config, sources=["alpha", "beta"], skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.skipped_sources == ()


def test_skipping_changes_nothing_for_a_full_scope_run(tmp_path):
    config = _built(tmp_path)

    result = _reconcile(config, skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.skipped_sources == () and result.clean is True


# --- a real discovered repo: "not in the plan" is not "gone" unless discovery finished ----------------

def _discovered_config(tmp_path: Path, gitutil) -> tuple[AppConfig, str]:
    """A static root `alpha` plus one git repo found under the scan root `scan`."""
    config = _config(tmp_path)
    superpowers = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(config.local.roots[0],), scan_roots=(scan,),
        discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),), wake=WakeSettings(),
        state_dir=config.local.state_dir, db_path=config.local.db_path,
    )
    config = AppConfig(
        policies={**config.policies, "superpowers_docs": superpowers}, overrides=config.overrides, local=local,
    )
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", "Old plan.")
    _write(tmp_path / "alpha" / "a.md", "Old a.")
    repo_ids = [plan.source_root_id for plan in plan_run(config).sources if plan.repo is not None]
    assert len(repo_ids) == 1
    assert sync.rebuild(config).outcome == "succeeded"
    return config, repo_ids[0]


def test_an_unknown_id_is_not_dropped_while_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    before = _generation(config)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert result.outcome == "partial" and result.reason_code is None
    assert result.skipped_sources == () and result.failed_sources == (repo_id,)
    assert result.index_generation == before and _generation(config) == before
    assert repo_id in result.message

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    healed = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert healed.outcome == "succeeded" and healed.skipped_sources == ()


def test_a_mixed_request_runs_its_known_part_but_stays_unresolved_while_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=["alpha", repo_id], skip_unknown_sources=True)

    assert result.outcome == "partial"
    assert result.skipped_sources == () and repo_id in result.failed_sources
    assert result.documents_written == 1, "the known source is still reconciled"
    assert "New a" in _texts(config)["a.md"]


def test_a_repo_that_really_left_a_complete_discovery_is_skipped(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    shutil.rmtree(tmp_path / "scan" / "repo-a")

    result = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert result.outcome == "succeeded"
    assert result.skipped_sources == (repo_id,) and result.failed_sources == ()


def test_the_default_still_fails_with_config_error_even_when_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=[repo_id])

    assert (result.outcome, result.reason_code) == ("failed", "config_error")


# --- requested_sources: what a full-scope run reports for the requests it satisfies -------------------

def test_a_first_build_reports_the_requested_ids_the_plan_does_not_have(tmp_path):
    config = _config(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "A.")
    _write(tmp_path / "beta" / "b.md", "B.")

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        result = sync.rebuild_locked(config, lease, requested_sources=["ghost", "alpha", "ghost"])

    assert result.outcome == "succeeded" and result.skipped_sources == ("ghost",)


def test_an_upgrading_rebuild_reports_them_too(tmp_path):
    config = _built(tmp_path)
    conn = schema.open_writer(config.local.db_path)
    try:
        conn.execute("UPDATE meta SET schema_version = 0")
        conn.commit()
    finally:
        conn.close()

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        result = sync.rebuild_locked(config, lease, requested_sources=["ghost"])

    assert result.outcome == "succeeded" and result.skipped_sources == ("ghost",)


def test_rebuild_reports_nothing_by_default_and_nothing_when_it_failed(tmp_path):
    config = _built(tmp_path)

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        plain = sync.rebuild_locked(config, lease)
    assert plain.skipped_sources == ()

    shutil.rmtree(tmp_path / "beta")
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        failed = sync.rebuild_locked(config, lease, requested_sources=["ghost"])
    assert failed.outcome == "failed" and failed.skipped_sources == ()


def test_a_clean_full_reconcile_reports_the_stale_requested_ids_and_an_incomplete_one_does_not(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)

    clean = _reconcile(config, requested_sources=["ghost", repo_id])
    assert clean.outcome == "succeeded" and clean.clean is True and clean.skipped_sources == ("ghost",)

    (tmp_path / "scan").rename(tmp_path / "scan-away")
    incomplete = _reconcile(config, requested_sources=["ghost"])
    assert incomplete.outcome == "partial" and incomplete.skipped_sources == ()
