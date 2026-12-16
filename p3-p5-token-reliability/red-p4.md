# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/hooks/test_prompt.py -k ACP35_S04_1 --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T23:45:10.830+08:00
- 結束：2026-12-16T23:45:12.895+08:00
- 測試指令結束碼：1
- HEAD：6ead28330d47a90731b8143cc8810acaaf556147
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
- 執行目錄：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-p35-m4/.scratch/ac-runs/f9ade094

## 紅燈結果

- ACP35_S04_1｜tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats｜failure｜｜assert True is False

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "6ead28330d47a90731b8143cc8810acaaf556147", "spec_path": "docs/acceptance/p3-p5-token-reliability.md", "spec_hash": "dc08ef4051f1ce3de98eea6bfd0578557ceb76e7", "approval_version": "v1", "cases": {"ACP35_S04_1": [{"test": "tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats", "result": "failure", "type": "", "message": "assert True is False"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
