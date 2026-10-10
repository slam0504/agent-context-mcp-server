"""Shared fixtures for the runtime package tests. Everything lives under tmp_path; nothing
here reads the user's real config, home directory or agent-context state."""
from __future__ import annotations

import hashlib
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.config.models import AppConfig, LocalConfig, Overrides, WakeSettings
from agent_context.runtime import statefiles
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import schema
from agent_context.store.sync import RunResult

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    def set(self, value: datetime) -> None:
        self._now = value


@pytest.fixture
def taipei_tz():
    """Run with the machine-local zone set to Asia/Taipei (UTC+8), so a naive datetime that
    is wrongly read as local time shifts by 8 hours instead of silently matching UTC."""
    patch = pytest.MonkeyPatch()
    patch.setenv("TZ", "Asia/Taipei")
    time.tzset()
    try:
        yield
    finally:
        patch.undo()
        time.tzset()


@pytest.fixture
def fsync_log(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every directory passed to statefiles.fsync_dir, in order. The runtime package fsyncs
    directories only through that function."""
    log: list[Path] = []
    real = statefiles.fsync_dir

    def recording(directory: Path) -> None:
        log.append(Path(directory))
        real(directory)

    monkeypatch.setattr(statefiles, "fsync_dir", recording)
    return log


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def layout(tmp_path: Path) -> StateLayout:
    state = StateLayout(tmp_path / "state")
    state.ensure_dirs()
    return state


@pytest.fixture
def runtime_config(tmp_path: Path) -> AppConfig:
    local = LocalConfig(
        roots=(), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


@pytest.fixture
def repo_src() -> Path:
    # tests/runtime/conftest.py -> tests/runtime -> tests -> repo root -> src
    return Path(__file__).resolve().parent.parent.parent / "src"


@pytest.fixture
def child_env(repo_src: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    return env


@pytest.fixture
def dir_snapshot() -> Callable[[Path], dict[str, tuple[str, int] | None]]:
    """Maps every path under a directory to (sha256, mtime_ns); directories map to None.
    A missing directory is an empty snapshot, so 'did not create anything' is comparable."""

    def snapshot(root: Path) -> dict[str, tuple[str, int] | None]:
        result: dict[str, tuple[str, int] | None] = {}
        if not root.exists():
            return result
        for path in sorted(root.rglob("*")):
            key = str(path.relative_to(root))
            if path.is_dir():
                result[key] = None
            else:
                result[key] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        return result

    return snapshot


@pytest.fixture
def make_db() -> Callable[..., Path]:
    """Builds a database with the real schema, then rewrites meta so a test can ask for an
    older or newer schema_version, a different journal mode, or a clean generation."""

    def build(
        path: Path, *, schema_version: int = schema.SCHEMA_VERSION, journal_mode: str = "WAL",
        last_clean_generation: int | None = None,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(f"PRAGMA journal_mode={journal_mode}")
            schema.create_schema(conn)
            conn.execute(
                "UPDATE meta SET schema_version = ?, last_clean_generation = ?", (schema_version, last_clean_generation),
            )
            conn.commit()
        finally:
            conn.close()
        return path

    return build


@dataclass(frozen=True)
class Project:
    """A real on-disk configuration (YAML, as the CLI loads it) with one approved_memory
    root. Subprocess tests load the very same files, so parent and child see one config."""

    root: Path
    config_dir: Path
    local_config: Path
    approved: Path
    state_dir: Path
    db_path: Path

    def load(self) -> AppConfig:
        return load_config(self.config_dir, self.local_config)

    @property
    def layout(self) -> StateLayout:
        return StateLayout(self.state_dir)

    def write_doc(self, name: str, body: str = "Body.\n") -> Path:
        path = self.approved / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {Path(name).stem}\n---\n{body}", encoding="utf-8")
        return path

    def canonical(self, name: str) -> Path:
        from agent_context.ownership.slug import canonical_path

        return canonical_path(self.approved / name, strict=False)


def build_project(tmp_path: Path, wake: dict | None = None) -> Project:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")
    approved = tmp_path / "approved"
    approved.mkdir(exist_ok=True)
    local = {
        "roots": [{"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": wake or {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_config = tmp_path / "sources.local.yaml"
    local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
    return Project(tmp_path, config_dir, local_config, approved, tmp_path / "state", tmp_path / "state" / "index.db")


@pytest.fixture
def make_project(tmp_path: Path) -> Callable[..., Project]:
    return lambda **kwargs: build_project(tmp_path, **kwargs)


@pytest.fixture
def project(make_project: Callable[..., Project]) -> Project:
    return make_project()


class RecordingSpawner:
    """Stands in for the detached-worker spawner: records every token id it is asked to start
    and never starts anything. Set `error` to make the next calls fail."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.error: Exception | None = None

    def __call__(self, token_id: str) -> None:
        self.calls.append(token_id)
        if self.error is not None:
            raise self.error


@pytest.fixture
def spawner() -> RecordingSpawner:
    return RecordingSpawner()


@pytest.fixture
def run_result() -> Callable[..., RunResult]:
    def build(
        outcome: str = "succeeded", reason_code: str | None = None, *, written: int = 0, deleted: int = 0,
        errors: int = 0, failed_sources: tuple[str, ...] = (), clean: bool = True, generation: int | None = 1,
        message: str | None = None, processed: tuple[tuple[str, str], ...] = (),
    ) -> RunResult:
        return RunResult(
            outcome, reason_code, written, deleted, errors, failed_sources, clean, generation, message, processed,
        )

    return build


@pytest.fixture
def put_marker(clock: "FakeClock") -> Callable[[StateLayout, Path], None]:
    def put(state: StateLayout, path: Path) -> None:
        write_marker(state, new_marker(path, reason="test", tool=None, clock=clock))

    return put


# Source text prepended to every subprocess script of the concurrency and crash tests. Kill
# points are injected HERE, by wrapping a durable boundary inside the child; src/ has no hook
# for it (C18). All clocks in children are fixed, so token and heartbeat ages are decided by
# the test, not by how long a loaded machine takes.
CHILD_PRELUDE = r"""
import json, os, signal, sys, time
from datetime import datetime, timezone
from pathlib import Path

from agent_context.config.loader import load_config

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)


class FixedClock:
    def now(self):
        return T0


def wait_for(path, timeout=120):
    deadline = time.monotonic() + timeout
    while not Path(path).exists():
        if time.monotonic() > deadline:
            raise SystemExit("timed out waiting for " + str(path))
        time.sleep(0.01)


def touch(path):
    Path(path).write_text("1")


def rendezvous(directory, name):
    # Every child announces itself, then waits for the parent's go-file: a start line, not a sleep.
    touch(Path(directory) / ("ready-" + name))
    wait_for(Path(directory) / "go")


def kill_after(module, name, when=lambda *args, **kwargs: True):
    real = getattr(module, name)

    def wrapper(*args, **kwargs):
        result = real(*args, **kwargs)
        if when(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGKILL)
        return result

    setattr(module, name, wrapper)


class FileSpawner:
    def __init__(self, path):
        self.path = path

    def __call__(self, token_id):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
        os.write(fd, (token_id + "\n").encode())
        os.close(fd)
"""


@pytest.fixture
def start_child(child_env: dict[str, str]):
    """Starts `python -c PRELUDE+body args...` with captured text pipes."""

    def start(body: str, *args: object) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-c", CHILD_PRELUDE + body, *map(str, args)], env=child_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    return start


@pytest.fixture
def finish_child():
    def finish(proc: subprocess.Popen, *, killed: bool = False, timeout: float = 180) -> str:
        stdout, stderr = proc.communicate(timeout=timeout)
        if killed:
            assert proc.returncode == -signal.SIGKILL, f"expected SIGKILL, got {proc.returncode}: {stderr}"
        else:
            assert proc.returncode == 0, stderr
        return stdout

    return finish


@pytest.fixture
def wait_for_file():
    def wait(path: Path, timeout: float = 120) -> None:
        deadline = time.monotonic() + timeout
        while not Path(path).exists():
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {path}")
            time.sleep(0.01)

    return wait
