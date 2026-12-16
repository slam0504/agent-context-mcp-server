# 交接紀錄：M2 P4-1 session_context 平行祖先解析與 Fail-Closed 收斂

- 階段：M2（第 1 輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`ACP35_S02_1`、`ACP35_S02_2`）
- 分支：`feat/p3-p5-token-reliability-p2-resolver`
- HEAD SHA：`ed537d33748865e7b35462c0e1b522c1f65df7fa`
- RED Commit SHA：`28fb73e27b36747f27cef0aa257c12e8e65b3214`（`red-p2.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/ownership/resolver.py`
  - `ProjectResolver.session_context` 於 `len(dirs) <= 1` 時維持單執行緒直接呼叫模組層級 `directory_project_id(d)`，不建立 `ThreadPoolExecutor`。
  - `len(dirs) > 1` 時以 `with ThreadPoolExecutor(max_workers=min(3, len(dirs))) as pool:` 平行呼叫模組層級 `directory_project_id`，等待全部 future 收斂完畢後才離開（無殘留背景執行緒）；若任一祖先拋出 `OSError`，整組 fail-closed 回傳 `SessionContext(project_ids=frozenset(), trusted=False, error=...)`，絕不洩漏部分 `project_ids`。
  - `claude_slug_aliases` 維持以已正規化的 `dirs` 純字串查表，零額外 `canonical_path` 呼叫。
- `tests/ownership/test_resolver.py`
  - 新增 `ACP35_S02_1`（平行工作執行緒上限 3、單層不建 pool、`claude_slug_aliases` 零額外 `canonical_path`）與 `ACP35_S02_2`（首／中／末層任一 `OSError` fail-closed 整組撤銷信任且無孤兒執行緒）驗收測試。
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S02_1` 與 `ACP35_S02_2` 對應測試（已隨 RED Commit 納入）。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/ownership/test_resolver.py tests/query/test_context.py -q -W error`：`86 passed in 3.27s`
