"""Decode a Claude Code hook payload (read from stdin by the hook entry) into a typed event.

Only fields are parsed here: no filesystem access and no path canonicalization (that is the
launcher's prefilter_path). Field names come from the real-payload report
eval/local/plan4-host/payload-report.md.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

HookEvent = Literal["post-tool-use", "session-start", "session-end", "user-prompt-submit"]

HOOK_EVENT_NAMES: Mapping[HookEvent, str] = {
    "post-tool-use": "PostToolUse",
    "session-start": "SessionStart",
    "session-end": "SessionEnd",
    "user-prompt-submit": "UserPromptSubmit",
}

MAX_PAYLOAD_BYTES = 4 * 1024 * 1024


class HookPayloadError(ValueError):
    """The payload is not a usable hook payload for the requested event."""


@dataclass(frozen=True)
class HookCommon:
    session_id: str
    cwd: str | None
    hook_event_name: str


@dataclass(frozen=True)
class PostToolUse:
    common: HookCommon
    tool: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class SessionStart:
    common: HookCommon
    source: str


@dataclass(frozen=True)
class SessionEnd:
    common: HookCommon
    reason: str | None


@dataclass(frozen=True)
class UserPromptSubmit:
    common: HookCommon
    prompt: str


def _field_decoder(field: str) -> Callable[[Mapping[str, Any]], tuple[str, ...]]:
    def decode(tool_input: Mapping[str, Any]) -> tuple[str, ...]:
        value = tool_input.get(field)
        return (value,) if isinstance(value, str) else ()

    return decode


PATH_DECODERS: Mapping[str, Callable[[Mapping[str, Any]], tuple[str, ...]]] = {
    "Write": _field_decoder("file_path"),
    "Edit": _field_decoder("file_path"),
    "NotebookEdit": _field_decoder("notebook_path"),
}


def _str_or(value: object, default: Any) -> Any:
    return value if isinstance(value, str) else default


def parse_payload(event: HookEvent, raw: bytes) -> PostToolUse | SessionStart | SessionEnd | UserPromptSubmit:
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise HookPayloadError("payload exceeds the size limit")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise HookPayloadError(f"payload is not UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise HookPayloadError("payload is not a JSON object")
    expected = HOOK_EVENT_NAMES[event]
    if data.get("hook_event_name") != expected:
        raise HookPayloadError(f"hook_event_name is not {expected}")
    session_id = data.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise HookPayloadError("session_id is not a non-empty string")
    common = HookCommon(session_id=session_id, cwd=_str_or(data.get("cwd"), None), hook_event_name=expected)

    if event == "post-tool-use":
        tool = _str_or(data.get("tool_name"), "")
        decoder = PATH_DECODERS.get(tool)
        tool_input = data.get("tool_input")
        paths = decoder(tool_input) if decoder is not None and isinstance(tool_input, dict) else ()
        return PostToolUse(common=common, tool=tool, paths=paths)
    if event == "session-start":
        return SessionStart(common=common, source=_str_or(data.get("source"), ""))
    if event == "session-end":
        return SessionEnd(common=common, reason=_str_or(data.get("reason"), None))
    return UserPromptSubmit(common=common, prompt=_str_or(data.get("prompt"), ""))
