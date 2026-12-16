# M5（唯讀評估重播工具與凍結集驗證）交接紀錄

- 里程碑：M5（P1 按行號取文協定重播、P2 緊湊／`compact` 節省量測與 `real-c1-20261211-v2` 唯讀驗證）
- Worktree：`/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m5`
- 分支：`feat/token-reliability-p5-replay`
- 基準 SHA：`77df5572b06bca8743cab3451ea2d1af7b762e58` (`token-reliability-base-v4`)
- 最新 HEAD SHA（第 2 輪）：`806d3f775e58c7f39783fc1097b67a4e30dabf69`（第 1 輪：`68d7d220fde5e342bec8d95e5963488a923d677d`）
- 紅燈 Commit SHA：`01c08c3da55190192434f5ea667629106334083f`（`red-p5.md` 結論：通過）

## 修改檔案清單

- `scripts/replay_token_eval.py`（新增，第 2 輪補強）
  - 以 `mode=ro&immutable=1`、`PRAGMA query_only=ON`、`PRAGMA temp_store=MEMORY` 與單一 `BEGIN`/`ROLLBACK` 唯讀交易重播凍結評估集，並於執行前後雙重檢查 `_verify_frozen_files` 與完整目錄樹雜湊／權限（`0o700`/`0o600`）零變動。
  - 拒絕 `--out` 指向 `--frozen` 內部，輸出報告零本機絕對路徑、零語料原文、零 prompt 原文。
  - 第 2 輪修正審計阻塞項 1：追蹤 `missed_positive_violations = manual_positives_total - manual_positives_hit_at_5`，要求全部正例命中（`manual_positives_total > 0` 且 `missed_positive_violations == 0`），並要求 `holdout_recall_gate["status"] == "pass"`（拒絕 `"fail"` 與缺少基準之 `"n/a"`）；頂層揭露 `verification_passed` 與 `_replay_exit_code`。
  - 第 2 輪修正審計阻塞項 2：純離線載入 `o200k_base`（預先檢查快取檔 `fb374d419588a4632f3f557e76b4b70aebbca790` 存在，絕不觸發網路下載或建立快取目錄；預設缺少離線 tokenizer 直接報錯，僅 `--allow-no-tokens` 可顯式放行）；以 `enc.encode_ordinary` 同時量測 P0 前重建基準 `pre_p0_legacy_spaced`（精確重現 `402,358 chars / 157,247 tokens`）、P0 後基準 `default_legacy_spaced`（`403,462 chars / 157,619 tokens`）、`p0_diagnostic_overhead`（`+1,104 chars / +372 tokens`）、`savings_ratio_vs_pre_p0_legacy`、`savings_ratio_vs_default_legacy` 與 `reference_baseline_comparison`。
  - 第 2 輪修正審計阻塞項 3：對所有手動案例實際取回之全部 top-5 候選逐筆檢查 `stale`、`truncated`（`candidate_range5_truncations`）、非空且含 snippet 之 `segments` 及 `index_generation` 一致，並將 `candidate_range5_truncations == 0` 與 `missed_positive_violations == 0` 納入 `protocol_checks["all_passed"]`。
- `tests/evalkit/test_replay_token_eval.py`（新增，第 2 輪擴充）、`docs/acceptance/token-reliability.tests.md`
  - `ACTR_S05_1` 無條件斷言 `tokens_available is True`、`verification_passed is True` 及五種模式字元／位元組／token 嚴格遞減與雙次重播一致性（零 `skipif`）。
  - 涵蓋 6 項負向與邊界測試：holdout recall 退步 `> 5pp`、calibration 正例未命中（11/12 攔截）、缺少 holdout 基準（`"n/a"` 攔截）、非目標第 2 候選截斷（#1 目標未截斷但 `candidate_range5_truncations >= 1` 攔截）、固定基準比對相符與不符偵測、離線 tokenizer 缺失預設攔截與 `--allow-no-tokens`。

## 實測驗證結果

1. 自動化測試：`tests/evalkit/test_replay_token_eval.py`、`tests/query/test_get.py`、`tests/query/test_workflow_contract.py`、`tests/query/test_workflow_contract_doc.py` 共 `64 passed in 17.57s`（`-W error`，0 skip）。
2. 真實凍結集 `eval/local/real-c1-20261211-v2` 唯讀重播（`verification_passed: true`、`tokens_available: true`）：
   - `manual_positives_hit_at_5`：`12/12`，`default_get_truncations`：`6` -> `range5_get_truncations`：`0`、`candidate_range5_truncations`：`0`。
   - `holdout_recall_gate`：`pass`（`1.0000 -> 1.0000`，`drop = 0.0`）。
   - 固定基準核對（`reference_baseline_comparison.matches_reference == true`）：`pre_p0_legacy_spaced` 精確重現 `402,358 chars / 157,247 tokens`；P0 診斷欄位額外開銷 `+1,104 chars / +372 tokens`（`default_legacy_spaced` = `403,462 chars / 157,619 tokens`）。
   - Token／字元下降：
     - `default_compact_json`：`388,856 chars` / `144,559 tokens`（較固定基準 `-8.07%` tokens，較 P0 後基準 `-8.29%` tokens）。
     - `range5_compact_json`：`119,860 chars` / `39,856 tokens`（較固定基準 `-70.21%` chars / `-74.65%` tokens；較 P0 後基準 `-70.29%` chars / `-74.71%` tokens）。
     - `range5_compact_mode`：`92,220 chars` / `30,367 tokens`（較固定基準 `-77.08%` chars / `-80.69%` tokens；較 P0 後基準 `-77.14%` chars / `-80.73%` tokens）。
   - `eval/local/` 前後檔案雜湊與權限零變動。
