# M2（查詢引擎：截斷行號精確性、查詢狀態與可見範圍收錄完整性摘要）交接紀錄

- 里程碑：M2（P1 `run_get` 截斷行號、P0-2 `SearchResponse.query_status`、P0-1 `IngestIntegrity` 資料層）
- Worktree：`/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m2`
- 分支：`feat/token-reliability-p2-engine`
- 基準 SHA：`bd74aef484c7cb01354b8deb94acec776dedf05a` (`token-reliability-base-v2`)
- 第 1 輪受審 SHA：`6bf297017e7f8da4ce1082abcff10b1ddc34a7ab`（`review-p2-r1.md` 結論：需修正 `claude_slug` 別名與衝突合併）
- 第 2 輪最新 HEAD SHA：`36d1270bdaea9f6124d326329e3c9a492bfb8835`
- 紅燈 Commit SHA：`d6f111091f98ff5fa04dbea884ffb33edaab8eb0`（`red-p2.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/query/integrity.py`（新增）
  - 定義 `IngestIntegrity(incomplete, count, by_kind)`、`EMPTY_INGEST_INTEGRITY` 與 `summarize_ingest_integrity(...)`。
  - 嚴格於既有唯讀交易 `conn` 內查詢 `ingest_errors`／`source_roots`（必要時惰性讀取 `documents`／`repos`），零檔案系統 I/O 且不匯入任何 `adapters` 或 writer 模組。
  - 嚴格過濾 `excluded`、`mode="auto"` 檢索政策、`source_kinds` 與 `scope="default"` 專案可見性（跨專案與無法確證歸屬之 project-scoped 靜態根一律 fail-closed 不計入，回傳結果零檔名與零路徑）。
- `src/agent_context/query/engine.py`
  - `run_get`：於 `max_chars` 截斷段落時依實際保留 `prefix` 換行數重算 `Segment.end_line` 與 `covered_range`（尾端恰為 `\n` 時不虛報下一行）。
  - `SearchResponse`：末尾新增具預設值之 `query_status`（`"ok" | "no_searchable_terms" | "truncated" | "no_match"`）與 `ingest_integrity: IngestIntegrity | None = None`。
  - `run_search`：純記憶體計算 `query_status`，全短詞查詢維持 0 次 SQL（`test_search.py:106-115` 原封不動通過）。
  - `search` facade：於同一 `read_snapshot` 唯讀交易內計算並填入 `ingest_integrity`。
- `src/agent_context/query/__init__.py`：匯出 `IngestIntegrity`、`QueryStatus`。
- `tests/query/test_get.py`、`tests/query/test_search.py`、`tests/query/test_integrity.py`、`docs/acceptance/token-reliability.tests.md`：補齊 `ACTR_S02_1`、`ACTR_S02_2`、`ACTR_S02_3` BDD 驗收測試與單元邊界測試。

## 實測驗證結果

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/query/ -q -W error`：`275 passed in 41.55s`（0 error, 0 skip）。
