"""doctor's discovery section (spec 3.3, 6.10): what discovery finds now, compared with the repo
manifest the index recorded. The first inventory is a baseline, not an alarm."""
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError
from agent_context.runtime import doctor
from agent_context.runtime.doctor import collect, exit_code, render_json, render_text
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import MAX_DELAY_SECONDS, StatusFile, TrackState, write_status
from agent_context.store import schema, sync

SUPERPOWERS = SourceKindPolicy(
    source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
    default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
    include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000,
    chunked=False,
)


def _scan_config(project, tmp_path, *scan_roots, discovered=("scan",)):
    base = project.load()
    return replace(
        base,
        policies={**base.policies, "superpowers_docs": SUPERPOWERS},
        local=replace(
            base.local, scan_roots=tuple(scan_roots),
            discovered_sources=tuple(DiscoveredSource(kind="superpowers_docs", scan_root_id=item) for item in discovered),
        ),
    )


def _scan(tmp_path, scan_root_id="scan", sub="scan"):
    return ScanRoot(scan_root_id=scan_root_id, path=tmp_path / sub, max_depth=5, exclude_dirs=(), follow_symlinks=False)


def _repo(gitutil, tmp_path, name, sub="scan"):
    repo = tmp_path / sub / name
    gitutil.init_repo(repo)
    plan = repo / "docs" / "superpowers" / "plans" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    return repo


def _built(project, config):
    project.write_doc("a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    project.layout.ensure_dirs()


def _discovery(config, clock):
    return collect(config, clock=clock).discovery


def _ids(entries):
    return [entry.main_checkout_relative for entry in entries]


@pytest.fixture
def world(project, gitutil, tmp_path):
    """An index built over the approved-memory root and one repo, `repo-a`, under the scan root `scan`."""
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, config)
    return config


# --- nothing changed ---------------------------------------------------------------------------------------

def test_a_discovery_that_matches_the_manifest_reports_nothing(world, clock):
    discovery = _discovery(world, clock)

    assert discovery.baseline == "present" and discovery.complete is True and discovery.observed_repos == 1
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    assert discovery.scan_root_errors == () and discovery.identity_error is None and discovery.error is None
    assert "discovery: 1 repos observed (complete)" in render_text(collect(world, clock=clock))


# --- new, vanished -----------------------------------------------------------------------------------------

def test_a_repo_that_appeared_after_the_baseline_is_new_and_its_source_was_never_enumerated(world, gitutil, tmp_path, clock):
    _repo(gitutil, tmp_path, "repo-b")

    report = collect(world, clock=clock)

    [entry] = report.discovery.new
    assert entry.main_checkout_relative == "repo-b" and entry.scan_root_id == "scan" and entry.status == "ok"
    assert entry.repo_identity.startswith("repo-local:") and entry.common_dir.endswith("repo-b/.git")
    assert (report.discovery.vanished, report.discovery.ownership_changed) == ((), ())
    [never] = [root for root in report.source_roots if root.source_root_id.endswith(entry.repo_identity)]
    assert never.last_enum_at is None and never.age_seconds is None
    assert json.loads(render_json(report))["discovery"]["new"] == [{
        "repo_identity": entry.repo_identity, "common_dir": entry.common_dir, "scan_root_id": "scan",
        "main_checkout_relative": "repo-b", "status": "ok", "previous_scan_root_id": None,
        "previous_main_checkout_relative": None,
    }]
    assert any(f"new: {entry.repo_identity}" in line for line in render_text(report).splitlines())
    assert any("`agent-context reconcile`" in suggestion for suggestion in report.suggestions)


def test_a_repo_that_disappeared_from_a_complete_discovery_is_vanished_with_the_manifest_values(world, tmp_path, clock):
    shutil.rmtree(tmp_path / "scan" / "repo-a")

    discovery = _discovery(world, clock)

    [entry] = discovery.vanished
    assert entry.main_checkout_relative == "repo-a" and entry.scan_root_id == "scan"
    assert discovery.complete is True and discovery.observed_repos == 0
    assert (discovery.new, discovery.ownership_changed) == ((), ())
    assert any("`agent-context reconcile`" in suggestion for suggestion in collect(world, clock=clock).suggestions)


def test_a_repo_that_cannot_be_seen_because_its_scan_root_is_unreadable_is_not_called_vanished(world, tmp_path, clock):
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    report = collect(world, clock=clock)

    discovery = report.discovery
    assert discovery.complete is False and discovery.vanished == ()
    [(scan_root_id, message)] = discovery.scan_root_errors
    assert scan_root_id == "scan" and message
    text = render_text(report)
    assert "INCOMPLETE" in text and "vanished repos cannot be determined while a scan root is unreadable" in text
    assert f"scan root scan unreadable: {message}" in text
    assert json.loads(render_json(report))["discovery"]["scan_root_errors"] == [["scan", message]]


def test_the_first_repos_after_a_baseline_without_any_are_new(project, gitutil, tmp_path, clock):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    (tmp_path / "scan").mkdir()
    _built(project, config)
    _repo(gitutil, tmp_path, "repo-a")

    discovery = _discovery(config, clock)

    assert discovery.baseline == "present" and _ids(discovery.new) == ["repo-a"]


# --- the baseline -----------------------------------------------------------------------------------------

def test_an_index_with_no_manifest_yet_is_a_baseline_and_reports_nothing_as_new(project, gitutil, tmp_path, clock, make_db):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _repo(gitutil, tmp_path, "repo-b")
    make_db(project.db_path, last_clean_generation=None)

    report = collect(config, clock=clock)

    discovery = report.discovery
    assert discovery.baseline == "none" and discovery.observed_repos == 2
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    text = render_text(report)
    assert "no baseline yet" in text and "nothing is reported as new" in text
    assert not any("Discovery found changes" in suggestion for suggestion in report.suggestions)
    assert exit_code(report) == 0


def test_without_a_usable_index_there_is_nothing_to_compare_with(project, gitutil, tmp_path, clock):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")

    report = collect(config, clock=clock)

    assert report.discovery.baseline == "unavailable" and report.discovery.observed_repos == 1
    assert (report.discovery.new, report.discovery.vanished) == ((), ())
    assert "no baseline available: the index cannot be read" in render_text(report)


# --- ambiguous --------------------------------------------------------------------------------------------

def test_a_repo_seen_only_through_a_worktree_is_ambiguous_with_or_without_a_baseline(project, gitutil, tmp_path, clock, make_db):
    outside = tmp_path / "outside" / "main-repo"
    gitutil.init_repo(outside)
    gitutil.add_worktree(outside, tmp_path / "scan" / "wt", "wt-branch")
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    make_db(project.db_path, last_clean_generation=None)

    without_baseline = _discovery(config, clock)

    assert without_baseline.baseline == "none" and without_baseline.new == ()
    [entry] = without_baseline.ambiguous
    assert entry.status == "ambiguous" and entry.main_checkout_relative is None

    plain = replace(config, local=replace(config.local, scan_roots=(), discovered_sources=()))
    _built(project, plain)
    report = collect(config, clock=clock)

    assert report.discovery.baseline == "present"
    assert [item.repo_identity for item in report.discovery.ambiguous] == [entry.repo_identity]
    assert [item.repo_identity for item in report.discovery.new] == [entry.repo_identity]
    assert report.discovery.git_errors == () and report.discovery.complete is True
    assert any(f"ambiguous: {entry.repo_identity}" in line for line in render_text(report).splitlines())
    assert any("no unique main checkout" in suggestion for suggestion in report.suggestions)


def test_a_repo_whose_main_checkout_is_no_longer_seen_turns_ambiguous_and_is_not_called_new(world, gitutil, tmp_path, clock):
    gitutil.add_worktree(tmp_path / "scan" / "repo-a", tmp_path / "scan" / "wt-a", "wt-branch")
    [hidden] = [replace(root, exclude_dirs=("repo-a",)) for root in world.local.scan_roots]
    hiding = replace(world, local=replace(world.local, scan_roots=(hidden,)))

    discovery = _discovery(hiding, clock)

    [entry] = discovery.ambiguous
    assert entry.status == "ambiguous" and entry.main_checkout_relative is None
    assert (discovery.new, discovery.vanished, discovery.ownership_changed) == ((), (), ())
    assert discovery.git_errors == () and discovery.complete is True


# --- a repo git rejects (spec 3.3: never a reason to delete or to announce changes) -----------------------

GIT_REJECTS = "garbage\n"
VANISHED_UNKNOWN = "vanished repos cannot be determined while git rejects a repo"


def _reject(tmp_path, name):
    """Invalid .git/HEAD: git then rejects the repo and discovery gives it a git-error identity."""
    head = tmp_path / "scan" / name / ".git" / "HEAD"
    original = head.read_text(encoding="utf-8")
    head.write_text(GIT_REJECTS, encoding="utf-8")
    return original


def test_a_repo_git_starts_rejecting_is_a_git_error_not_a_new_or_a_vanished_repo(world, tmp_path, clock):
    _reject(tmp_path, "repo-a")

    report = collect(world, clock=clock)

    discovery = report.discovery
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    assert discovery.complete is False and discovery.scan_root_errors == () and discovery.baseline == "present"
    [entry] = discovery.git_errors
    assert entry.repo_identity.startswith("git-error:") and entry.status == "git_error"
    assert entry.common_dir.endswith("repo-a") and entry.scan_root_id == "scan"
    assert discovery.observed_repos == 1
    assert not any("Discovery found changes" in suggestion for suggestion in report.suggestions)
    assert exit_code(report) == 0
    as_json = json.loads(render_json(report))["discovery"]
    assert (as_json["new"], as_json["vanished"], as_json["ownership_changed"], as_json["ambiguous"]) == ([], [], [], [])
    assert as_json["complete"] is False and [item["repo_identity"] for item in as_json["git_errors"]] == [entry.repo_identity]
    lines = render_text(report).splitlines()
    assert "discovery: 1 repos observed (INCOMPLETE)" in lines
    assert f"  git error: {doctor._entry_text(entry)}" in lines
    assert f"  {VANISHED_UNKNOWN}" in lines
    assert not any("scan root" in line for line in lines), "no scan root is unreadable"
    assert not any(line.startswith(("  new:", "  vanished:", "  ownership changed:", "  ambiguous:")) for line in lines)


def test_the_advice_for_a_git_error_claims_only_what_holds_with_and_without_a_source_for_the_repo(
    world, project, gitutil, tmp_path, clock,
):
    _reject(tmp_path, "repo-a")

    [advice] = collect(world, clock=clock).suggestions

    assert advice == (
        "Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to "
        "enumerate, and nothing indexed for it is removed until Git accepts it again."
    )


def test_a_real_reconcile_keeps_what_is_indexed_for_a_rejected_repo_whether_or_not_a_source_uses_its_scan_root(
    project, gitutil, tmp_path, clock,
):
    def documents(config):
        conn = sqlite3.connect(config.local.db_path)
        try:
            return conn.execute("SELECT source_root_id, relative_path FROM documents ORDER BY 1, 2").fetchall()
        finally:
            conn.close()

    # A scan root that a source uses: the rejected repo's source fails to enumerate and keeps its documents.
    used = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, used)
    before = documents(used)
    assert any("repo" in source_root_id for source_root_id, _ in before)
    _reject(tmp_path, "repo-a")
    result = sync.reconcile(used)
    assert result.outcome == "partial" and len(result.failed_sources) == 1 and "git-error" in result.failed_sources[0]
    assert documents(used) == before

    # The configuration no longer has a source for that scan root: Git still rejects the repo, so the run is not
    # clean (spec 3.3) and what was indexed from it is kept.
    unused = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    result = sync.reconcile(unused)
    assert result.outcome == "partial" and result.clean is False and documents(unused) == before
    [advice] = collect(unused, clock=clock).suggestions
    assert "failed source" not in advice and "manifest" not in advice


def test_a_git_error_without_a_baseline_is_not_new_either(project, gitutil, tmp_path, clock, make_db):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _reject(tmp_path, "repo-a")
    make_db(project.db_path, last_clean_generation=None)

    discovery = collect(config, clock=clock).discovery

    assert discovery.baseline == "none" and discovery.new == () and len(discovery.git_errors) == 1


def test_a_git_error_does_not_hide_an_unrelated_new_repo(world, gitutil, tmp_path, clock):
    _reject(tmp_path, "repo-a")
    _repo(gitutil, tmp_path, "repo-b")

    report = collect(world, clock=clock)

    assert _ids(report.discovery.new) == ["repo-b"] and report.discovery.vanished == ()
    assert len(report.discovery.git_errors) == 1 and report.discovery.complete is False
    assert any("Discovery found changes" in suggestion for suggestion in report.suggestions)


def test_a_git_error_the_index_recorded_is_not_a_vanished_repo_once_git_accepts_it_again(world, tmp_path, clock):
    original = _reject(tmp_path, "repo-a")
    assert sync.reconcile(world).outcome == "partial"
    conn = sqlite3.connect(world.local.db_path)
    recorded = conn.execute("SELECT status FROM repos ORDER BY repo_identity").fetchall()
    conn.close()
    assert recorded == [("git_error",), ("ok",)], "reconcile records the rejected repo and keeps the old row"
    (tmp_path / "scan" / "repo-a" / ".git" / "HEAD").write_text(original, encoding="utf-8")

    discovery = _discovery(world, clock)

    assert discovery.complete is True and discovery.git_errors == ()
    assert (discovery.new, discovery.vanished, discovery.ownership_changed) == ((), (), ())


# --- ownership changed -------------------------------------------------------------------------------------

def test_a_repo_now_observed_through_another_scan_root_is_ownership_changed_with_its_previous_owner(
    project, gitutil, tmp_path, clock,
):
    config = _scan_config(project, tmp_path, _scan(tmp_path, "z-scan", "scan"), discovered=("z-scan",))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, config)
    above = ScanRoot(scan_root_id="a-scan", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    wider = replace(config, local=replace(config.local, scan_roots=(*config.local.scan_roots, above)))

    discovery = _discovery(wider, clock)

    [entry] = discovery.ownership_changed
    assert (entry.scan_root_id, entry.main_checkout_relative) == ("a-scan", "scan/repo-a")
    assert (entry.previous_scan_root_id, entry.previous_main_checkout_relative) == ("z-scan", "repo-a")
    [as_json] = json.loads(render_json(collect(wider, clock=clock)))["discovery"]["ownership_changed"]
    assert (as_json["previous_scan_root_id"], as_json["previous_main_checkout_relative"]) == ("z-scan", "repo-a")
    assert (discovery.new, discovery.vanished) == ((), ())
    assert any("`agent-context reconcile`" in suggestion for suggestion in collect(wider, clock=clock).suggestions)


@pytest.mark.parametrize(
    ("column", "recorded"), [("main_checkout_relative", "old/place"), ("scan_root_id", "elsewhere")],
)
def test_a_manifest_row_that_differs_in_either_owner_field_is_ownership_changed(world, clock, column, recorded):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(f"UPDATE repos SET {column} = ?", (recorded,))
    conn.commit()
    conn.close()

    [entry] = _discovery(world, clock).ownership_changed

    assert (entry.scan_root_id, entry.main_checkout_relative) == ("scan", "repo-a")
    previous = {"main_checkout_relative": "repo-a", "scan_root_id": "scan", column: recorded}
    assert (entry.previous_scan_root_id, entry.previous_main_checkout_relative) == (
        previous["scan_root_id"], previous["main_checkout_relative"],
    )


def test_a_manifest_row_that_matches_is_not_ownership_changed(world, clock):
    assert _discovery(world, clock).ownership_changed == ()


# --- an index whose values are not what the schema says (hand-edited) -------------------------------------

BLOB = b"\xff\x00blob"
WRONG_TYPE = [
    ("source_roots", "source_root_id"), ("source_roots", "kind"), ("source_roots", "last_enum_status"),
    ("source_roots", "last_enum_at"), ("repos", "repo_identity"), ("repos", "common_dir"), ("repos", "scan_root_id"),
    ("repos", "main_checkout_relative"), ("repos", "status"),
]


@pytest.mark.parametrize(("table", "column"), WRONG_TYPE, ids=[f"{table}.{column}" for table, column in WRONG_TYPE])
def test_a_non_text_value_in_an_index_that_otherwise_works_is_an_index_error_in_both_formats(world, clock, table, column):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = (SELECT MIN(rowid) FROM {table})", (BLOB,))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert report.db_state == "ok" and report.index_error is not None
    assert f"{table}.{column}" in report.index_error
    assert report.discovery.baseline == "unavailable" and (report.discovery.vanished, report.discovery.new) == ((), ())
    data = json.loads(render_json(report))
    assert data["index_error"] == report.index_error and data["discovery"]["baseline"] == "unavailable"
    assert all(root["last_enum_status"] is None for root in data["source_roots"])
    assert any(line.startswith("index: ") and f"error: {report.index_error}" in line for line in render_text(report).splitlines())
    assert (report.state, exit_code(report)) == ("clean", 0)


# --- failures of discovery itself --------------------------------------------------------------------------

def test_an_identity_invariant_violation_is_reported_with_the_state_and_makes_exit_code_3(world, clock, monkeypatch):
    def collision(config):
        raise RepoIdentityCollisionError("repo-local:abc", [world.local.scan_roots[0].path / "x", world.local.scan_roots[0].path / "y"])

    monkeypatch.setattr(doctor, "plan_run", collision)

    report = collect(world, clock=clock)

    assert report.discovery.identity_error is not None and "repo-local:abc" in report.discovery.identity_error
    assert report.state == "clean" and exit_code(report) == 3
    data = json.loads(render_json(report))
    assert data["state"] == "clean" and data["exit_code"] == 3 and data["discovery"]["identity_error"]


def test_a_duplicate_source_root_id_is_also_exit_code_3(world, clock, monkeypatch):
    def duplicate(config):
        raise DuplicateSourceRootIdError(["approved-memory"])

    monkeypatch.setattr(doctor, "plan_run", duplicate)

    report = collect(world, clock=clock)

    assert "approved-memory" in report.discovery.identity_error and exit_code(report) == 3


def test_a_discovery_that_fails_with_an_os_error_is_reported_and_does_not_change_the_exit_code(world, clock, monkeypatch):
    def broken(config):
        raise PermissionError("scan root denied")

    monkeypatch.setattr(doctor, "plan_run", broken)

    report = collect(world, clock=clock)

    assert report.discovery.error == "scan root denied" and report.discovery.complete is None
    assert exit_code(report) == 0
    assert "discovery: failed: scan root denied" in render_text(report)


def test_discovery_runs_on_every_call_and_is_never_cached(world, gitutil, tmp_path, clock):
    assert _discovery(world, clock).new == ()
    _repo(gitutil, tmp_path, "repo-b")
    assert _ids(_discovery(world, clock).new) == ["repo-b"]
    shutil.rmtree(tmp_path / "scan" / "repo-b")
    assert _discovery(world, clock).new == ()


# --- time since the last enumeration (spec 6.10) -----------------------------------------------------------

def test_every_source_root_shows_the_time_since_its_last_enumeration(world, tmp_path, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ? WHERE kind = 'approved_memory'", (format_utc(clock.now() - timedelta(hours=3)),))
    conn.execute("UPDATE source_roots SET last_enum_at = ?, last_enum_status = 'error' WHERE kind = 'superpowers_docs'", (format_utc(clock.now() - timedelta(seconds=45)),))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    by_kind = {root.kind: root for root in report.source_roots}
    assert by_kind["approved_memory"].age_seconds == 10800.0 and by_kind["approved_memory"].last_enum_status == "ok"
    assert by_kind["superpowers_docs"].age_seconds == 45.0 and by_kind["superpowers_docs"].last_enum_status == "error"
    text = render_text(report)
    assert "approved-memory: 3.0h ago (ok)" in text
    assert "45s ago (error)" in text


def test_a_source_root_the_index_knows_but_the_configuration_no_longer_plans_is_still_listed(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(
        "INSERT INTO source_roots VALUES ('retired-root', 'approved_memory', 'ok', ?)",
        (format_utc(clock.now() - timedelta(seconds=45)),),
    )
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    [retired] = [root for root in report.source_roots if root.source_root_id == "retired-root"]
    assert (retired.last_enum_status, retired.age_seconds) == ("ok", 45.0)
    assert "  retired-root: 45s ago (ok)" in render_text(report).splitlines()


def test_a_timestamp_that_cannot_be_read_is_unknown_not_an_error(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = 'yesterday-ish'")
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert all(root.last_enum_at is None and root.age_seconds is None for root in report.source_roots)
    assert "never enumerated" in render_text(report)


def test_a_timestamp_in_the_future_is_shown_as_such_not_as_zero(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ?", (format_utc(clock.now() + timedelta(seconds=30)),))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert all(root.age_seconds == -30.0 for root in report.source_roots)
    assert "  approved-memory: 30s in the future (ok)" in render_text(report).splitlines()
    assert "in the future ago" not in render_text(report)


# --- the rebuild advice follows what a real rebuild would do (codex msg 1293, I1) ------------------------------

NO_INDEX_ADVICE = "There is no index yet: build it with `agent-context rebuild`."
OLDER_ADVICE = "The index was written by an older schema: `agent-context rebuild` recreates it."
PLAN_INCOMPLETE = (
    "The index cannot be built or upgraded while the current source plan is incomplete. Fix the repository, "
    "scan-root, ownership, or configured-source problem; use `agent-context inventory` when the discovery section "
    "does not identify it, then run `agent-context rebuild`."
)
LAST_REBUILD_REFUSED = (
    "The last rebuild was refused because discovery or ownership was incomplete, or a source failed to enumerate. "
    "Fix that problem, then run `agent-context rebuild`."
)
IN_BACKOFF = "Full sync is still in backoff; use `agent-context rebuild --ignore-backoff` to retry before next_retry_after."


def _ambiguous_scan(project, gitutil, tmp_path, *, referenced):
    """A worktree under the scan root whose main checkout is outside it, so the repo is ambiguous."""
    outside = tmp_path / "outside" / "main-repo"
    gitutil.init_repo(outside)
    gitutil.add_worktree(outside, tmp_path / "scan" / "wt", "wt-branch")
    return _scan_config(project, tmp_path, _scan(tmp_path), discovered=("scan",) if referenced else ())


def _advice(config, clock):
    report = collect(config, clock=clock)
    assert report.state == "unavailable"
    return report.suggestions[0]


def test_an_ambiguous_repo_no_source_uses_keeps_the_normal_advice_and_a_real_rebuild_succeeds(
    project, gitutil, tmp_path, clock,
):
    config = _ambiguous_scan(project, gitutil, tmp_path, referenced=False)
    project.write_doc("a.md")

    report = collect(config, clock=clock)

    assert len(report.discovery.ambiguous) == 1 and report.discovery.complete is True
    assert report.suggestions[0] == NO_INDEX_ADVICE
    assert sync.rebuild(config).outcome == "succeeded" and config.local.db_path.exists()


def test_an_ambiguous_repo_a_source_uses_replaces_the_advice_and_a_real_rebuild_refuses(
    project, gitutil, tmp_path, clock,
):
    config = _ambiguous_scan(project, gitutil, tmp_path, referenced=True)
    project.write_doc("a.md")

    report = collect(config, clock=clock)

    assert len(report.discovery.ambiguous) == 1 and report.discovery.complete is True
    assert report.suggestions[0] == PLAN_INCOMPLETE
    refused = sync.rebuild(config)
    assert (refused.outcome, refused.reason_code) == ("failed", "incomplete_run") and not config.local.db_path.exists()


@pytest.mark.parametrize("discovered", [(), ("scan",)], ids=["unreferenced", "referenced"])
def test_a_repo_git_rejects_replaces_the_advice_whether_or_not_a_source_uses_its_scan_root(
    project, gitutil, tmp_path, clock, discovered,
):
    project.write_doc("a.md")
    _repo(gitutil, tmp_path, "repo-a")
    _reject(tmp_path, "repo-a")
    config = _scan_config(project, tmp_path, _scan(tmp_path), discovered=discovered)

    assert len(collect(config, clock=clock).discovery.git_errors) == 1
    assert _advice(config, clock) == PLAN_INCOMPLETE
    assert sync.rebuild(config).reason_code == "incomplete_run" and not config.local.db_path.exists()


def test_a_scan_root_that_cannot_be_read_replaces_the_advice_and_a_real_rebuild_refuses(project, tmp_path, clock):
    config = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    project.write_doc("a.md")

    report = collect(config, clock=clock)

    assert report.discovery.complete is False and len(report.discovery.scan_root_errors) == 1
    assert report.suggestions[0] == PLAN_INCOMPLETE
    assert sync.rebuild(config).reason_code == "incomplete_run" and not config.local.db_path.exists()


def test_an_incomplete_ownership_replaces_the_advice_and_a_real_rebuild_refuses(
    project, gitutil, tmp_path, clock, monkeypatch,
):
    # build_slug_index walks into a repo's working tree while repo discovery stops at .git, so a directory inside the
    # repo that cannot be listed breaks ownership without breaking discovery.
    import os

    repo = _repo(gitutil, tmp_path, "repo-a")
    blocked = repo / "blocked"
    blocked.mkdir()
    real_scandir = os.scandir

    def flaky(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", flaky)
    config = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    project.write_doc("a.md")

    report = collect(config, clock=clock)

    assert report.discovery.complete is True and report.discovery.git_errors == () and report.discovery.ambiguous == ()
    assert report.suggestions[0] == PLAN_INCOMPLETE
    assert sync.rebuild(config).reason_code == "incomplete_run" and not config.local.db_path.exists()


@pytest.mark.parametrize(
    "error", [RepoIdentityCollisionError("repo-local:abc", [Path("/x"), Path("/y")]), DuplicateSourceRootIdError(["a"]), PermissionError("denied")],
    ids=["identity", "duplicate_source_root_id", "os_error"],
)
def test_a_discovery_that_cannot_even_plan_replaces_the_advice(project, clock, monkeypatch, error):
    def broken(config):
        raise error

    monkeypatch.setattr(doctor, "plan_run", broken)

    assert _advice(project.load(), clock) == PLAN_INCOMPLETE


def test_an_older_index_gets_the_same_advice_for_the_same_reasons(project, gitutil, tmp_path, clock, make_db):
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)
    clean = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    (tmp_path / "scan").mkdir()
    assert _advice(clean, clock) == OLDER_ADVICE

    _repo(gitutil, tmp_path, "repo-a")
    _reject(tmp_path, "repo-a")

    assert _advice(clean, clock) == PLAN_INCOMPLETE
    assert sync.rebuild(clean).reason_code == "incomplete_run"


def test_the_advice_after_a_refused_rebuild_names_the_last_rebuild_until_the_plan_is_known_to_be_clean(
    project, gitutil, tmp_path, clock, spawner,
):
    project.write_doc("a.md")
    config = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    _repo(gitutil, tmp_path, "repo-a")
    original = _reject(tmp_path, "repo-a")

    refused = run_writer(config, RunRequest("manual_rebuild"), spawner=spawner, clock=clock)

    assert (refused.outcome, refused.reason_code) == ("failed", "incomplete_run") and not config.local.db_path.exists()
    assert _advice(config, clock) == f"{PLAN_INCOMPLETE} {IN_BACKOFF}"

    (tmp_path / "scan" / "repo-a" / ".git" / "HEAD").write_text(original, encoding="utf-8")
    report = collect(config, clock=clock)
    assert report.full_sync.reason == "incomplete_run" and report.discovery.complete is True
    assert report.suggestions[0] == f"{LAST_REBUILD_REFUSED} {IN_BACKOFF}"

    clock.advance(31)
    assert _advice(config, clock) == LAST_REBUILD_REFUSED


def _track_due_in(clock, seconds, *, reason="transaction_failed"):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), reason, None, ())


@pytest.mark.parametrize("db", ["missing", "older"])
@pytest.mark.parametrize(
    ("seconds", "waiting"),
    [(30, True), (1, True), (MAX_DELAY_SECONDS, True), (0, False), (-30, False), (MAX_DELAY_SECONDS + 1, False)],
    ids=["30s", "1s", "max_delay", "due_now", "overdue", "further_than_any_backoff"],
)
def test_the_ignore_backoff_sentence_appears_only_while_the_existing_due_rule_says_to_wait(
    project, clock, make_db, db, seconds, waiting,
):
    if db == "older":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)
    project.layout.ensure_dirs()
    write_status(project.layout, replace(StatusFile.initial(), full_sync=_track_due_in(clock, seconds)))
    expected = (NO_INDEX_ADVICE if db == "missing" else OLDER_ADVICE) + (f" {IN_BACKOFF}" if waiting else "")

    assert _advice(project.load(), clock) == expected


def test_no_status_to_read_means_no_backoff_sentence(project, clock):
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")

    report = collect(project.load(), clock=clock)

    assert report.full_sync is None and report.suggestions[0] == NO_INDEX_ADVICE


# --- no rebuild advice while status.json is unreadable (it fails with state_io_failed; controller ruling, Minor 2) ---

STATUS_FIRST = (
    "status.json cannot be read because of an I/O or permission error, or because it is not a regular file, so no "
    "writer can run, including a rebuild. Fix status.json first: check the permissions and the filesystem of "
    "{state_dir}, and that the path is a regular file. The advice for the index follows once status.json can be read."
)


@pytest.mark.parametrize("db", ["missing", "older"])
def test_an_unreadable_status_comes_before_any_rebuild_advice_and_a_real_rebuild_does_fail(
    project, clock, spawner, make_db, db,
):
    if db == "older":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)
    project.layout.ensure_dirs()
    project.layout.status.mkdir()
    config = project.load()

    advice = _advice(config, clock)

    assert advice == STATUS_FIRST.format(state_dir=project.state_dir) and "agent-context rebuild" not in advice
    refused = run_writer(config, RunRequest("manual_rebuild"), spawner=spawner, clock=clock)
    assert (refused.outcome, refused.reason_code) == ("failed", "state_io_failed")
    assert config.local.db_path.exists() == (db == "older")

    project.layout.status.rmdir()
    assert _advice(config, clock) == (NO_INDEX_ADVICE if db == "missing" else OLDER_ADVICE)


def test_an_unreadable_status_also_outranks_a_plan_that_is_known_to_be_incomplete(project, gitutil, tmp_path, clock):
    _repo(gitutil, tmp_path, "repo-a")
    _reject(tmp_path, "repo-a")
    config = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    project.layout.ensure_dirs()
    project.layout.status.mkdir()

    assert _advice(config, clock) == STATUS_FIRST.format(state_dir=project.state_dir)


# --- the ambiguous advice holds whether or not a source uses the repo (controller ruling, Minor 3) ---------------

AMBIGUOUS_USED = (
    "Ambiguous repos have no unique main checkout (only worktrees were seen, or several main checkouts): reconcile "
    "keeps reporting the sources that use them as failed sources until that is resolved."
)
AMBIGUOUS_UNUSED = (
    "Ambiguous repos have no unique main checkout (only worktrees were seen, or several main checkouts); no "
    "configured source uses them, so nothing fails now, but a source that uses one will fail to enumerate until that "
    "is resolved."
)


@pytest.mark.parametrize(
    ("referenced", "outcome", "advice"),
    [(True, "partial", AMBIGUOUS_USED), (False, "succeeded", AMBIGUOUS_UNUSED)],
    ids=["referenced", "unreferenced"],
)
def test_the_ambiguous_advice_matches_what_a_real_reconcile_does(
    project, gitutil, tmp_path, clock, referenced, outcome, advice,
):
    config = _ambiguous_scan(project, gitutil, tmp_path, referenced=referenced)
    plain = replace(config, local=replace(config.local, scan_roots=(), discovered_sources=()))
    _built(project, plain)

    report = collect(config, clock=clock)
    result = sync.reconcile(config)

    assert [item for item in report.suggestions if "no unique main checkout" in item] == [advice]
    assert result.outcome == outcome and bool(result.failed_sources) == referenced


def test_a_healthy_repo_a_source_uses_does_not_make_an_ambiguous_repo_in_another_scan_root_used(
    project, gitutil, tmp_path, clock,
):
    _repo(gitutil, tmp_path, "repo-a")
    outside = tmp_path / "outside" / "main-repo"
    gitutil.init_repo(outside)
    gitutil.add_worktree(outside, tmp_path / "other" / "wt", "wt-branch")
    config = _scan_config(
        project, tmp_path, _scan(tmp_path), _scan(tmp_path, "other", "other"), discovered=("scan",),
    )
    plain = replace(config, local=replace(config.local, scan_roots=(), discovered_sources=()))
    _built(project, plain)

    report = collect(config, clock=clock)

    assert len(report.discovery.ambiguous) == 1 and report.discovery.observed_repos == 2
    assert [item for item in report.suggestions if "no unique main checkout" in item] == [AMBIGUOUS_UNUSED]
    assert sync.reconcile(config).failed_sources == ()
