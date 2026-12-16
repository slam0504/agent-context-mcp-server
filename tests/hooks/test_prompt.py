"""The UserPromptSubmit flow (Plan 4 Task 7): off / shadow / on behind one output gate. The index
is the real one from `indexed_project`; the Budget clock and the gate's exit are injected, so
deadlines are made by moving a clock, not by sleeping."""
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_context.hooks import entry, prompt
from agent_context.hooks.budget import DeadlineAbandoned
from agent_context.hooks.payload import HookCommon, UserPromptSubmit
from agent_context.hooks.sessions import claim_hint, session_dir, sessions_root
from agent_context.hooks.shadowlog import (
    SHADOW_RECORD_MAX_BYTES,
    read_shadow_records,
    shadow_dir,
    shadow_log_path,
)
from agent_context.ownership.slug import canonical_path
from agent_context.query.errors import DEADLINE_EXCEEDED, INDEX_UNAVAILABLE, QueryError
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.status import StatusFile, write_status
from agent_context.store import sync
from agent_context.runtime.worklog import log_event  # noqa: F401  (documents where worker.log lines come from)
from tests.hooks.prompt_support import (
    PROMPT, SESSION, Harness, hint_markers, notice_markers, set_local_mode, write_hint_config,
    hook_args, prompt_payload,
)
from tests.runtime.conftest import T0, FakeClock

HINT_PATH = "global-style.md"


@pytest.fixture
def ip(indexed_project):
    write_hint_config(indexed_project)
    return indexed_project


@pytest.fixture
def harness(ip, tmp_path):
    return Harness(ip, tmp_path)


def shadow_records(ip, day=T0.date()):
    return read_shadow_records(shadow_log_path(ip.layout, day))


def decisions(ip, day=T0.date()):
    return [r for r in shadow_records(ip, day).records if r["record_type"] == "decision"]


def make_unsynced(ip):
    write_marker(ip.layout, new_marker(
        canonical_path(ip.approved_dir / HINT_PATH, strict=False), reason="test", tool=None, clock=SYSTEM_CLOCK,
    ))


NOTICE = {"systemMessage": "agent-context index 尚未同步；本次未加入檢索提示。"}


def damage_index(ip, kind):
    for sidecar in ip.db_path.parent.glob(ip.db_path.name + "-*"):
        sidecar.unlink()
    if kind == "not_sqlite":
        ip.db_path.write_bytes(b"this is not a sqlite database" * 20)
        return
    # "pages_destroyed": the first page still carries the SQLite header, every later page is noise.
    data = ip.db_path.read_bytes()
    page_size = int.from_bytes(data[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    assert len(data) > page_size, "the index fits in one page, so nothing would be destroyed"
    ip.db_path.write_bytes(data[:page_size] + b"\xa5" * (len(data) - page_size))


def worker_log(ip) -> str:
    path = ip.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# --- off ----------------------------------------------------------------------------------

def test_off_wakes_when_due_and_creates_no_session_or_shadow_files(ip, harness):
    make_unsynced(ip)

    run = harness.run(mode="off")

    assert run.stdout == "" and run.gate.state == "abandoned"
    assert len(run.spawner.calls) == 1  # D17: the wake runs in every mode
    assert not sessions_root(ip.layout).exists() and not shadow_dir(ip.layout).exists()


def test_env_off_overrides_configured_on(ip, harness):
    run = harness.run(mode="on", env={"AGENT_CONTEXT_AUTO_HINT": "off"})

    assert run.stdout == "" and "abort: off" in run.log
    assert not sessions_root(ip.layout).exists() and not shadow_dir(ip.layout).exists()


def test_invalid_env_value_is_logged_and_ignored(ip, harness):
    run = harness.run(mode="on", env={"AGENT_CONTEXT_AUTO_HINT": "on"})

    assert HINT_PATH in run.context()
    assert "AGENT_CONTEXT_AUTO_HINT" in worker_log(ip)


# --- on: injection and dedup --------------------------------------------------------------

def test_on_injects_once_per_session_and_document(ip, harness):
    first = harness.run()
    second = harness.run()
    other_session = harness.run(session="session-2")

    assert f"approved-memory / {HINT_PATH}" in first.context()
    assert second.stdout == "" and "abort: no_hint" in second.log
    assert HINT_PATH in other_session.context()


def test_changed_content_is_hinted_again(ip, harness):
    assert harness.run().stdout != ""
    (ip.approved_dir / HINT_PATH).write_text(
        "---\nname: global-style\n---\nPrefer small reviewable commits, now with new advice.\n", encoding="utf-8",
    )
    assert sync.reconcile(ip.config).outcome == "succeeded"

    again = harness.run()

    assert HINT_PATH in again.context()
    assert len(hint_markers(ip.layout)) == 2  # the old and the new content hash


def add_numbered_docs(ip, count, token="zanzibar"):
    for n in range(count):
        ip.add_global_doc(f"zz-doc-{n}.md", f"{token} protocol note number {n}.\n")


def paths_in(context: str) -> set[str]:
    return {f"zz-doc-{n}.md" for n in range(10) if f"zz-doc-{n}.md" in context}


def test_fourth_eligible_document_is_hinted_after_the_first_three_were_seen(ip, harness):
    add_numbered_docs(ip, 5)

    first = paths_in(harness.run(prompt="zanzibar protocol").context())
    second = paths_in(harness.run(prompt="zanzibar protocol").context())

    assert len(first) == 3 and len(second) == 2  # eligibility before dedup, the cap after it
    assert first.isdisjoint(second) and len(first | second) == 5
    assert harness.run(prompt="zanzibar protocol").stdout == ""


def test_hint_that_does_not_fit_is_skipped_without_a_marker(ip, harness):
    long_stem = "q" * 200
    ip.add_global_doc(f"{long_stem}.md", "quokka quokka quokka quokka.\n")  # ranks first, far too long
    ip.add_global_doc("short-one.md", "quokka habitat notes with several extra words to rank below the first.\n")
    write_hint_config(ip, max_total_chars=400)

    shadow = harness.run(mode="shadow", prompt="quokka")
    assert [c["relative_path"] for c in decisions(ip)[0]["candidates"]][0].startswith("q" * 50), "premise: the long one ranks first"
    run = harness.run(prompt="quokka")

    assert "short-one.md" in run.context() and long_stem not in run.context()
    assert len(hint_markers(ip.layout)) == 1
    assert shadow.stdout == ""


# --- shadow -------------------------------------------------------------------------------

def test_shadow_prints_nothing_creates_no_sessions_dir_and_logs(ip, harness):
    run = harness.run(mode="shadow")

    assert run.stdout == "" and "abort: shadow" in run.log
    assert not sessions_root(ip.layout).exists()
    result = shadow_records(ip)
    begin, decision = result.records
    assert begin["record_type"] == "begin" and decision["record_type"] == "decision"
    assert begin["invocation_id"] == decision["invocation_id"] and result.unmatched_begins == 0
    assert decision["session_hash"] == hashlib.sha256(SESSION.encode()).hexdigest()
    assert decision["prompt_sha256"] == hashlib.sha256(PROMPT.encode()).hexdigest()
    assert decision["would_inject"] is True and decision["dedup_applied"] is False
    assert decision["hint_version"] == "t-permissive" and decision["ranker_version"]
    accepted = [c for c in decision["candidates"] if c["accepted"]]
    assert accepted[0]["relative_path"] == HINT_PATH and accepted[0]["score_breakdown"]
    assert SESSION not in shadow_log_path(ip.layout, T0.date()).read_text(encoding="utf-8")


def test_shadow_does_not_touch_an_existing_session_dir(ip, harness):
    claim_hint(ip.layout, SESSION, "k").keep()
    directory = session_dir(ip.layout, SESSION)
    old = (T0 - timedelta(days=3)).timestamp()
    for path in (directory, directory / "hints"):
        os.utime(path, (old, old))
    before = [(p.name, p.stat().st_mtime_ns) for p in (directory, directory / "hints", *(directory / "hints").iterdir())]

    harness.run(mode="shadow")

    after = [(p.name, p.stat().st_mtime_ns) for p in (directory, directory / "hints", *(directory / "hints").iterdir())]
    assert after == before


def test_on_touches_an_existing_session_dir(ip, harness):
    claim_hint(ip.layout, SESSION, "k").keep()
    directory = session_dir(ip.layout, SESSION)
    old = (T0 - timedelta(days=3)).timestamp()
    os.utime(directory, (old, old))

    harness.run(mode="on", clock=FakeClock(T0))  # D12 utime: the session stays alive

    assert directory.stat().st_mtime == pytest.approx(T0.timestamp(), abs=1)


def test_shadow_then_on_still_hints_in_the_same_session(ip, harness):
    harness.run(mode="shadow")

    assert HINT_PATH in harness.run(mode="on").context()


def test_shadow_not_clean_logs_would_notify_without_marker(ip, harness):
    make_unsynced(ip)

    run = harness.run(mode="shadow")

    assert run.stdout == "" and not sessions_root(ip.layout).exists()
    decision = decisions(ip)[0]
    assert decision["would_notify"] is True and decision["observed_state"] == "requested"


def test_prompt_text_is_logged_only_when_enabled(ip, harness):
    text = "reviewable commits SECRET-MARKER-123"
    harness.run(mode="shadow", prompt=text)
    assert "prompt_text" not in decisions(ip)[0]
    assert "SECRET-MARKER-123" not in shadow_log_path(ip.layout, T0.date()).read_text(encoding="utf-8")
    assert "SECRET-MARKER-123" not in worker_log(ip)

    harness.run(mode="shadow", prompt=text, log_prompt_text=True)

    assert decisions(ip)[1]["prompt_text"] == text
    assert "SECRET-MARKER-123" not in worker_log(ip)


def test_begin_and_decision_across_utc_midnight_stay_in_the_begin_day_file(ip, harness, monkeypatch):
    start = datetime(2026, 10, 8, 23, 59, 59, 900_000, tzinfo=timezone.utc)
    clock = FakeClock(start)
    real = prompt.eligible_hints

    def crossing(results, cfg):
        clock.advance(1.0)  # past midnight between begin and decision
        return real(results, cfg)

    monkeypatch.setattr(prompt, "eligible_hints", crossing)

    harness.run(mode="shadow", clock=clock)

    day = start.date()
    result = read_shadow_records(shadow_log_path(ip.layout, day))
    assert [r["record_type"] for r in result.records] == ["begin", "decision"] and result.unmatched_begins == 0
    assert not shadow_log_path(ip.layout, day + timedelta(days=1)).exists()


def test_shadow_search_exception_writes_a_decision_with_the_skip_reason(ip, harness, monkeypatch):
    monkeypatch.setattr("agent_context.query.engine.search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    run = harness.run(mode="shadow")

    assert run.stdout == ""
    result = shadow_records(ip)
    assert result.unmatched_begins == 0 and decisions(ip)[0]["skip_reason"] == "error:RuntimeError"


# --- notices ------------------------------------------------------------------------------

def test_not_clean_on_notifies_once_per_notice_key(ip, harness):
    make_unsynced(ip)

    first = harness.run()
    second = harness.run()
    other_session = harness.run(session="session-2")

    assert first.json() == {"systemMessage": "agent-context index 尚未同步；本次未加入檢索提示。"}
    assert second.stdout == "" and "abort: notice_seen" in second.log
    assert other_session.json().keys() == {"systemMessage"}
    assert len(notice_markers(ip.layout)) == 1


def test_notice_after_deadline_prints_nothing_and_releases_its_marker(ip, harness, monkeypatch):
    make_unsynced(ip)
    budget = harness.budget()
    real = prompt.render_notice_json

    def late():
        harness.set_remaining(budget, -1)
        return real()

    monkeypatch.setattr(prompt, "render_notice_json", late)

    run = harness.run(budget=budget)

    assert run.stdout == "" and notice_markers(ip.layout) == []
    assert any("commit refused after the deadline" in line for line in run.log)


def test_unavailable_index_notifies_in_on_mode(ip, harness):
    from dataclasses import replace

    ip.config = replace(ip.config, local=replace(ip.config.local, db_path=ip.layout.root / "absent.db"))

    run = harness.run()

    assert run.json().keys() == {"systemMessage"}


def test_damaged_index_notifies_in_on_mode(ip, harness):
    damage_index(ip, "not_sqlite")

    run = harness.run()

    assert run.json() == NOTICE and len(notice_markers(ip.layout)) == 1


def test_adopt_refused_for_a_notice_releases_the_marker(ip, harness):
    make_unsynced(ip)

    run = harness.run(gate_hook=lambda gate: gate.abort("watchdog"))

    assert run.stdout == "" and notice_markers(ip.layout) == []


# --- skip rules ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("ab", "skip:short_prompt"),
        ("", "skip:short_prompt"),  # a missing or non-string prompt decodes to ""
        ("　 \n\t ", "skip:short_prompt"),
        ("/review the diff", "skip:slash_command"),
        ("   /compact", "skip:slash_command"),
        ("/plugin:command", "skip:slash_command"),
        ("/tmp 這是什麼", "skip:slash_command"),  # accepted residual risk (R7): looks like a command
    ],
)
def test_short_prompt_and_slash_command_skip_the_search(ip, harness, monkeypatch, text, reason):
    def forbidden(*args, **kwargs):
        raise AssertionError("must not be reached")

    monkeypatch.setattr("agent_context.query.engine.search", forbidden)
    monkeypatch.setattr(prompt, "observe", forbidden)

    run = harness.run(prompt=text)

    assert run.stdout == "" and f"abort: {reason}" in run.log


def test_a_multi_segment_absolute_path_is_not_a_slash_command(ip, harness, monkeypatch):
    seen = []
    monkeypatch.setattr(
        "agent_context.query.engine.search", lambda *a, **k: seen.append(a) or (_ for _ in ()).throw(QueryError(INDEX_UNAVAILABLE, "x")),
    )

    harness.run(prompt="/Users/someone/project/file.py what does this do")

    assert len(seen) == 1


def test_relative_or_missing_cwd_searches_global_only(ip, harness, monkeypatch):
    from agent_context.query import context as query_context

    seen = []
    real = query_context.resolve_project_context

    def spy(*, cwd, project, overrides):
        seen.append(cwd)
        return real(cwd=cwd, project=project, overrides=overrides)

    monkeypatch.setattr(query_context, "resolve_project_context", spy)

    run = harness.run(cwd=None)

    assert seen == [None] and HINT_PATH in run.context()
    assert entry._cwd_of("relative/dir") is None and entry._cwd_of(None) is None  # never the process cwd
    assert str(entry._cwd_of("/abs/dir")) == "/abs/dir"


def test_on_without_a_session_id_aborts_without_markers(ip, harness):
    run = harness.run(session="")

    assert run.stdout == "" and "abort: no_session_id" in run.log
    assert not sessions_root(ip.layout).exists()


# --- deadline checkpoints -----------------------------------------------------------------

@pytest.mark.parametrize("stage", ["wake", "observe", "search"])
def test_each_checkpoint_skips_with_its_stage_name(ip, harness, monkeypatch, stage):
    budget = harness.budget()
    if stage == "wake":
        make_unsynced(ip)
        harness.set_remaining(budget, prompt.WAKE_MIN_MS - 1)
    elif stage == "observe":
        monkeypatch.setattr(prompt, "wake_if_pending", lambda *a, **k: harness.set_remaining(budget, prompt.OBSERVE_MIN_MS - 1))
    else:
        real_observe = prompt.observe

        def slow_observe(*args, **kwargs):
            result = real_observe(*args, **kwargs)
            harness.set_remaining(budget, prompt.SEARCH_MIN_MS - 1)
            return result

        monkeypatch.setattr(prompt, "observe", slow_observe)

    run = harness.run(mode="shadow", budget=budget)

    assert run.stdout == ""
    if stage == "wake":
        assert "deadline:wake" in worker_log(ip) and run.spawner.calls == []
        expected = "deadline:observe"  # the same low budget stops the next stage too
    else:
        expected = f"deadline:{stage}"
    assert f"abort: {expected}" in run.log and decisions(ip)[0]["skip_reason"] == expected


# --- claims, abort and commit --------------------------------------------------------------

def test_deadline_after_claim_releases_markers_and_prints_nothing(ip, harness):
    # The watchdog (here: an abort) revokes the gate; adopt() then refuses the fresh claim and
    # the caller must release it itself.
    run = harness.run(gate_hook=lambda gate: gate.abort("watchdog"))

    assert run.stdout == "" and hint_markers(ip.layout) == []
    assert any("abort: watchdog" == line for line in run.log)


def test_adopt_refusal_raises_deadline_abandoned_after_releasing(ip, tmp_path):
    from agent_context.hooks.budget import Budget, OutputGate

    claim = claim_hint(ip.layout, SESSION, "k")
    gate = OutputGate(Budget(1000, start=0.0, now=lambda: 0.0), os.open(os.devnull, os.O_WRONLY), log=lambda m: None)
    gate.abort("x")

    with pytest.raises(DeadlineAbandoned):
        prompt._adopt_or_abandon(gate, claim)
    assert claim.closed and hint_markers(ip.layout) == []


def test_exception_after_claim_before_deadline_removes_marker(ip, harness, monkeypatch):
    real = prompt.assemble_context

    def broken(sections):
        assert len(hint_markers(ip.layout)) == 1  # claimed and adopted already
        raise RuntimeError("assemble failed")

    monkeypatch.setattr(prompt, "assemble_context", broken)
    failed = harness.run()
    assert failed.stdout == "" and hint_markers(ip.layout) == []
    assert any("error:RuntimeError" in line for line in failed.log)

    monkeypatch.setattr(prompt, "assemble_context", real)
    assert HINT_PATH in harness.run().context()  # the same session hints the same document again


def test_successful_commit_keeps_markers(ip, harness):
    run = harness.run()

    assert run.stdout != "" and run.gate.state == "done"
    assert len(hint_markers(ip.layout)) == 1


def test_commit_after_expiry_removes_markers(ip, harness, monkeypatch):
    budget = harness.budget()
    real = prompt.assemble_context

    def late(sections):
        harness.set_remaining(budget, -1)
        return real(sections)

    monkeypatch.setattr(prompt, "assemble_context", late)

    run = harness.run(budget=budget)

    assert run.stdout == "" and hint_markers(ip.layout) == []
    assert any("commit refused after the deadline" in line for line in run.log)


def test_query_deadline_exceeded_prints_nothing(ip, harness, monkeypatch):
    def slow(*args, **kwargs):
        raise QueryError(DEADLINE_EXCEEDED, "deadline exceeded")

    monkeypatch.setattr("agent_context.query.engine.search", slow)

    run = harness.run()

    assert run.stdout == "" and f"abort: query:{DEADLINE_EXCEEDED}" in run.log and hint_markers(ip.layout) == []


def test_search_exception_prints_nothing_and_logs_skip_reason(ip, harness, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("agent_context.query.engine.search", boom)

    run = harness.run()

    assert run.stdout == "" and "abort: error:RuntimeError" in run.log
    assert "error:RuntimeError" in worker_log(ip) and "boom" in worker_log(ip)


def test_missing_hint_config_aborts_with_a_logged_reason_instead_of_crashing(ip, harness):
    (ip.config_dir / "auto-hint.yaml").unlink()

    run = harness.run()

    assert run.stdout == "" and any(line.startswith("abort: error:") for line in run.log)
    assert "auto-hint.yaml" in worker_log(ip)


def test_output_is_one_json_object_never_both_keys(ip, harness):
    inject = harness.run().json()
    make_unsynced(ip)
    notice = harness.run(session="session-2").json()

    assert set(inject) == {"hookSpecificOutput"} and set(notice) == {"systemMessage"}
    assert set(inject["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert str(ip.approved_dir) not in inject["hookSpecificOutput"]["additionalContext"]  # no absolute paths


# --- a slow reader on a real process ------------------------------------------------------

def test_slow_stdout_reader_receives_one_complete_json(ip, tmp_path, child_env):
    import time

    set_local_mode(ip, "on")
    process = subprocess.Popen(
        [sys.executable, "-m", "agent_context.cli", "hook", *hook_args(ip)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_env,
    )
    try:
        process.stdin.write(prompt_payload())
        process.stdin.close()
        time.sleep(0.5)  # the parent reads late; the output is far below the pipe capacity
        stdout = process.stdout.read()
        process.wait(timeout=30)
        stderr = process.stderr.read().decode()
    finally:
        for stream in (process.stdout, process.stderr):
            stream.close()
        if process.poll() is None:
            process.kill()
            process.wait()

    assert process.returncode == 0, stderr
    if stdout:  # blank is allowed when the 300 ms budget ran out on a slow machine; half a document is not
        assert set(json.loads(stdout)) == {"hookSpecificOutput"}


# --- a damaged index through the real CLI -------------------------------------------------

@pytest.mark.parametrize("mode", ["off", "shadow", "on"])
@pytest.mark.parametrize("kind", ["not_sqlite", "pages_destroyed"])
def test_user_prompt_submit_on_a_damaged_index_exits_zero_with_blank_or_one_legal_json(kind, mode, ip, child_env):
    damage_index(ip, kind)
    set_local_mode(ip, mode)

    done = subprocess.run(
        [sys.executable, "-m", "agent_context.cli", "hook", *hook_args(ip)], input=prompt_payload(),
        capture_output=True, env=child_env, timeout=60, check=False,
    )

    assert done.returncode == 0, done.stderr
    if mode != "on":
        assert done.stdout == b""
    elif done.stdout:  # blank is allowed: the 300 ms budget ran out, or the query failed on the damage
        output = json.loads(done.stdout)
        if kind == "not_sqlite":
            assert output == NOTICE  # a file that is not an index never yields a hint
        else:
            if output != NOTICE:  # the only other legal document (Global Constraints): keys, event name, text
                assert set(output) == {"hookSpecificOutput"}
                hint = output["hookSpecificOutput"]
                assert set(hint) == {"hookEventName", "additionalContext"}
                assert hint["hookEventName"] == "UserPromptSubmit"
                assert isinstance(hint["additionalContext"], str)


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats(
    ip, harness, monkeypatch,
):
    _record_data_source(
        "ACP35_S04_1",
        "tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats",
        "fake",
        "22+ synthetic documents with realistic long relative paths in tmp_path index exercising UserPromptSubmit shadow mode with 20 candidates, untouched accepted 7-feature score_breakdown, oversized prompt_text _fit truncation under 8192B, and running/requested non-clean states",
    )
    # Build 22 matching documents at ip.approved_dir top level (approved_memory uses include_globs=["*.md"])
    # with realistic long filenames (69-200 chars, <= macOS NAME_MAX=255):
    # 1 oversized eligible doc (too_long), 14 normal eligible docs (3 accepted + 11 max_hints),
    # and 7 low-coverage docs (coverage).
    long_stem = "zz-long-" + ("x" * 235)
    long_desc = "zanzibar protocol " + ("d " * 90)
    (ip.approved_dir / f"{long_stem}.md").write_text(
        f"---\nname: {long_stem}\ndescription: {long_desc}\n---\n" + ("zanzibar protocol " * 17) + "\n",
        encoding="utf-8",
    )
    for n in range(14):
        stem = f"zz-doc-{n:02d}-detailed-reference-guide-for-auto-hint-calibration-notes"
        (ip.approved_dir / f"{stem}.md").write_text(
            f"---\nname: {stem}\n---\nzanzibar protocol note number {n}.\n",
            encoding="utf-8",
        )
    for n in range(7):
        stem = f"zz-cov-{n:02d}-partial-coverage-guidance-for-auto-hint-calibration-notes"
        (ip.approved_dir / f"{stem}.md").write_text(
            f"---\nname: {stem}\n---\nzanzibar partial match {n}.\n",
            encoding="utf-8",
        )
    assert sync.reconcile(ip.config).outcome == "succeeded"

    write_hint_config(ip, search_limit=20, max_hints=3, min_coverage=0.6, max_total_chars=940)

    captured_results = {}
    real_search = prompt._search

    def capture_search(*args, **kwargs):
        response = real_search(*args, **kwargs)
        for r in response.results:
            captured_results[(r.source_root_id, r.relative_path)] = r
        return response

    monkeypatch.setattr(prompt, "_search", capture_search)

    # (a) 20 candidates with realistic long paths + full accepted score_breakdown fit in (4096, 8192] without truncation.
    run_normal = harness.run(mode="shadow", prompt="zanzibar protocol")
    assert run_normal.stdout == ""

    log_file = shadow_log_path(ip.layout, T0.date())
    decision_lines = [
        line for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("record_type") == "decision"
    ]
    assert len(decision_lines) == 1
    raw_len = len(decision_lines[0].encode("utf-8"))
    # AC-ASSERT: ACP35_S04_1 20-candidate shadow decision stays <= 8192 bytes with untouched accepted 7-feature score_breakdown, slimmed rejected candidates, and pre-truncation top-level stats
    decision = json.loads(decision_lines[0])
    assert len(decision["candidates"]) > 0
    assert decision["truncated"] is False
    assert len(decision["candidates"]) == 20
    assert all(len(c["relative_path"]) >= 65 for c in decision["candidates"])

    accepted = [c for c in decision["candidates"] if c["accepted"]]
    rejected = [c for c in decision["candidates"] if not c["accepted"]]
    assert len(accepted) == 3
    assert len(rejected) == 17
    expected_features = {
        "bm25", "coverage", "authority", "current_project",
        "weak_signal", "recency", "checkbox_progress",
    }
    for c in accepted:
        sb = c["score_breakdown"]
        assert isinstance(sb, dict)
        assert set(sb) == expected_features
        for detail in sb.values():
            assert isinstance(detail, dict)
            assert set(detail) == {"raw", "normalized", "weight"}
        raw_result = captured_results[(c["source_root_id"], c["relative_path"])]
        assert sb == raw_result.score_breakdown
        weighted_sum = sum(d["normalized"] * d["weight"] for d in sb.values())
        assert weighted_sum == pytest.approx(raw_result.score)
    for c in rejected:
        assert "score_breakdown" not in c
        assert isinstance(c["source_root_id"], str) and c["source_root_id"]
        assert isinstance(c["relative_path"], str) and c["relative_path"]
        assert c["accepted"] is False
        assert isinstance(c["reject_reason"], str) and c["reject_reason"]
        assert isinstance(c["score"], (int, float))
        assert isinstance(c["coverage"], (int, float))
    assert len({c["reject_reason"] for c in rejected}) >= 2
    assert SHADOW_RECORD_MAX_BYTES == 8192
    assert 4096 < raw_len <= SHADOW_RECORD_MAX_BYTES

    expected_accepted_sources = [f"{c['source_root_id']}/{c['relative_path']}" for c in accepted]
    expected_rejection_reasons = dict(Counter(c["reject_reason"] for c in rejected))
    assert decision["candidate_total"] == 20
    assert decision["accepted_sources"] == expected_accepted_sources
    assert decision["rejection_reasons"] == expected_rejection_reasons
    assert sum(decision["rejection_reasons"].values()) == 17

    # (b) Oversized prompt_text (> 10,000 chars) triggers shadowlog._fit truncation under 8192B while preserving top-level stats.
    oversized_prompt = "zanzibar protocol " + ("a " * 5000)
    assert len(oversized_prompt) > 10_000
    run_truncated = harness.run(mode="shadow", prompt=oversized_prompt, log_prompt_text=True)
    assert run_truncated.stdout == ""

    decision_lines_b = [
        line for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("record_type") == "decision"
    ]
    assert len(decision_lines_b) == 2
    assert len(decision_lines_b[-1].encode("utf-8")) <= SHADOW_RECORD_MAX_BYTES
    decision2 = json.loads(decision_lines_b[-1])
    assert decision2["truncated"] is True
    assert "prompt_text" not in decision2
    assert decision2["candidate_total"] == 20
    assert decision2["accepted_sources"] == expected_accepted_sources
    assert decision2["rejection_reasons"] == expected_rejection_reasons
    assert sum(decision2["rejection_reasons"].values()) == 17

    # (c) Non-clean sync states (requested / running) stay non-searching.
    make_unsynced(ip)
    run_requested = harness.run(mode="shadow", prompt="zanzibar protocol")
    assert run_requested.stdout == ""
    dec_requested = decisions(ip)[-1]
    assert dec_requested["would_notify"] is True
    assert dec_requested["would_inject"] is False
    assert dec_requested["observed_state"] == "requested"
    assert dec_requested["candidates"] == []
    assert dec_requested["candidate_total"] == 0
    assert dec_requested["accepted_sources"] == []
    assert dec_requested["rejection_reasons"] == {}

    running_status = replace(
        StatusFile.initial(),
        run_id="r-shadow-running",
        state="running",
        operation="reconcile",
        started_at=T0,
        heartbeat_at=T0,
    )
    write_status(ip.layout, running_status)
    run_running = harness.run(mode="shadow", prompt="zanzibar protocol")
    assert run_running.stdout == ""
    dec_running = decisions(ip)[-1]
    assert dec_running["would_notify"] is True
    assert dec_running["would_inject"] is False
    assert dec_running["observed_state"] == "running"
    assert dec_running["candidates"] == []
    assert dec_running["candidate_total"] == 0
    assert dec_running["accepted_sources"] == []
    assert dec_running["rejection_reasons"] == {}
