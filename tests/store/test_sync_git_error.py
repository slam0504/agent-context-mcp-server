"""A repo Git rejects makes discovery incomplete (spec 3.3), also when the current configuration no longer has a
source that references its scan root: reconcile keeps the sources it cannot enumerate or that the plan no longer
has, with their documents and the manifest (other sources that enumerate are updated as usual), and rebuild refuses,
until Git recovers and a discovery completes without errors."""
import shutil

import pytest

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

PLAN = "docs/superpowers/plans/p.md"


def _config(tmp_path, *, referenced):
    policy = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=(PLAN,), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = (DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),) if referenced else ()
    local = LocalConfig(
        roots=(), scan_roots=(scan_root,), discovered_sources=discovered, wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"superpowers_docs": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _dump(config):
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _make_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plan = repo / PLAN
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    return repo / ".git" / "HEAD"


def test_a_repo_git_rejects_blocks_every_removal_and_rebuild_until_git_recovers_even_when_no_source_uses_its_scan_root(
    tmp_path, gitutil,
):
    head = _make_repo(tmp_path, gitutil)
    original = head.read_text(encoding="utf-8")
    referenced, unreferenced = _config(tmp_path, referenced=True), _config(tmp_path, referenced=False)
    assert sync.rebuild(referenced).outcome == "succeeded"
    healthy = _dump(referenced)
    [ok_row] = healthy["repos"]
    assert ok_row["status"] == "ok" and len(healthy["documents"]) == 1 and len(healthy["source_roots"]) == 1

    # Git fails, and the configuration no longer has a source for that scan root.
    head.write_text("garbage\n", encoding="utf-8")
    reconciled = sync.reconcile(unreferenced)

    assert (reconciled.outcome, reconciled.clean) == ("partial", False)
    after = _dump(referenced)
    assert after["documents"] == healthy["documents"] and after["source_roots"] == healthy["source_roots"]
    assert ok_row in after["repos"], "the healthy manifest row stays; a git_error row may be added"
    assert {row["status"] for row in after["repos"]} <= {"ok", "git_error"}

    refused = sync.rebuild(unreferenced)

    assert (refused.outcome, refused.reason_code) == ("failed", "incomplete_run")
    assert _dump(referenced) == after, "rebuild refuses the incomplete input and keeps the existing DB"

    # Git recovers: a clean run now applies the current configuration.
    head.write_text(original, encoding="utf-8")
    recovered = sync.reconcile(unreferenced)

    assert (recovered.outcome, recovered.clean) == ("succeeded", True)
    final = _dump(referenced)
    assert final["documents"] == [] and final["source_roots"] == []
    assert final["repos"] == [ok_row], "the manifest is fully replaced"


def test_a_repo_git_rejects_also_blocks_removal_when_a_source_uses_its_scan_root(tmp_path, gitutil):
    head = _make_repo(tmp_path, gitutil)
    config = _config(tmp_path, referenced=True)
    assert sync.rebuild(config).outcome == "succeeded"
    healthy = _dump(config)
    head.write_text("garbage\n", encoding="utf-8")

    result = sync.reconcile(config)

    assert (result.outcome, result.clean) == ("partial", False) and len(result.failed_sources) == 1
    after = _dump(config)
    assert after["documents"] == healthy["documents"] and healthy["repos"][0] in after["repos"]
    assert sync.rebuild(config).reason_code == "incomplete_run"
