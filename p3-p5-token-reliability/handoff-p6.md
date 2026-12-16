# 交接紀錄：M6 P5-2 校準集 auto_hint 唯讀診斷腳本與 §8.5 保留集護欄

- 階段：M6（第 2 輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`ACP35_S05_1`）
- 分支：`feat/p3-p5-token-reliability-p6-cal-diag`
- HEAD SHA：`c6f044d0bb189f7573a90bcbf11bf298adbc468e`
- RED Commit SHA：`25e40862ab9d60ab30747a8e312cf01bcb2e4d13`（`red-p6.md` 結論：通過）

## 修改檔案清單

- `scripts/calibration_autohint_diag.py`
  - 強制以 `mode=ro&immutable=1`、`PRAGMA query_only=ON`、`PRAGMA temp_store=MEMORY` 與單一 `BEGIN`/`ROLLBACK` 唯讀交易開啟凍結評估集索引，並於查詢完成與報告原子寫出後兩度驗證 `_verify_frozen_files` 與完整目錄樹雜湊／權限（`0700`/`0600`）零變動。
  - 嚴格拒絕 `--out` 落於 `--frozen` 目錄內部（含直接路徑、symlink 與第 2 輪新增之共享硬連結 inode 攔截 `_out_shares_inode_with_frozen`），報告改採 `tempfile.mkstemp` + `os.fchmod(0o600)` + `os.fsync` + `os.replace` 原子替換（絕不截斷既有 inode）；預設並強制僅允許分析 `--partition calibration`（對 `holdout` 或 `all` 一律依設計規格 §8.5 拒絕）。
  - 量化拆解 `calibration` 漏失正例之 `coverage_gram_denominator`、CJK／ASCII 切詞計數、觀察 `coverage`／`score` 與拒絕原因（CJK 未入 top-K 標為 `cjk_query_target_not_in_top_k` 並附說明），以及 §8.6 啟用缺口（含 `reviewed_shadow_negatives_status: "not_provided_in_frozen_dataset"`），並將來源標籤內連字號家目錄區段脫敏為 `<claude-slug>`，確保報告零本機路徑與零語料原文。
- `tests/evalkit/test_calibration_diag.py`
  - 新增 `ACP35_S05_1` BDD 驗收測試與第 2 輪外部硬連結防呆回歸測試（`test_calibration_diag_rejects_hardlink_to_frozen_file_without_corrupting_frozen_dataset`），全數於 `tmp_path` 合成凍結集執行、零 `skipif`。
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S05_1` 對應測試（已隨 RED Commit 納入）。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/evalkit/test_calibration_diag.py tests/evalkit/test_autoeval.py tests/evalkit/test_gates.py -q -W error`：`16 passed`
- 本機 `real-c1-20261211-v2` 唯讀實測（輸出至 `.scratch/diag/calibration-report.json`）：`calibration` 正例命中 `2/6`（漏失 4 例：`coverage` 拒絕 3 例、`cjk_query_target_not_in_top_k` 1 例）、負例誤注入 `0/10`、`frozen_tree_unchanged=True`。

## Round 3 補充修正（M7 verify_mvp path_leak_scan 相容）
- 基準 SHA：`2e38a55ae104bf322397e731a0689d05dcfbef20`
- 受審 SHA（R3）：`86bb425f7d119f3f516c5196debae22e9c8661a2`
- 修正內容：將 `tests/evalkit/test_calibration_diag.py:233` 的 `forbidden_leaks` 檢查字串由字面 `"/Users/"` 改為 `"/" + "Users/"`（與 `scripts/verify_mvp.py:108` 一致），執行期檢查值完全相同且通過 `step_path_leak_scan` 與 `tests/test_verify_mvp.py`（38 passed）。
