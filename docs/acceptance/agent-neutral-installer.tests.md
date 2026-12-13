# 測試清單：Agent-Neutral 安裝器與多 Agent 支援（ACINS）

## ACINS_S01

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S01_1 | `tests.test_installer_registry::test_ACINS_S01_1_builtin_adapters_and_bash32_compat` | `tests/test_installer_registry.py` |
| ACINS_S01_2 | `tests.test_installer_registry::test_ACINS_S01_2_custom_adapter_via_ac_agents_dir` | `tests/test_installer_registry.py` |
| ACINS_S01_3 | `tests.test_installer_registry::test_ACINS_S01_3_missing_contract_function_fails_loudly` | `tests/test_installer_registry.py` |

## ACINS_S02

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S02_1 | `tests.test_installer_mcp_config::test_ACINS_S02_1_json_apply_preserves_servers_and_is_idempotent` | `tests/test_installer_mcp_config.py` |
| ACINS_S02_2 | `tests.test_installer_mcp_config::test_ACINS_S02_2_toml_apply_preserves_tables_comments_and_is_idempotent` | `tests/test_installer_mcp_config.py` |
| ACINS_S02_3 | `tests.test_installer_mcp_config::test_ACINS_S02_3_conflict_fail_closed_and_backup_override` | `tests/test_installer_mcp_config.py` |
| ACINS_S02_4 | `tests.test_installer_mcp_wrapper::test_ACINS_S02_4_corrupt_files_and_multi_agent_conflict_fail_closed` | `tests/test_installer_mcp_wrapper.py` |

## ACINS_S03

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S03_1 | `tests.test_installer_sources::test_ACINS_S03_1_generates_and_validates_sources_local_yaml` | `tests/test_installer_sources.py` |
| ACINS_S03_2 | `tests.test_installer_sources::test_ACINS_S03_2_conflict_fail_closed_and_backup_overwrite` | `tests/test_installer_sources.py` |

## ACINS_S04

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S04_1 | `tests.test_installer_e2e::test_ACINS_S04_1_interactive_stdin_numbers_and_ids` | `tests/test_installer_e2e.py` |
| ACINS_S04_2 | `tests.test_installer_e2e::test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status` | `tests/test_installer_e2e.py` |
| ACINS_S04_3 | `tests.test_installer_e2e::test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes` | `tests/test_installer_e2e.py` |

## ACINS_S05

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S05_1 | `tests.test_installer_steps::test_ACINS_S05_1_python_version_preflight_fails_below_313` | `tests/test_installer_steps.py` |
| ACINS_S05_2 | `tests.test_installer_steps::test_ACINS_S05_2_venv_mcp_install_and_rebuild_steps` | `tests/test_installer_steps.py` |
| ACINS_S05_3 | `tests.test_installer_steps::test_ACINS_S05_3_capability_gated_hooks_application` | `tests/test_installer_steps.py` |

## ACINS_S06

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S06_1 | `tests.test_installer_uninstall::test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes` | `tests/test_installer_uninstall.py` |
| ACINS_S06_2 | `tests.test_installer_uninstall::test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent` | `tests/test_installer_uninstall.py` |
| ACINS_S06_3 | `tests.test_installer_uninstall::test_ACINS_S06_3_yes_purge_config_removes_sources_local_only` | `tests/test_installer_uninstall.py` |

## ACINS_S07

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACINS_S07_1 | `tests.test_installer_docs::test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity` | `tests/test_installer_docs.py` |
