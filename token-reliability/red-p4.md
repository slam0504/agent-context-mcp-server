# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/test_mcp_server.py::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract tests/test_mcp_server.py::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T18:05:03.997+08:00
- 結束：2026-12-16T18:05:10.133+08:00
- 測試指令結束碼：1
- HEAD：866b7667754a1dee4555b38de41a8e3e3a6204cd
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
- 執行目錄：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m4/.scratch/ac-runs/555cc1cc

## 紅燈結果

- ACTR_S04_1｜tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract｜failure｜｜AssertionError: assert 'compact' in {'query': {'title': 'Query', 'type': 'string'}, 'scope': {'default': 'default', 'enum': ['default', 'all'], 'title': '...title': 'Cwd'}, 'project': {'anyOf': [{'type': 'string'}, {'type': 'null'}], 'default': None, 'title': 'Project'}, ...}
- ACTR_S04_2｜tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions｜failure｜｜AssertionError: project_context assert 'project_context' in 'Search the agent-context index (manual mode). Pass cwd (absolute path) or project, not both; with neither, only globa...efault is the project plus global, scope=all must be explicit. limit is 1-20 (default 10); larger values are rejected.' [+1 more line; full report in element text]

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "866b7667754a1dee4555b38de41a8e3e3a6204cd", "spec_path": "docs/acceptance/token-reliability.md", "spec_hash": "7d81752d237a998525f92bb542ff0a18505570ed", "approval_version": "v1", "cases": {"ACTR_S04_1": [{"test": "tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract", "result": "failure", "type": "", "message": "AssertionError: assert 'compact' in {'query': {'title': 'Query', 'type': 'string'}, 'scope': {'default': 'default', 'enum': ['default', 'all'], 'title': '...title': 'Cwd'}, 'project': {'anyOf': [{'type': 'string'}, {'type': 'null'}], 'default': None, 'title': 'Project'}, ...}"}], "ACTR_S04_2": [{"test": "tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions", "result": "failure", "type": "", "message": "AssertionError: project_context\nassert 'project_context' in 'Search the agent-context index (manual mode). Pass cwd (absolute path) or project, not both; with neither, only globa...efault is the project plus global, scope=all must be explicit. limit is 1-20 (default 10); larger values are rejected.'\n[+1 more line; full report in element text]"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
