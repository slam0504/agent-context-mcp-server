# M3（P0-1 本機診斷 `doctor`）交接紀錄

- 里程碑：M3 (`doctor` 揭露 `ingest_errors` 統計與明細，同步狀態維持 `clean`)
- Worktree：`/Users/eason/.gemini/antigravity-cli/worktrees/66be624c-047a-4f56-b057-d3fa2b1f3757/subagent-M3-Doctor-Builder-self-a2756042`
- 分支：`feat/token-reliability-p3-doctor`
- HEAD SHA：`2f66e38c8f51df4a8650be0ed2f97b9f781d7129`
- 紅燈 Commit SHA：`6c1a477bfea8118495dcbfa7da4eeb6f50571dc5`（`red-p3.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/runtime/doctor.py`
  - 新增 `IngestErrorEntry`、`IngestErrorsReport` 與預設常數 `EMPTY_INGEST_ERRORS`，並於 `DoctorReport` 掛載 `ingest_errors: IngestErrorsReport = EMPTY_INGEST_ERRORS`。
  - 於 `_Index` 與 `_read_index` 透過同一唯讀連線查詢 `ingest_errors`（依 `source_root_id, relative_path` 排序，並以 `_text()` 驗證欄位型別；表遺失或型別異常時由既有 `except (sqlite3.Error, TypeError, KeyError)` 安全回傳 `(None, str(exc))`，`collect()` 自動回退 `EMPTY_INGEST_ERRORS`）。
  - 於 `to_dict()` 將 `ingest_errors.items` 轉為 `list` 以與 `render_json()` 結構完全對齊。
  - 於 `render_text()` 在 `source_roots` 之後、`discovery` 之前於 `count > 0` 時輸出 `ingest errors: <count> (...)` 與縮排明細行，經 `_printable()` 處理且不帶尾端 `\n`。
- `tests/runtime/test_doctor_states.py`
  - 紅燈階段已新增 `test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table`（未削弱任何斷言）。
  - 綠燈階段同步更新 `_expected()`，加入 `"ingest_errors": {"by_kind": {}, "count": 0, "items": []}`。
- `tests/runtime/test_doctor_cli.py`（紅燈 commit 已納入）：`test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean` 未改動。
- `docs/acceptance/token-reliability.tests.md`（紅燈 commit 已納入）：`ACTR_S03_1`、`ACTR_S03_2` 登記完成。

## 實測驗證結果

1. 目標驗收測試：
   - 指令：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -o cache_dir=/tmp/m3-pytest-cache tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_states.py -q -W error`
   - 結果：`49 passed in 1.68s`（包含 `ACTR_S03_1`、`ACTR_S03_2` 與全數既有測試）。
2. 全量 `doctor` 測試套件：
   - 指令：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -o cache_dir=/tmp/m3-pytest-cache tests/runtime/test_doctor_*.py -q -W error`
   - 結果：`292 passed in 11.29s`（7 支 `test_doctor_*.py` 全數通過）。
