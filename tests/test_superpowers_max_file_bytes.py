"""M5.5 regression test: 1.2 MB superpowers_docs plan ingests cleanly without too_large error."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_superpowers_docs_1_2mb_ingests_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "sample-repo"
    plans_dir = repo / "docs" / "superpowers" / "plans"
    plans_dir.mkdir(parents=True)
    # Initialize git repo so discovery recognizes it
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    # Create a ~1.25 MB markdown plan file (> 1 MiB old limit, < 4 MiB new limit)
    body = "# Large Plan\n\n" + ("Line of plan content for M5.5 regression test.\n" * 28000)
    plan_file = plans_dir / "2026-10-08-large-plan.md"
    plan_file.write_text(body, encoding="utf-8")
    assert plan_file.stat().st_size > 1_048_576

    state_dir = tmp_path / "state"
    db_path = state_dir / "index.db"
    local_cfg = tmp_path / "sources.local.yaml"
    local_cfg.write_text(
        f"""roots: []
scan_roots:
  - scan_root_id: test-root
    path: {tmp_path}
    max_depth: 3
    exclude_dirs:
      - .git
    follow_symlinks: false
discovered_sources:
  - kind: superpowers_docs
    scan_root_id: test-root
state_dir: {state_dir}
db_path: {db_path}
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOME"] = str(tmp_path)

    reconcile = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "agent_context.cli",
            "reconcile",
            "--config-dir",
            str(REPO_ROOT / "config"),
            "--local-config",
            str(local_cfg),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert reconcile.returncode == 0, reconcile.stdout + reconcile.stderr

    doctor = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "agent_context.cli",
            "doctor",
            "--json",
            "--config-dir",
            str(REPO_ROOT / "config"),
            "--local-config",
            str(local_cfg),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    payload = json.loads(doctor.stdout)
    assert payload["state"] == "clean", payload
    assert payload["ingest_errors"]["count"] == 0, payload["ingest_errors"]
    assert payload["full_sync"]["last_result"] == "succeeded", payload["full_sync"]

    # Confirm the 1.2 MB plan file was actually ingested into index.db
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT relative_path FROM documents WHERE relative_path LIKE '%2026-10-08-large-plan.md'"
        ).fetchall()
    assert len(rows) == 1, f"expected 1 indexed large plan doc, got {rows}"
