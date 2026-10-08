import os
import stat
from collections import Counter
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import (
    SYSTEM_CLOCK,
    StateLayout,
    atomic_write_bytes,
    atomic_write_json,
    format_utc,
    link_new,
    list_entries,
    parse_utc,
    require_utc,
    synced_dirs,
)
from agent_context.store import sync


def test_layout_paths_follow_the_documented_state_dir_layout(tmp_path):
    layout = StateLayout(tmp_path / "state")
    root = tmp_path / "state"
    assert layout.writer_lock == root / "writer.lock"
    assert layout.wake_lock == root / "wake.lock"
    assert layout.wake_token == root / "wake.token"
    assert layout.status == root / "status.json"
    assert layout.dirty_dir == root / "dirty"
    assert layout.requests_pending_dir == root / "requests" / "pending"
    assert layout.processing_dir == root / "processing"
    assert layout.logs_dir == root / "logs"


def test_layout_writer_lock_is_the_path_plan_2a_locks(runtime_config):
    layout = StateLayout.for_config(runtime_config)
    assert layout.root == runtime_config.local.state_dir
    assert layout.writer_lock == sync._writer_lock_path(runtime_config)


def test_ensure_dirs_creates_every_directory_and_is_idempotent(tmp_path):
    layout = StateLayout(tmp_path / "state")
    layout.ensure_dirs()
    layout.ensure_dirs()
    for directory in (layout.dirty_dir, layout.requests_pending_dir, layout.processing_dir, layout.logs_dir):
        assert directory.is_dir()


def test_reading_helpers_do_not_create_the_state_dir(tmp_path):
    layout = StateLayout(tmp_path / "state")
    assert list_entries(layout.dirty_dir) == []
    assert not layout.root.exists()


def test_atomic_write_bytes_creates_then_replaces_without_leftovers(tmp_path):
    target = tmp_path / "file.bin"
    atomic_write_bytes(target, b"one")
    assert target.read_bytes() == b"one"
    atomic_write_bytes(target, b"two")
    assert target.read_bytes() == b"two"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]


def test_atomic_write_bytes_failure_keeps_the_old_file_and_removes_the_temp_file(tmp_path, monkeypatch, fsync_log):
    target = tmp_path / "file.bin"
    atomic_write_bytes(target, b"old")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(statefiles.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(target, b"new")
    monkeypatch.undo()
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]
    assert fsync_log[-1:] == [tmp_path]


def test_atomic_write_json_round_trips_unicode(tmp_path):
    target = tmp_path / "file.json"
    atomic_write_json(target, {"b": 1, "a": "文件"})
    assert target.read_text(encoding="utf-8") == '{"a": "文件", "b": 1}'


def test_atomic_write_syncs_the_file_before_the_directory(tmp_path, monkeypatch):
    synced_directory_flags = []
    real_fsync = os.fsync

    def recording_fsync(fd):
        synced_directory_flags.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        real_fsync(fd)

    monkeypatch.setattr(statefiles.os, "fsync", recording_fsync)
    atomic_write_bytes(tmp_path / "file.bin", b"data")
    monkeypatch.undo()
    assert synced_directory_flags == [False, True]


def test_link_new_publishes_once_and_never_overwrites(tmp_path):
    target = tmp_path / "request.yaml"
    assert link_new(target, b"first") is True
    assert link_new(target, b"second") is False
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["request.yaml"]


def test_link_new_syncs_the_directory_whether_or_not_it_published(tmp_path, fsync_log):
    target = tmp_path / "request.yaml"
    assert link_new(target, b"first") is True
    assert fsync_log == [tmp_path]
    fsync_log.clear()
    assert link_new(target, b"second") is False
    assert fsync_log == [tmp_path]
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["request.yaml"]


def test_link_new_syncs_the_directory_when_linking_fails_for_another_reason(tmp_path, fsync_log, monkeypatch):
    def broken_link(src, dst):
        raise PermissionError("no links here")

    monkeypatch.setattr(statefiles.os, "link", broken_link)
    with pytest.raises(PermissionError, match="no links here"):
        link_new(tmp_path / "request.yaml", b"data")
    monkeypatch.undo()
    assert fsync_log == [tmp_path]
    assert list(tmp_path.iterdir()) == []


def test_a_failing_directory_sync_never_hides_the_original_error(tmp_path, monkeypatch):
    def broken_link(src, dst):
        raise PermissionError("no links here")

    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles.os, "link", broken_link)
    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(PermissionError, match="no links here"):
        link_new(tmp_path / "request.yaml", b"data")


def test_a_failing_directory_sync_is_reported_when_nothing_else_failed(tmp_path, monkeypatch):
    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(OSError, match="fsync failed"):
        atomic_write_bytes(tmp_path / "file.bin", b"data")


def test_list_entries_sorts_and_ignores_temp_files(tmp_path):
    for name in ("b.json", "a.json", ".tmp-a.json-1234", "c.json"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in list_entries(tmp_path)] == ["a.json", "b.json", "c.json"]


def test_parse_utc_accepts_aware_values_and_normalizes_to_utc():
    parsed = parse_utc("2026-10-08T08:00:00+08:00")
    assert parsed == datetime(2026, 10, 8, 0, 0, tzinfo=timezone.utc)
    assert parsed.utcoffset() == timedelta(0)
    assert parse_utc("2026-10-08T00:00:00Z") == datetime(2026, 10, 8, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", ["2026-10-08T00:00:00", "not a time", "", None, 12, "9999-12-31T23:59:59-05:00"])
def test_parse_utc_rejects_naive_garbage_non_strings_and_out_of_range(bad):
    with pytest.raises(ValueError):
        parse_utc(bad)


def test_format_utc_round_trips_through_parse_utc():
    value = datetime(2026, 10, 8, 1, 2, 3, 456789, tzinfo=timezone.utc)
    assert parse_utc(format_utc(value)) == value


def test_system_clock_is_utc_aware():
    now = SYSTEM_CLOCK.now()
    assert now.utcoffset() == timedelta(0)


def test_synced_dirs_counts_each_directory_exactly_once(tmp_path, fsync_log):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    with synced_dirs() as touched:
        touched.update((first, second, first))
    assert Counter(fsync_log) == Counter({first: 1, second: 1})
    fsync_log.clear()
    with pytest.raises(RuntimeError):
        with synced_dirs() as touched:
            touched.update((first, second))
            raise RuntimeError("mid-batch")
    assert Counter(fsync_log) == Counter({first: 1, second: 1})


def test_format_utc_refuses_a_naive_datetime_instead_of_reading_it_as_local_time():
    with pytest.raises(ValueError):
        format_utc(datetime(2026, 1, 1))


def test_format_utc_refuses_a_tzinfo_that_reports_no_offset():
    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

        def dst(self, dt):
            return None

    with pytest.raises(ValueError):
        format_utc(datetime(2026, 1, 1, tzinfo=NoOffset()))


def test_utc_handling_does_not_depend_on_the_machine_local_zone(taipei_tz):
    naive = datetime(2026, 1, 1)
    assert naive.astimezone(timezone.utc) == datetime(2025, 12, 31, 16, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        format_utc(naive)
    with pytest.raises(ValueError):
        require_utc(naive)
    assert format_utc(datetime(2026, 1, 1, tzinfo=timezone.utc)) == "2026-01-01T00:00:00+00:00"
    assert format_utc(datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))) == "2026-01-01T00:00:00+00:00"
