import os
import threading

from agent_context.runtime import worklog
from agent_context.runtime.worklog import LOG_MAX_BYTES, log_event, open_capped_log


def test_log_event_appends_one_timestamped_line_per_call(layout, clock):
    log_event(layout, clock, "first")
    clock.advance(1)
    log_event(layout, clock, "second\nwith a newline")

    lines = (layout.logs_dir / "worker.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0] == f"2026-10-08T00:00:00+00:00 pid={os.getpid()} first"
    assert lines[1].endswith("second with a newline")
    assert "2026-10-08T00:00:01+00:00" in lines[1]


def test_log_event_creates_the_logs_directory(tmp_path, clock):
    from agent_context.runtime.statefiles import StateLayout

    state = StateLayout(tmp_path / "fresh-state")
    log_event(state, clock, "hello")
    assert (state.logs_dir / "worker.log").exists()


def test_log_event_never_raises_when_the_state_dir_cannot_be_written(tmp_path, clock):
    from agent_context.runtime.statefiles import StateLayout

    blocker = tmp_path / "state"
    blocker.write_text("a file where the state directory should be", encoding="utf-8")
    log_event(StateLayout(blocker), clock, "lost, but harmless")


def test_log_event_survives_a_message_that_is_not_encodable(layout, clock):
    log_event(layout, clock, "bad path \udcff here")
    assert "bad path" in (layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_log_event_never_raises_on_a_naive_clock(layout):
    class NaiveClock:
        def now(self):
            from datetime import datetime

            return datetime(2026, 1, 1)

    log_event(layout, NaiveClock(), "dropped")


def test_a_log_over_the_cap_is_moved_aside_and_only_one_backup_is_kept(layout, clock):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    big = layout.logs_dir / "worker.log"
    big.write_bytes(b"x" * (LOG_MAX_BYTES + 1))
    (layout.logs_dir / "worker.log.1").write_bytes(b"older backup")

    log_event(layout, clock, "fresh start")

    assert sorted(path.name for path in layout.logs_dir.iterdir()) == ["worker.log", "worker.log.1"]
    assert (layout.logs_dir / "worker.log.1").stat().st_size == LOG_MAX_BYTES + 1
    assert "fresh start" in big.read_text(encoding="utf-8")
    assert big.stat().st_size < 1024


def test_a_log_exactly_at_the_cap_is_kept(layout):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (layout.logs_dir / "worker.log").write_bytes(b"x" * LOG_MAX_BYTES)

    os.close(open_capped_log(layout))

    assert [path.name for path in layout.logs_dir.iterdir()] == ["worker.log"]


def test_open_capped_log_returns_an_append_descriptor(layout):
    fd = open_capped_log(layout)
    try:
        os.write(fd, b"one\n")
    finally:
        os.close(fd)
    fd = open_capped_log(layout)
    try:
        os.write(fd, b"two\n")
    finally:
        os.close(fd)
    assert (layout.logs_dir / "worker.log").read_bytes() == b"one\ntwo\n"


def test_concurrent_writers_never_lose_a_line(layout, clock):
    threads = [threading.Thread(target=lambda n=n: [log_event(layout, clock, f"w{n}-{i}") for i in range(20)]) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len((layout.logs_dir / "worker.log").read_text(encoding="utf-8").splitlines()) == 80


def test_the_cap_is_one_mebibyte():
    assert worklog.LOG_MAX_BYTES == 1_048_576
