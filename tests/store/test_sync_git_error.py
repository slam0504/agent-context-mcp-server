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
from agent_context.store.lock import WriterLock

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


# --- a partial run caused only by an incomplete discovery or ownership says why (codex msg 1293, M1) -----------------

def _two_repos(tmp_path, gitutil):
    """repo-a stays healthy; repo-b is the one Git later rejects. Returns the HEAD of repo-b."""
    _make_repo(tmp_path, gitutil)
    other = tmp_path / "scan" / "repo-b"
    gitutil.init_repo(other)
    return other / ".git" / "HEAD"


def _repo_source_ids(config):
    from agent_context.pipeline import plan_run

    return sorted(plan.source_root_id for plan in plan_run(config).sources if plan.repo is not None)


def test_a_partial_run_caused_only_by_a_rejected_repo_no_source_uses_names_it(tmp_path, gitutil):
    head = _make_repo(tmp_path, gitutil)
    assert sync.rebuild(_config(tmp_path, referenced=True)).outcome == "succeeded"
    head.write_text("garbage\n", encoding="utf-8")

    result = sync.reconcile(_config(tmp_path, referenced=False))

    assert (result.outcome, result.reason_code, result.failed_sources, result.clean) == ("partial", None, (), False)
    assert result.message == "discovery incomplete: Git rejected 1 repo(s)"


def test_a_failed_source_keeps_the_run_without_a_message_because_failed_sources_already_says_why(tmp_path, gitutil):
    head = _make_repo(tmp_path, gitutil)
    config = _config(tmp_path, referenced=True)
    assert sync.rebuild(config).outcome == "succeeded"
    head.write_text("garbage\n", encoding="utf-8")

    result = sync.reconcile(config)

    assert result.outcome == "partial" and len(result.failed_sources) == 1 and result.message is None


def test_a_scoped_run_of_a_healthy_source_is_partial_with_the_message_when_git_rejects_a_repo_elsewhere(tmp_path, gitutil):
    config = _config(tmp_path, referenced=True)
    head = _two_repos(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    head.write_text("garbage\n", encoding="utf-8")
    [healthy] = [source_id for source_id in _repo_source_ids(config) if "repo-local" in source_id]

    result = sync.reconcile(config, sources=[healthy])

    assert (result.outcome, result.reason_code, result.failed_sources, result.clean) == ("partial", None, (), False)
    assert result.message == "discovery incomplete: Git rejected 1 repo(s)"


def test_an_unresolved_requested_source_is_the_stated_cause_so_the_message_stays_empty(tmp_path, gitutil):
    config = _config(tmp_path, referenced=True)
    head = _two_repos(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    head.write_text("garbage\n", encoding="utf-8")
    [healthy] = [source_id for source_id in _repo_source_ids(config) if "repo-local" in source_id]

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        result = sync.reconcile_locked(config, lease, sources=[healthy, "gone-source"], skip_unknown_sources=True)

    assert (result.outcome, result.failed_sources, result.message) == ("partial", ("gone-source",), None)


def test_an_unreadable_scan_root_no_source_uses_is_counted_next_to_its_failed_source_entry(tmp_path, gitutil):
    _make_repo(tmp_path, gitutil)
    assert sync.rebuild(_config(tmp_path, referenced=True)).outcome == "succeeded"
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = sync.reconcile(_config(tmp_path, referenced=False))

    assert (result.outcome, result.reason_code) == ("partial", None)
    assert result.failed_sources == ("scan",)
    # The slug index cannot read that scan root either, so ownership is incomplete as well.
    assert result.message == "discovery incomplete: 1 scan root(s) unreadable; ownership incomplete: 1 slug index error(s)"


def test_an_incomplete_ownership_is_counted_and_comes_after_the_discovery_part(tmp_path, gitutil, monkeypatch):
    import os
    from pathlib import Path

    head = _make_repo(tmp_path, gitutil)
    blocked = tmp_path / "scan" / "repo-a" / "blocked"
    blocked.mkdir()
    config = _config(tmp_path, referenced=False)
    assert sync.rebuild(_config(tmp_path, referenced=True)).outcome == "succeeded"
    real_scandir = os.scandir

    def flaky(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", flaky)

    ownership_only = sync.reconcile(config)

    assert (ownership_only.outcome, ownership_only.failed_sources) == ("partial", ())
    assert ownership_only.message == "ownership incomplete: 1 slug index error(s)"

    head.write_text("garbage\n", encoding="utf-8")
    both = sync.reconcile(config)

    assert both.failed_sources == () and both.reason_code is None
    assert both.message == "discovery incomplete: Git rejected 1 repo(s); ownership incomplete: 1 slug index error(s)"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"discovery_complete": False}, "discovery incomplete"),
        ({"ownership_complete": False}, "ownership incomplete"),
        ({"discovery_complete": False, "ownership_complete": False}, "discovery incomplete; ownership incomplete"),
    ],
)
def test_a_cause_the_message_has_no_count_for_falls_back_to_the_plain_words(tmp_path, gitutil, monkeypatch, changes, message):
    from dataclasses import replace

    config = _config(tmp_path, referenced=False)
    _make_repo(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    real = sync.plan_run
    monkeypatch.setattr(sync, "plan_run", lambda cfg: replace(real(cfg), **changes))

    result = sync.reconcile(config)

    assert (result.outcome, result.reason_code, result.failed_sources) == ("partial", None, ())
    assert result.message == message


def test_a_clean_run_has_no_message(tmp_path, gitutil):
    _make_repo(tmp_path, gitutil)
    config = _config(tmp_path, referenced=True)
    assert sync.rebuild(config).outcome == "succeeded"

    result = sync.reconcile(config)

    assert (result.outcome, result.clean, result.message) == ("succeeded", True, None)
