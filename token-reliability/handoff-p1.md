# 交接紀錄：M1 查詢解析器（P0-2 核心）

- 階段：M1（第 1 輪）
- 對應規格：`docs/acceptance/token-reliability.md`（`ACTR_S01_1`、`ACTR_S01_2`）
- 分支：`feat/token-reliability-p1-parser`
- HEAD SHA：`48e8b2190c8f9335110c0d5ff62dd2bf4370e90f`
- RED Commit SHA：`4ea87891a1ab0a9b52efae5881b2bef95b38d655`（`red-p1.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/query/parser.py`
  - `PARSER_VERSION` 由 `"p1"` 遞增為 `"p2"`；保留 `MAX_QUERY_CHARS = 1000`、`MAX_FRAGMENTS = 16`、`MAX_COVERAGE_GRAMS = 64`。
  - `ParsedQuery` 末尾新增 `fragments_truncated: bool = False`、`searchable_count: int = 0`（既有 6 個欄位名稱與順序維持不變）。
  - `parse_query` 先對所有去重 token 計算 `_route`，以 `MAX_FRAGMENTS` 槽位優先保留前 `searchable_count` 個非 `skipped` 片段，剩餘 `MAX_FRAGMENTS - searchable_count` 個槽位按原出現順序填入 `skipped` 片段，維持原相對順序與 `len(fragments) <= 16` 不變式。
- `tests/query/test_parser.py`
  - 步驟 A 新增 `record_data_source`、`test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version`、`test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags`。
  - 步驟 B 新增 Hypothesis 性質測試 `test_searchable_fragments_never_evicted_by_skipped_tokens`。
- `docs/acceptance/token-reliability.tests.md`
  - 步驟 A 登記 `ACTR_S01_1` 與 `ACTR_S01_2` 測試對應（已隨 RED Commit 納入）。
- 相容確認（未修改）：`src/agent_context/query/ranker.py`、`tests/query/test_ranker.py` 皆與 `PARSER_VERSION = "p2"` 相容且無寫死舊版雜湊斷言。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -o cache_dir=/tmp/m1-pytest-cache tests/query/test_parser.py tests/query/test_ranker.py -q -W error`：`41 passed in 0.36s`
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -o cache_dir=/tmp/m1-pytest-cache tests/query/test_search.py -q -W error`：`89 passed in 23.57s`
