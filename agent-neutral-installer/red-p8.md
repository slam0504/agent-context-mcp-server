# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_uninstall.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-13T13:05:58.469+08:00
- 結束：2026-12-13T13:06:41.044+08:00
- 測試指令結束碼：1
- HEAD：b94efdd932c62c2c0d0fb5f91a2f311c711b23b4
- 規格：docs/acceptance/agent-neutral-installer.md
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：e51f3325bf662f9a2199145ea9eca1ab5c89b46d
- ac_trace.py 所在 commit：f78a17b07a5df8dcfc9179899a7a08061938c4b1
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/.scratch/ac-runs/ba4d0573

## 紅燈結果

- ACINS_S06_1｜tests.test_installer_uninstall::test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes｜failure｜｜AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file
- ACINS_S06_2｜tests.test_installer_uninstall::test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent｜failure｜｜AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file
- ACINS_S06_3｜tests.test_installer_uninstall::test_ACINS_S06_3_yes_purge_config_removes_sources_local_only｜failure｜｜AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "b94efdd932c62c2c0d0fb5f91a2f311c711b23b4", "spec_path": "docs/acceptance/agent-neutral-installer.md", "spec_hash": "bae1b52696b7c8be92ad3451743eed498d2c1195", "approval_version": "v1", "cases": {"ACINS_S06_1": [{"test": "tests.test_installer_uninstall::test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes", "result": "failure", "type": "", "message": "AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file"}], "ACINS_S06_2": [{"test": "tests.test_installer_uninstall::test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent", "result": "failure", "type": "", "message": "AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file"}], "ACINS_S06_3": [{"test": "tests.test_installer_uninstall::test_ACINS_S06_3_yes_purge_config_removes_sources_local_only", "result": "failure", "type": "", "message": "AssertionError: missing uninstaller script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-Builder-self-fdb19b54/uninstall.sh').is_file"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "f78a17b07a5df8dcfc9179899a7a08061938c4b1", "hash": "e51f3325bf662f9a2199145ea9eca1ab5c89b46d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
