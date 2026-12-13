# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_e2e.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-13T10:05:37.752+08:00
- 結束：2026-12-13T10:05:38.201+08:00
- 測試指令結束碼：1
- HEAD：90d8e9f7877eabe17f0e364048abf802ce474ab0
- 規格：docs/acceptance/agent-neutral-installer.md
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准紀錄版本：v1
- Python 版本：3.9.6
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：e51f3325bf662f9a2199145ea9eca1ab5c89b46d
- ac_trace.py 所在 commit：e3544c1a5a9c6a3b8b48a42f5eb055af6e59c7af
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/.scratch/ac-runs/f5dfd159

## 紅燈結果

- ACINS_S04_1｜tests.test_installer_e2e::test_ACINS_S04_1_interactive_stdin_numbers_and_ids｜failure｜｜AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file
- ACINS_S04_2｜tests.test_installer_e2e::test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status｜failure｜｜AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file
- ACINS_S04_3｜tests.test_installer_e2e::test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes｜failure｜｜AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh assert False + where False = is_file() + where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "90d8e9f7877eabe17f0e364048abf802ce474ab0", "spec_path": "docs/acceptance/agent-neutral-installer.md", "spec_hash": "bae1b52696b7c8be92ad3451743eed498d2c1195", "approval_version": "v1", "cases": {"ACINS_S04_1": [{"test": "tests.test_installer_e2e::test_ACINS_S04_1_interactive_stdin_numbers_and_ids", "result": "failure", "type": "", "message": "AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file"}], "ACINS_S04_2": [{"test": "tests.test_installer_e2e::test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status", "result": "failure", "type": "", "message": "AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file"}], "ACINS_S04_3": [{"test": "tests.test_installer_e2e::test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes", "result": "failure", "type": "", "message": "AssertionError: missing installer script: /Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh\nassert False\n +  where False = is_file()\n +    where is_file = PosixPath('/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-Install-sh-E2E-Builder-self-b5df40b2/install.sh').is_file"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "e3544c1a5a9c6a3b8b48a42f5eb055af6e59c7af", "hash": "e51f3325bf662f9a2199145ea9eca1ab5c89b46d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
