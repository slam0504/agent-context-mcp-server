"""The in-process deadline: bounded stdin reads and the OutputGate state machine (Plan 4 Task 3, D7, D21).
Timing tests print every measurement as `TIMING <name> <ms>` (run with -s or -rA to see them)."""
import errno
import os
import select
import threading
import time

import pytest

from agent_context.hooks import budget as budget_module
from agent_context.hooks.budget import (
    WATCHDOG_TOLERANCE_MS,
    Budget,
    OutputGate,
    StdinTimeout,
    read_bounded,
)
from agent_context.hooks.payload import HookPayloadError
from agent_context.hooks.sessions import claim_hint, session_dir
from agent_context.runtime.statefiles import StateLayout

TOLERANCE_S = WATCHDOG_TOLERANCE_MS / 1000


def _budget(deadline_ms):
    return Budget(deadline_ms, start=time.monotonic())


@pytest.fixture
def pipe():
    read_fd, write_fd = os.pipe()
    yield read_fd, write_fd
    for fd in (read_fd, write_fd):
        try:
            os.close(fd)
        except OSError:
            pass


def _drain(read_fd):
    os.set_blocking(read_fd, False)
    chunks = []
    while True:
        try:
            chunk = os.read(read_fd, 65536)
        except BlockingIOError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _claims(tmp_path, count=1):
    layout = StateLayout(tmp_path / "state")
    claims = [claim_hint(layout, "session", f"key{i}") for i in range(count)]
    assert all(claim is not None for claim in claims)
    return layout, claims


def _marker(layout, claim):
    return session_dir(layout, "session") / "hints" / claim.name


def _gate(pipe, deadline_ms=10_000, *, exits=None, logs=None):
    exits = [] if exits is None else exits
    logs = [] if logs is None else logs
    budget = _budget(deadline_ms)
    gate = OutputGate(
        budget, pipe[1], log=logs.append, exit=lambda code: exits.append((time.monotonic(), code)),
    )
    return gate, budget, exits, logs


def _record_lateness(name, budget, fired_at):
    lateness_ms = (fired_at - budget.deadline_at()) * 1000
    print(f"TIMING {name} {lateness_ms:.2f}")
    return lateness_ms


# --- Budget and read_bounded -------------------------------------------------------------

def test_checkpoint_reports_the_stage_when_time_is_short():
    budget = _budget(100)

    assert budget.checkpoint("wake", 500) == "deadline:wake"
    assert budget.checkpoint("wake", 1) is None
    assert not budget.expired()


def test_read_bounded_returns_everything_until_eof(pipe):
    os.write(pipe[1], b"hello ")
    os.write(pipe[1], b"world")
    os.close(pipe[1])

    assert read_bounded(pipe[0], max_bytes=100, budget=_budget(1000)) == b"hello world"


def test_read_bounded_times_out_when_the_writer_never_closes(pipe):
    os.write(pipe[1], b"partial")
    budget = _budget(100)
    started = time.monotonic()

    with pytest.raises(StdinTimeout):
        read_bounded(pipe[0], max_bytes=100, budget=budget)

    elapsed_ms = (time.monotonic() - started) * 1000
    print(f"TIMING read_bounded_timeout_over_deadline {elapsed_ms - 100:.2f}")
    assert elapsed_ms <= 100 + WATCHDOG_TOLERANCE_MS


def test_read_bounded_rejects_oversized_input(pipe):
    os.write(pipe[1], b"x" * 20)
    os.close(pipe[1])

    with pytest.raises(HookPayloadError):
        read_bounded(pipe[0], max_bytes=10, budget=_budget(1000))


# --- OutputGate contract -----------------------------------------------------------------

def test_commit_writes_the_whole_text_and_keeps_claims(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, logs = _gate(pipe)
    assert gate.adopt(claim) is True

    assert gate.commit('{"a": 1}') is True

    assert _drain(pipe[0]) == b'{"a": 1}'
    assert _marker(layout, claim).exists() and claim.closed
    assert gate.state == "done" and exits == []
    assert any(line.startswith("commit_start_lateness_ms=") for line in logs)


def test_commit_after_deadline_writes_nothing_and_releases_claims(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, _ = _gate(pipe, deadline_ms=0)
    gate.adopt(claim)

    assert gate.commit("text") is False

    assert _drain(pipe[0]) == b""
    assert not _marker(layout, claim).exists() and claim.closed
    assert gate.state == "abandoned"


def test_commit_rejects_empty_text(pipe):
    gate, *_ = _gate(pipe)

    with pytest.raises(ValueError):
        gate.commit("")

    assert gate.state == "open"


def test_abort_releases_claims_and_a_later_commit_writes_nothing(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, _, logs = _gate(pipe)
    gate.adopt(claim)

    gate.abort("no_output")
    gate.abort("again")  # repeatable

    assert not _marker(layout, claim).exists() and claim.closed
    assert gate.commit("text") is False and _drain(pipe[0]) == b""
    assert gate.state == "abandoned"
    assert sum("no_output" in line for line in logs) == 1


def test_adopt_after_abandon_returns_false_and_the_caller_still_owns_the_claim(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, *_ = _gate(pipe)
    gate.abort("x")

    assert gate.adopt(claim) is False

    assert not claim.closed and _marker(layout, claim).exists()
    claim.release()


def test_commit_loops_over_short_writes(tmp_path, pipe, monkeypatch):
    real_write = os.write
    sizes = []

    def short_write(fd, data):
        sizes.append(len(data))
        return real_write(fd, data[:7])

    monkeypatch.setattr(budget_module.os, "write", short_write)
    gate, *_ = _gate(pipe)
    text = '{"additionalContext": "a long enough text"}'

    assert gate.commit(text) is True

    assert _drain(pipe[0]).decode() == text
    assert len(sizes) > 1


def test_commit_write_error_releases_claims(tmp_path, pipe, monkeypatch):
    layout, (claim,) = _claims(tmp_path)
    gate, _, _, logs = _gate(pipe)
    gate.adopt(claim)

    def broken(fd, data):
        raise BrokenPipeError(errno.EPIPE, "broken")

    monkeypatch.setattr(budget_module.os, "write", broken)

    assert gate.commit("text") is False

    assert not _marker(layout, claim).exists() and claim.closed
    assert gate.state == "done"
    assert any("stdout_write_failed written=0/4" in line for line in logs)


def test_partial_write_then_error_is_a_failure_not_a_success(tmp_path, pipe, monkeypatch):
    layout, (claim,) = _claims(tmp_path)
    gate, _, _, logs = _gate(pipe)
    gate.adopt(claim)
    real_write = os.write
    calls = []

    def flaky(fd, data):
        calls.append(len(data))
        if len(calls) == 1:
            return real_write(fd, data[:10])
        raise OSError(errno.EIO, "io error")

    monkeypatch.setattr(budget_module.os, "write", flaky)

    assert gate.commit('{"additionalContext": "0123456789"}') is False

    assert gate.state == "done" and claim.closed and not _marker(layout, claim).exists()
    assert any("written=10/" in line for line in logs)
    assert gate.commit("more") is False
    assert len(_drain(pipe[0])) == 10  # nothing was appended after the failure


@pytest.mark.parametrize("state", ["done", "abandoned"])
def test_commit_in_a_non_open_state_is_rejected_without_changing_state(state, tmp_path, pipe):
    gate, *_ = _gate(pipe)
    if state == "done":
        assert gate.commit("first") is True
        _drain(pipe[0])
    else:
        gate.abort("x")

    assert gate.commit("second") is False

    assert gate.state == state and _drain(pipe[0]) == b""


def test_release_failure_on_one_claim_still_releases_the_others(tmp_path, pipe, monkeypatch):
    layout, claims = _claims(tmp_path, 3)
    gate, _, _, logs = _gate(pipe)
    for claim in claims:
        gate.adopt(claim)
    real_unlink = os.unlink
    failing = claims[1].name

    def unlink(path, *args, **kwargs):
        if path == failing:
            raise OSError(errno.EIO, "unlink failed")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr("agent_context.hooks.sessions.os.unlink", unlink)

    gate.abort("no_output")

    assert not _marker(layout, claims[0]).exists() and not _marker(layout, claims[2]).exists()
    assert all(claim.closed for claim in claims)
    assert any("releasing marker" in line and failing in line for line in logs)


# --- watchdog ----------------------------------------------------------------------------

def test_watchdog_exits_and_releases_claims_when_the_main_thread_sleeps(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, budget, exits, _ = _gate(pipe, deadline_ms=100)
    gate.adopt(claim)
    gate.arm()

    time.sleep(0.4)

    assert [code for _, code in exits] == [0]
    assert _record_lateness("watchdog_sleep", budget, exits[0][0]) <= WATCHDOG_TOLERANCE_MS
    assert claim.closed and not _marker(layout, claim).exists()


def test_watchdog_fires_while_the_main_thread_blocks_in_select(pipe):
    gate, budget, exits, _ = _gate(pipe, deadline_ms=100)
    gate.arm()

    select.select([pipe[0]], [], [], 0.4)  # nothing ever arrives

    assert len(exits) == 1
    assert _record_lateness("watchdog_select", budget, exits[0][0]) <= WATCHDOG_TOLERANCE_MS


def test_watchdog_does_nothing_after_commit(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, _ = _gate(pipe, deadline_ms=100)
    gate.adopt(claim)
    gate.arm()
    assert gate.commit("text") is True

    time.sleep(0.3)

    assert exits == [] and _marker(layout, claim).exists()


def test_watchdog_does_not_exit_while_commit_is_blocked_on_a_full_pipe(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, logs = _gate(pipe, deadline_ms=150)
    gate.adopt(claim)
    os.set_blocking(pipe[1], False)
    filler = 0
    while True:
        try:
            filler += os.write(pipe[1], b"f" * 4096)
        except BlockingIOError:
            break
    os.set_blocking(pipe[1], True)
    gate.arm()
    text = '{"additionalContext": "after the pipe drained"}'
    result = []
    committer = threading.Thread(target=lambda: result.append(gate.commit(text)))
    committer.start()

    time.sleep(0.35)  # well past the deadline; the write is still blocked

    assert committer.is_alive() and exits == []
    assert not claim.closed and gate.state == "committing"
    os.set_blocking(pipe[0], True)
    remaining = filler
    while remaining:
        remaining -= len(os.read(pipe[0], min(remaining, 65536)))
    committer.join(5)
    assert not committer.is_alive() and result == [True]
    assert _drain(pipe[0]).decode() == text
    assert claim.closed and _marker(layout, claim).exists()
    assert exits == []


def test_pause_between_decision_and_write_still_yields_complete_output(tmp_path, pipe, monkeypatch):
    layout, (claim,) = _claims(tmp_path)
    gate, budget, exits, logs = _gate(pipe, deadline_ms=100)
    gate.adopt(claim)
    gate.arm()
    monkeypatch.setattr(budget_module, "_before_write", lambda: time.sleep(0.2))  # past the deadline by 100 ms
    text = '{"additionalContext": "complete"}'

    assert gate.commit(text) is True

    time.sleep(0.1)
    assert _drain(pipe[0]).decode() == text and exits == []
    assert _marker(layout, claim).exists()
    lateness = [float(line.split("=")[1]) for line in logs if line.startswith("commit_start_lateness_ms=")]
    print(f"TIMING commit_start_lateness_after_injected_pause {lateness[0]:.2f}")
    assert lateness and lateness[0] > 0


COMMIT_OFFSETS_MS = (20, 10, 5, 2, 1)


def test_commit_start_lateness_under_normal_load_stays_within_tolerance(tmp_path, pipe):
    """D7 (c): no injected pause. Each sample uses a fresh gate, budget and claim, sleeps until
    `offset` ms before a 150 ms deadline, then commits. Every committed sample must start writing
    within WATCHDOG_TOLERANCE_MS of the deadline; a commit that reached the lock after the deadline
    is a scheduling refusal, counted and checked for a clean release, not a lateness violation."""
    committed = []  # (offset_ms, lateness_ms)
    refused = 0
    watchdog_won = 0
    sample = 0
    for _ in range(12):
        for offset in COMMIT_OFFSETS_MS:
            sample += 1
            layout = StateLayout(tmp_path / f"state{sample}")
            claim = claim_hint(layout, "session", "key")
            assert claim is not None
            gate, budget, exits, logs = _gate(pipe, deadline_ms=150)
            assert gate.adopt(claim) is True
            gate.arm()
            time.sleep(max(0.0, budget.remaining_ms() - offset) / 1000)
            text = '{"additionalContext": "normal load"}'

            ok = gate.commit(text)
            gate.finish()
            written = _drain(pipe[0])

            if ok:
                lateness = [float(l.split("=")[1]) for l in logs if l.startswith("commit_start_lateness_ms=")]
                assert len(lateness) == 1
                print(f"TIMING commit_start_lateness_normal_load {offset} {lateness[0]:.2f}")
                assert lateness[0] <= WATCHDOG_TOLERANCE_MS
                assert written.decode() == text
                assert _marker(layout, claim).exists() and claim.closed
                assert gate.state == "done" and exits == []
                committed.append((offset, lateness[0]))
            else:
                kind = "watchdog_won" if exits else "commit_refused"
                if kind == "watchdog_won":
                    watchdog_won += 1
                    assert exits == [(exits[0][0], 0)]
                else:
                    refused += 1
                    assert exits == [] and "deadline: commit refused after the deadline" in logs
                print(f"TIMING commit_refused_normal_load {offset} {kind}")
                assert written == b""
                assert claim.closed and not _marker(layout, claim).exists()
                assert gate.state == "abandoned"

    values = sorted(lateness for _, lateness in committed)
    print(f"TIMING_SUMMARY commit_start_lateness_normal_load committed={len(committed)} commit_refused={refused} watchdog_won={watchdog_won} "
          + (f"min={values[0]:.2f} median={values[len(values) // 2]:.2f} max={values[-1]:.2f}" if values else "no commits"))
    assert committed


def test_watchdog_and_commit_race_has_exactly_one_owner_of_the_claims(tmp_path):
    layout = StateLayout(tmp_path / "state")
    outcomes = {"committed": 0, "exited": 0, "refused_late": 0}
    for index in range(200):
        read_fd, write_fd = os.pipe()
        try:
            claim = claim_hint(layout, "session", f"race{index}")
            counts = {"release": 0, "keep": 0}
            for name in counts:
                original = getattr(claim, name)

                def counted(_original=original, _name=name):
                    counts[_name] += 1
                    _original()

                setattr(claim, name, counted)
            gate, budget, exits, _ = _gate((read_fd, write_fd), deadline_ms=3, exits=[])
            assert gate.adopt(claim)
            barrier = threading.Barrier(2)
            arming = threading.Thread(target=lambda: (barrier.wait(), gate.arm()))
            arming.start()
            barrier.wait()
            threshold_ms = (index % 10 - 6)  # commit from 3 ms before to 6 ms after the deadline
            while budget.remaining_ms() > threshold_ms:
                time.sleep(0)
            committed = gate.commit("text")
            arming.join()
            gate.finish()  # let a late watchdog finish
            marker = (session_dir(layout, "session") / "hints" / claim.name).exists()
            assert counts["release"] + counts["keep"] == 1
            if committed:
                outcomes["committed"] += 1
                assert counts == {"release": 0, "keep": 1} and marker and exits == []
            else:
                assert counts == {"release": 1, "keep": 0} and not marker
                outcomes["exited" if exits else "refused_late"] += 1
        finally:
            os.close(read_fd)
            os.close(write_fd)
    print(f"RACE outcomes {outcomes}")


def test_watchdog_release_does_not_close_a_fd_the_main_thread_reopened(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, _ = _gate(pipe, deadline_ms=50)
    gate.adopt(claim)
    gate.arm()
    time.sleep(0.25)
    assert exits and claim.closed

    reopened = os.open(tmp_path, os.O_RDONLY)  # very likely the number the claim just gave back
    try:
        gate.abort("late")
        claim.release()  # a second release must be inert too
        os.fstat(reopened)  # still open
    finally:
        os.close(reopened)


def test_finish_waits_for_a_watchdog_that_is_mid_exit(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    exits = []
    release_started = threading.Event()
    proceed = threading.Event()
    budget = _budget(50)
    gate = OutputGate(budget, pipe[1], log=lambda _: None, exit=exits.append)
    gate.adopt(claim)
    original = claim.release
    claim.release = lambda: (release_started.set(), proceed.wait(5), original())
    gate.arm()
    assert release_started.wait(5)  # the watchdog owns the claims and is stuck in release

    finisher = threading.Thread(target=gate.finish)
    finisher.start()
    time.sleep(0.1)
    assert finisher.is_alive() and exits == []  # the main thread must not return under the watchdog
    proceed.set()
    finisher.join(5)

    assert not finisher.is_alive() and exits == [0] and claim.closed


def test_commit_with_unencodable_text_raises_while_the_gate_is_still_open(tmp_path, pipe):
    layout, (claim,) = _claims(tmp_path)
    gate, *_ = _gate(pipe)
    gate.adopt(claim)

    with pytest.raises(UnicodeEncodeError):
        gate.commit("lone surrogate \ud800")

    assert gate.state == "open" and not claim.closed
    gate.abort("encode_failed")
    assert claim.closed and not _marker(layout, claim).exists()
    assert _drain(pipe[0]) == b""


def test_a_non_oserror_raised_while_writing_releases_the_claims_and_reraises(tmp_path, pipe, monkeypatch):
    layout, (claim,) = _claims(tmp_path)
    gate, _, exits, _ = _gate(pipe)
    gate.adopt(claim)
    monkeypatch.setattr(budget_module, "_before_write", lambda: (_ for _ in ()).throw(RuntimeError("signal")))

    with pytest.raises(RuntimeError):
        gate.commit("text")

    assert gate.state == "done"
    assert not _marker(layout, claim).exists()
    assert claim.closed
    assert _drain(pipe[0]) == b"" and exits == []
    assert gate.commit("more") is False and _drain(pipe[0]) == b""
