"""The MCP SDK is an optional extra: it must import when installed, and the core
packages must never load it (plan Task 8; spec 4.4)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_PROBE = """
import json, sys
import agent_context.cli
import agent_context.query
print(json.dumps(sorted(
    name for name in sys.modules if name == "mcp" or name.startswith("mcp.")
)))
"""


def test_mcp_extra_is_importable():
    pytest.importorskip("mcp")
    from mcp.server.mcpserver import MCPServer  # mcp 2.x renamed v1 FastMCP to MCPServer

    assert callable(MCPServer)


def test_core_import_does_not_load_mcp():
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src")}
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == []
