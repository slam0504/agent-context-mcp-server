"""The Claude Code payload decoder (Plan 4 Task 1): real, de-identified payloads in, typed events out."""
import json
from pathlib import Path

import pytest

from agent_context.hooks.payload import (
    HOOK_EVENT_NAMES,
    MAX_PAYLOAD_BYTES,
    PATH_DECODERS,
    HookPayloadError,
    PostToolUse,
    SessionEnd,
    SessionStart,
    UserPromptSubmit,
    parse_payload,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "claude_code"
FIXTURE_NAMES = sorted(p.name for p in FIXTURE_DIR.glob("*.json"))
EVENT_BY_NAME = {name: event for event, name in HOOK_EVENT_NAMES.items()}


def fixture(name: str) -> bytes:
    return (FIXTURE_DIR / name).read_bytes()


def _payload(**overrides) -> bytes:
    data = {"session_id": "s1", "cwd": "/tmp/example-repo", "hook_event_name": "PostToolUse", "tool_name": "Bash"}
    data.update(overrides)
    return json.dumps(data).encode()


def test_fixture_set_is_not_empty():
    assert len(FIXTURE_NAMES) == 13


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_every_real_fixture_parses(name):
    raw = fixture(name)
    data = json.loads(raw)
    ev = parse_payload(EVENT_BY_NAME[data["hook_event_name"]], raw)
    assert ev.common.session_id == data["session_id"]
    assert ev.common.cwd == data["cwd"]
    assert ev.common.hook_event_name == data["hook_event_name"]
    if isinstance(ev, SessionStart):
        assert ev.source == data["source"]
    elif isinstance(ev, SessionEnd):
        assert ev.reason == data["reason"]
    elif isinstance(ev, UserPromptSubmit):
        assert ev.prompt == data["prompt"]
    else:
        assert isinstance(ev, PostToolUse)
        assert ev.tool == data["tool_name"]


def test_write_fixture_yields_its_file_path():
    ev = parse_payload("post-tool-use", fixture("post_tool_use_write.json"))
    assert ev.tool == "Write" and ev.paths == ("/tmp/example-repo/notes.txt",)


def test_edit_fixture_yields_its_file_path():
    ev = parse_payload("post-tool-use", fixture("post_tool_use_edit.json"))
    assert ev.tool == "Edit" and len(ev.paths) == 1 and ev.paths[0].startswith("/tmp/example-repo/")


def test_notebook_edit_uses_its_own_field():
    ev = parse_payload("post-tool-use", fixture("post_tool_use_notebook_edit.json"))
    data = json.loads(fixture("post_tool_use_notebook_edit.json"))
    assert ev.tool == "NotebookEdit"
    assert ev.paths == (data["tool_input"]["notebook_path"],)
    assert "file_path" not in data["tool_input"]


def test_decoders_cover_only_observed_tools():
    assert set(PATH_DECODERS) == {"Write", "Edit", "NotebookEdit"}


def test_unknown_tool_has_no_paths():
    ev = parse_payload("post-tool-use", _payload(tool_input={"command": "ls", "file_path": "/x"}))
    assert ev.tool == "Bash" and ev.paths == ()


@pytest.mark.parametrize("tool_input", [{"file_path": 3}, {"file_path": None}, {}, "oops", None])
def test_non_string_decoder_value_is_skipped(tool_input):
    ev = parse_payload("post-tool-use", _payload(tool_name="Write", tool_input=tool_input))
    assert ev.paths == ()


def test_event_name_mismatch_is_rejected():
    with pytest.raises(HookPayloadError):
        parse_payload("user-prompt-submit", fixture("session_start_startup.json"))


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"not json",
        b"\xff\xfe",
        b'{"hook_event_name":"UserPromptSubmit"}',
        b'{"hook_event_name":"UserPromptSubmit","session_id":""}',
        b'{"hook_event_name":"UserPromptSubmit","session_id":7}',
        b"[" * 100000,
    ],
)
def test_malformed_payload_is_rejected(raw):
    with pytest.raises(HookPayloadError):
        parse_payload("user-prompt-submit", raw)


def test_oversized_payload_is_rejected():
    raw = _payload(pad="x" * MAX_PAYLOAD_BYTES)
    assert len(raw) > MAX_PAYLOAD_BYTES
    with pytest.raises(HookPayloadError):
        parse_payload("post-tool-use", raw)


def test_non_string_cwd_becomes_none():
    assert parse_payload("post-tool-use", _payload(cwd=5)).common.cwd is None
    assert parse_payload("post-tool-use", _payload()).common.cwd == "/tmp/example-repo"


def test_session_end_without_reason_is_none():
    raw = json.dumps({"session_id": "s1", "hook_event_name": "SessionEnd"}).encode()
    assert parse_payload("session-end", raw).reason is None


def test_fixtures_contain_no_real_home():
    home = str(Path.home())
    for path in FIXTURE_DIR.glob("*.json"):
        assert home not in path.read_text(), path.name


def _event_payload(event_name, **fields) -> bytes:
    return json.dumps({"session_id": "s1", "cwd": "/tmp/example-repo", "hook_event_name": event_name, **fields}).encode()


@pytest.mark.parametrize("fields", [{}, {"prompt": None}, {"prompt": 7}, {"prompt": ["x"]}])
def test_missing_or_non_string_prompt_becomes_an_empty_string(fields):
    event = parse_payload("user-prompt-submit", _event_payload("UserPromptSubmit", **fields))
    assert isinstance(event, UserPromptSubmit) and event.prompt == ""


@pytest.mark.parametrize("fields", [{}, {"source": None}, {"source": 3}, {"source": {"a": 1}}])
def test_missing_or_non_string_source_becomes_an_empty_string(fields):
    event = parse_payload("session-start", _event_payload("SessionStart", **fields))
    assert isinstance(event, SessionStart) and event.source == ""


@pytest.mark.parametrize("fields", [{}, {"tool_name": None}, {"tool_name": 3}])
def test_missing_or_non_string_tool_name_becomes_an_empty_string_without_paths(fields):
    event = parse_payload("post-tool-use", _event_payload("PostToolUse", tool_input={"file_path": "/x"}, **fields))
    assert isinstance(event, PostToolUse) and event.tool == "" and event.paths == ()
