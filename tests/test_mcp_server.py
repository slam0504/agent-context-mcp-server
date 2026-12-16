"""The MCP server end to end: a real `python -m agent_context.cli mcp` subprocess driven by the
SDK's stdio client. This proves the protocol integration with the SDK client, not a real host.
Everything lives under tmp_path; the index comes from the real writer (indexed_project)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402
from mcp.types import (  # noqa: E402
    CLIENT_CAPABILITIES_META_KEY,
    CLIENT_INFO_META_KEY,
    PROTOCOL_VERSION_META_KEY,
    Implementation,
)
from mcp_types.version import LATEST_MODERN_VERSION  # noqa: E402

from agent_context.ownership.slug import claude_slug  # noqa: E402
from agent_context.store import schema  # noqa: E402
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, indexed_project  # noqa: E402,F401  (fixture reused)

SRC = str(Path(__file__).resolve().parent.parent / "src")
TIMEOUT = 60.0


@pytest.fixture
def server(indexed_project: IndexedProject, tmp_path: Path) -> StdioServerParameters:
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", indexed_project.config_dir / "ranker.yaml")
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m", "agent_context.cli", "mcp",
            "--config-dir", str(indexed_project.config_dir), "--local-config", str(indexed_project.local_config),
        ],
        env={"PYTHONPATH": SRC},
        cwd=tmp_path,  # D2: the server's own cwd is never a project source
    )


def _session(params: StdioServerParameters, steps):
    """Run steps(client) against one server process, bounded so a hung server cannot hang the suite."""

    async def main():
        async with Client(params) as client:
            return await steps(client)

    return asyncio.run(asyncio.wait_for(main(), TIMEOUT))


def _decode(result) -> dict:
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


def _call(params, tool: str, arguments: dict):
    async def steps(client):
        return await client.call_tool(tool, arguments)

    result = _session(params, steps)
    return result, _decode(result)


def _keys(payload: dict) -> set[str]:
    return {f"{r['source_root_id']}/{r['relative_path']}" for r in payload["results"]}


def test_lists_exactly_two_tools(server):
    async def steps(client):
        return (await client.list_tools()).tools

    tools = _session(server, steps)
    assert sorted(t.name for t in tools) == ["get_context", "search_context"]
    get_tool = next(t for t in tools if t.name == "get_context")
    assert "covered_range" in get_tool.description and "empty" in get_tool.description
    search_tool = next(t for t in tools if t.name == "search_context")
    assert search_tool.input_schema["properties"]["limit"]["default"] == 10


def test_search_context_with_cwd_returns_project_and_global(server, indexed_project):
    alpha = indexed_project.repo_dirs["alpha"]
    result, payload = _call(server, "search_context", {"query": "rollout", "cwd": str(alpha), "scope": "default"})
    assert not result.is_error
    assert payload["project_context"]["source"] == "cwd"
    assert indexed_project.project_ids["alpha"] in payload["project_context"]["project_ids"]
    assert payload["project_context"]["trusted"] is True
    _, global_payload = _call(server, "search_context", {"query": "Always prefer small reviewable commits", "cwd": str(alpha)})
    assert "approved-memory/global-style.md" in _keys(global_payload)
    assert any("alpha-hint.md" in k for k in _keys(payload))
    assert not any("beta-hint.md" in k for k in _keys(payload))
    assert {"source", "project_ids", "trusted"} == set(payload["project_context"])
    assert set(payload["freshness"]) == {
        "observed_state", "reason", "index_generation", "last_clean_generation",
        "last_reconcile_completed_at", "pending_work", "stale",
    }
    assert {"scope", "ranker_version", "like_truncated", "broader_scope_matches"} <= set(payload)


def test_search_context_without_cwd_or_project_is_global_only(server):
    result, payload = _call(server, "search_context", {"query": "rollout"})
    assert not result.is_error
    assert payload["project_context"] == {"source": "none", "project_ids": [], "trusted": False}
    assert not any("hint" in k for k in _keys(payload))
    _, global_payload = _call(server, "search_context", {"query": "Always prefer small reviewable commits"})
    assert "approved-memory/global-style.md" in _keys(global_payload)


def test_cwd_and_project_together_is_tool_error(server, indexed_project):
    alpha = str(indexed_project.repo_dirs["alpha"])
    for tool, extra in (
        ("search_context", {"query": "rollout"}),
        ("get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"}),
    ):
        result, payload = _call(server, tool, {**extra, "cwd": alpha, "project": "x"})
        assert result.is_error is True
        assert payload["error"]["code"] == "conflicting_project_arguments"
        assert set(payload) == {"error"}


def test_response_contains_no_absolute_path(server, indexed_project, tmp_path):
    alpha = str(indexed_project.repo_dirs["alpha"])
    _, found = _call(server, "search_context", {"query": "rollout", "cwd": alpha, "scope": "all"})
    assert found["results"]
    rel = next(r for r in found["results"] if "alpha-hint.md" in r["relative_path"])
    _, got = _call(server, "get_context", {
        "source_root_id": rel["source_root_id"], "relative_path": rel["relative_path"], "cwd": alpha,
    })
    assert got["segments"]
    result, missing = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "nope.md"})
    assert result.is_error is True and missing["error"]["code"] == "not_found"
    for payload in (found, got, missing):
        text = json.dumps(payload)
        assert str(tmp_path) not in text
        assert str(tmp_path.resolve()) not in text
        assert "canonical_path" not in text and "ownership_evidence" not in text


def test_get_context_returns_segments_and_ranges(server):
    _, payload = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"})
    assert payload["document"]["relative_path"] == "global-style.md"
    assert "small reviewable commits" in payload["segments"][0]["text"]
    assert payload["truncated"] is False and payload["requested_range"] is None
    assert payload["covered_range"] is not None
    _, empty = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "global-style.md", "start_line": 500, "end_line": 600,
    })
    assert empty["segments"] == [] and empty["covered_range"] is None
    assert empty["requested_range"] == [500, 600]
    assert (empty["document"]["start_line"], empty["document"]["end_line"]) == (0, 0)


def test_get_context_rejects_half_open_range(server):
    result, payload = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "global-style.md", "start_line": 3,
    })
    assert result.is_error and payload["error"]["code"] == "invalid_arguments"


def test_limit_over_max_is_invalid_arguments(server):
    result, payload = _call(server, "search_context", {"query": "rollout", "limit": 21})
    assert result.is_error and payload["error"]["code"] == "invalid_arguments"
    result, payload = _call(server, "search_context", {"query": "commits", "limit": 20})
    assert not result.is_error


def test_get_context_cannot_bypass_scope_with_known_ids(server, indexed_project):
    alpha = str(indexed_project.repo_dirs["alpha"])
    beta_rel = f"{claude_slug(indexed_project.repo_dirs['beta'].resolve())}/memory/beta-hint.md"
    args = {"source_root_id": "claude-auto-memory", "relative_path": beta_rel}
    for extra in ({"cwd": alpha}, {}, {"project": indexed_project.project_ids["alpha"]}):
        result, payload = _call(server, "get_context", {**args, **extra})
        assert result.is_error and payload["error"]["code"] == "not_found", extra
    # excluded stays hidden even with an explicit scope=all
    result, payload = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "excluded-note.md", "scope": "all",
    })
    assert result.is_error and payload["error"]["code"] == "not_found"
    # the explicit cross-project request is allowed
    result, payload = _call(server, "get_context", {**args, "scope": "all", "cwd": alpha})
    assert not result.is_error


def test_schema_upgrade_during_server_life_fails_next_call(server, indexed_project):
    async def steps(client):
        first = await client.call_tool("search_context", {"query": "commits"})
        conn = sqlite3.connect(indexed_project.db_path)
        conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        conn.commit()
        conn.close()
        second = await client.call_tool("search_context", {"query": "commits"})
        return first, second

    first, second = _session(server, steps)
    assert not first.is_error
    assert second.is_error is True
    error = _decode(second)["error"]
    assert error["code"] == "index_unavailable" and "schema_newer" in error["message"]
    assert str(indexed_project.db_path) not in json.dumps(error)


def test_missing_index_is_structured_error_not_traceback(server, indexed_project):
    indexed_project.db_path.unlink()
    result, payload = _call(server, "search_context", {"query": "commits"})
    assert result.is_error is True
    assert payload["error"]["code"] == "index_unavailable" and "no_index" in payload["error"]["message"]
    assert "Traceback" not in json.dumps(payload)
    result, payload = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"})
    assert result.is_error and payload["error"]["code"] == "index_unavailable"


def test_unresolvable_cwd_searches_global_only(server, tmp_path):
    async def steps(client):
        return [
            await client.call_tool("search_context", {"query": "rollout commits", "cwd": cwd})
            for cwd in ("relative/path", str(tmp_path / "does-not-exist"))
        ]

    for result in _session(server, steps):
        assert not result.is_error
        payload = _decode(result)
        assert payload["project_context"] == {"source": "cwd", "project_ids": [], "trusted": False}
        assert payload["results"]
        assert all(r["scope"] == "global" for r in payload["results"])
        assert not any("hint" in k for k in _keys(payload))


def test_get_context_hides_copies_and_missing_documents_alike(server, indexed_project):
    beta_rel = f"{claude_slug(indexed_project.repo_dirs['beta'].resolve())}/memory/beta-hint.md"

    async def steps(client):
        mirror = await client.call_tool("get_context", {"source_root_id": "a-mirror", "relative_path": "identical.md"})
        missing = await client.call_tool("get_context", {"source_root_id": "approved-memory", "relative_path": "nope.md"})
        out_of_scope = await client.call_tool(
            "get_context", {"source_root_id": "claude-auto-memory", "relative_path": beta_rel},
        )
        return mirror, missing, out_of_scope

    mirror, missing, out_of_scope = _session(server, steps)
    for result in (mirror, missing, out_of_scope):
        assert result.is_error is True
        assert set(_decode(result)) == {"error"}  # no document or segments
    assert _decode(mirror)["error"]["code"] == "not_representative"
    assert "approved-memory:identical.md" in _decode(mirror)["error"]["message"]
    assert _decode(missing)["error"]["code"] == "not_found"
    assert _decode(missing)["error"] == _decode(out_of_scope)["error"]  # same code and message: no existence leak


def test_mcp_search_response_keys_are_unchanged(server):
    """Plan 4 D8: SearchResult gained hint fields, but the MCP result allowlist must not."""
    from agent_context.mcp_server import _RESULT_FIELDS

    _, payload = _call(server, "search_context", {"query": "small reviewable commits", "scope": "all"})
    assert payload["results"]
    for result in payload["results"]:
        assert set(result) == set(_RESULT_FIELDS)


# --- Plan 4 Task 10 (D20): --trust-process-cwd-for NAME@VERSION ------------------------------------
# Every server below runs with its process cwd inside the alpha repo unless a test says otherwise.
# Whether that cwd may stand in for the missing cwd/project arguments depends only on the flag and on
# the clientInfo of the request being served. "legacy" is the initialize handshake; "auto" is the SDK
# client's default, which this server answers on the 2026-07-28 per-request envelope.

HOST = Implementation(name="probe-host", version="1.2.3")
TRUST_HOST = "probe-host@1.2.3"
LISTED = {"name": "probe-host", "version": "1.2.3"}
OTHER_VERSION = {"name": "probe-host", "version": "1.2.4"}
GLOBAL_ONLY = {"source": "none", "project_ids": [], "trusted": False}
UNTRUSTED_PROCESS_CWD = {"source": "process_cwd", "project_ids": [], "trusted": False}
# A global document the fixture is known to index, and a query that finds it (see the tests above).
GLOBAL_QUERY = "Always prefer small reviewable commits"
GLOBAL_KEY = "approved-memory/global-style.md"
GLOBAL_DOC = {"source_root_id": "approved-memory", "relative_path": "global-style.md"}
GLOBAL_TEXT = "small reviewable commits"
MODES = ["legacy", "auto"]
ERAS = ["legacy", "modern"]
LEGACY_PROTOCOL_VERSION = "2025-11-25"
RAW_STEP_TIMEOUT = 30.0
RAW_EXIT_TIMEOUT = 10.0
_OMITTED = object()
INVALID_PARAMS = -32602

Answers = list[tuple[bool, dict]]  # (is_error, decoded payload) per call, in call order
# What a raw session records, instead of a tool answer, for a request it expected the SDK to refuse.
REJECTED: tuple[bool, dict] = (True, {"rejected_before_the_tool": INVALID_PARAMS})


@dataclass(frozen=True)
class Malformed:
    """A clientInfo value that is present but is not a {name, version} object. On the 2026-07-28
    envelope the SDK validates the request's `_meta` before any tool runs and refuses the whole
    request (-32602); only an omitted or null clientInfo reaches the tool as "not supplied"."""

    value: object


MALFORMED = {
    "no-version": Malformed({"name": "probe-host"}),
    "no-name": Malformed({"version": "1.2.3"}),
    "string": Malformed("probe-host@1.2.3"),
}


def _assert_rejected_before_the_tool(message: dict, request_id: int) -> None:
    """Exactly the refusal expected, not just any JSON-RPC error."""
    assert message.get("id") == request_id, message
    assert "result" not in message, message
    assert isinstance(message.get("error"), dict), message
    assert message["error"].get("code") == INVALID_PARAMS, message


def _server_in(indexed_project: IndexedProject, cwd: Path, *trusted: str) -> StdioServerParameters:
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", indexed_project.config_dir / "ranker.yaml")
    flags = [arg for entry in trusted for arg in ("--trust-process-cwd-for", entry)]
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m", "agent_context.cli", "mcp",
            "--config-dir", str(indexed_project.config_dir), "--local-config", str(indexed_project.local_config),
            *flags,
        ],
        env={"PYTHONPATH": SRC},
        cwd=cwd,
    )


def _hint(indexed_project: IndexedProject, name: str) -> dict:
    relative = f"{claude_slug(indexed_project.repo_dirs[name].resolve())}/memory/{name}-hint.md"
    return {"source_root_id": "claude-auto-memory", "relative_path": relative}


def _calls(indexed_project: IndexedProject, extra: dict | None = None, hint: str = "alpha") -> list[tuple[str, dict]]:
    """The four calls every scenario makes, with no cwd/project unless `extra` adds one:
    search for project documents, read one project document, search for a known global document,
    read that global document. A fallback must keep the last two working, not just hide the first two."""
    extra = extra or {}
    return [
        ("search_context", {"query": "rollout", **extra}),
        ("get_context", {**_hint(indexed_project, hint), **extra}),
        ("search_context", {"query": GLOBAL_QUERY, **extra}),
        ("get_context", {**GLOBAL_DOC, **extra}),
    ]


def _ask(params: StdioServerParameters, client_info: Implementation, mode: str, calls: list[tuple[str, dict]]) -> Answers:
    async def main():
        async with Client(params, client_info=client_info, mode=mode) as client:
            answers = []
            for tool, arguments in calls:
                result = await client.call_tool(tool, arguments)
                answers.append((bool(result.is_error), _decode(result)))
            return answers

    return asyncio.run(asyncio.wait_for(main(), TIMEOUT))


def _assert_global_only(answers: Answers, context: dict = GLOBAL_ONLY) -> None:
    """No project document is visible, and the global ones still are (an implementation that answers
    every fallback with nothing must not pass)."""
    (search_error, found), (get_error, got), (global_search_error, global_found), (global_get_error, global_doc) = answers
    assert search_error is False and found["project_context"] == context
    assert not any("hint" in k for k in _keys(found))
    assert all(r["scope"] == "global" for r in found["results"])
    # The project document exists, but nothing vouches for the project: same answer as a missing one.
    assert get_error is True and got["error"]["code"] == "not_found"
    assert global_search_error is False and global_found["project_context"] == context
    assert GLOBAL_KEY in _keys(global_found)
    assert all(r["scope"] == "global" for r in global_found["results"])
    assert global_get_error is False and global_doc["project_context"] == context
    assert global_doc["document"]["relative_path"] == "global-style.md"
    assert GLOBAL_TEXT in global_doc["segments"][0]["text"]


def _assert_project_visible(indexed_project: IndexedProject, answers: Answers, *, source: str, name: str, other: str) -> None:
    (search_error, found), (get_error, got), (global_search_error, global_found), (global_get_error, global_doc) = answers
    context = found["project_context"]
    assert search_error is False and context["source"] == source and context["trusted"] is True
    assert indexed_project.project_ids[name] in context["project_ids"]
    assert indexed_project.project_ids[other] not in context["project_ids"]
    assert any(f"{name}-hint.md" in k for k in _keys(found))
    assert not any(f"{other}-hint.md" in k for k in _keys(found))
    assert get_error is False and got["project_context"] == context
    assert got["document"]["relative_path"].endswith(f"{name}-hint.md")
    assert global_search_error is False and global_found["project_context"] == context
    assert GLOBAL_KEY in _keys(global_found)
    assert global_get_error is False and GLOBAL_TEXT in global_doc["segments"][0]["text"]


def _assert_alpha_from_process_cwd(indexed_project: IndexedProject, answers: Answers) -> None:
    _assert_project_visible(indexed_project, answers, source="process_cwd", name="alpha", other="beta")


@pytest.mark.parametrize("mode", MODES)
def test_process_cwd_is_ignored_without_the_flag(indexed_project, mode):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"])
    _assert_global_only(_ask(params, HOST, mode, _calls(indexed_project)))


@pytest.mark.parametrize("mode", MODES)
def test_process_cwd_is_used_for_a_listed_client(indexed_project, mode):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    _assert_alpha_from_process_cwd(indexed_project, _ask(params, HOST, mode, _calls(indexed_project)))


def test_trust_flag_is_repeatable(indexed_project):
    # The same valid entry given twice is accepted.
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], "other-host@0.1.0", TRUST_HOST, TRUST_HOST)
    for client in (HOST, Implementation(name="other-host", version="0.1.0")):
        _assert_alpha_from_process_cwd(indexed_project, _ask(params, client, "legacy", _calls(indexed_project)))
    # Listing two clients does not list their cross product.
    mixed = Implementation(name="other-host", version="1.2.3")
    _assert_global_only(_ask(params, mixed, "legacy", _calls(indexed_project)))


def test_trust_entries_are_compared_without_case_folding(indexed_project):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], "Probe-Host@1.2.3-RC1")
    _assert_global_only(_ask(params, HOST, "legacy", _calls(indexed_project)))
    lower = Implementation(name="probe-host", version="1.2.3-rc1")
    _assert_global_only(_ask(params, lower, "legacy", _calls(indexed_project)))
    exact = Implementation(name="Probe-Host", version="1.2.3-RC1")
    _assert_alpha_from_process_cwd(indexed_project, _ask(params, exact, "legacy", _calls(indexed_project)))


@pytest.mark.parametrize(("name", "version"), [
    ("probe-host", "1.2.4"),
    ("probe-host", "1.2.30"),  # the listed version is a prefix of this one
    ("probe-host", "1.2"),  # ... and this one is a prefix of the listed version
    ("probe-host", "1.2.3 "),  # the client's own value is not trimmed either
    ("probe-host", " 1.2.3"),
    (" probe-host", "1.2.3"),
    ("probe-host", "v1.2.3"),
    ("Probe-Host", "1.2.3"),
    ("probe-host-x", "1.2.3"),
    ("probe", "1.2.3"),
    ("1.2.3", "probe-host"),
    ("probe-host@1.2.3", "1.2.3"),
    ("probe", "host@1.2.3"),
])
def test_process_cwd_is_ignored_for_another_client_version(indexed_project, name, version):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    client = Implementation(name=name, version=version)
    _assert_global_only(_ask(params, client, "legacy", _calls(indexed_project)))


def test_process_cwd_is_ignored_for_another_client_version_on_the_modern_envelope(indexed_project):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    client = Implementation(name="probe-host", version="1.2.4")
    _assert_global_only(_ask(params, client, "auto", _calls(indexed_project)))


# --- hand-written JSON-RPC: the SDK client always sends clientInfo and hides the server's stderr ---


@dataclass
class RawRun:
    answers: Answers
    stderr: str
    stray_stdout: list[str]  # stdout lines that are not JSON-RPC messages
    returncode: int | None

    @property
    def stderr_lines(self) -> list[str]:
        return [line for line in self.stderr.splitlines() if line.strip()]


def _jsonrpc(line: bytes) -> dict | None:
    try:
        message = json.loads(line)
    except ValueError:
        return None
    return message if isinstance(message, dict) and message.get("jsonrpc") == "2.0" else None


async def _raw_request(process, frame: dict, stray: list[str]) -> dict:
    process.stdin.write((json.dumps(frame) + "\n").encode())
    await process.stdin.drain()
    while True:
        line = await asyncio.wait_for(process.stdout.readline(), RAW_STEP_TIMEOUT)
        assert line, f"the server closed stdout before answering request {frame['id']} ({frame['method']})"
        message = _jsonrpc(line)
        if message is None:
            stray.append(line.decode(errors="replace"))
        elif message.get("id") == frame["id"]:
            return message


async def _raw_finish(process, stray: list[str]) -> str:
    """Close stdin and let the server leave on its own; kill it only when it does not. Never raises,
    so a failure while shutting down cannot replace the failure that brought us here."""
    try:
        process.stdin.close()
        rest = await asyncio.wait_for(process.stdout.read(), RAW_EXIT_TIMEOUT)
        stray.extend(
            line.decode(errors="replace") for line in rest.splitlines() if line.strip() and _jsonrpc(line) is None
        )
        await asyncio.wait_for(process.wait(), RAW_EXIT_TIMEOUT)
        return "exited on its own after stdin closed"
    except Exception as exc:  # noqa: BLE001  (reported in the outcome below, never raised)
        outcome = f"did not exit cleanly ({exc!r})"
        try:
            if process.returncode is None:
                process.kill()
                outcome += "; killed"
            await asyncio.wait_for(process.wait(), RAW_EXIT_TIMEOUT)
        except Exception as cleanup_exc:  # noqa: BLE001
            outcome += f"; cleanup failed ({cleanup_exc!r})"
        return outcome


def _raw_session(
    params: StdioServerParameters, calls: list[tuple[object, str, dict]], *, handshake: dict | None = None,
) -> RawRun:
    """Drive ONE server process with hand-written frames and keep its stderr.

    Each call is (clientInfo value, _OMITTED or Malformed(value), tool, arguments). Without `handshake`
    every request carries its own 2026-07-28 envelope with that clientInfo. With `handshake` (a
    clientInfo object) the connection opens with the initialize handshake instead and the per-call
    value is unused. A Malformed sender must be refused with -32602 and no result, and is recorded as
    REJECTED; every other request must produce a tool result.
    A failed exchange is re-raised with the server's stderr and the way the process ended.
    """

    async def main() -> RawRun:
        with tempfile.TemporaryFile() as stderr_file:
            process = await asyncio.create_subprocess_exec(
                params.command, *params.args, cwd=params.cwd, env={**os.environ, **(params.env or {})},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=stderr_file, limit=2**22,
            )
            stray: list[str] = []
            answers: Answers = []
            failure: Exception | None = None
            try:
                try:
                    if handshake is not None:
                        opened = await _raw_request(process, {
                            "jsonrpc": "2.0", "id": 0, "method": "initialize",
                            "params": {"protocolVersion": LEGACY_PROTOCOL_VERSION, "capabilities": {}, "clientInfo": handshake},
                        }, stray)
                        assert "result" in opened, opened
                        process.stdin.write(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
                        await process.stdin.drain()
                    for request_id, (client_info, tool, arguments) in enumerate(calls, start=1):
                        malformed = isinstance(client_info, Malformed)
                        if malformed:
                            assert handshake is None, "a Malformed sender only means something on the envelope"
                            client_info = client_info.value
                        call: dict = {"name": tool, "arguments": arguments}
                        if handshake is None:
                            meta: dict = {PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION, CLIENT_CAPABILITIES_META_KEY: {}}
                            if client_info is not _OMITTED:
                                meta[CLIENT_INFO_META_KEY] = client_info
                            call["_meta"] = meta
                        message = await _raw_request(
                            process, {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": call}, stray,
                        )
                        if malformed:
                            _assert_rejected_before_the_tool(message, request_id)
                            answers.append(REJECTED)
                            continue
                        assert "result" in message, message
                        content = message["result"]["content"]
                        assert len(content) == 1, message
                        answers.append((bool(message["result"].get("isError", False)), json.loads(content[0]["text"])))
                except Exception as exc:  # noqa: BLE001  (re-raised below, with the evidence attached)
                    failure = exc
                ending = await _raw_finish(process, stray)
            finally:
                if process.returncode is None:  # only reachable when this coroutine is cancelled
                    process.kill()
                    try:
                        await asyncio.wait_for(process.wait(), RAW_EXIT_TIMEOUT)
                    except Exception as exc:  # noqa: BLE001
                        raise AssertionError(f"raw MCP server was killed but not reaped ({exc!r})") from exc
            stderr_file.seek(0)
            stderr = stderr_file.read().decode(errors="replace")
            evidence = f"server {ending}; returncode={process.returncode}; stray stdout={stray!r}\n--- server stderr ---\n{stderr}"
            if failure is not None:
                raise AssertionError(f"raw MCP exchange failed: {failure!r}\n{evidence}") from failure
            assert ending.startswith("exited"), evidence
            assert process.returncode == 0, evidence
            return RawRun(answers, stderr, stray, process.returncode)

    return asyncio.run(asyncio.wait_for(main(), 4 * TIMEOUT))


def _raw_as(params: StdioServerParameters, era: str, sender: dict, calls: list[tuple[str, dict]]) -> RawRun:
    """All calls from one sender, on the handshake ("legacy") or on the envelope ("modern")."""
    return _raw_session(params, [(sender, *call) for call in calls], handshake=sender if era == "legacy" else None)


@pytest.mark.parametrize("client_info", [_OMITTED, None], ids=["omitted", "null"])
def test_missing_client_params_falls_back_to_global(indexed_project, client_info):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    run = _raw_session(params, [(client_info, *call) for call in _calls(indexed_project)])
    _assert_global_only(run.answers)


@pytest.mark.parametrize("kind", sorted(MALFORMED))
def test_malformed_client_info_is_rejected_before_the_tool(indexed_project, kind):
    """Not a fallback: the request never reaches a tool, so it gets no documents at all, global or
    project. The -32602 / no-result check on each response is made by the raw session."""
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    calls = _calls(indexed_project)
    run = _raw_session(params, [(MALFORMED[kind], *call) for call in calls])
    assert len(run.answers) == len(calls)
    assert all(answer is REJECTED for answer in run.answers)
    assert run.stray_stdout == []


@pytest.mark.parametrize("era", ERAS)
def test_raw_listed_client_gets_the_process_cwd(indexed_project, era):
    """Keeps the hand-written sessions honest: the same frames with a listed client do reach the
    project, so the fallbacks seen through them are decisions, not a broken harness."""
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    run = _raw_as(params, era, LISTED, _calls(indexed_project))
    _assert_alpha_from_process_cwd(indexed_project, run.answers)
    assert run.stderr_lines == [] and run.stray_stdout == []


def test_modern_requests_never_inherit_an_earlier_requests_client_info(indexed_project):
    """One server process, one connection: a listed client's request must not leave trust behind for
    the requests that follow it, for either tool. A request the SDK refuses in between neither
    breaks the connection nor passes the identity before it on to the request after it."""
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    refused = MALFORMED["no-version"]
    senders = [LISTED, _OMITTED, OTHER_VERSION, LISTED, refused, _OMITTED, OTHER_VERSION, refused, LISTED]
    calls = _calls(indexed_project)
    run = _raw_session(params, [(sender, *call) for sender in senders for call in calls])
    for index, sender in enumerate(senders):
        answers = run.answers[len(calls) * index: len(calls) * (index + 1)]
        try:
            if sender is LISTED:
                _assert_alpha_from_process_cwd(indexed_project, answers)
            elif sender is refused:
                assert len(answers) == len(calls) and all(answer is REJECTED for answer in answers)
            else:
                _assert_global_only(answers)
        except AssertionError as exc:
            raise AssertionError(f"sender #{index} ({'omitted' if sender is _OMITTED else sender})") from exc


@pytest.mark.parametrize("mode", MODES)
def test_untrusted_process_cwd_searches_global_only(indexed_project, tmp_path, mode):
    """The flag and the client both match, but the process cwd stops being resolvable while the
    server runs: no project may be derived from it, and the calls still answer from global."""
    doomed = tmp_path / "doomed"
    doomed.mkdir()
    params = _server_in(indexed_project, doomed, TRUST_HOST)

    async def main():
        async with Client(params, client_info=HOST, mode=mode) as client:
            before = await client.call_tool("search_context", {"query": GLOBAL_QUERY})
            doomed.rmdir()
            after = []
            for tool, arguments in _calls(indexed_project):
                result = await client.call_tool(tool, arguments)
                after.append((bool(result.is_error), _decode(result)))
            return before, after

    before, after = asyncio.run(asyncio.wait_for(main(), TIMEOUT))
    assert not before.is_error
    assert _decode(before)["project_context"]["source"] == "process_cwd"
    assert _decode(before)["project_context"]["trusted"] is True
    assert GLOBAL_KEY in _keys(_decode(before))
    _assert_global_only(after, context=UNTRUSTED_PROCESS_CWD)


@pytest.mark.parametrize("mode", MODES)
def test_explicit_cwd_or_project_still_wins_over_process_cwd(indexed_project, mode):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    beta_id = indexed_project.project_ids["beta"]
    by_cwd = _calls(indexed_project, {"cwd": str(indexed_project.repo_dirs["beta"])}, hint="beta")
    by_project = _calls(indexed_project, {"project": beta_id}, hint="beta")
    alpha_doc_via_beta = [("get_context", {**_hint(indexed_project, "alpha"), "project": beta_id})]
    bad_cwd = _calls(indexed_project, {"cwd": "relative/path"})
    answers = _ask(params, HOST, mode, by_cwd + by_project + alpha_doc_via_beta + bad_cwd)

    _assert_project_visible(indexed_project, answers[0:4], source="cwd", name="beta", other="alpha")
    _assert_project_visible(indexed_project, answers[4:8], source="project", name="beta", other="alpha")
    assert answers[4][1]["project_context"]["project_ids"] == [beta_id]
    hidden_error, hidden = answers[8]
    assert hidden_error is True and hidden["error"]["code"] == "not_found"
    # An explicit cwd that cannot be trusted stays untrusted; the process cwd is not a second try.
    _assert_global_only(answers[9:13], context={"source": "cwd", "project_ids": [], "trusted": False})


@pytest.mark.parametrize("mode", MODES)
def test_conflicting_arguments_still_rejected_with_the_flag(indexed_project, mode):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    conflict = {"cwd": str(indexed_project.repo_dirs["alpha"]), "project": indexed_project.project_ids["alpha"]}
    answers = _ask(params, HOST, mode, _calls(indexed_project, conflict))
    assert len(answers) == 4
    for is_error, payload in answers:
        assert is_error is True
        assert payload["error"]["code"] == "conflicting_project_arguments"
        assert set(payload) == {"error"}


# --- the fallback log: at most once per server process, stderr only, no client metadata dump --------


@pytest.mark.parametrize("era", ERAS)
def test_fallback_is_logged_once_per_process_on_stderr(indexed_project, era):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    calls = _calls(indexed_project)
    once = _raw_as(params, era, OTHER_VERSION, calls[:1])
    many = _raw_as(params, era, OTHER_VERSION, calls + calls + calls)
    _assert_global_only(many.answers[:4])
    _assert_global_only(many.answers[-4:])
    assert once.stderr_lines, "a fallback caused by an unlisted client must be logged"
    # Twelve fallbacks in one process log exactly what a single one does.
    assert len(many.stderr_lines) == len(once.stderr_lines), many.stderr
    assert once.stray_stdout == [] and many.stray_stdout == []


def test_fallback_log_is_shared_by_every_reason_within_one_process(indexed_project):
    """Omitted, null and unlisted clientInfo on one modern connection: still one log. The requests the
    SDK refuses in between are not fallbacks and add nothing to it."""
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    search = ("search_context", {"query": GLOBAL_QUERY})
    once = _raw_session(params, [(_OMITTED, *search)])
    senders = [
        MALFORMED["string"], _OMITTED, OTHER_VERSION, MALFORMED["no-version"], None, LISTED,
        MALFORMED["no-name"], _OMITTED, OTHER_VERSION,
    ]
    many = _raw_session(params, [(sender, *search) for sender in senders])
    assert [answer is REJECTED for answer in many.answers] == [isinstance(sender, Malformed) for sender in senders]
    assert once.stderr_lines
    assert len(many.stderr_lines) == len(once.stderr_lines), many.stderr
    assert once.stray_stdout == [] and many.stray_stdout == []


def test_requests_refused_by_the_sdk_do_not_write_the_fallback_log(indexed_project):
    """The fallback log records a decision made by this server's tools. A request refused before any
    tool ran made no such decision, however many of them arrive."""
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    calls = _calls(indexed_project)
    run = _raw_session(params, [(MALFORMED[kind], *call) for kind in sorted(MALFORMED) for call in calls])
    assert len(run.answers) == len(MALFORMED) * len(calls)
    assert all(answer is REJECTED for answer in run.answers)
    assert run.stderr_lines == [], run.stderr
    assert run.stray_stdout == []


@pytest.mark.parametrize("era", ERAS)
def test_nothing_is_logged_when_no_fallback_was_decided(indexed_project, era):
    alpha = indexed_project.repo_dirs["alpha"]
    calls = _calls(indexed_project)
    explicit = (
        _calls(indexed_project, {"cwd": str(alpha)})
        + _calls(indexed_project, {"project": indexed_project.project_ids["alpha"]})
        + _calls(indexed_project, {"cwd": "relative/path"})
    )
    runs = {
        "no trust list configured": _raw_as(_server_in(indexed_project, alpha), era, OTHER_VERSION, calls),
        "listed client": _raw_as(_server_in(indexed_project, alpha, TRUST_HOST), era, LISTED, calls),
        "unlisted client passing cwd/project": _raw_as(
            _server_in(indexed_project, alpha, TRUST_HOST), era, OTHER_VERSION, explicit,
        ),
    }
    for reason, run in runs.items():
        assert run.stderr_lines == [], (reason, run.stderr)
        assert run.stray_stdout == [], reason


@pytest.mark.parametrize("era", ERAS)
def test_fallback_log_does_not_dump_client_metadata(indexed_project, era):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    sender = {
        "name": "probe-host", "version": "9.9.9",
        "title": "TITLE-SENTINEL-7F3A", "websiteUrl": "https://sentinel-7f3a.example/path",
    }
    run = _raw_as(params, era, sender, _calls(indexed_project))
    _assert_global_only(run.answers)
    assert run.stderr_lines
    assert "sentinel-7f3a" not in run.stderr.lower()
    assert run.stray_stdout == []


# --- tool descriptions: the meaning is pinned, the sentences are not ----------------------------------

_PROCESS_CWD_WORDS = ("process cwd", "working directory")
# "explicit" alone is not accepted: the search description already says "scope=all must be explicit".
_PRECEDENCE_WORDS = ("precedence", "priority", "override", "wins", "first")


def _descriptions(params: StdioServerParameters) -> dict[str, str]:
    async def steps(client):
        return {tool.name: " ".join(tool.description.lower().split()) for tool in (await client.list_tools()).tools}

    descriptions = _session(params, steps)
    assert sorted(descriptions) == ["get_context", "search_context"]
    return descriptions


def test_tool_descriptions_state_the_global_only_default(indexed_project):
    for name, text in _descriptions(_server_in(indexed_project, indexed_project.repo_dirs["alpha"])).items():
        assert "global" in text, name
        assert "cwd" in text and "project" in text, name


def test_tool_descriptions_explain_the_trusted_process_cwd(indexed_project):
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], TRUST_HOST)
    for name, text in _descriptions(params).items():
        assert "global" in text, name  # the default without a match is still global only
        assert any(word in text for word in _PROCESS_CWD_WORDS), name
        assert "exact" in text and "client" in text, name  # only an exactly matching client
        assert "cwd" in text and "project" in text, name
        assert any(word in text for word in _PRECEDENCE_WORDS), name  # explicit cwd/project come first


# --- flag format: exactly one "@", both sides non-empty, no whitespace, no trimming ------------------


@pytest.mark.parametrize("entry", [
    "probe-host", "probe-host@", "@1.2.3", "@", "", " ",
    "probe-host@1.2.3@", "probe@host@1.2.3", "probe-host@@1.2.3",
    "probe host@1.2.3", "probe-host@1.2 .3", " probe-host@1.2.3", "probe-host@1.2.3 ", "probe-host @1.2.3",
    "probe-host@ 1.2.3", "probe-host@1.2.3\n", "probe\thost@1.2.3",
])
@pytest.mark.parametrize("position", ["alone", "after-a-valid-entry"])
def test_malformed_trust_entry_refuses_to_start(indexed_project, entry, position):
    entries = (entry,) if position == "alone" else (TRUST_HOST, entry)
    params = _server_in(indexed_project, indexed_project.repo_dirs["alpha"], *entries)
    completed = subprocess.run(
        [params.command, *params.args], cwd=params.cwd, env={**os.environ, **params.env},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, check=False,
    )
    assert completed.returncode == 2, completed.stderr
    assert completed.stdout == ""
    # argparse's own wording for a rejected value; "unrecognized arguments" (the flag not existing
    # at all) does not contain it.
    assert "argument --trust-process-cwd-for" in completed.stderr


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _assert_compact_json(result) -> dict:
    assert len(result.content) == 1
    raw = result.content[0].text
    parsed = json.loads(raw)
    assert raw == json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    return parsed


def test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract(server):
    _record_data_source(
        "ACTR_S04_1",
        "tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract",
        "fake",
        "real stdio MCP subprocess over indexed_project verifying compact JSON, optional compact=True, and locked contract fields",
    )
    from agent_context import mcp_server
    from agent_context.workflow_adapter import contract

    assert mcp_server._RESULT_FIELDS == contract.HIT_FIELDS
    assert mcp_server._FRESHNESS_FIELDS == contract.FRESHNESS_FIELDS

    async def steps(client):
        tools = (await client.list_tools()).tools
        default_res = await client.call_tool(
            "search_context", {"query": "Always prefer small reviewable commits", "scope": "all"}
        )
        false_res = await client.call_tool(
            "search_context", {"query": "Always prefer small reviewable commits", "scope": "all", "compact": False}
        )
        compact_res = await client.call_tool(
            "search_context", {"query": "Always prefer small reviewable commits", "scope": "all", "compact": True}
        )
        get_res = await client.call_tool(
            "get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"}
        )
        return tools, default_res, false_res, compact_res, get_res

    tools, default_res, false_res, compact_res, get_res = _session(server, steps)

    search_tool = next(t for t in tools if t.name == "search_context")
    props = search_tool.input_schema["properties"]
    assert props["limit"]["default"] == 10
    assert "compact" in props
    assert props["compact"]["type"] == "boolean"
    assert props["compact"]["default"] is False
    assert "compact" not in search_tool.input_schema.get("required", [])

    # AC-ASSERT: ACTR_S04_1 default search_context, compact=False, and get_context emit compact JSON and lock contract fields
    assert not default_res.is_error
    assert not false_res.is_error
    assert not compact_res.is_error
    assert not get_res.is_error

    default_payload = _assert_compact_json(default_res)
    false_payload = _assert_compact_json(false_res)
    compact_payload = _assert_compact_json(compact_res)
    get_payload = _assert_compact_json(get_res)

    assert default_payload["results"]
    assert false_payload["results"]
    assert default_payload["results"] == false_payload["results"]
    for hit in default_payload["results"]:
        assert set(hit) == set(mcp_server._RESULT_FIELDS)
    for hit in false_payload["results"]:
        assert set(hit) == set(mcp_server._RESULT_FIELDS)
    assert set(default_payload["freshness"]) == set(mcp_server._FRESHNESS_FIELDS)
    assert len(default_payload["freshness"]) == 7
    assert set(false_payload["freshness"]) == set(mcp_server._FRESHNESS_FIELDS)
    assert set(get_payload["freshness"]) == set(mcp_server._FRESHNESS_FIELDS)

    # AC-ASSERT: ACTR_S04_1 compact=True shrinks raw JSON and removes only score_breakdown
    default_raw = default_res.content[0].text
    compact_raw = compact_res.content[0].text
    assert len(compact_raw) < len(default_raw)
    expected_compact_fields = set(mcp_server._RESULT_FIELDS) - {"score_breakdown"}
    assert len(expected_compact_fields) == 20
    assert len(compact_payload["results"]) == len(false_payload["results"])
    for full_hit, compact_hit in zip(false_payload["results"], compact_payload["results"], strict=True):
        assert set(compact_hit) == expected_compact_fields
        assert compact_hit == {k: v for k, v in full_hit.items() if k != "score_breakdown"}
    assert set(compact_payload["freshness"]) == set(mcp_server._FRESHNESS_FIELDS)


def test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions(
    tmp_path: Path, gitutil, write_bytes_file
):
    _record_data_source(
        "ACTR_S04_2",
        "tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions",
        "fake",
        "real stdio MCP subprocess with two git repos (alpha, beta), global approved_memory, max_file_bytes=128, UTF-8 error, and excluded overrides",
    )
    import yaml

    from agent_context import mcp_server
    from agent_context.config.loader import load_config
    from agent_context.ownership.git import git_info
    from agent_context.ownership.identity import identity_for_git_info, project_id_for_identity
    from agent_context.runtime.statefiles import StateLayout
    from agent_context.store import sync

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", config_dir / "ranker.yaml")
    policies = yaml.safe_load((SHIPPED_CONFIG / "source-policies.yaml").read_text(encoding="utf-8"))
    policies["approved_memory"]["max_file_bytes"] = 128
    policies["superpowers_docs"]["max_file_bytes"] = 128
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")

    overrides = {
        "documents": {
            "approved-memory": {
                "excluded-oversize.md": {"retrieval_policy": "excluded"},
                "excluded-doc.md": {"retrieval_policy": "excluded"},
            }
        },
        "project_aliases": {"claude_project_slug": {}},
    }
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    approved = tmp_path / "approved"
    approved.mkdir()
    (approved / "global-ok.md").write_text(
        "---\nname: global-ok\n---\nGlobal guidance for commit hygiene.\n", encoding="utf-8"
    )
    (approved / "global-oversize.md").write_text(("Global oversize line.\n" * 12), encoding="utf-8")
    write_bytes_file(approved / "global-bad-utf8.md", b"---\nname: bad\n---\n\xff\xfe\xfd\n")
    (approved / "excluded-oversize.md").write_text(("Excluded oversize line.\n" * 12), encoding="utf-8")
    (approved / "excluded-doc.md").write_text("---\nname: excluded-doc\n---\nHidden small doc.\n", encoding="utf-8")

    scan = tmp_path / "scan"
    repo_alpha = scan / "alpha"
    repo_beta = scan / "beta"
    gitutil.init_repo(repo_alpha)
    gitutil.init_repo(repo_beta)

    alpha_plans = repo_alpha / "docs" / "superpowers" / "plans"
    alpha_plans.mkdir(parents=True)
    (alpha_plans / "alpha-ok.md").write_text("# Alpha Plan\nAlpha guidance plan.\n", encoding="utf-8")
    (alpha_plans / "alpha-oversize.md").write_text(("Alpha oversize plan.\n" * 12), encoding="utf-8")

    beta_plans = repo_beta / "docs" / "superpowers" / "plans"
    beta_plans.mkdir(parents=True)
    (beta_plans / "beta-ok.md").write_text("# Beta Plan\nBeta guidance plan.\n", encoding="utf-8")
    (beta_plans / "beta-oversize.md").write_text(("Beta oversize plan.\n" * 12), encoding="utf-8")
    (beta_plans / "beta-extra-oversize.md").write_text(("Beta extra oversize.\n" * 12), encoding="utf-8")

    state = tmp_path / "state"
    local = {
        "roots": [
            {
                "source_root_id": "approved-memory",
                "kind": "approved_memory",
                "path": str(approved),
                "canonical": True,
                "required": True,
            }
        ],
        "scan_roots": [
            {
                "scan_root_id": "scan",
                "path": str(scan),
                "max_depth": 3,
                "exclude_dirs": [],
                "follow_symlinks": False,
            }
        ],
        "discovered_sources": [{"kind": "superpowers_docs", "scan_root_id": "scan"}],
        "wake": {},
        "state_dir": str(state),
        "db_path": str(state / "index.db"),
    }
    local_config = tmp_path / "sources.local.yaml"
    local_config.write_text(yaml.safe_dump(local), encoding="utf-8")

    config = load_config(config_dir, local_config)
    StateLayout(state).ensure_dirs()
    built = sync.rebuild(config)
    assert built.outcome == "completed_with_errors" and built.clean is True
    assert built.ingest_errors == 6

    alpha_info = git_info(repo_alpha)
    beta_info = git_info(repo_beta)
    assert alpha_info is not None and beta_info is not None
    alpha_identity = identity_for_git_info(alpha_info)
    beta_identity = identity_for_git_info(beta_info)
    alpha_id = project_id_for_identity(alpha_identity)
    alpha_root_id = f"superpowers_docs:repo:{alpha_identity}"
    beta_root_id = f"superpowers_docs:repo:{beta_identity}"

    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m", "agent_context.cli", "mcp",
            "--config-dir", str(config_dir),
            "--local-config", str(local_config),
        ],
        env={"PYTHONPATH": SRC},
        cwd=tmp_path,
    )

    seventeen_terms = "guidance " + " ".join(f"extra{i:02d}" for i in range(16))

    async def steps(client):
        tools = (await client.list_tools()).tools
        res_skipped = await client.call_tool("search_context", {"query": "Go CI"})
        res_truncated = await client.call_tool("search_context", {"query": seventeen_terms})
        res_no_match = await client.call_tool("search_context", {"query": "nonexistent_zephyr_token"})
        res_global_ok = await client.call_tool("search_context", {"query": "guidance"})
        res_alpha_ok = await client.call_tool(
            "search_context", {"query": "guidance", "cwd": str(repo_alpha), "scope": "default"}
        )
        res_conflict_search = await client.call_tool(
            "search_context", {"query": "guidance", "cwd": str(repo_alpha), "project": alpha_id}
        )
        res_conflict_get = await client.call_tool(
            "get_context",
            {
                "source_root_id": "approved-memory",
                "relative_path": "global-ok.md",
                "cwd": str(repo_alpha),
                "project": alpha_id,
            },
        )
        res_untrusted_rel = await client.call_tool(
            "search_context", {"query": "guidance", "cwd": "rel/path"}
        )
        res_untrusted_missing = await client.call_tool(
            "search_context", {"query": "guidance", "cwd": str(tmp_path / "missing")}
        )
        res_get_alpha_oversize = await client.call_tool(
            "get_context",
            {
                "source_root_id": alpha_root_id,
                "relative_path": "docs/superpowers/plans/alpha-oversize.md",
                "cwd": str(repo_alpha),
            },
        )
        res_get_beta_cross = await client.call_tool(
            "get_context",
            {
                "source_root_id": beta_root_id,
                "relative_path": "docs/superpowers/plans/beta-ok.md",
                "cwd": str(repo_alpha),
                "scope": "default",
            },
        )
        res_get_excluded = await client.call_tool(
            "get_context",
            {"source_root_id": "approved-memory", "relative_path": "excluded-doc.md", "scope": "all"},
        )
        res_get_excluded_oversize = await client.call_tool(
            "get_context",
            {"source_root_id": "approved-memory", "relative_path": "excluded-oversize.md", "scope": "all"},
        )
        res_get_missing = await client.call_tool(
            "get_context",
            {"source_root_id": "approved-memory", "relative_path": "does-not-exist.md"},
        )
        return (
            tools,
            res_skipped,
            res_truncated,
            res_no_match,
            res_global_ok,
            res_alpha_ok,
            res_conflict_search,
            res_conflict_get,
            res_untrusted_rel,
            res_untrusted_missing,
            res_get_alpha_oversize,
            res_get_beta_cross,
            res_get_excluded,
            res_get_excluded_oversize,
            res_get_missing,
        )

    (
        tools,
        res_skipped,
        res_truncated,
        res_no_match,
        res_global_ok,
        res_alpha_ok,
        res_conflict_search,
        res_conflict_get,
        res_untrusted_rel,
        res_untrusted_missing,
        res_get_alpha_oversize,
        res_get_beta_cross,
        res_get_excluded,
        res_get_excluded_oversize,
        res_get_missing,
    ) = _session(params, steps)

    # AC-ASSERT: ACTR_S04_2 search_context and get_context descriptions advertise range, protocol, and freshness rules
    search_tool = next(t for t in tools if t.name == "search_context")
    get_tool = next(t for t in tools if t.name == "get_context")
    for token in ("project_context", "limit=5", "start_line", "end_line"):
        assert token in search_tool.description, token
    for token in ("covered_range", "empty", "stale", "truncated", "index_generation"):
        assert token in get_tool.description, token

    # AC-ASSERT: ACTR_S04_2 query_status and visible-scope ingest_integrity with zero filename or tmp_path leaks
    forbidden_fragments = (
        "global-oversize.md",
        "global-bad-utf8.md",
        "excluded-oversize.md",
        "excluded-doc.md",
        "alpha-oversize.md",
        "beta-oversize.md",
        "beta-extra-oversize.md",
        str(tmp_path),
        str(tmp_path.resolve()),
    )
    expected_global_integrity = {"incomplete": True, "count": 2, "by_kind": {"too_large": 1, "utf8_decode": 1}}

    for res, expected_status in (
        (res_skipped, "no_searchable_terms"),
        (res_truncated, "truncated"),
        (res_no_match, "no_match"),
        (res_global_ok, "ok"),
    ):
        assert not res.is_error
        payload = _assert_compact_json(res)
        assert payload["query_status"] == expected_status
        assert payload["project_context"] == {"source": "none", "project_ids": [], "trusted": False}
        assert set(payload["ingest_integrity"]) == {"incomplete", "count", "by_kind"}
        assert payload["ingest_integrity"] == expected_global_integrity
        raw = res.content[0].text
        for fragment in forbidden_fragments:
            assert fragment not in raw

    skipped_payload = json.loads(res_skipped.content[0].text)
    assert skipped_payload["results"] == []
    no_match_payload = json.loads(res_no_match.content[0].text)
    assert no_match_payload["results"] == []
    global_ok_payload = json.loads(res_global_ok.content[0].text)
    assert global_ok_payload["results"]
    assert all(r["scope"] == "global" for r in global_ok_payload["results"])

    assert not res_alpha_ok.is_error
    alpha_payload = _assert_compact_json(res_alpha_ok)
    assert alpha_payload["query_status"] == "ok"
    assert alpha_payload["project_context"]["source"] == "cwd"
    assert alpha_payload["project_context"]["trusted"] is True
    assert alpha_id in alpha_payload["project_context"]["project_ids"]
    assert set(alpha_payload["ingest_integrity"]) == {"incomplete", "count", "by_kind"}
    assert alpha_payload["ingest_integrity"] == {"incomplete": True, "count": 3, "by_kind": {"too_large": 2, "utf8_decode": 1}}
    assert set(alpha_payload["freshness"]) == set(mcp_server._FRESHNESS_FIELDS)
    assert len(alpha_payload["freshness"]) == 7
    assert alpha_payload["freshness"]["observed_state"] == "clean"
    assert f"{alpha_root_id}/docs/superpowers/plans/alpha-ok.md" in _keys(alpha_payload)
    assert not any("beta-ok.md" in k for k in _keys(alpha_payload))
    for fragment in forbidden_fragments:
        assert fragment not in res_alpha_ok.content[0].text

    # AC-ASSERT: ACTR_S04_2 cwd+project conflict returns compact error and untrusted cwd stays global-only
    for conflict_res in (res_conflict_search, res_conflict_get):
        assert conflict_res.is_error is True
        conflict_payload = _assert_compact_json(conflict_res)
        assert conflict_payload["error"]["code"] == "conflicting_project_arguments"
        assert str(tmp_path) not in conflict_res.content[0].text
        assert str(tmp_path.resolve()) not in conflict_res.content[0].text

    for untrusted_res in (res_untrusted_rel, res_untrusted_missing):
        assert not untrusted_res.is_error
        untrusted_payload = _assert_compact_json(untrusted_res)
        assert untrusted_payload["project_context"] == {"source": "cwd", "project_ids": [], "trusted": False}
        assert untrusted_payload["scope"] == "default"
        assert untrusted_payload["results"]
        assert all(r["scope"] == "global" for r in untrusted_payload["results"])
        assert not any("alpha-ok.md" in k or "beta-ok.md" in k for k in _keys(untrusted_payload))
        assert untrusted_payload["ingest_integrity"] == expected_global_integrity
        for fragment in forbidden_fragments:
            assert fragment not in untrusted_res.content[0].text

    # AC-ASSERT: ACTR_S04_2 get_context returns identical not_found across unindexed, cross-project, excluded, and missing
    expected_not_found = {"error": {"code": "not_found", "message": "document not found"}}
    for nf_res in (
        res_get_alpha_oversize,
        res_get_beta_cross,
        res_get_excluded,
        res_get_excluded_oversize,
        res_get_missing,
    ):
        assert nf_res.is_error is True
        nf_payload = _assert_compact_json(nf_res)
        assert nf_payload == expected_not_found
        for fragment in forbidden_fragments:
            assert fragment not in nf_res.content[0].text

