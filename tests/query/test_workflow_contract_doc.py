"""Consistency tests locking ``docs/integration/three-party-contract.md`` to ``contract.py`` (M7)."""
from __future__ import annotations

import re
from pathlib import Path

from agent_context.workflow_adapter import contract

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DOC_PATH = _REPO_ROOT / "docs" / "integration" / "three-party-contract.md"

_REQUIRED_HEADINGS = (
    "## 架構分工與邊界",
    "## 唯讀 CLI／MCP 契約",
    "## 環境變數與 roles.conf 對接",
    "## Stage B 修改清單",
    "## Stage C 路線圖",
    "## 已知限制",
)

_USERS_PREFIX = "/" + "Users/"
_USERS_PATH_RE = re.compile(re.escape(_USERS_PREFIX) + r"([A-Za-z0-9._-]+)")


def _section_text(doc: str, heading: str) -> str:
    start = doc.index(heading)
    rest = doc[start + len(heading) :]
    match = re.search(r"\n## ", rest)
    return rest[: match.start()] if match else rest


def _parse_markdown_table_rows(section: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
            continue
        rows.append(cells)
    return rows


def test_contract_doc_has_all_required_headings_and_no_real_user_paths() -> None:
    assert _DOC_PATH.is_file(), f"missing {_DOC_PATH}"
    text = _DOC_PATH.read_text(encoding="utf-8")

    for heading in _REQUIRED_HEADINGS:
        assert heading in text, f"missing required heading: {heading}"

    # Verify two-layer division keywords are explicitly documented.
    arch = _section_text(text, "## 架構分工與邊界")
    assert "agent-context" in arch
    assert "ai-harness/rag-lib" in arch
    assert "workflow" in arch

    # Only /Users/example is allowed as a placeholder user path.
    found_users = set(_USERS_PATH_RE.findall(text))
    assert found_users <= {"example"}, f"disallowed user home path found in doc: {found_users}"


def test_contract_doc_exit_codes_and_error_codes_match_contract_module() -> None:
    text = _DOC_PATH.read_text(encoding="utf-8")
    cli_section = _section_text(text, "## 唯讀 CLI／MCP 契約")
    rows = _parse_markdown_table_rows(cli_section)
    # Skip header row
    data_rows = rows[1:]
    assert data_rows, "expected exit code table rows"

    doc_exit_codes: set[int] = set()
    doc_error_map: dict[str, int] = {}
    for cells in data_rows:
        code = int(cells[0].strip("`"))
        err_cell = cells[1].strip("`")
        doc_exit_codes.add(code)
        if err_cell and err_cell != "—":
            doc_error_map[err_cell] = code

    assert doc_exit_codes == set(contract.EXIT_CODES)
    assert doc_error_map == dict(contract.ERROR_CODE_TO_EXIT)
    assert set(doc_error_map.keys()) == set(contract.ERROR_CODES)


def test_contract_doc_env_vars_and_roles_conf_keys_match_contract_module() -> None:
    text = _DOC_PATH.read_text(encoding="utf-8")
    env_section = _section_text(text, "## 環境變數與 roles.conf 對接")
    rows = _parse_markdown_table_rows(env_section)
    data_rows = rows[1:]
    assert data_rows, "expected env var / roles.conf table rows"

    doc_env_to_key: dict[str, str] = {}
    for cells in data_rows:
        env_var = cells[0].strip("`")
        conf_key = cells[1].strip("`")
        doc_env_to_key[env_var] = conf_key

    assert tuple(doc_env_to_key.keys()) == contract.ENV_VARS
    assert tuple(doc_env_to_key.values()) == contract.ROLES_CONF_KEYS
    assert doc_env_to_key == dict(contract.ENV_VAR_TO_ROLES_CONF_KEY)
