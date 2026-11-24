"""Plan 4 Task 10 Step 1 (feasibility only, no product behaviour): can a tool registered on the
MCPServer that `build_server` returns read the clientInfo of the session that called it?

The probe tool below is added by this test, on top of the real server object, the same way the
product tools are registered (`@server.tool`, sync function). Nothing here trusts a cwd or adds a flag.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402
from mcp.server.mcpserver import Context  # noqa: E402
from mcp.types import Implementation  # noqa: E402

from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, indexed_project  # noqa: E402,F401  (fixture reused)

SRC = str(Path(__file__).resolve().parent.parent / "src")
TIMEOUT = 60.0
CLIENT_A = Implementation(name="probe-host-a", version="1.2.3")
CLIENT_B = Implementation(name="probe-host-b", version="9.8.7")


def add_probe(server) -> None:
    @server.tool(name="probe_client_info")
    def probe_client_info(ctx: Context) -> str:
        params = ctx.session.client_params
        info = None if params is None else {"name": params.client_info.name, "version": params.client_info.version}
        return json.dumps({"client_info": info, "protocol_version": ctx.request_context.protocol_version, "pid": os.getpid()})


# The subprocess runs the same steps as cli._run_mcp_command, plus add_probe (same source as above).
_SERVER_SCRIPT = "import json\nimport os\nfrom mcp.server.mcpserver import Context\n\n" + inspect.getsource(add_probe) + """
import sys
from pathlib import Path
from agent_context.config.loader import load_config
from agent_context.mcp_server import build_server
from agent_context.query.ranker import load_ranker_config
from agent_context.runtime.statefiles import SYSTEM_CLOCK

config_dir, local_config = Path(sys.argv[1]), Path(sys.argv[2])
server = build_server(load_config(config_dir, local_config), load_ranker_config(config_dir), clock=SYSTEM_CLOCK)
add_probe(server)
server.run("stdio")
"""


@pytest.fixture
def config_paths(indexed_project: IndexedProject) -> tuple[Path, Path]:
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", indexed_project.config_dir / "ranker.yaml")
    return indexed_project.config_dir, indexed_project.local_config


@pytest.fixture
def stdio_server(config_paths, tmp_path: Path) -> StdioServerParameters:
    script = tmp_path / "probe_server.py"
    script.write_text(_SERVER_SCRIPT, encoding="utf-8")
    return StdioServerParameters(
        command=sys.executable,
        args=[str(script), str(config_paths[0]), str(config_paths[1])],
        env={"PYTHONPATH": SRC},
        cwd=tmp_path,
    )


async def _probe(client: Client) -> dict:
    result = await client.call_tool("probe_client_info", {})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _two_overlapping_sessions(target, mode: str) -> tuple[list[dict], list[dict]]:
    """Both sessions are open at once and their calls alternate, then run concurrently."""

    async def main():
        async with Client(target, client_info=CLIENT_A, mode=mode) as a, Client(target, client_info=CLIENT_B, mode=mode) as b:
            seen_a, seen_b = [await _probe(a)], [await _probe(b)]
            seen_a.append(await _probe(a))
            seen_b.append(await _probe(b))
            more = await asyncio.gather(_probe(a), _probe(b), _probe(a), _probe(b))
            return seen_a + [more[0], more[2]], seen_b + [more[1], more[3]]

    return asyncio.run(asyncio.wait_for(main(), TIMEOUT))


def _assert_each_session_sees_its_own_client(seen_a: list[dict], seen_b: list[dict]) -> None:
    assert [s["client_info"] for s in seen_a] == [{"name": "probe-host-a", "version": "1.2.3"}] * 4
    assert [s["client_info"] for s in seen_b] == [{"name": "probe-host-b", "version": "9.8.7"}] * 4


# "legacy" = the initialize handshake; "auto" = the SDK client's default (it probes server/discover first).
@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_tool_reads_its_own_sessions_client_info_over_stdio(stdio_server, mode, capsys):
    seen_a, seen_b = _two_overlapping_sessions(stdio_server, mode)
    with capsys.disabled():
        print(f"\n[evidence stdio mode={mode}] a={seen_a[0]} b={seen_b[0]}")
    _assert_each_session_sees_its_own_client(seen_a, seen_b)
    # stdio: one server process per session, and neither is the test process.
    assert len({s["pid"] for s in seen_a}) == 1 and len({s["pid"] for s in seen_b}) == 1
    assert len({seen_a[0]["pid"], seen_b[0]["pid"], os.getpid()}) == 3
    # The product tools are still served by the same server object.
    async def tools():
        async with Client(stdio_server, mode=mode) as client:
            return sorted(t.name for t in (await client.list_tools()).tools)

    assert asyncio.run(asyncio.wait_for(tools(), TIMEOUT)) == ["get_context", "probe_client_info", "search_context"]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_one_server_object_keeps_client_info_per_session(config_paths, mode, capsys):
    """Stricter than stdio: two sessions share ONE server object in ONE process, so a server-global
    slot for clientInfo would make one of them read the other's."""
    from agent_context.config.loader import load_config
    from agent_context.mcp_server import build_server
    from agent_context.query.ranker import load_ranker_config
    from agent_context.runtime.statefiles import SYSTEM_CLOCK

    server = build_server(load_config(*config_paths), load_ranker_config(config_paths[0]), clock=SYSTEM_CLOCK)
    add_probe(server)
    seen_a, seen_b = _two_overlapping_sessions(server, mode)
    with capsys.disabled():
        print(f"\n[evidence in-process mode={mode}] a={seen_a[0]} b={seen_b[0]}")
    _assert_each_session_sees_its_own_client(seen_a, seen_b)
    assert {s["pid"] for s in seen_a + seen_b} == {os.getpid()}
