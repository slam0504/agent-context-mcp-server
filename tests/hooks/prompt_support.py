"""Shared helpers for the UserPromptSubmit tests (test_prompt.py, test_prompt_concurrency.py)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from agent_context.config.models import AutoHintSettings
from agent_context.hooks.budget import Budget, OutputGate
from agent_context.hooks.payload import HookCommon, UserPromptSubmit
from agent_context.hooks.prompt import handle_user_prompt_submit
from agent_context.hooks.sessions import session_dir
from tests.query.conftest import SHIPPED_CONFIG
from tests.runtime.conftest import FakeClock, RecordingSpawner

PROMPT = "reviewable commits"
SESSION = "session-1"
DEADLINE_MS = 10_000

HINT_YAML = {
    "hint_version": "t-permissive", "min_score": 0.0, "min_coverage": 0.0, "min_authority": "auto-memory",
    "excluded_lifecycles": ["superseded"], "max_gap_from_top": 1000.0, "max_hints": 3, "max_total_chars": 1500,
    "max_excerpt_chars": 300, "max_summary_chars": 200, "min_prompt_chars": 4, "search_limit": 20,
}


def write_hint_config(ip, **overrides) -> None:
    """auto-hint.yaml with permissive thresholds (the shipped ones are uncalibrated) and the shipped ranker.yaml."""
    (ip.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump({**HINT_YAML, **overrides}), encoding="utf-8")
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ip.config_dir / "ranker.yaml")


def set_local_mode(ip, mode: str, *, log_prompt_text: bool = False) -> None:
    """Persist auto_hint into sources.local.yaml, for subprocess tests that load the real file."""
    local = yaml.safe_load(ip.local_config.read_text(encoding="utf-8"))
    local["auto_hint"] = {"mode": mode, "log_prompt_text": log_prompt_text}
    ip.local_config.write_text(yaml.safe_dump(local), encoding="utf-8")


def hint_markers(layout, session_id: str = SESSION) -> list[Path]:
    directory = session_dir(layout, session_id) / "hints"
    return sorted(directory.glob("*.seen")) if directory.exists() else []


def notice_markers(layout, session_id: str = SESSION) -> list[Path]:
    directory = session_dir(layout, session_id) / "notices"
    return sorted(directory.glob("*.seen")) if directory.exists() else []


@dataclass
class Run:
    stdout: str
    log: list[str]
    gate: OutputGate
    spawner: RecordingSpawner
    clock: FakeClock

    def json(self) -> dict:
        return json.loads(self.stdout)

    def context(self) -> str:
        return self.json()["hookSpecificOutput"]["additionalContext"]


@dataclass
class Harness:
    """Runs handle_user_prompt_submit in-process with an injectable Budget clock (`skew`, seconds)
    and a recording gate exit. The Budget starts at the real monotonic clock because the search
    deadline is compared with time.monotonic()."""

    ip: object
    tmp_path: Path
    skew: list[float] = field(default_factory=lambda: [0.0])
    counter: int = 0

    def budget(self, deadline_ms: int = DEADLINE_MS) -> Budget:
        return Budget(deadline_ms, start=time.monotonic(), now=lambda: time.monotonic() + self.skew[0])

    def set_remaining(self, budget: Budget, remaining_ms: float) -> None:
        self.skew[0] += (budget.remaining_ms() - remaining_ms) / 1000

    def run(
        self, *, mode: str = "on", prompt: str = PROMPT, session: str = SESSION, cwd: Path | None = None, env=None,
        log_prompt_text: bool = False, clock: FakeClock | None = None, budget: Budget | None = None,
        gate_hook=None, handler=handle_user_prompt_submit, spawner: RecordingSpawner | None = None,
    ) -> Run:
        self.counter += 1
        config = replace(self.ip.config, local=replace(
            self.ip.config.local, auto_hint=AutoHintSettings(mode=mode, log_prompt_text=log_prompt_text),
        ))
        clock = clock or FakeClock()
        spawner = spawner or RecordingSpawner()
        budget = budget or self.budget()
        log: list[str] = []
        out_path = self.tmp_path / f"stdout-{self.counter}"
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        gate = OutputGate(budget, fd, log=log.append, exit=lambda code: None)
        if gate_hook is not None:
            gate_hook(gate)
        event = UserPromptSubmit(HookCommon(session_id=session, cwd=None, hook_event_name="UserPromptSubmit"), prompt)
        try:
            handler(event, config, self.ip.config_dir, cwd, env or {}, clock, spawner, budget, gate)
        finally:
            os.close(fd)
        return Run(out_path.read_text(encoding="utf-8"), log, gate, spawner, clock)


CHILD_SCRIPT = """
import os, sys, time
import agent_context.hooks.entry as entry
import agent_context.hooks.prompt as prompt
from agent_context.hooks.entry import run_hook

entry.PROMPT_DEADLINE_MS = 10000  # the test is about marker races, not about the real deadline
ready, go, hold = sys.argv[1], sys.argv[2], sys.argv[3]
if hold != "-":
    real = prompt.assemble_context
    def held(sections):
        open(hold, "w").close()  # a marker is claimed and adopted; wait for the parent
        while not os.path.exists(hold + ".go"):
            time.sleep(0.005)
        return real(sections)
    prompt.assemble_context = held
open(ready, "w").close()
while not os.path.exists(go):
    time.sleep(0.005)
sys.exit(run_hook(sys.argv[4:], stdin_fd=0, stdout_fd=1, stderr=sys.stderr, env=os.environ, spawner=lambda token: None))
"""


def hook_args(ip) -> list[str]:
    return ["user-prompt-submit", "--config-dir", str(ip.config_dir), "--local-config", str(ip.local_config)]


def prompt_payload(session: str = SESSION, prompt: str = PROMPT, cwd: str = "/") -> bytes:
    return json.dumps({
        "session_id": session, "cwd": cwd, "hook_event_name": "UserPromptSubmit", "prompt": prompt,
    }).encode()


def start_child(ip, env, tmp_path: Path, name: str, *, hold: bool = False, session: str = SESSION):
    import subprocess

    ready, hold_file = tmp_path / f"{name}.ready", tmp_path / f"{name}.hold"
    process = subprocess.Popen(
        [sys.executable, "-c", CHILD_SCRIPT, str(ready), str(tmp_path / "go"), str(hold_file) if hold else "-", *hook_args(ip)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    process.stdin.write(prompt_payload(session))
    process.stdin.close()
    return process, ready, hold_file
