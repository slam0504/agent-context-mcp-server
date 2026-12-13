"""Shared test helpers for agent-neutral installer and uninstaller test suites."""
from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
BASH_BIN: str = "/bin/bash" if Path("/bin/bash").exists() else "bash"


def run_bash(
    script_body: str,
    env: Mapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
    input_text: str | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Execute a bash snippet using system bash (Bash 3.2 on macOS) and return CompletedProcess."""
    proc_env = os.environ.copy()
    proc_env.pop("BASH_ENV", None)
    proc_env.pop("ENV", None)
    if env is not None:
        for key, value in env.items():
            proc_env[key] = str(value)
    return subprocess.run(
        [BASH_BIN, "-c", script_body],
        cwd=cwd or REPO_ROOT,
        env=proc_env,
        input=input_text,
        capture_output=True,
        text=True,
        check=check,
    )


def make_isolated_home(tmp_path: Path, name: str = "home") -> Path:
    """Create and return an isolated temporary HOME directory."""
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    return home


def tree_hashes(root: Path) -> dict[str, str]:
    """Return a deterministic SHA-256 snapshot of all files under root."""
    if not root.exists():
        return {}
    snapshot: dict[str, str] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        if entry.is_symlink():
            target_digest = hashlib.sha256(os.readlink(entry).encode("utf-8")).hexdigest()
            snapshot[rel] = f"symlink:{target_digest}"
        elif entry.is_file():
            snapshot[rel] = hashlib.sha256(entry.read_bytes()).hexdigest()
    return snapshot


def record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    import json

    record = {
        "case_id": case_id,
        "test_id": test_id,
        "mode": mode,
        "detail": detail,
    }
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
