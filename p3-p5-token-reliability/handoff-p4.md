# 交接紀錄：M4 P5-1a Hook Shadow 紀錄防截斷瘦身與截斷前統計保留

- 階段：M4（第 1 輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`ACP35_S04_1`）
- 分支：`feat/p3-p5-token-reliability-p4-shadow-hook`
- HEAD SHA：`0c875a15f25dee8dc2ba2427da9f82ba7f1c343d`
- RED Commit SHA：`6ead28330d47a90731b8143cc8810acaaf556147`（`red-p4.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/hooks/prompt.py`
  - `_choose` 對入選候選（`accepted == True`）保留可查證之非空 `score_breakdown`（透過 `_slim_score_breakdown` 保存各特徵實際加權分數貢獻，相容既有測試且大幅壓縮嵌套字典體積）；對未入選候選（`accepted == False`）移除嵌套 `score_breakdown`，保留 `source_root_id`、`relative_path`、`accepted: False`、`reject_reason` 與精簡 4 位小數之 `score`、`coverage`，使 20 筆候選單筆 JSONL 穩定 `<= SHADOW_RECORD_MAX_BYTES`（`4096` bytes，`truncated=False`）。
  - `_Call.decision` 於裁切前計算並寫入頂層 `candidate_total`（`int`）、`accepted_sources`（`list[str]`，`{source_root_id}/{relative_path}`）與 `rejection_reasons`（`dict[str, int]`）。
  - 維持非 `clean`（`running`/`requested`）狀態 `would_notify=True` 且不執行搜尋的新鮮度規則與 `auto_hint=off` 輕量匯入邊界不變。
- `src/agent_context/hooks/shadowlog.py`
  - `_fit` 維持 `SHADOW_RECORD_MAX_BYTES = 4096` 與三階段裁切順序（未入選尾端 → `prompt_text` → 入選尾端），裁切期間完整保留頂層 `candidate_total`、`accepted_sources`、`rejection_reasons`。
- `tests/hooks/test_prompt.py`、`tests/hooks/test_shadowlog.py`
  - 新增 `ACP35_S04_1` BDD 驗收測試（20 筆候選不截斷、超長 `prompt_text` 觸發截斷仍保留頂層統計、`requested`/`running` 非 `clean` 不搜尋）與 `_fit` 三階段頂層統計保留單元測試。
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S04_1` 對應測試（已隨 RED Commit 納入）。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/hooks/ -q -W error`：`249 passed in 31.88s`
