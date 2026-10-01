"""Shared pytest fixtures for agent-context tests."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def write_bytes_file() -> Callable[[Path, bytes], Path]:
    """Return a callable that writes exact bytes to a path, creating parent dirs as needed.

    Tests use this instead of `Path.write_text()` so that CRLF, BOM and
    non-UTF-8 byte sequences reach disk unmodified. Exposed as a fixture
    (not a plain importable function) because the project has no
    `tests/__init__.py`, so cross-file `from conftest import ...` is not
    reliable under pytest's rootless test collection.
    """

    def _write(path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    return _write
