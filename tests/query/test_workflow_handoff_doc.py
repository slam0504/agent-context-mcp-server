"""Consistency and privacy tests for ``docs/handoff/stage-a-closeout.md`` (M8)."""
from __future__ import annotations

import re
from pathlib import Path

from agent_context.workflow_adapter import contract

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_HANDOFF_PATH = _REPO_ROOT / "docs" / "handoff" / "stage-a-closeout.md"

_REQUIRED_HEADINGS = (
    "## 已完成項目（M1–M7）",
    "## Stage B 接手入口",
    "## Stage C 接手入口",
    "## 未驗證與剩餘風險",
)

_USERS_PREFIX = "/" + "Users/"
_USERS_PATH_RE = re.compile(re.escape(_USERS_PREFIX) + r"([A-Za-z0-9._-]+)")


def test_handoff_doc_has_stage_b_stage_c_and_risk_sections() -> None:
    assert _HANDOFF_PATH.is_file(), f"missing {_HANDOFF_PATH}"
    text = _HANDOFF_PATH.read_text(encoding="utf-8")

    for heading in _REQUIRED_HEADINGS:
        assert heading in text, f"missing required heading: {heading}"

    # Stage B must reference every contract env var and roles.conf key.
    for env_var in contract.ENV_VARS:
        assert env_var in text, f"missing env var in handoff doc: {env_var}"
    for conf_key in contract.ROLES_CONF_KEYS:
        assert conf_key in text, f"missing roles.conf key in handoff doc: {conf_key}"

    # Stage C must explicitly preserve auto_hint default off and G4 r7 freeze rules.
    assert 'auto_hint.mode: "off"' in text
    assert "G4 r7" in text


def test_handoff_doc_contains_no_real_user_paths() -> None:
    text = _HANDOFF_PATH.read_text(encoding="utf-8")
    found_users = set(_USERS_PATH_RE.findall(text))
    assert found_users <= {"example"}, f"disallowed user home path found in handoff doc: {found_users}"
