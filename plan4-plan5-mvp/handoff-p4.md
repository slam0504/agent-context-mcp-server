# 交接紀錄：plan4-plan5-mvp-p4-bench-latency

- **目前狀態**：待審查（分支：`feat/plan4-plan5-mvp-p4-bench-latency`，最新 SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`，已推送至 `origin/feat/plan4-plan5-mvp-p4-bench-latency`）
- **基準起點**：`plan4-plan5-mvp-base-v2`（`3c515260fc119f20c06bc49fc28531894d36b2a8`）
- **相關連結**：`Refs: plan4-plan5-mvp-plan-v1` ｜ `Phase: plan4-plan5-mvp-p4`

## 1. 已做的決定

- **H1（`hook_no_deadline` 不修改 `hooks/`）**：確認可在不修改 `src/agent_context/hooks/*` 的前提下量測「不套 300ms 截止」的 hook 端到端延遲。做法與既有 `tests/hooks/test_hook_import_weight.py` 一致：在冷啟動子程序中先設定 `entry.PROMPT_DEADLINE_MS = 60000`，再執行 `agent_context.cli.main(["hook", "user-prompt-submit", "--config-dir", ..., "--local-config", ...])`。如此完整走過 Python 冷啟動、`cli.main`、`run_hook`、`read_bounded`、設定載入、`observe`、`search`、`claim_hint` 與 `OutputGate.commit` 並正常 join watchdog，完全無須在 `hooks/entry.py` 新增 test seam。
- **H3（完全隔離合成環境）**：於 `evalkit/bench.py` 透過 `tempfile.TemporaryDirectory` 建立獨立的 `config_dir`、`local_config_path`、`corpus_dir`、`state_dir` 與空 `home_dir`，並於子程序環境覆寫 `HOME`、`XDG_CONFIG_HOME` 與 `PYTHONPATH`，不依賴 M5 亦不讀取或寫入任何使用者真實設定與語料。
- **Import 邊界與 `reader_under_writer`**：`evalkit/bench.py` 不 import `mcp`、`agent_context.mcp_server`、`scripts/`、`evalkit.gates` 或 `evalkit.synthetic`。`reader_under_writer` 以獨立背景子程序持續執行 `coordinator.run_writer`（`manual_reconcile`）寫入 SQLite WAL 與取得 `writer.lock`，同時 reader 以 `query.engine.search(..., mode="manual")`（與 `mcp_server.py:search_context` 相同查詢路徑）併發量測延遲並確認零錯誤、零鎖死。
- **Gate 形狀與分類**：實作 `percentile`（nearest-rank）、`classify_skip_reason`（對照 spec 8.6 區分 `none`／`expected`／`technical`）與 `evaluate_latency_gates`（輸出 C1 形狀紀錄，每筆 `detail` 標明「合成資料量測，不代表真實語料」，且 `hook_deadline_runs < 100` 時維持 `n/a` 並註明 spec 8.6 要求）。

## 2. 修改／新增檔案清單

- `src/agent_context/evalkit/bench.py`（新增）
- `scripts/bench_latency.py`（新增）
- `tests/evalkit/test_bench.py`（新增）
- `src/agent_context/hooks/*`：未修改

## 3. 已驗證／未驗證

- **環境準備時間**：`.venv`（Python `3.13.15`）於階段 worktree 建立前已預先存在（2026-12-08 11:31，不需重建，耗時 0s）。
- **已驗證**（受測 SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`，Python `3.13.15`）：
  1. `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_bench.py tests/test_bench_sync.py tests/test_mcp_sdk_available.py tests/hooks/test_hook_import_weight.py tests/query/test_import_boundary.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4.xml`
     - 結果：`63 passed in 4.50s`（exit code `0`，0 skipped，0 warnings）
  2. `PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite all --runs 5 --format json --out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5.json`
     - 結果：exit code `0`
     - `hook_no_deadline`（5 runs）：`p50_ms=182.47`、`p95_ms=187.408`、`min_ms=181.413`、`max_ms=187.408`、`injected_count=5`；gate `hook_no_deadline_p95` = `pass`
     - `hook_deadline`（5 runs）：`p50_ms=178.047`、`p95_ms=180.208`、`injected_count=5`、`technical_skips=0`；gate `hook_deadline_technical_skip_rate` = `n/a`（`runs=5 < 100`）
     - `search_cold`（5 runs）：`p50_ms=180.642`、`p95_ms=181.282`
     - `reader_under_writer`（5 runs）：`p50_ms=2.317`、`p95_ms=3.909`、`errors=0`、`writer_iterations=2`
  3. `PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite deadline --runs 100 --format json --out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100.json`
     - 結果：exit code `0`
     - `hook_deadline`（100 runs, `hook_mode="on"`, `deadline_ms=300`）：`p50_ms=182.62`、`p95_ms=206.715`、`min_ms=174.25`、`max_ms=378.867`、`injected_count=100`、`expected_skips=0`、`technical_skips=0`、`technical_skip_rate=0.0`
     - gate `hook_deadline_technical_skip_rate`：`status="pass"`（`observed=0.0 <= 0.01`）
  4. `git status --porcelain`：空（工作區乾淨）。
  5. 路徑洩漏檢查：`src/agent_context/evalkit/bench.py`、`scripts/bench_latency.py`、`tests/evalkit/test_bench.py` 均無 `/Users/` 或本機使用者名稱。
- **未驗證**：
  - 全域整合（需 M2–M6 合併後於 `feat/plan4-plan5-mvp` 執行）。
  - 真實語料與真實 host（超出合成 benchmark 範圍）。

## 4. 證據檔案與 SHA-256

- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4.log`
  - SHA-256：`1e6beea201f8200ad338ae113e18822f63cbd7ea19e5b295bb45dc86a8b5b6d0`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4.xml`
  - SHA-256：`ed135c63d6b95843022ca4bfb645bdfef96d7df012a0c11b577d84c41d39c32d`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5.json`
  - SHA-256：`c90eb69460635cbcc1868cb4901657292c5e934d5262ee5cdcd256d57fec8bd4`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100.json`
  - SHA-256：`2256856ac9792e6a7253f2774a7d19191a72b02ffda9c2a5cb0a7281104fa8c9`

## 5. 下一步

1. 由整合者呼叫 Codex 對 `feat/plan4-plan5-mvp-p4-bench-latency`（`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`）執行 M4 唯讀審查。
2. 審查通過後依 `git-branch-workflow` 4.5 合併至整合分支 `feat/plan4-plan5-mvp`。
