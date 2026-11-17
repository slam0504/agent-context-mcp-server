"""The query library is read-only: importing it must not pull in any writer-side module
(plan Global Constraints; spec 4.3 item 3, 6.7)."""
import json
import os
import pkgutil
import subprocess
import sys
from pathlib import Path

FORBIDDEN = (
    "agent_context.store.sync",
    "agent_context.store.writer",
    "agent_context.pipeline",
    "agent_context.adapters",
    "agent_context.runtime.coordinator",
)

_PROBE = """
import importlib, json, pkgutil, sys
import agent_context.query as pkg
for info in pkgutil.iter_modules(pkg.__path__):
    importlib.import_module("agent_context.query." + info.name)
forbidden = sys.argv[1:]
print(json.dumps(sorted(
    name for name in sys.modules
    if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
)))
"""


def test_query_package_does_not_import_writer_modules():
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent.parent / "src")}
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, *FORBIDDEN], env=env, capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == []


def test_probe_covers_every_query_submodule():
    import agent_context.query as pkg

    names = {info.name for info in pkgutil.iter_modules(pkg.__path__)}
    assert {"parser", "ranker", "context", "errors", "snapshot", "engine"} <= names
