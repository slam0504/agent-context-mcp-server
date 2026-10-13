"""The detached worker (spec 6.4, 6.9): how a launcher starts one, and what the hidden
`agent-context worker` command does once it is running. Import-light on purpose -- a hook
reaches spawn_detached through the launcher -- so the sync core and the config loader are
only imported inside worker_main."""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.wake import Spawner, install_cooldown, read_token, release_own_token
from agent_context.runtime.worklog import log_event, open_capped_log


def spawn_detached(config_args: Sequence[str], layout: StateLayout) -> Spawner:
    """A Spawner that starts `agent-context worker` in its own session, with stdin closed and
    stdout/stderr appended to the capped worker log, and does not wait for it (spec 6.9)."""

    def spawn(token_id: str) -> None:
        log_fd = open_capped_log(layout)
        try:
            subprocess.Popen(
                [sys.executable, "-m", "agent_context.cli", "worker", "--token-id", token_id,
                 "--state-dir", str(layout.root), *config_args],
                start_new_session=True, stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd, close_fds=True,
            )
        finally:
            os.close(log_fd)

    return spawn


def worker_main(
    config_dir: Path, local_config: Path, token_id: str, state_dir: Path, *,
    clock: Clock = SYSTEM_CLOCK, spawner: Spawner | None = None,
) -> int:
    """Always returns 0: a worker has no caller to tell. Whatever goes wrong is written to the
    log, and the token is released on every path so a later launcher is not misled into
    thinking a worker is on its way. `state_dir` comes from the command line because the
    configuration may be the very thing that cannot be loaded."""
    layout = StateLayout(state_dir)
    try:
        _work(config_dir, local_config, token_id, layout, clock, spawner)
    except Exception:
        log_event(layout, clock, "worker failed: " + " | ".join(traceback.format_exc().strip().splitlines()))
    finally:
        try:
            release_own_token(layout, token_id)
        except OSError as exc:
            log_event(layout, clock, f"cannot remove wake token {token_id}: {exc!r}")
    return 0


def _work(
    config_dir: Path, local_config: Path, token_id: str, layout: StateLayout, clock: Clock, spawner: Spawner | None,
) -> None:
    log_event(layout, clock, f"worker started token={token_id} sid={os.getsid(0)}")
    from agent_context.config.loader import load_config

    try:
        config = load_config(config_dir, local_config)
    except Exception as exc:
        log_event(layout, clock, f"cannot load the configuration, giving up: {exc}")
        return
    if os.path.abspath(config.local.state_dir) != os.path.abspath(layout.root):
        log_event(
            layout, clock,
            f"configured state_dir {config.local.state_dir} differs from --state-dir {layout.root}, giving up",
        )
        return

    token = read_token(layout)
    if token is not None and token.token_id == token_id:
        elapsed = (clock.now() - token.created_at).total_seconds()
        if elapsed > config.local.wake.spawn_timeout_seconds:
            log_event(
                layout, clock,
                f"worker start took {elapsed:.1f}s, over wake.spawn_timeout_seconds={config.local.wake.spawn_timeout_seconds}",
            )

    from agent_context.runtime.coordinator import RunRequest, run_writer, state_not_recorded

    if spawner is None:
        spawner = spawn_detached(("--config-dir", str(config_dir), "--local-config", str(local_config)), layout)
    result = run_writer(
        config,
        RunRequest("worker", wait_seconds=config.local.wake.lock_wait_seconds, token_id=token_id),
        spawner=spawner, clock=clock,
    )
    if state_not_recorded(result):
        # The cooldown carries a new token_id, so worker_main's cleanup of this worker's own
        # token (which runs next) cannot delete it.
        log_event(
            layout, clock,
            f"the outcome could not be recorded (reason={result.reason_code} "
            f"status_write_failed={result.status_write_failed} disposition_failed={result.disposition_failed}), "
            f"attempting a wake cooldown of {config.local.wake.stale_seconds}s",
        )
        if install_cooldown(
            layout, config.local.wake, clock=clock, own_token_id=token_id, log=partial(log_event, layout, clock),
        ):
            log_event(layout, clock, f"wake cooldown of {config.local.wake.stale_seconds}s installed")
