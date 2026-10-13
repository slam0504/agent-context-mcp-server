"""A stored source-scoped request for a DISCOVERED repo (a real git repo under a scan root).
"Not in the plan" only means "gone" when discovery finished without errors (spec 3.3, fail
closed): while the scan root cannot be read the request must survive, and a healthy run must
still complete and delete it afterwards."""
from dataclasses import replace

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import plan_run
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import read_status
from agent_context.store import sync


@pytest.fixture
def world(project, gitutil, tmp_path):
    """(config, repo source_root_id, repo path) -- an index built over `approved-memory` and one repo."""
    base = project.load()
    superpowers = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = replace(
        base,
        policies={**base.policies, "superpowers_docs": superpowers},
        local=replace(
            base.local, scan_roots=(scan,), discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),),
        ),
    )
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plan = repo / "docs" / "superpowers" / "plans" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nOld plan.\n", encoding="utf-8")
    project.write_doc("a.md", "Old.\n")
    [repo_id] = [item.source_root_id for item in plan_run(config).sources if item.repo is not None]
    assert sync.rebuild(config).outcome == "succeeded"
    project.layout.ensure_dirs()
    return config, repo_id, repo


def _worker(config, spawner, clock):
    return run_writer(config, RunRequest("worker"), spawner=spawner, clock=clock)


def _pending(project):
    return sorted(path.name for path in project.layout.requests_pending_dir.iterdir())


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _request(project, clock, *sources):
    return create_request(project.layout, operation="reconcile", scope="sources", sources=sources, reasons=("x",), clock=clock)


def test_a_request_for_a_discovered_repo_survives_an_unreadable_scan_root_and_completes_afterwards(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    request = _request(project, clock, repo_id)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    during = _worker(config, spawner, clock)

    assert during.outcome == "partial"
    assert _pending(project) == [f"{request.request_id}.yaml"], "nothing is dropped while the repo may only be hidden"
    assert "dropping" not in _log(project)
    assert during.full_sync.skipped_sources == () and during.full_sync.failed_sources == (repo_id,)
    assert read_status(project.layout).full_sync.consecutive_failures == 1

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    clock.advance(31)
    after = _worker(config, spawner, clock)

    assert after.outcome == "succeeded" and after.full_sync.skipped_sources == ()
    assert _pending(project) == [] and "dropping" not in _log(project)


def test_a_mixed_request_keeps_its_unresolved_part_pending_and_still_reconciles_the_known_one(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    project.write_doc("a.md", "New.\n")
    request = _request(project, clock, "approved-memory", repo_id)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    during = _worker(config, spawner, clock)

    assert during.outcome == "partial" and during.full_sync.documents_written == 1
    assert _pending(project) == [f"{request.request_id}.yaml"]
    assert "dropping" not in _log(project)

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    clock.advance(31)
    after = _worker(config, spawner, clock)

    assert after.outcome == "succeeded" and _pending(project) == []


def test_a_repo_that_really_disappeared_from_a_complete_discovery_is_dropped_and_logged(world, project, spawner, clock, tmp_path):
    import shutil

    config, repo_id, repo = world
    _request(project, clock, repo_id)
    shutil.rmtree(repo)

    result = _worker(config, spawner, clock)

    assert result.outcome == "succeeded" and result.full_sync.skipped_sources == (repo_id,)
    assert _pending(project) == [] and "dropping" in _log(project) and repo_id in _log(project)


def test_a_manual_source_run_for_a_hidden_repo_is_refused_up_front_and_publishes_nothing(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    (tmp_path / "scan").rename(tmp_path / "scan-away")
    # The pre-publish check cannot see the repo either: refusing is safe (nothing is dropped, nothing is
    # published), and the user can simply run it again once the scan root is back.
    refused = run_writer(config, RunRequest("manual_reconcile", sources=(repo_id,)), spawner=spawner, clock=clock)

    assert (refused.outcome, refused.reason_code) == ("failed", "config_error")
    assert _pending(project) == []


def test_a_partial_run_caused_only_by_a_rejected_repo_carries_its_message_into_status_and_the_result(
    world, project, spawner, clock, tmp_path,
):
    # Nothing in the configuration uses the scan root any more, so no source fails: the run is partial for
    # the discovery alone, and the message is the only explanation (codex msg 1293, M1).
    config, repo_id, repo = world
    config = replace(config, local=replace(config.local, discovered_sources=()))
    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")

    result = run_writer(config, RunRequest("manual_reconcile"), spawner=spawner, clock=clock)

    message = "discovery incomplete: Git rejected 1 repo(s)"
    assert (result.outcome, result.message) == ("partial", message)
    assert result.full_sync.failed_sources == () and result.full_sync.reason_code is None
    track = read_status(project.layout).full_sync
    assert (track.last_result, track.consecutive_failures, track.last_message) == ("partial", 1, message)
    assert track.last_reason_code is None and track.failed_sources == ()
