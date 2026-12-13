# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_docs.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-13T14:53:09.488+08:00
- 結束：2026-12-13T14:53:09.840+08:00
- 測試指令結束碼：1
- HEAD：bdfa61232e92607053d1338197dfbcc42099ca42
- 規格：docs/acceptance/agent-neutral-installer.md
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：e51f3325bf662f9a2199145ea9eca1ab5c89b46d
- ac_trace.py 所在 commit：b48cebfe84cf55446bec537427d399a77a672627
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M9-Builder-self-8ad80084/.scratch/ac-runs/6c74b102

## 紅燈結果

- ACINS_S07_1｜tests.test_installer_docs::test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity｜failure｜｜AssertionError: sources.local.example.yaml should use /Users/example/... placeholder paths assert '/ABSOLUTE/PATH/TO/' not in 'roots:\n -...t/index.db\n' '/ABSOLUTE/PATH/TO/' is contained here: path: /ABSOLUTE/PATH/TO/ai-agent-config/memories/approved ? ++++++++++++++++++ canonical: true required: true - source_root_id: review-memory... ...Full output truncated, use '-vv' to show

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "bdfa61232e92607053d1338197dfbcc42099ca42", "spec_path": "docs/acceptance/agent-neutral-installer.md", "spec_hash": "bae1b52696b7c8be92ad3451743eed498d2c1195", "approval_version": "v1", "cases": {"ACINS_S07_1": [{"test": "tests.test_installer_docs::test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity", "result": "failure", "type": "", "message": "AssertionError: sources.local.example.yaml should use /Users/example/... placeholder paths\nassert '/ABSOLUTE/PATH/TO/' not in 'roots:\\n  -...t/index.db\\n'\n  \n  '/ABSOLUTE/PATH/TO/' is contained here:\n        path: /ABSOLUTE/PATH/TO/ai-agent-config/memories/approved\n  ?           ++++++++++++++++++\n        canonical: true\n        required: true\n      - source_root_id: review-memory...\n  \n  ...Full output truncated, use '-vv' to show"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "b48cebfe84cf55446bec537427d399a77a672627", "hash": "e51f3325bf662f9a2199145ea9eca1ab5c89b46d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
