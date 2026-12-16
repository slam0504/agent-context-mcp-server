# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/evalkit/test_shadow_report_cli.py -k ACP35_S04_2 --junitxml={junit_dir}/junit.xml
- 開始：2026-12-17T01:16:00.346+08:00
- 結束：2026-12-17T01:16:01.302+08:00
- 測試指令結束碼：1
- HEAD：78cc5b504c15a2135a1befcea924590f697b995b
- 規格：docs/acceptance/p3-p5-token-reliability.md
- 規格雜湊：570cfae625cce81ec3557b0ed217cdf75f942540
- 核准紀錄版本：v2
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：2387219ccdf6e7a71a1372792325d8b18cc9857d
- ac_trace.py 所在 commit：04fd1fff5ace559cb26f6e94331cff7fad2c0745
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-p35-m5/.scratch/ac-runs/62f6f366

## 紅燈結果

- ACP35_S04_2｜tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats｜failure｜｜assert False + where False = all(<generator object test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats.<locals>.<genexpr> at 0x10baf5700>)

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "78cc5b504c15a2135a1befcea924590f697b995b", "spec_path": "docs/acceptance/p3-p5-token-reliability.md", "spec_hash": "570cfae625cce81ec3557b0ed217cdf75f942540", "approval_version": "v2", "cases": {"ACP35_S04_2": [{"test": "tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats", "result": "failure", "type": "", "message": "assert False\n +  where False = all(<generator object test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats.<locals>.<genexpr> at 0x10baf5700>)"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
