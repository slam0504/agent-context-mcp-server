"""Contract tests for agent_context.workflow_adapter.contract."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType

from agent_context import mcp_server
from agent_context.metadata.enums import Authority, Lifecycle, RetrievalPolicy
from agent_context.workflow_adapter import contract

_SRC_DIR = Path(__file__).resolve().parent.parent.parent / "src"

_ISOLATED_IMPORT_PROBE = """
import json
import sys

sys.path.insert(0, sys.argv[1])
import agent_context.workflow_adapter.contract as mod

ac_modules = sorted(
    name for name in sys.modules
    if name == "agent_context" or name.startswith("agent_context.")
)
print(json.dumps({"ac_modules": ac_modules, "contract_file": mod.__file__}))
"""


def test_hit_and_freshness_fields_match_mcp_server():
    assert contract.HIT_FIELDS == mcp_server._RESULT_FIELDS
    assert "canonical_path" not in contract.HIT_FIELDS
    assert contract.FRESHNESS_FIELDS == mcp_server._FRESHNESS_FIELDS


def test_exit_codes_and_error_code_mapping():
    assert contract.EXIT_OK == 0
    assert contract.EXIT_VERIFICATION_FAILED == 1
    assert contract.EXIT_RESOURCE_UNAVAILABLE == 2
    assert contract.EXIT_PARSE_ERROR == 3
    assert contract.EXIT_CONFIG_ERROR == 4
    assert contract.EXIT_USAGE_ERROR == 64
    assert contract.EXIT_CODES == frozenset({0, 1, 2, 3, 4, 64})

    expected_error_codes = {
        "DOC_NOT_FOUND",
        "DOC_SUPERSEDED",
        "DOC_NOT_REPRESENTATIVE",
        "INDEX_UNAVAILABLE",
        "DEADLINE_EXCEEDED",
        "SOURCE_UNAVAILABLE",
        "CORPUS_PARSE_ERROR",
        "CONFIG_ERROR",
        "USAGE_ERROR",
    }
    assert set(contract.ERROR_CODES) == expected_error_codes
    assert len(contract.ERROR_CODES) == len(expected_error_codes)
    assert set(contract.ERROR_CODE_TO_EXIT.keys()) == expected_error_codes
    assert all(code in contract.EXIT_CODES for code in contract.ERROR_CODE_TO_EXIT.values())

    assert contract.ERROR_CODE_TO_EXIT["DOC_NOT_FOUND"] == contract.EXIT_VERIFICATION_FAILED
    assert contract.ERROR_CODE_TO_EXIT["DOC_SUPERSEDED"] == contract.EXIT_VERIFICATION_FAILED
    assert contract.ERROR_CODE_TO_EXIT["DOC_NOT_REPRESENTATIVE"] == contract.EXIT_VERIFICATION_FAILED
    assert contract.ERROR_CODE_TO_EXIT["INDEX_UNAVAILABLE"] == contract.EXIT_RESOURCE_UNAVAILABLE
    assert contract.ERROR_CODE_TO_EXIT["DEADLINE_EXCEEDED"] == contract.EXIT_RESOURCE_UNAVAILABLE
    assert contract.ERROR_CODE_TO_EXIT["SOURCE_UNAVAILABLE"] == contract.EXIT_RESOURCE_UNAVAILABLE
    assert contract.ERROR_CODE_TO_EXIT["CORPUS_PARSE_ERROR"] == contract.EXIT_PARSE_ERROR
    assert contract.ERROR_CODE_TO_EXIT["CONFIG_ERROR"] == contract.EXIT_CONFIG_ERROR
    assert contract.ERROR_CODE_TO_EXIT["USAGE_ERROR"] == contract.EXIT_USAGE_ERROR


def test_contract_import_is_stdlib_only_in_isolated_subprocess():
    env = {**os.environ, "PYTHONPATH": str(_SRC_DIR)}
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _ISOLATED_IMPORT_PROBE, str(_SRC_DIR)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ac_modules"] == [
        "agent_context",
        "agent_context.workflow_adapter",
        "agent_context.workflow_adapter.contract",
    ]
    assert Path(payload["contract_file"]).resolve() == (_SRC_DIR / "agent_context" / "workflow_adapter" / "contract.py").resolve()

    tree = ast.parse(Path(contract.__file__).read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".", 1)[0])
    assert imported_roots <= sys.stdlib_module_names
    assert "agent_context" not in imported_roots


def test_planner_constraints_and_exclude_reasons_match_metadata_enums():
    assert contract.PLANNER_CONSTRAINT_AUTHORITY == Authority.APPROVED.value
    assert contract.PLANNER_CONSTRAINT_LIFECYCLE == Lifecycle.ACTIVE.value
    assert contract.PLANNER_EXCLUDED_POLICY == RetrievalPolicy.EXCLUDED.value

    assert contract.PLANNER_EXCLUDE_REASONS == (
        "superseded",
        "not_approved",
        "lifecycle_inactive",
        "policy_excluded",
    )
    assert Lifecycle.SUPERSEDED.value in contract.PLANNER_EXCLUDE_REASONS
    assert any(a != Authority.APPROVED for a in Authority)
    assert any(lc not in {Lifecycle.ACTIVE, Lifecycle.SUPERSEDED} for lc in Lifecycle)
    assert RetrievalPolicy.EXCLUDED.value == contract.PLANNER_EXCLUDED_POLICY


def test_env_vars_and_roles_conf_keys_are_one_to_one():
    assert contract.ENV_VARS == (
        "WORKFLOW_AC_ROOT",
        "WORKFLOW_AC_PYTHON",
        "WORKFLOW_AC_CONFIG_DIR",
        "WORKFLOW_AC_LOCAL_CONFIG",
    )
    assert contract.ROLES_CONF_KEYS == (
        "ac_root",
        "ac_python",
        "ac_config_dir",
        "ac_local_config",
    )
    assert len(contract.ENV_VARS) == len(contract.ROLES_CONF_KEYS)
    assert len(set(contract.ENV_VARS)) == len(contract.ENV_VARS)
    assert len(set(contract.ROLES_CONF_KEYS)) == len(contract.ROLES_CONF_KEYS)

    assert set(contract.ENV_VAR_TO_ROLES_CONF_KEY.keys()) == set(contract.ENV_VARS)
    assert set(contract.ENV_VAR_TO_ROLES_CONF_KEY.values()) == set(contract.ROLES_CONF_KEYS)
    assert len(contract.ENV_VAR_TO_ROLES_CONF_KEY) == len(contract.ENV_VARS)

    assert set(contract.ROLES_CONF_KEY_TO_ENV_VAR.keys()) == set(contract.ROLES_CONF_KEYS)
    assert set(contract.ROLES_CONF_KEY_TO_ENV_VAR.values()) == set(contract.ENV_VARS)
    for env_var, conf_key in contract.ENV_VAR_TO_ROLES_CONF_KEY.items():
        assert contract.ROLES_CONF_KEY_TO_ENV_VAR[conf_key] == env_var
        assert env_var == f"WORKFLOW_{conf_key.upper()}"


def test_roles_citation_forbidden_modules_and_immutability():
    assert contract.ROLES == ("explorer", "planner", "builder", "auditor", "sentinel")
    assert contract.READONLY_ROLES == ("explorer", "planner", "builder", "auditor")
    assert set(contract.READONLY_ROLES) < set(contract.ROLES)
    assert contract.AUDITOR_CITATION_PREFIX == "ac"
    assert contract.FORBIDDEN_WORKFLOW_MODULES == (
        "agent_context.store.sync",
        "agent_context.store.writer",
        "agent_context.pipeline",
        "agent_context.adapters",
        "agent_context.runtime.coordinator",
        "agent_context.inventory",
        "agent_context.hooks",
        "mcp",
    )
    assert isinstance(contract.ERROR_CODE_TO_EXIT, MappingProxyType)
    assert isinstance(contract.ENV_VAR_TO_ROLES_CONF_KEY, MappingProxyType)
    assert isinstance(contract.ROLES_CONF_KEY_TO_ENV_VAR, MappingProxyType)
    assert isinstance(contract.EXIT_CODES, frozenset)
