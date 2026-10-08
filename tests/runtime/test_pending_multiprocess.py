import subprocess
import sys
from pathlib import Path

from agent_context.runtime.pending import claim, marker_key, new_run_id, pending_summary
from agent_context.runtime.statefiles import SYSTEM_CLOCK

_CREATE_REQUESTS = """
import sys
from pathlib import Path
from agent_context.runtime.pending import create_request
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

layout = StateLayout(Path(sys.argv[1]))
ids = [
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=(sys.argv[3],), clock=SYSTEM_CLOCK).request_id
    for _ in range(int(sys.argv[2]))
]
print(len(ids), flush=True)
"""

_WRITE_MARKERS = """
import sys
from pathlib import Path
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

layout = StateLayout(Path(sys.argv[1]))
count = int(sys.argv[2])
for round_number in range(2):
    for index in range(count):
        write_marker(layout, new_marker(Path(f"/work/doc-{index}.md"), reason=f"round-{round_number}", tool=None, clock=SYSTEM_CLOCK))
"""


def _run(script, child_env, *args):
    return subprocess.Popen(
        [sys.executable, "-c", script, *map(str, args)],
        env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _finish(proc):
    stdout, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 0, stderr
    return stdout


def test_concurrent_launchers_never_lose_or_collide_on_requests(layout, child_env):
    procs = [_run(_CREATE_REQUESTS, child_env, layout.root, 50, f"launcher-{n}") for n in range(2)]
    for proc in procs:
        assert _finish(proc).strip() == "50"
    names = [p.name for p in layout.requests_pending_dir.iterdir()]
    assert len(names) == len(set(names)) == 100
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.corrupt) == (100, 0)
    claimed = claim(
        layout, new_run_id(SYSTEM_CLOCK), claim_requests=True, full_scope=True, sources=None,
        allow_rebuild=True, claim_markers=False, unknown=(),
    )
    reasons = sorted(r for item in claimed.requests for r in item.request.reasons)
    assert reasons == ["launcher-0"] * 50 + ["launcher-1"] * 50


def test_markers_written_while_a_writer_claims_are_never_lost_or_torn(layout, child_env):
    count = 150
    writer = _run(_WRITE_MARKERS, child_env, layout.root, count)
    claimed_keys: list[str] = []
    claimed_markers = []
    while True:
        finished = writer.poll() is not None
        claimed = claim(
            layout, new_run_id(SYSTEM_CLOCK), claim_requests=False, full_scope=True, sources=None,
            allow_rebuild=True, claim_markers=True, unknown=(),
        )
        claimed_keys += [item.key for item in claimed.markers]
        claimed_markers += [item.marker for item in claimed.markers]
        if finished:
            break
    _finish(writer)
    still_dirty = {p.stem for p in layout.dirty_dir.iterdir()}
    every_key = {marker_key(Path(f"/work/doc-{i}.md")) for i in range(count)}
    assert set(claimed_keys) | still_dirty == every_key
    assert all(marker is not None for marker in claimed_markers)
