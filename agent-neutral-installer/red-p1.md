# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_registry.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-13T00:06:42.330+08:00
- 結束：2026-12-13T00:06:52.163+08:00
- 測試指令結束碼：1
- HEAD：27760be1390fda446ddfa24cf715594b9b3af471
- 規格：docs/acceptance/agent-neutral-installer.md
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准紀錄版本：v1
- Python 版本：3.9.6
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：e51f3325bf662f9a2199145ea9eca1ab5c89b46d
- ac_trace.py 所在 commit：d0e4ff05f685b2426d2dad64f34f0313751ec6d3
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/.scratch/ac-runs/d57d7fdc

## 紅燈結果

- ACINS_S01_1｜tests.test_installer_registry::test_ACINS_S01_1_builtin_adapters_and_bash32_compat｜failure｜｜AssertionError: missing shell file: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh').is_file
- ACINS_S01_2｜tests.test_installer_registry::test_ACINS_S01_2_custom_adapter_via_ac_agents_dir｜failure｜｜AssertionError: stderr='/bin/bash: line 2: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh: No such file or directory\n' assert 1 == 0 [+1 more line; full report in element text]
- ACINS_S01_3｜tests.test_installer_registry::test_ACINS_S01_3_missing_contract_function_fails_loudly｜failure｜｜assert 'agent_broken_source_kinds' in '/bin/bash: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh: No such file or directory\n/bin/bash: ac_load_agent: command not found\n' [+1 more line; full report in element text]

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "27760be1390fda446ddfa24cf715594b9b3af471", "spec_path": "docs/acceptance/agent-neutral-installer.md", "spec_hash": "bae1b52696b7c8be92ad3451743eed498d2c1195", "approval_version": "v1", "cases": {"ACINS_S01_1": [{"test": "tests.test_installer_registry::test_ACINS_S01_1_builtin_adapters_and_bash32_compat", "result": "failure", "type": "", "message": "AssertionError: missing shell file: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh').is_file"}], "ACINS_S01_2": [{"test": "tests.test_installer_registry::test_ACINS_S01_2_custom_adapter_via_ac_agents_dir", "result": "failure", "type": "", "message": "AssertionError: stderr='/bin/bash: line 2: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh: No such file or directory\\n'\nassert 1 == 0\n[+1 more line; full report in element text]"}], "ACINS_S01_3": [{"test": "tests.test_installer_registry::test_ACINS_S01_3_missing_contract_function_fails_loudly", "result": "failure", "type": "", "message": "assert 'agent_broken_source_kinds' in '/bin/bash: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73/lib/installer-lib.sh: No such file or directory\\n/bin/bash: ac_load_agent: command not found\\n'\n[+1 more line; full report in element text]"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "d0e4ff05f685b2426d2dad64f34f0313751ec6d3", "hash": "e51f3325bf662f9a2199145ea9eca1ab5c89b46d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
