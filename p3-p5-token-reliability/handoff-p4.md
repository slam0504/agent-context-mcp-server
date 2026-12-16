# 交接紀錄：M4 P5-1a Hook Shadow 紀錄防截斷瘦身與截斷前統計保留（v2 規格對齊）

- 階段：M4（`v2` 規格對齊輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`v2`，`ACP35_S04_1`）
- 分支：`feat/p3-p5-token-reliability-p4-shadow-hook`
- HEAD SHA：`c83405cece40398e057b9cf986c9ac6621c6584a`
- RED Commit SHA：`8160eba85c1257747072d639565f54d707212474`（`red-p4.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/hooks/shadowlog.py`
  - 依使用者契約決策與 BDD `v2` 規格，將 `SHADOW_RECORD_MAX_BYTES` 由 `4096` 調升為 `8192`（仍低於 macOS `16384` bytes page size，維持 `SHADOW_DAILY_CAP_BYTES = 5 MiB`、`SHADOW_RETENTION_DAYS = 14` 與三階段 `_fit` 裁切順序不變），裁切期間完整保留頂層 `candidate_total`、`accepted_sources`、`rejection_reasons`。
- `src/agent_context/hooks/prompt.py`
  - `_choose` 對入選候選（`accepted == True`）**原封不動保留完整 `r.score_breakdown`**（全部 7 項特徵 `{raw, normalized, weight}` 零改寫）；對未入選候選（`accepted == False`）移除嵌套 `score_breakdown`，保留 `source_root_id`、`relative_path`、`accepted: False`、`reject_reason` 與精簡 4 位小數之 `score`、`coverage`，使含真實長路徑之 20 筆候選單筆 JSONL（實測 `6,339` bytes）穩定 `<= SHADOW_RECORD_MAX_BYTES`（`8192` bytes，`truncated=False`）。
  - `_Call.decision` 於裁切前計算並寫入頂層 `candidate_total`、`accepted_sources` 與 `rejection_reasons`；維持非 `clean`（`running`/`requested`）不搜尋與 `auto_hint=off` 輕量匯入邊界不變。
- `tests/hooks/test_prompt.py`、`tests/hooks/test_shadowlog.py`
  - 新增 `ACP35_S04_1` BDD 驗收測試（驗證 20 筆長檔名候選 `6,339B <= 8,192B` 不截斷、入選候選 7 項 `{raw, normalized, weight}` 與 `SearchResult.score_breakdown` 完全相等、超長 `prompt_text` 觸發截斷仍保留頂層統計、以及 `requested`/`running` 非 `clean` 不搜尋）與 `8192B` 下三階段 `_fit` 裁切及頂層統計保留單元測試。
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S04_1` 對應測試。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/hooks/ -q -W error`：`249 passed in 31.23s`
