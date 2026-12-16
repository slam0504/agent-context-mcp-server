# 交接紀錄：M3 P4-2 run_get SQL 主鍵可見性先查與單一群組代表計算

- 階段：M3（第 2 輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`ACP35_S03_1`）
- 分支：`feat/p3-p5-token-reliability-p3-run-get`
- HEAD SHA：`7447b201faea743536bd87aee751a4dd802bad8f`
- RED Commit SHA：`3ee400d7284a9297cf313056871ab3285e8aceba`（`red-p3.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/query/engine.py`
  - 抽離共用可見性條件 `_eligibility_where`，並於 `_rep_cte` 新增選填 `content_group_id: str | None = None` 參數（不變更 `run_search` 與 `_broader_scope_matches` 既有全表搜尋語意，不變更 `SCHEMA_VERSION = 1`）。
  - `run_get` 第一步先以主鍵 `(source_root_id, relative_path)` 結合呼叫端可見範圍與檢索政策查詢 `documents.content_group_id`；不可見或不存在時立即拋出逐字一致之 `NOT_FOUND`（不執行視窗排序 CTE，確保跨範圍複本即使同組另有可見複本仍回 `NOT_FOUND`）。
  - 第二步僅針對 `content_group_id = target_group_id` 執行一次 `_rep_cte`，並於外層以 `SELECT * FROM rep WHERE rn = 1` 直接取回單一代表列（保留 CTE 內 `duplicate_count` 視窗計算）；非代表複本拋出 `NOT_REPRESENTATIVE` 指向代表文件。
- `tests/query/test_get.py`
  - 新增 `ACP35_S03_1` BDD 驗收測試：驗證 SQL trace 單群組範圍限制、不可見／不存在先擋且不跑 `ROW_NUMBER()` CTE、四類 `not_found` 逐字一致、跨範圍同組複本 `not_found` 優先於 `not_representative`、以及 `EXPLAIN QUERY PLAN` 主鍵搜尋。
  - 第 2 輪新增固定舊版兩次全表 `_rep_cte(..., content_group_id=None)` 參考實作 `_reference_full_table_run_get`，以及純記憶體 `:memory:` 交叉矩陣測試（2,560 組）與真實 writer 索引交叉矩陣測試（1,152 組），共 3,712 組逐欄比對成功回應及 `NOT_FOUND`／`NOT_REPRESENTATIVE` 100% 相符。
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S03_1` 對應測試（已隨 RED Commit 納入）。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/query/test_get.py tests/test_mcp_server.py tests/query/test_import_boundary.py tests/hooks/test_hook_import_weight.py tests/query/test_workflow_contract.py tests/query/test_workflow_adapter.py -q -W error`：`169 passed in 77.17s`
