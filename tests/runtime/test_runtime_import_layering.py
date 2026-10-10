"""The state-file layer must stay importable from a hook path without pulling in the sync
core (spec 6.2 step 2). Each module is imported in a fresh interpreter so a violation names
the module that caused it."""
import subprocess
import sys

import pytest

FORBIDDEN = ("agent_context.store.sync", "agent_context.pipeline", "agent_context.adapters")

LAYERED_MODULES = [
    "agent_context.runtime.statefiles",
    "agent_context.runtime.status",
    "agent_context.runtime.pending",
    "agent_context.runtime.observe",
    "agent_context.runtime.wake",
    "agent_context.runtime.worklog",
    "agent_context.runtime.trigger",
]

_PROBE = """
import importlib, json, sys
importlib.import_module(sys.argv[1])
forbidden = sys.argv[2:]
loaded = sorted(
    name for name in sys.modules
    if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
)
print(json.dumps(loaded))
"""


@pytest.mark.parametrize("module", LAYERED_MODULES)
def test_module_does_not_load_the_sync_core(module, child_env):
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, module, *FORBIDDEN],
        env=child_env, capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"
