"""Concurrent hooks on one session (spec 8.2): real processes released together by a barrier file.
The children use a no-op spawner and a long deadline, and every process is killed on failure."""
import json
import time

import pytest

from agent_context.hooks.sessions import reset_session
from agent_context.ownership.slug import canonical_path
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from tests.hooks.prompt_support import (
    SESSION, hint_markers, notice_markers, set_local_mode, start_child, write_hint_config,
)
from agent_context.hooks.sessions import session_dir


@pytest.fixture
def ip(indexed_project):
    write_hint_config(indexed_project)
    set_local_mode(indexed_project, "on")
    return indexed_project


def wait_for(path, timeout=30):
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.01)


def finish(processes, timeout=60):
    results = []
    for process in processes:
        stdout = process.stdout.read()
        process.wait(timeout=timeout)
        results.append((process.returncode, stdout.decode(), process.stderr.read().decode()))
    return results


def cleanup(processes):
    for process in processes:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        if process.poll() is None:
            process.kill()
            process.wait()


def release_together(tmp_path, readies):
    for ready in readies:
        wait_for(ready)
    (tmp_path / "go").touch()


def test_two_hooks_same_session_same_document_only_one_outputs(ip, tmp_path, child_env):
    started = [start_child(ip, child_env, tmp_path, f"c{n}") for n in range(2)]
    processes = [p for p, _, _ in started]
    try:
        release_together(tmp_path, [r for _, r, _ in started])
        results = finish(processes)
    finally:
        cleanup(processes)

    assert [code for code, _, _ in results] == [0, 0], results
    outputs = [out for _, out, _ in results if out]
    assert len(outputs) == 1, results
    assert "global-style.md" in json.loads(outputs[0])["hookSpecificOutput"]["additionalContext"]
    assert len(hint_markers(ip.layout)) == 1


def test_same_notice_key_is_notified_only_once_under_concurrency(ip, tmp_path, child_env):
    write_marker(ip.layout, new_marker(
        canonical_path(ip.approved_dir / "global-style.md", strict=False), reason="test", tool=None, clock=SYSTEM_CLOCK,
    ))
    started = [start_child(ip, child_env, tmp_path, f"c{n}") for n in range(2)]
    processes = [p for p, _, _ in started]
    try:
        release_together(tmp_path, [r for _, r, _ in started])
        results = finish(processes)
    finally:
        cleanup(processes)

    assert [code for code, _, _ in results] == [0, 0], results
    outputs = [out for _, out, _ in results if out]
    assert len(outputs) == 1 and set(json.loads(outputs[0])) == {"systemMessage"}, results
    assert len(notice_markers(ip.layout)) == 1


def test_compact_during_an_injecting_hook_keeps_the_new_generation_consistent(ip, tmp_path, child_env):
    process, ready, held = start_child(ip, child_env, tmp_path, "c0", hold=True)
    try:
        release_together(tmp_path, [ready])
        wait_for(held)  # the hook claimed and adopted its marker and now waits before committing
        assert len(hint_markers(ip.layout)) == 1
        reset_session(ip.layout, SESSION)  # SessionStart(compact) removes the generation under it
        assert hint_markers(ip.layout) == []
        (tmp_path / "c0.hold.go").touch()
        [(code, out, err)] = finish([process])
    finally:
        cleanup([process])

    assert code == 0 and out, err  # the old generation's hook still printed its one document
    assert hint_markers(ip.layout) == []  # and its late keep() did not resurrect a marker in the new one

    second, ready2, _ = start_child(ip, child_env, tmp_path, "c1")
    try:
        wait_for(ready2)
        [(code2, out2, err2)] = finish([second])
    finally:
        cleanup([second])

    assert code2 == 0, err2
    assert "global-style.md" in json.loads(out2)["hookSpecificOutput"]["additionalContext"]  # new generation: hinted again
    assert len(hint_markers(ip.layout)) == 1
    assert [p.name for p in session_dir(ip.layout, SESSION).parent.iterdir() if p.name.startswith(".trash-")] == []
