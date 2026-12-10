"""Subprocess import-boundary probes for ``agent-context workflow`` (M6)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from agent_context.workflow_adapter.contract import EXIT_OK, FORBIDDEN_WORKFLOW_MODULES
from tests.query.conftest import SHIPPED_CONFIG

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = _REPO_ROOT / "src"

_PROBE_SCRIPT = """
import io, json, sys
from agent_context.cli import main

argv = json.loads(sys.argv[1])
old_out, old_err = sys.stdout, sys.stderr
buf_out, buf_err = io.StringIO(), io.StringIO()
sys.stdout, sys.stderr = buf_out, buf_err
try:
    rc = main(argv)
finally:
    sys.stdout, sys.stderr = old_out, old_err

print(json.dumps({
    "rc": rc,
    "stdout": buf_out.getvalue(),
    "stderr": buf_err.getvalue(),
    "modules": sorted(sys.modules.keys()),
}))
"""


def _with_ranker(indexed_project):
    ranker_dst = indexed_project.config_dir / "ranker.yaml"
    if not ranker_dst.exists():
        shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ranker_dst)
    return indexed_project


def test_four_workflow_roles_never_import_forbidden_modules(
    indexed_project, tmp_path: Path
) -> None:
    _with_ranker(indexed_project)
    cfg_args = [
        "--config-dir", str(indexed_project.config_dir),
        "--local-config", str(indexed_project.local_config),
    ]
    report = tmp_path / "probe-report.md"
    report.write_text("Ref [ac:approved-memory/deploy-active.md]\n", encoding="utf-8")

    env = {**os.environ, "PYTHONPATH": str(_SRC_DIR), "PYTHONDONTWRITEBYTECODE": "1"}

    role_argvs = [
        ["workflow", "explorer", "--text", "reviewable commits", *cfg_args],
        ["workflow", "planner", "--text", "deployment procedure", *cfg_args],
        ["workflow", "builder", "--doc", "approved-memory/deploy-active.md", *cfg_args],
        ["workflow", "auditor", "--report", str(report), *cfg_args],
    ]
    for argv in role_argvs:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", _PROBE_SCRIPT, json.dumps(argv)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, f"probe crashed for {argv}: {proc.stderr}"
        data = json.loads(proc.stdout)
        assert data["rc"] == EXIT_OK, f"argv={argv} rc={data['rc']} err={data['stderr']}"
        loaded = set(data["modules"])
        violations = [
            mod
            for mod in FORBIDDEN_WORKFLOW_MODULES
            if any(m == mod or m.startswith(mod + ".") for m in loaded)
        ]
        assert not violations, f"argv={argv} imported forbidden modules: {violations}"
