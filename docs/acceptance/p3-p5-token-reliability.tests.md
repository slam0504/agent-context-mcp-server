# 測試清單：目錄掃描加速、查詢延遲最佳化與自動提示診斷強化（ACP35）

## ACP35_S01

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACP35_S01_1 | `tests.ownership.test_slug_scandir::test_ACP35_S01_1_scandir_closes_iterator_before_recursion_skips_path_iterdir_and_preserves_error_semantics` | `tests/ownership/test_slug_scandir.py` |

## ACP35_S02

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACP35_S02_1 | `tests.ownership.test_resolver::test_ACP35_S02_1_session_context_resolves_ancestors_in_parallel_up_to_three_workers_and_skips_pool_on_single_dir` | `tests/ownership/test_resolver.py` |
| ACP35_S02_2 | `tests.ownership.test_resolver::test_ACP35_S02_2_parallel_session_context_fails_closed_across_concurrent_ancestor_error` | `tests/ownership/test_resolver.py` |

## ACP35_S03

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACP35_S03_1 | `tests.query.test_get::test_ACP35_S03_1_run_get_checks_primary_key_visibility_first_and_scopes_group_ranking_to_single_content_group` | `tests/query/test_get.py` |

## ACP35_S04

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACP35_S04_1 | `tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats` | `tests/hooks/test_prompt.py` |
| ACP35_S04_2 | `tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats` | `tests/evalkit/test_shadow_report_cli.py` |

## ACP35_S05

| 案例 ID | 測試識別 | 原始檔 |
|---|---|---|
| ACP35_S05_1 | `tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses` | `tests/evalkit/test_calibration_diag.py` |
