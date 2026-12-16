# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/query/test_get.py::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range tests/query/test_search.py::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped tests/query/test_integrity.py::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T17:21:54.237+08:00
- 結束：2026-12-16T17:21:56.132+08:00
- 測試指令結束碼：1
- HEAD：d6f111091f98ff5fa04dbea884ffb33edaab8eb0
- 規格：docs/acceptance/token-reliability.md
- 規格雜湊：7d81752d237a998525f92bb542ff0a18505570ed
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：2387219ccdf6e7a71a1372792325d8b18cc9857d
- ac_trace.py 所在 commit：04fd1fff5ace559cb26f6e94331cff7fad2c0745
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m2/.scratch/ac-runs/23aadbbd

## 紅燈結果

- ACTR_S02_1｜tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range｜failure｜｜AssertionError: assert 24 == 15 + where 24 = Segment(ordinal=1, start_line=15, end_line=24, heading_path=['Preface heading', 'Section fifteen heading over twenty five chars'], text='## Section fifteen h').end_line
- ACTR_S02_2｜tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped｜failure｜｜AttributeError: 'SearchResponse' object has no attribute 'query_status'
- ACTR_S02_3｜tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak｜failure｜｜ModuleNotFoundError: No module named 'agent_context.query.integrity'

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "d6f111091f98ff5fa04dbea884ffb33edaab8eb0", "spec_path": "docs/acceptance/token-reliability.md", "spec_hash": "7d81752d237a998525f92bb542ff0a18505570ed", "approval_version": "v1", "cases": {"ACTR_S02_1": [{"test": "tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range", "result": "failure", "type": "", "message": "AssertionError: assert 24 == 15\n +  where 24 = Segment(ordinal=1, start_line=15, end_line=24, heading_path=['Preface heading', 'Section fifteen heading over twenty five chars'], text='## Section fifteen h').end_line"}], "ACTR_S02_2": [{"test": "tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped", "result": "failure", "type": "", "message": "AttributeError: 'SearchResponse' object has no attribute 'query_status'"}], "ACTR_S02_3": [{"test": "tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak", "result": "failure", "type": "", "message": "ModuleNotFoundError: No module named 'agent_context.query.integrity'"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
