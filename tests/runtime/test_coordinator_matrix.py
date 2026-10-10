"""The two pure decision tables of the coordinator: the C21 claim matrix (eligibility) and
the C16 outcome table (combine). One test per row, so a wrong row names itself."""
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime.coordinator import (
    ClaimArgs,
    Eligibility,
    RunRequest,
    Stage,
    combine,
    eligibility,
    to_track_outcome,
)
from agent_context.runtime.pending import MergedRequest, PendingSummary
from agent_context.runtime.status import StatusFile, TrackState


def _summary(*, full=0, incremental=0, requests=0):
    return PendingSummary(full, incremental, 0, 0, None, requests)


def _backoff(clock, seconds=30):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", None, ())


def _status(clock, *, full_wait=False, incremental_wait=False):
    base = StatusFile.initial()
    return replace(
        base,
        full_sync=_backoff(clock) if full_wait else base.full_sync,
        incremental=_backoff(clock) if incremental_wait else base.incremental,
    )


def _decide(clock, kind, db_state, *, status=None, summary=None, sources=None, ignore_backoff=False):
    return eligibility(
        kind, db_state, status or StatusFile.initial(), summary or _summary(), sources=sources,
        ignore_backoff=ignore_backoff, now=clock.now(),
    )


# --- C21 claim matrix ---------------------------------------------------------------------

def test_worker_on_a_usable_index_runs_both_phases_when_both_are_due(clock):
    result = _decide(clock, "worker", "ok", summary=_summary(full=1, incremental=2))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_worker_with_its_full_sync_in_backoff_still_takes_the_markers(clock):
    result = _decide(clock, "worker", "ok", status=_status(clock, full_wait=True), summary=_summary(full=1, incremental=1))
    assert result == (Eligibility(False, True), ClaimArgs(False, True, None, True, True))


def test_worker_with_no_full_sync_work_has_no_full_sync_eligibility(clock):
    result = _decide(clock, "worker", "ok", summary=_summary(incremental=1))
    assert result[0] == Eligibility(False, True)


def test_worker_with_both_tracks_in_backoff_claims_nothing(clock):
    status = _status(clock, full_wait=True, incremental_wait=True)
    result = _decide(clock, "worker", "ok", status=status, summary=_summary(full=1, incremental=1))
    assert result == (Eligibility(False, False), ClaimArgs(False, True, None, True, False))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_worker_without_a_usable_index_needs_the_full_sync_even_for_markers_only(clock, db_state):
    result = _decide(clock, "worker", db_state, summary=_summary(incremental=3))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_worker_without_a_usable_index_waits_for_the_full_sync_backoff_for_markers_too(clock, db_state):
    result = _decide(clock, "worker", db_state, status=_status(clock, full_wait=True), summary=_summary(incremental=3))
    assert result[0] == Eligibility(False, False)
    assert result[1].claim_markers is False


@pytest.mark.parametrize("db_state", ["newer", "unrecognized"])
@pytest.mark.parametrize("kind", ["worker", "manual_reconcile", "manual_rebuild"])
def test_a_fatal_index_has_no_eligibility_at_all(clock, kind, db_state):
    with pytest.raises(ValueError, match="fatal"):
        _decide(clock, kind, db_state)


def test_manual_reconcile_on_a_usable_index_does_not_take_rebuild_requests(clock):
    result = _decide(clock, "manual_reconcile", "ok", summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, False, True))


def test_manual_reconcile_ignore_backoff_makes_both_tracks_due(clock):
    status = _status(clock, full_wait=True, incremental_wait=True)
    assert _decide(clock, "manual_reconcile", "ok", status=status, summary=_summary(full=1))[0] == Eligibility(False, False)
    assert _decide(clock, "manual_reconcile", "ok", status=status, summary=_summary(full=1), ignore_backoff=True)[0] == Eligibility(
        True, True
    )


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_manual_reconcile_without_a_usable_index_may_become_a_first_build_or_upgrade(clock, db_state):
    result = _decide(clock, "manual_reconcile", db_state, summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_manual_reconcile_for_some_sources_only_takes_requests_its_sources_cover(clock):
    result = _decide(clock, "manual_reconcile", "ok", summary=_summary(full=1), sources=("a", "b"))
    assert result == (Eligibility(True, True), ClaimArgs(True, False, frozenset({"a", "b"}), False, True))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_manual_reconcile_for_some_sources_cannot_build_or_upgrade(clock, db_state):
    result = _decide(clock, "manual_reconcile", db_state, summary=_summary(full=1), sources=("a",))
    assert result == (Eligibility(False, False), ClaimArgs(False, False, None, False, False))


@pytest.mark.parametrize("db_state", ["ok", "missing", "older"])
def test_manual_rebuild_takes_rebuild_requests_and_everything_full_scope(clock, db_state):
    result = _decide(clock, "manual_rebuild", db_state, summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_manual_rebuild_in_backoff_without_the_flag_claims_nothing_but_markers_on_a_usable_index(clock):
    status = _status(clock, full_wait=True)
    assert _decide(clock, "manual_rebuild", "ok", status=status)[1] == ClaimArgs(False, True, None, True, True)
    assert _decide(clock, "manual_rebuild", "missing", status=status)[1] == ClaimArgs(False, True, None, True, False)


def test_manual_index_only_ever_takes_markers_and_only_on_a_usable_index(clock):
    assert _decide(clock, "manual_index", "ok", summary=_summary(full=2, incremental=1)) == (
        Eligibility(False, True), ClaimArgs(False, False, None, False, True),
    )
    waiting = _status(clock, incremental_wait=True)
    assert _decide(clock, "manual_index", "ok", status=waiting) == (
        Eligibility(False, False), ClaimArgs(False, False, None, False, False),
    )
    for db_state in ("missing", "older"):
        assert _decide(clock, "manual_index", db_state)[0] == Eligibility(False, False)


# --- to_track_outcome ----------------------------------------------------------------------

def test_to_track_outcome_takes_full_scope_from_the_merged_work(run_result):
    result = run_result("succeeded")
    assert to_track_outcome(result, merged=MergedRequest("reconcile", "all", (), ())).full_scope is True
    assert to_track_outcome(result, merged=MergedRequest("rebuild", "all", (), ())).full_scope is True
    assert to_track_outcome(result, merged=MergedRequest("reconcile", "sources", ("a",), ())).full_scope is False
    assert to_track_outcome(result, merged=None).full_scope is False


def test_to_track_outcome_records_a_deferred_result_as_a_failure_keeping_its_reason(run_result):
    outcome = to_track_outcome(run_result("deferred", "schema_mismatch", message="why"), merged=None)
    assert (outcome.result, outcome.reason_code, outcome.message) == ("failed", "schema_mismatch", "why")


@pytest.mark.parametrize("name", ["succeeded", "completed_with_errors", "partial", "failed"])
def test_to_track_outcome_keeps_every_other_outcome_and_the_failed_sources(run_result, name):
    outcome = to_track_outcome(run_result(name, failed_sources=("x", "y")), merged=None)
    assert outcome.result == name
    assert outcome.failed_sources == ("x", "y")


# --- C16 outcome table --------------------------------------------------------------------

@pytest.fixture
def ran(run_result):
    def build(outcome, reason=None):
        return Stage("ran", run_result(outcome, reason))

    return build


NOT_NEEDED = Stage("not_needed")
BACKOFF = Stage("skipped_backoff")


def _unavailable(reason):
    return Stage("skipped_unavailable", reason=reason)


def test_row_1_a_failed_stage_wins_and_the_full_sync_reason_is_preferred(ran):
    assert combine("worker", ran("failed", "transaction_failed"), ran("succeeded")) == ("failed", "transaction_failed")
    assert combine("worker", ran("succeeded"), ran("failed", "transaction_failed")) == ("failed", "transaction_failed")
    assert combine("worker", ran("failed", "incomplete_run"), ran("failed", "transaction_failed")) == ("failed", "incomplete_run")


def test_row_2_partial_in_either_stage_makes_the_run_partial(ran):
    assert combine("worker", ran("succeeded"), ran("partial")) == ("partial", None)
    assert combine("worker", ran("partial"), ran("succeeded")) == ("partial", None)
    assert combine("worker", ran("completed_with_errors"), ran("partial")) == ("partial", None)


def test_row_2_does_not_outrank_row_1(ran):
    assert combine("worker", ran("partial"), ran("failed", "transaction_failed")) == ("failed", "transaction_failed")


def test_row_3_a_deferred_inside_the_lease_stays_deferred_with_its_reason(ran):
    assert combine("worker", ran("deferred", "no_index"), NOT_NEEDED) == ("deferred", "no_index")
    assert combine("manual_index", NOT_NEEDED, ran("deferred", "schema_mismatch")) == ("deferred", "schema_mismatch")


def test_row_4_an_unavailable_main_stage_defers_with_its_reason(ran):
    assert combine("manual_index", NOT_NEEDED, _unavailable("schema_newer")) == ("deferred", "schema_newer")
    assert combine("manual_reconcile", _unavailable("no_index"), ran("succeeded")) == ("deferred", "no_index")
    assert combine("manual_rebuild", _unavailable("schema_mismatch"), NOT_NEEDED) == ("deferred", "schema_mismatch")


def test_row_5_a_backed_off_main_stage_defers_with_backoff_even_if_the_other_stage_ran(ran):
    assert combine("manual_reconcile", BACKOFF, ran("succeeded")) == ("deferred", "backoff")
    assert combine("manual_index", NOT_NEEDED, BACKOFF) == ("deferred", "backoff")
    assert combine("manual_rebuild", BACKOFF, NOT_NEEDED) == ("deferred", "backoff")


def test_row_6_completed_with_errors(ran):
    assert combine("worker", ran("completed_with_errors"), ran("succeeded")) == ("completed_with_errors", None)
    assert combine("worker", NOT_NEEDED, ran("completed_with_errors")) == ("completed_with_errors", None)


def test_row_7_succeeded_even_if_a_worker_stage_was_backed_off(ran):
    assert combine("worker", BACKOFF, ran("succeeded")) == ("succeeded", None)
    assert combine("worker", ran("succeeded"), NOT_NEEDED) == ("succeeded", None)


def test_row_8_an_unavailable_stage_of_a_worker_defers_and_the_full_sync_reason_is_preferred():
    assert combine("worker", NOT_NEEDED, _unavailable("schema_newer")) == ("deferred", "schema_newer")
    assert combine("worker", _unavailable("no_index"), _unavailable("schema_mismatch")) == ("deferred", "no_index")


def test_row_9_when_every_needed_stage_is_backed_off_the_run_defers_with_backoff():
    assert combine("worker", BACKOFF, BACKOFF) == ("deferred", "backoff")
    assert combine("worker", BACKOFF, NOT_NEEDED) == ("deferred", "backoff")
    assert combine("worker", NOT_NEEDED, BACKOFF) == ("deferred", "backoff")


def test_row_10_nothing_to_do_is_a_success():
    assert combine("worker", NOT_NEEDED, NOT_NEEDED) == ("succeeded", None)
    assert combine("manual_index", NOT_NEEDED, NOT_NEEDED) == ("succeeded", None)


# --- RunRequest validation ----------------------------------------------------------------

@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": "nonsense"},
        {"kind": "worker", "ignore_backoff": True},
        {"kind": "manual_index", "ignore_backoff": True},
        {"kind": "manual_rebuild", "sources": ("a",)},
        {"kind": "manual_reconcile", "sources": ()},
        {"kind": "manual_reconcile", "token_id": "t"},
        {"kind": "worker", "wait_seconds": float("nan")},
        {"kind": "worker", "wait_seconds": -1},
    ],
)
def test_a_run_request_refuses_combinations_that_make_no_sense(kwargs):
    with pytest.raises(ValueError):
        RunRequest(**kwargs)


def test_valid_run_requests_are_accepted():
    RunRequest("worker", wait_seconds=10, token_id="abc")
    RunRequest("manual_reconcile", sources=("a",), ignore_backoff=True)
    RunRequest("manual_rebuild", ignore_backoff=True)
    RunRequest("manual_index", wait_seconds=1.5)
