# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/evalkit/test_calibration_diag.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T23:45:33.849+08:00
- 結束：2026-12-16T23:45:34.860+08:00
- 測試指令結束碼：1
- HEAD：25e40862ab9d60ab30747a8e312cf01bcb2e4d13
- 規格：docs/acceptance/p3-p5-token-reliability.md
- 規格雜湊：dc08ef4051f1ce3de98eea6bfd0578557ceb76e7
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：2387219ccdf6e7a71a1372792325d8b18cc9857d
- ac_trace.py 所在 commit：04fd1fff5ace559cb26f6e94331cff7fad2c0745
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-p35-m6/.scratch/ac-runs/dba0f045

## 紅燈結果

- ACP35_S05_1｜tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses｜failure｜｜AssertionError: diag CLI run 1 failed: /Users/eason/.cache/agent-context-py314-venv/bin/python: can't open file '/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-p35-m6/scripts/calibration_autohint_diag.py': [Errno 2] No such file or directory assert 2 == 0 [+1 more line; full report in element text]

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "25e40862ab9d60ab30747a8e312cf01bcb2e4d13", "spec_path": "docs/acceptance/p3-p5-token-reliability.md", "spec_hash": "dc08ef4051f1ce3de98eea6bfd0578557ceb76e7", "approval_version": "v1", "cases": {"ACP35_S05_1": [{"test": "tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses", "result": "failure", "type": "", "message": "AssertionError: diag CLI run 1 failed: /Users/eason/.cache/agent-context-py314-venv/bin/python: can't open file '/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-p35-m6/scripts/calibration_autohint_diag.py': [Errno 2] No such file or directory\n  \nassert 2 == 0\n[+1 more line; full report in element text]"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
