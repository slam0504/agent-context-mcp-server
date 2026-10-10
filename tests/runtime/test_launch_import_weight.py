"""A hook must not pay for the sync core (spec 6.2 step 2): importing the launcher and running
every launcher entry point leaves the heavy modules unloaded."""
import json
import subprocess
import sys

FORBIDDEN = (
    "agent_context.store.sync", "agent_context.pipeline", "agent_context.adapters",
    "agent_context.runtime.coordinator", "agent_context.inventory",
)

_PROBE = """
import json, sys
from pathlib import Path

forbidden = json.loads(sys.argv[5])

def loaded():
    return sorted(
        name for name in sys.modules if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
    )

import agent_context.runtime.launch as launch
after_import = loaded()

from agent_context.config.loader import load_config
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
spawned = []
launch.launch_post_tool_use(config, [Path(sys.argv[3]) / "a.md"], cwd=Path(sys.argv[3]), tool="Edit", spawner=spawned.append)
launch.launch_session_start(config, spawner=spawned.append)
launch.wake_if_pending(config, spawner=spawned.append)
print(json.dumps({"after_import": after_import, "after_calls": loaded(), "spawned": len(spawned)}))
"""


def test_importing_and_running_the_launchers_loads_none_of_the_heavy_modules(project, child_env):
    project.write_doc("a.md")

    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, str(project.config_dir), str(project.local_config), str(project.approved), "unused", json.dumps(FORBIDDEN)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report["after_import"] == []
    assert report["after_calls"] == []
    assert report["spawned"] >= 1
    assert completed.stdout.strip().count("\n") == 0, "the launchers must not print"
