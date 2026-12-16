# M4（MCP 緊湊回應、選用 `compact`、範圍與取文協定及三方契約鎖定）交接紀錄

- 里程碑：M4（P0-1 呼叫端完整性摘要、P0-3 範圍指引、P1 取文協定描述、P2 緊湊 JSON 與選用 `compact`）
- Worktree：`/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m4`
- 分支：`feat/token-reliability-p4-mcp`
- 基準 SHA：`5d6cfef5d7c19a18381aa4d9a4139a4f8344ae91` (`token-reliability-base-v3`)
- 最新 HEAD SHA：`b5d89fc6dc5d51de27a579e71af2e2a2e14f0b1c`
- 紅燈 Commit SHA：`866b7667754a1dee4555b38de41a8e3e3a6204cd`（`red-p4.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/mcp_server.py`
  - `_RESULT_FIELDS`、`_FRESHNESS_FIELDS`、`_SEGMENT_FIELDS` 與 `_neither_clause` 維持鎖定不變（`contract.HIT_FIELDS == mcp_server._RESULT_FIELDS`、`contract.FRESHNESS_FIELDS == mcp_server._FRESHNESS_FIELDS`）。
  - `_text` 改以 `json.dumps(data, ensure_ascii=False, separators=(",", ":"))` 輸出緊湊 JSON。
  - `search_payload(..., *, compact: bool = False)` 與 `search_context(..., compact: bool = False)` 支援選用 `compact`（預設 `False`，`limit` 預設 `10` 不變；`compact=True` 僅移除每筆結果之 `score_breakdown`），並於頂層掛載 `query_status` 與 `ingest_integrity`（零檔名與零路徑）。
  - `_search_description` 與 `_get_description` 補齊 `project_context`、`limit=5`＋`start_line`/`end_line` 取文協定，以及 `freshness.stale`、`truncated`、空 `segments` 與 `freshness.index_generation` 檢查指引。
- `docs/integration/three-party-contract.md`：於 `### 1. CLI 子命令與輸出格式` 條列補述 MCP 緊湊 JSON、頂層 `query_status`／`ingest_integrity` 與選用 `compact=True` 行為。
- `tests/test_mcp_server.py`、`docs/acceptance/token-reliability.tests.md`：補齊 `ACTR_S04_1`、`ACTR_S04_2` 真實 stdio MCP 端到端驗收測試。

## 實測驗證結果

- 9 支 MCP 與三方契約測試套件：`143 passed in 77.34s`（`-W error`，0 error, 0 skip）。
