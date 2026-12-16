"""D14 shadow log: per-day append-only files, detectable loss, retention pruning."""
import os
import stat
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_context.hooks import shadowlog
from agent_context.hooks.shadowlog import (
    SHADOW_DAILY_CAP_BYTES,
    SHADOW_RECORD_MAX_BYTES,
    append_shadow_record,
    prune_shadow_logs,
    read_shadow_records,
    shadow_dir,
    shadow_log_path,
)
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.worklog import LOG_NAME

DAY = date(2026, 11, 20)
SRC = str(Path(__file__).resolve().parents[2] / "src")
PROCESSES = 8
PER_PROCESS = 200


@pytest.fixture
def layout(tmp_path):
    return StateLayout(tmp_path / "state")


def _log_text(layout):
    path = layout.logs_dir / LOG_NAME
    return path.read_text(encoding="utf-8") if path.exists() else ""


_CHILD = """
import sys
from datetime import date
from pathlib import Path
from agent_context.hooks.shadowlog import append_shadow_record
from agent_context.runtime.statefiles import StateLayout
state, index, count = StateLayout(Path(sys.argv[1])), sys.argv[2], int(sys.argv[3])
print("ready", flush=True)
sys.stdin.readline()
for n in range(count):
    append_shadow_record(
        state, {"record_type": "decision", "invocation_id": f"{index}-{n}", "pad": "x" * 200}, day=date(2026, 11, 20),
    )
"""


def test_concurrent_appends_keep_every_record_on_its_own_line(tmp_path, layout):
    # corrupt_lines == 0 relies on one write() call not interleaving on the local filesystem (APFS).
    children = [
        subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(layout.root), str(i), str(PER_PROCESS)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=os.environ | {"PYTHONPATH": SRC},
        )
        for i in range(PROCESSES)
    ]
    try:
        for child in children:
            assert child.stdout.readline().strip() == "ready"  # every child is up before any starts
        for child in children:
            child.stdin.write("go\n")
            child.stdin.close()
        for child in children:
            assert child.wait(timeout=120) == 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
            for pipe in (child.stdin, child.stdout):
                if pipe is not None:
                    pipe.close()

    result = read_shadow_records(shadow_log_path(layout, DAY))
    assert len(result.records) == PROCESSES * PER_PROCESS
    assert result.corrupt_lines == 0
    assert len({r["invocation_id"] for r in result.records}) == PROCESSES * PER_PROCESS


def test_records_go_to_the_given_day_file_and_no_file_is_renamed(tmp_path, layout):
    before, after = date(2026, 11, 20), date(2026, 11, 21)
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "a"}, day=before)
    inode = os.stat(shadow_log_path(layout, before)).st_ino
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "b"}, day=after)

    assert sorted(p.name for p in shadow_dir(layout).iterdir()) == [
        "shadow-20261120.jsonl", "shadow-20261121.jsonl",
    ]
    assert os.stat(shadow_log_path(layout, before)).st_ino == inode
    assert [r["invocation_id"] for r in read_shadow_records(shadow_log_path(layout, before)).records] == ["a"]
    assert [r["invocation_id"] for r in read_shadow_records(shadow_log_path(layout, after)).records] == ["b"]


def test_writer_holding_an_older_day_fd_still_lands_in_a_visible_file(tmp_path, layout, monkeypatch):
    yesterday = date(2026, 11, 20)
    now = datetime(2026, 11, 21, 0, 0, 1, tzinfo=timezone.utc)
    real_write = os.write
    pruned: list[int] = []

    def prune_then_write(fd, data):
        pruned.append(prune_shadow_logs(layout, now=now))  # runs while the writer holds yesterday's fd
        return real_write(fd, data)

    monkeypatch.setattr(shadowlog.os, "write", prune_then_write)
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "held"}, day=yesterday)
    monkeypatch.undo()

    assert pruned == [0]
    assert [r["invocation_id"] for r in read_shadow_records(shadow_log_path(layout, yesterday)).records] == ["held"]


def test_short_writes_are_completed_by_the_loop(tmp_path, layout, monkeypatch):
    real_write = os.write
    calls: list[int] = []

    def short(fd, data):
        calls.append(1)
        return real_write(fd, bytes(data[:100]))

    monkeypatch.setattr(shadowlog.os, "write", short)
    record = {"record_type": "decision", "invocation_id": "x", "pad": "y" * 500}
    append_shadow_record(layout, record, day=DAY)
    monkeypatch.undo()

    result = read_shadow_records(shadow_log_path(layout, DAY))
    assert result.records == (record,) and result.corrupt_lines == 0
    assert len(calls) > 1


def test_short_write_interleaved_with_another_record_corrupts_only_itself(tmp_path, layout, monkeypatch):
    real_write = os.write
    path = shadow_log_path(layout, DAY)
    other = {"record_type": "decision", "invocation_id": "other"}
    state = {"first": True}

    def interleave(fd, data):
        if not state["first"]:
            return real_write(fd, data)
        state["first"] = False
        written = real_write(fd, bytes(data[:100]))
        other_fd = os.open(path, os.O_WRONLY | os.O_APPEND)
        try:
            real_write(other_fd, shadowlog._encode(other))
        finally:
            os.close(other_fd)
        return written

    monkeypatch.setattr(shadowlog.os, "write", interleave)
    append_shadow_record(layout, {"record_type": "decision", "invocation_id": "split", "pad": "z" * 500}, day=DAY)
    monkeypatch.undo()

    result = read_shadow_records(path)
    assert [r["invocation_id"] for r in result.records] == ["other"]
    assert result.corrupt_lines == 2  # the split record's head and its tail, nothing else


def test_daily_cap_skips_the_write_and_leaves_an_overflow_marker(tmp_path, layout):
    shadow_dir(layout).mkdir(parents=True)
    path = shadow_log_path(layout, DAY)
    path.write_bytes(b"\n" * SHADOW_DAILY_CAP_BYTES)

    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "late"}, day=DAY)

    assert path.stat().st_size == SHADOW_DAILY_CAP_BYTES
    marker = shadow_dir(layout) / "shadow-20261120.overflow"
    assert marker.exists() and marker.stat().st_size == 0
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert read_shadow_records(path).overflowed is True


def test_begin_without_decision_is_counted_as_unmatched(tmp_path, layout):
    for rtype, ident in (("begin", "a"), ("decision", "a"), ("begin", "b")):
        append_shadow_record(layout, {"record_type": rtype, "invocation_id": ident}, day=DAY)
    path = shadow_log_path(layout, DAY)
    with open(path, "ab") as handle:
        handle.write(b"\n[1, 2]\n\nnot json\n")

    result = read_shadow_records(path)

    assert result.unmatched_begins == 1
    assert result.corrupt_lines == 2  # a JSON array is not a record; blank lines are skipped
    assert len(result.records) == 3
    assert result.overflowed is False


def test_oversized_record_is_shrunk_and_marked_truncated(tmp_path, layout):
    candidates = [{"path": f"doc-{i}.md", "pad": "c" * 100} for i in range(100)]
    record = {"record_type": "decision", "invocation_id": "big", "candidates": candidates, "truncated": False}
    append_shadow_record(layout, record, day=DAY)

    (stored,) = read_shadow_records(shadow_log_path(layout, DAY)).records
    assert stored["truncated"] is True
    assert 0 < len(stored["candidates"]) < 100
    assert stored["candidates"] == candidates[: len(stored["candidates"])]
    assert shadow_log_path(layout, DAY).stat().st_size <= SHADOW_RECORD_MAX_BYTES

    huge = {"record_type": "decision", "invocation_id": "text", "candidates": [], "prompt_text": "p" * 10_000}
    append_shadow_record(layout, huge, day=DAY)
    stored = read_shadow_records(shadow_log_path(layout, DAY)).records[-1]
    assert stored["invocation_id"] == "text" and stored["truncated"] is True and "prompt_text" not in stored

    unfittable = {"record_type": "decision", "invocation_id": "u", "other": "o" * 10_000}
    size = shadow_log_path(layout, DAY).stat().st_size
    append_shadow_record(layout, unfittable, day=DAY)
    assert shadow_log_path(layout, DAY).stat().st_size == size
    assert "exceeds the size limit" in _log_text(layout)


def test_write_failure_is_logged_not_raised(tmp_path, layout, monkeypatch):
    real_write = os.write

    def failing(fd, data):
        if bytes(data[:1]) == b"\n":
            raise OSError(28, "No space left on device")
        return real_write(fd, data)

    monkeypatch.setattr(shadowlog.os, "write", failing)
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "a"}, day=DAY)
    monkeypatch.undo()

    assert read_shadow_records(shadow_log_path(layout, DAY)).records == ()
    assert "shadow log: append failed" in _log_text(layout)


def test_fifo_in_place_of_the_log_does_not_block(tmp_path, layout):
    shadow_dir(layout).mkdir(parents=True)
    os.mkfifo(shadow_log_path(layout, DAY))

    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "a"}, day=DAY)

    assert "shadow log: append failed" in _log_text(layout)


def test_shadow_log_permissions(tmp_path, layout):
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "a"}, day=DAY)

    assert stat.S_IMODE(shadow_dir(layout).stat().st_mode) == 0o700
    assert stat.S_IMODE(shadow_log_path(layout, DAY).stat().st_mode) == 0o600


def test_prune_removes_only_files_past_retention(tmp_path, layout):
    directory = shadow_dir(layout)
    directory.mkdir(parents=True)
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    cutoff = now.date() - timedelta(days=14)
    names = {
        "expired_jsonl": f"shadow-{cutoff - timedelta(days=1):%Y%m%d}.jsonl",
        "expired_overflow": f"shadow-{cutoff - timedelta(days=1):%Y%m%d}.overflow",
        "boundary": f"shadow-{cutoff:%Y%m%d}.jsonl",
        "recent": f"shadow-{now.date():%Y%m%d}.jsonl",
        "bad_date": "shadow-20261399.jsonl",
        "bad_shape": "shadow-2026112.jsonl",
        "suffix": "shadow-20200101.jsonl.bak",
        "other": "notes.txt",
    }
    for name in names.values():
        (directory / name).write_text("x", encoding="utf-8")

    removed = prune_shadow_logs(layout, now=now)

    assert removed == 2
    assert sorted(p.name for p in directory.iterdir()) == sorted(
        names[k] for k in ("boundary", "recent", "bad_date", "bad_shape", "suffix", "other")
    )
    assert prune_shadow_logs(StateLayout(tmp_path / "missing"), now=now) == 0


def _mixed(accepted_at, total=60, pad=160):
    return [
        {"path": f"doc-{i}.md", "accepted": i in accepted_at, "pad": "c" * pad} for i in range(total)
    ]


def test_truncation_drops_rejected_candidates_before_accepted_ones(tmp_path, layout):
    accepted_at = {0, 3, 45, 58}  # accepted entries ranked far beyond what 8192 bytes would keep by tail order
    candidates = _mixed(accepted_at)
    record = {"record_type": "decision", "invocation_id": "mix", "candidates": candidates}
    append_shadow_record(layout, record, day=DAY)

    (stored,) = read_shadow_records(shadow_log_path(layout, DAY)).records
    assert stored["truncated"] is True
    kept = stored["candidates"]
    assert [c["path"] for c in kept if c["accepted"]] == [candidates[i]["path"] for i in sorted(accepted_at)]
    assert len(kept) < len(candidates)
    # rejected ones are dropped from the tail: the survivors are the first rejected entries, in order
    rejected_kept = [c["path"] for c in kept if not c["accepted"]]
    assert rejected_kept == [c["path"] for c in candidates if not c["accepted"]][: len(rejected_kept)]
    assert shadow_log_path(layout, DAY).stat().st_size <= SHADOW_RECORD_MAX_BYTES


def test_truncation_removes_prompt_text_before_any_accepted_candidate(tmp_path, layout):
    accepted_at = set(range(0, 60, 6))
    record = {
        "record_type": "decision", "invocation_id": "txt", "candidates": _mixed(accepted_at, pad=80),
        "prompt_text": "p" * 7800,
    }
    append_shadow_record(layout, record, day=DAY)

    (stored,) = read_shadow_records(shadow_log_path(layout, DAY)).records
    assert stored["truncated"] is True and "prompt_text" not in stored
    assert [c["accepted"] for c in stored["candidates"]].count(True) == len(accepted_at)


def test_accepted_candidates_are_dropped_last_from_the_tail(tmp_path, layout):
    candidates = _mixed(set(range(60)))  # everything accepted: only the final stage can shrink
    append_shadow_record(layout, {"record_type": "decision", "invocation_id": "acc", "candidates": candidates}, day=DAY)

    (stored,) = read_shadow_records(shadow_log_path(layout, DAY)).records
    assert stored["truncated"] is True
    assert 0 < len(stored["candidates"]) < 60
    assert stored["candidates"] == candidates[: len(stored["candidates"])]


def test_write_that_makes_no_progress_is_logged_instead_of_hanging(tmp_path, layout, monkeypatch):
    real_write = os.write
    calls: list[int] = []

    def stuck(fd, data):
        calls.append(1)
        return 0 if len(calls) == 1 else real_write(fd, data)  # only the shadow write stalls; the log_event write works

    monkeypatch.setattr(shadowlog.os, "write", stuck)
    append_shadow_record(layout, {"record_type": "begin", "invocation_id": "z"}, day=DAY)
    monkeypatch.undo()

    assert "append failed" in _log_text(layout) and "no progress" in _log_text(layout)
    assert len(calls) >= 2 and read_shadow_records(shadow_log_path(layout, DAY)).records == ()


def test_truncation_preserves_pre_truncation_summary_fields_across_all_stages(tmp_path, layout):
    base_stats = {
        "candidate_total": 60,
        "accepted_sources": ["approved-memory/doc-0.md", "approved-memory/doc-3.md"],
        "rejection_reasons": {"max_hints": 40, "coverage": 18},
    }
    # Stage 1: rejected tail trimmed -> stats intact
    stage1_rec = {
        "record_type": "decision", "invocation_id": "s1",
        "candidates": _mixed({0, 3}, total=60, pad=160), **base_stats,
    }
    append_shadow_record(layout, stage1_rec, day=DAY)

    # Stage 2: prompt_text dropped -> stats intact
    stage2_rec = {
        "record_type": "decision", "invocation_id": "s2",
        "candidates": _mixed(set(range(0, 60, 6)), total=60, pad=80),
        "prompt_text": "p" * 7800, **base_stats,
    }
    append_shadow_record(layout, stage2_rec, day=DAY)

    # Stage 3: accepted tail trimmed -> stats intact
    stage3_rec = {
        "record_type": "decision", "invocation_id": "s3",
        "candidates": _mixed(set(range(60)), total=60, pad=160), **base_stats,
    }
    append_shadow_record(layout, stage3_rec, day=DAY)

    records = read_shadow_records(shadow_log_path(layout, DAY)).records
    assert len(records) == 3
    for rec in records:
        assert rec["truncated"] is True
        assert rec["candidate_total"] == base_stats["candidate_total"]
        assert rec["accepted_sources"] == base_stats["accepted_sources"]
        assert rec["rejection_reasons"] == base_stats["rejection_reasons"]
    assert "prompt_text" not in records[1]
