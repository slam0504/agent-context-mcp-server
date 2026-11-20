"""`agent-context hook <event>`: the one entry Claude Code hooks call (Plan 4 D2, D3, D7).

It always returns 0 and never writes stdout except through the OutputGate: handling runs with
sys.stdout redirected to stderr. In Part A UserPromptSubmit only wakes pending work. On the
hook path: no sync core, writer, pipeline, adapters, coordinator or inventory imports.
"""
from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TextIO, NoReturn

from agent_context.config.loader import load_config
from agent_context.config.models import AppConfig
from agent_context.hooks.budget import NON_PROMPT_STDIN_MS, Budget, OutputGate, read_bounded
from agent_context.hooks.payload import (
    HOOK_EVENT_NAMES,
    MAX_PAYLOAD_BYTES,
    HookEvent,
    PostToolUse,
    SessionEnd,
    SessionStart,
    UserPromptSubmit,
    parse_payload,
)
from agent_context.hooks.sessions import reset_session
from agent_context.runtime.launch import launch_post_tool_use, launch_session_start, wake_if_pending
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.wake import Spawner
from agent_context.runtime.worker import spawn_detached
from agent_context.runtime.worklog import log_event

PROMPT_DEADLINE_MS = 300
WAKE_MIN_MS = 40  # Task 7 moves the stage constants to prompt.py
_FRESH_SESSION_SOURCES = ("startup", "resume", "clear", "fork")

# (event, config, payload cwd or None, env, clock, spawner, budget, gate). The cwd is None when
# the payload has none or a relative one: a handler then looks at global documents only.
UserPromptSubmitHandler = Callable[
    [UserPromptSubmit, AppConfig, "Path | None", Mapping[str, str], Clock, Spawner, Budget, OutputGate], None
]


def _wake_only_handler(
    event: UserPromptSubmit, config: AppConfig, cwd: Path | None, env: Mapping[str, str], clock: Clock,
    spawner: Spawner, budget: Budget, gate: OutputGate,
) -> None:
    skipped = budget.checkpoint("wake", WAKE_MIN_MS)
    if skipped is None:
        wake_if_pending(config, spawner=spawner, clock=clock)
    else:
        log_event(StateLayout.for_config(config), clock, skipped)
    gate.abort("no_output")


prompt_handler: UserPromptSubmitHandler = _wake_only_handler


class _Logger:
    """stderr until the configuration (and so the state directory) is known, then the capped log."""

    def __init__(self, stderr: TextIO, clock: Clock) -> None:
        self._stderr = stderr
        self._clock = clock
        self._layout: StateLayout | None = None
        self.muted = False

    def use_layout(self, layout: StateLayout) -> None:
        self._layout = layout

    @property
    def layout_loaded(self) -> bool:
        return self._layout is not None

    def __call__(self, message: str) -> None:
        if self.muted:
            return
        message = message.replace("\n", " ")
        layout = self._layout
        if layout is not None:
            log_event(layout, self._clock, f"hook: {message}")
            return
        try:
            print(f"agent-context hook: {message}", file=self._stderr, flush=True)
        except Exception:
            pass


def _parse_args(argv: Sequence[str]) -> tuple[HookEvent, Path, Path]:
    from agent_context.cli import _default_config_dir, _default_local_config_path

    if not argv or argv[0] not in HOOK_EVENT_NAMES:
        raise ValueError(f"unknown hook event: {argv[0] if argv else None!r}")
    config_dir, local_config = _default_config_dir(), _default_local_config_path()
    rest = list(argv[1:])
    while rest:
        flag = rest.pop(0)
        if flag not in ("--config-dir", "--local-config") or not rest:
            raise ValueError(f"unexpected argument: {flag!r}")
        value = Path(rest.pop(0))
        if flag == "--config-dir":
            config_dir = value
        else:
            local_config = value
    return argv[0], config_dir, local_config  # type: ignore[return-value]


def _cwd_of(raw: str | None) -> Path | None:
    return Path(raw) if raw is not None and os.path.isabs(raw) else None


def _handle(
    event_name: HookEvent, payload: PostToolUse | SessionStart | SessionEnd | UserPromptSubmit, config: AppConfig,
    layout: StateLayout, spawner: Spawner, clock: Clock, env: Mapping[str, str], log: _Logger,
    budget: Budget, gate: OutputGate,
) -> None:
    cwd = _cwd_of(payload.common.cwd)
    if isinstance(payload, PostToolUse):
        # Without an absolute cwd a relative path has nothing to resolve against: skip it
        # rather than fall back to this process's cwd.
        paths = [Path(p) for p in payload.paths if cwd is not None or os.path.isabs(p)]
        launch_post_tool_use(config, paths, cwd=cwd if cwd is not None else Path(os.sep), tool=payload.tool, spawner=spawner, clock=clock)
    elif isinstance(payload, SessionStart):
        if payload.source in _FRESH_SESSION_SOURCES:
            launch_session_start(config, reasons=("session_start",), spawner=spawner, clock=clock)
        elif payload.source == "compact":
            reset_session(layout, payload.common.session_id)
        else:
            log(f"session-start: ignoring source {payload.source!r}")
    elif isinstance(payload, SessionEnd):
        reset_session(layout, payload.common.session_id)
    else:
        prompt_handler(payload, config, cwd, env, clock, spawner, budget, gate)


def run_hook(
    argv: Sequence[str], *, stdin_fd: int, stdout_fd: int, stderr: TextIO, env: Mapping[str, str],
    clock: Clock = SYSTEM_CLOCK, spawner: Spawner | None = None, exit: Callable[[int], NoReturn] = os._exit,
) -> int:
    start = time.monotonic()
    log = _Logger(stderr, clock)
    is_prompt = bool(argv) and argv[0] == "user-prompt-submit"
    budget = Budget(PROMPT_DEADLINE_MS if is_prompt else NON_PROMPT_STDIN_MS, start=start)
    gate = OutputGate(budget, stdout_fd, log=log, exit=exit)
    if is_prompt:
        gate.arm()
    try:
        with contextlib.redirect_stdout(stderr):
            event_name, config_dir, local_config = _parse_args(argv)
            payload = parse_payload(event_name, read_bounded(stdin_fd, max_bytes=MAX_PAYLOAD_BYTES, budget=budget))
            config = load_config(config_dir, local_config)
            layout = StateLayout.for_config(config)
            log.use_layout(layout)
            if spawner is None:
                spawner = spawn_detached(("--config-dir", str(config_dir), "--local-config", str(local_config)), layout)
            _handle(event_name, payload, config, layout, spawner, clock, env, log, budget, gate)
    except Exception as exc:
        log(f"{argv[0] if argv else 'hook'} failed elapsed_ms={budget.elapsed_ms():.1f}: {exc!r}")
    finally:
        if is_prompt:
            log.muted = True  # the failure above was already reported once
            gate.abort("no_output")  # a no-op after commit/abort; otherwise stops the watchdog
            gate.finish()
    return 0
