"""doctor must report a FIFO (or a symlink to one) at any path it reads instead of waiting for a
writer that never comes (spec 6.1: a problem is reported, the command is not interrupted), as long
as the path's type is stable while doctor runs. Each run is a child process with a timeout, so a
regression fails the test instead of hanging it."""
import json
import os
import subprocess
import sys

import pytest

TIMEOUT_SECONDS = 10

# (id, path under the state dir, how the JSON report must look)
PLACES = [
    (
        "wake_token", "wake.token",
        lambda report: report["wake"]["state"] == "unusable" and report["state"] == "clean"
        and report["wake_token_error"] is None,
    ),
    (
        "worker_log", "logs/worker.log",
        lambda report: report["log_events"] == [] and report["state"] == "clean"
        and report["worker_log_error"] == "worker.log is not a regular file; automatic detached workers cannot start",
    ),
    (
        "status_json", "status.json",
        lambda report: report["status"]["file"] == "unreadable" and (report["state"], report["reason"]) == ("failed", "status_corrupt"),
    ),
    (
        "database", "index.db",
        lambda report: report["db_state"] == "unrecognized" and (report["state"], report["reason"]) == ("unavailable", "schema_mismatch"),
    ),
    ("pending_marker", "dirty/" + "a" * 64 + ".json", lambda report: report["pending"]["incremental_work"] == 0 and report["state"] == "clean"),
]


def _special(project, tmp_path, relative, kind):
    target = project.state_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(target)
    else:
        fifo = tmp_path / "elsewhere.fifo"
        os.mkfifo(fifo)
        target.symlink_to(fifo)


def _run(argv, child_env):
    try:
        return subprocess.run(
            argv, env=child_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"doctor blocked for more than {TIMEOUT_SECONDS}s on a special file")


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_fifo"])
@pytest.mark.parametrize(("name", "relative", "expect"), PLACES, ids=[item[0] for item in PLACES])
def test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on(
    project, child_env, tmp_path, make_db, name, relative, expect, kind,
):
    project.layout.ensure_dirs()
    if relative != "index.db":
        make_db(project.db_path, last_clean_generation=1)
    _special(project, tmp_path, relative, kind)

    completed = _run(
        [sys.executable, "-m", "agent_context.cli", "doctor", "--json", "--config-dir", str(project.config_dir),
         "--local-config", str(project.local_config)],
        child_env,
    )

    assert completed.returncode in (0, 1), completed.stderr
    report = json.loads(completed.stdout)
    assert expect(report), report
    assert report["exit_code"] == completed.returncode
