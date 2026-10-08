"""Shared fixtures for the runtime package tests. Everything lives under tmp_path; nothing
here reads the user's real config, home directory or agent-context state."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_context.config.models import AppConfig, LocalConfig, Overrides, WakeSettings
from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import schema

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
