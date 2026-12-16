# M3（P0-1 本機診斷 `doctor`）交接紀錄

- 里程碑：M3 (`doctor` 揭露 `ingest_errors` 統計與明細，同步狀態維持 `clean`)
- Worktree：`/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m3`
- 分支：`feat/token-reliability-p3-doctor`
- 基準 SHA：`841636214b4c766adcd80ff28babf71064621c15`
- 第 1 輪受審 SHA：`2f66e38c8f51df4a8650be0ed2f97b9f781d7129`（`review-p3-r1.md` 結論：需修正 B1）
- 第 2 輪最新 HEAD SHA：`252d68456ba42dc1d1ed8088826ebbcae46900e9`
- 紅燈 Commit SHA：`6c1a477bfea8118495dcbfa7da4eeb6f50571dc5`（`red-p3.md` 結論：通過）

## 第 2 輪修正內容（對應 `audit-m3-r1.md`）

1. **[已修正] 阻塞 B1（`_read_index` 單一唯讀交易）**：
   - 於 `src/agent_context/runtime/doctor.py` 的 `_read_index` 開啟 `schema.open_reader(db_path)` 後，於 `try:` 開頭執行 `conn.execute("BEGIN")`，使 `schema.read_meta`、`source_roots`、`repos`、`ingest_errors` 四次查詢共用單一 WAL 讀取交易快照；`finally:` 以巢狀 `if conn.in_transaction: conn.execute("ROLLBACK")` + `conn.close()` 確保交易關閉且不洩漏連線。
   - 於 `tests/runtime/test_doctor_states.py` 新增 `test_read_index_holds_single_read_snapshot_across_concurrent_writer_commit`，確定性驗證併發 writer 於 `read_meta` 後提交新 `ingest_errors` 時，當次 `doctor.collect` 維持單一快照一致性（`count == 0`），且連線完全關閉、下一次 `collect` 可見新提交紀錄（`count == 1`）。
2. **[已採納] 建議 1（文字輸出精確斷言）**：
   - 於 `tests/runtime/test_doctor_cli.py` 之 `test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean` 補齊文字輸出對 `ingest errors: 2 (too_large=1, utf8_decode=1)` 及各筆 `  <source_root_id>/<relative_path> [<error_kind>]: <message>` 的完整逐行斷言。
3. **[說明] 建議 2（`docs/acceptance/token-reliability.md` 文案）**：
   - 該 BDD 規格檔已由使用者核准鎖定指紋鏈（`acceptance-approval-v1.md`，blob `7d81752d`）且不在 M3 允許修改檔案清單內，故維持原核准規格不變。

## 實測驗證結果

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/runtime/ -q -W error`：`1091 passed in 31.31s`（0 error, 0 skip）。
