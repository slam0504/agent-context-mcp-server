"""A hook must not pay for the sync core, the writer, the pipeline, the adapters, the
coordinator or the inventory, for any event (Plan 4 constraints; mirrors
tests/runtime/test_launch_import_weight.py)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

FORBIDDEN = (
    "agent_context.store.sync", "agent_context.store.writer", "agent_context.pipeline", "agent_context.adapters",
    "agent_context.runtime.coordinator", "agent_context.inventory",
)
FIXTURES = Path(__file__).parent / "fixtures" / "claude_code"

_PROBE = """
import json, os, sys

forbidden = json.loads(sys.argv[1])
from agent_context.cli import main
import agent_context.hooks.entry as entry

# No real detached worker: it would outlive the test. The rest of the path stays production's.
entry.spawn_detached = lambda args, layout: (lambda token_id: None)
entry.PROMPT_DEADLINE_MS = 60000  # the probe measures imports, not the deadline

code = main(sys.argv[2:])
loaded = sorted(
    name for name in sys.modules if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
)
queried = "agent_context.query.engine" in sys.modules
sys.stderr.write("PROBE " + json.dumps({"code": code, "loaded": loaded, "queried": queried}) + "\\n")
"""


@pytest.mark.parametrize(
    ("event", "fixture"),
    [
        ("post-tool-use", "post_tool_use_write.json"),
        ("session-start", "session_start_startup.json"),
        ("session-end", "session_end_other.json"),
        ("user-prompt-submit", "user_prompt_submit_plain.json"),
    ],
)
def test_hook_entry_for_every_event_loads_none_of_the_heavy_modules(event, fixture, project, child_env):
    project.write_doc("a.md")
    payload = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
    payload["cwd"] = str(project.root)
    if event == "post-tool-use":
        payload["tool_input"] = {"file_path": str(project.approved / "a.md")}

    completed = subprocess.run(
        [
            sys.executable, "-c", _PROBE, json.dumps(FORBIDDEN), "hook", event,
            "--config-dir", str(project.config_dir), "--local-config", str(project.local_config),
        ],
        input=json.dumps(payload).encode(), env=child_env, capture_output=True, check=False, timeout=60,
    )

    stderr = completed.stderr.decode()
    assert completed.returncode == 0, stderr
    assert completed.stdout == b""
    report = json.loads(next(line for line in stderr.splitlines() if line.startswith("PROBE ")).removeprefix("PROBE "))
    assert report == {"code": 0, "loaded": [], "queried": False}  # off by default: the query stack stays unloaded


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_prompt_hook_in_shadow_and_on_mode_reaches_the_search_without_the_heavy_modules(mode, project, child_env):
    import shutil

    import yaml

    from agent_context.store import sync
    from tests.hooks.prompt_support import HINT_YAML
    from tests.query.conftest import SHIPPED_CONFIG

    project.write_doc("a.md", "Reply with the word OK as asked.\n")
    (project.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump(HINT_YAML), encoding="utf-8")
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", project.config_dir / "ranker.yaml")
    local = yaml.safe_load(project.local_config.read_text(encoding="utf-8"))
    local["auto_hint"] = {"mode": mode}
    project.local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    payload = json.loads((FIXTURES / "user_prompt_submit_plain.json").read_text(encoding="utf-8"))
    payload["cwd"] = str(project.root)

    completed = subprocess.run(
        [
            sys.executable, "-c", _PROBE, json.dumps(FORBIDDEN), "hook", "user-prompt-submit",
            "--config-dir", str(project.config_dir), "--local-config", str(project.local_config),
        ],
        input=json.dumps(payload).encode(), env=child_env, capture_output=True, check=False, timeout=60,
    )

    stderr = completed.stderr.decode()
    assert completed.returncode == 0, stderr
    if mode == "shadow":
        assert completed.stdout == b""
    report = json.loads(next(line for line in stderr.splitlines() if line.startswith("PROBE ")).removeprefix("PROBE "))
    assert report == {"code": 0, "loaded": [], "queried": True}
