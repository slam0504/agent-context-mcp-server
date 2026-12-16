# 測試清單：Token 消耗、檢索正確性與收錄完整性改善（ACTR）

## ACTR_S01

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACTR_S01_1 | `tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version` | `tests/query/test_parser.py` |
| ACTR_S01_2 | `tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags` | `tests/query/test_parser.py` |

## ACTR_S02

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACTR_S02_1 | `tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range` | `tests/query/test_get.py` |
| ACTR_S02_2 | `tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped` | `tests/query/test_search.py` |
| ACTR_S02_3 | `tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak` | `tests/query/test_integrity.py` |

## ACTR_S03

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACTR_S03_1 | `tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean` | `tests/runtime/test_doctor_cli.py` |
| ACTR_S03_2 | `tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table` | `tests/runtime/test_doctor_states.py` |

## ACTR_S04

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACTR_S04_1 | `tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract` | `tests/test_mcp_server.py` |
| ACTR_S04_2 | `tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions` | `tests/test_mcp_server.py` |

## ACTR_S05

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACTR_S05_1 | `tests.evalkit.test_replay_token_eval::test_ACTR_S05_1_readonly_immutable_replay_cli_verifies_zero_truncation_savings_and_frozen_hashes` | `tests/evalkit/test_replay_token_eval.py` |
