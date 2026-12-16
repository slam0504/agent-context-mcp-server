# 交接紀錄：M1 P3-1 目錄掃描改用 os.scandir 與跨模組錯誤注入測試遷移

- 階段：M1（第 1 輪）
- 對應規格：`docs/acceptance/p3-p5-token-reliability.md`（`ACP35_S01_1`）
- 分支：`feat/p3-p5-token-reliability-p1-scandir`
- HEAD SHA：`9e25692b3aa13310c691c075a086b0118cfa0713`
- RED Commit SHA：`58653da78dc86710d1aaf9cfc638f14a54bd9455`（`red-p1.md` 結論：通過）

## 修改檔案清單

- `src/agent_context/ownership/slug.py`
  - `_descendant_dirs` 改以 `with os.scandir(current) as it:` 搭配 `frozenset(exclude_dirs)` 做 `O(1)` 名稱過濾，再對非排除項目呼叫 `entry.stat(follow_symlinks=False)` 顯式分類，就地略過一般檔案而不配置 `Path` 或排序。
  - 在離開 `with os.scandir(current)`（關閉當層 `ScandirIterator`）後才排序倖存子目錄與錯誤並遞迴 `_walk(entry_path, depth + 1)`，確保同時開啟的 `ScandirIterator` 上限為 `1`。
  - 100% 保留 `FileNotFoundError` 競態忽略、權限拒絕與非 `FileNotFoundError` `lstat` / `canonical_path(..., strict=True)` `OSError` 轉為 `SlugIndexError`（`plan_run.ownership_complete=False`）、以及符號連結跳過語意。
- `tests/ownership/test_slug_scandir.py`、`tests/ownership/test_slug.py`
  - 新增 `ACP35_S01_1` BDD 驗收測試與 `os.scandir` FD 生命週期、排除目錄短路、大量一般檔案不配置 `Path`、競態與錯誤注入測試。
- 跨模組錯誤注入測試遷移（維持 `slug_index_errors` 與 `ownership_complete=False` 斷言強度不變）：
  - `tests/test_inventory.py`、`tests/test_cli.py`、`tests/test_pipeline.py`、`tests/runtime/test_doctor_discovery.py`、`tests/store/test_sync_git_error.py`、`tests/store/test_sync_index_paths.py`、`tests/store/test_sync_rebuild.py`、`tests/store/test_sync_reconcile.py`
- `docs/acceptance/p3-p5-token-reliability.tests.md`
  - 登記 `ACP35_S01_1` 對應測試（已隨 RED Commit 納入）。

## 驗證通過數據

- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src <venv>/bin/pytest -p no:cacheprovider tests/ownership/ tests/test_inventory.py tests/test_cli.py tests/test_pipeline.py tests/runtime/test_doctor_discovery.py tests/store/ -q -W error`：`536 passed`
