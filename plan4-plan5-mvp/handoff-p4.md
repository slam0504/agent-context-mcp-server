# 交接紀錄：plan4-plan5-mvp-p4-bench-latency

- **目前狀態**：待複審（r3）（分支：`feat/plan4-plan5-mvp-p4-bench-latency`，最新 SHA：`b7b7f451f3554761d67fb771709d8a86ff6ed1f4`，已推送至 `origin/feat/plan4-plan5-mvp-p4-bench-latency`；r2：`8e4cbfddd70363624eef1e62ed3faa6e03abf1ae`；r1：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`）
- **基準起點**：`plan4-plan5-mvp-base-v2`（`3c515260fc119f20c06bc49fc28531894d36b2a8`）
- **相關連結**：`Refs: plan4-plan5-mvp-plan-v1` ｜ `Phase: plan4-plan5-mvp-p4`

## 1. 已做的決定

- **H1（`hook_no_deadline` 不修改 `hooks/`）**：確認可在不修改 `src/agent_context/hooks/*` 的前提下量測「不套 300ms 截止」的 hook 端到端延遲。做法與既有 `tests/hooks/test_hook_import_weight.py` 一致：在冷啟動子程序中先設定 `entry.PROMPT_DEADLINE_MS = 60000`，再執行 `agent_context.cli.main(["hook", "user-prompt-submit", "--config-dir", ..., "--local-config", ...])`。如此完整走過 Python 冷啟動、`cli.main`、`run_hook`、`read_bounded`、設定載入、`observe`、`search`、`claim_hint` 與 `OutputGate.commit` 並正常 join watchdog，完全無須在 `hooks/entry.py` 新增 test seam。
- **H3（完全隔離合成環境，r2 改用 `./.scratch/bench-latency/`）**：於 `evalkit/bench.py` 預設在 `Path.cwd() / ".scratch" / "bench-latency"` 下建立 `tempfile.TemporaryDirectory`（亦支援呼叫端顯式傳入 `workdir: Path | None = None`），內部建立獨立的 `config_dir`、`local_config_path`、`corpus_dir`、`state_dir`、`tmp` 與空 `home_dir`，並於子程序環境覆寫 `HOME`、`XDG_CONFIG_HOME`、`TMPDIR` 與 `PYTHONPATH`，絕不依賴系統 `/tmp` 或外部 `TMPDIR`，亦不讀取或寫入任何使用者真實設定與語料，結束時清理該次暫存子目錄。
- **Import 邊界與 `reader_under_writer`（r2/r3 加入重疊樣本篩選與量測邊界）**：`evalkit/bench.py` 不 import `mcp`、`agent_context.mcp_server`、`scripts/`、`evalkit.gates` 或 `evalkit.synthetic`。`reader_under_writer` 以獨立背景子程序持續執行 `coordinator.run_writer`（`manual_reconcile`），並在進入實際寫入同步迴圈後才發出就緒訊號、逐次記錄 `(start_ns, end_ns)` monotonic 時間戳；reader 以 `query.engine.search(..., mode="manual")`（與 `mcp_server.py:search_context` 相同查詢核心，不含 JSON-RPC／stdio 傳輸序列化開銷）併發查詢，每筆成功查詢保留 `(r_start_ns, r_end_ns, elapsed_ms)`，r3 修正 B2-R2 以 `_overlaps_any` 篩選出真正與 `writer_intervals` 重疊的樣本 `overlapping_samples_ms`，**僅使用 `overlapping_samples_ms` 計算 `p50_ms`／`p95_ms`／`min_ms`／`max_ms`／`mean_ms`**，並同時回報 `valid_runs`、`overlapping_reads` 與 `non_overlapping_reads`，且於 JSON／Markdown 明示 `measurement_boundary`。
- **Gate 形狀、執行有效性分離與分類（r2 修正 B1/B2）**：實作 `percentile`（nearest-rank）、`classify_skip_reason`（對照 spec 8.6 區分 `none`／`expected`／`technical`）與 `evaluate_latency_gates`（輸出 C1 形狀紀錄，每筆 `detail` 標明「合成資料量測，不代表真實語料」）。`hook_no_deadline` 只統計成功注入樣本並追蹤 `valid_runs`／`failed_runs`，若 `failed_runs > 0` 或 `valid_runs == 0` 則 `hook_no_deadline_p95` 必判 `fail`；`hook_deadline` 若全數非零退出或無有效紀錄亦判 `fail`；`reader_under_writer_validity` 要求 `errors == 0 and overlapping_reads >= 1`（否則判 `fail`，使 `--enforce` 回傳 exit `2`）。

## 2. 修改／新增檔案清單

- `src/agent_context/evalkit/bench.py`（新增）
- `scripts/bench_latency.py`（新增）
- `tests/evalkit/test_bench.py`（新增）
- `src/agent_context/hooks/*`：未修改

## 3. 已驗證／未驗證

- **環境準備時間**：`.venv`（Python `3.13.15`）於階段 worktree 建立前已預先存在（2026-12-08 11:31，不需重建，耗時 0s）。
- **已驗證（r3 最新）**（受測 SHA：`b7b7f451f3554761d67fb771709d8a86ff6ed1f4`，Python `3.13.15`）：
  1. `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_bench.py tests/test_bench_sync.py tests/test_mcp_sdk_available.py tests/hooks/test_hook_import_weight.py tests/query/test_import_boundary.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4-r3.xml`
     - 結果：`70 passed in 7.54s`（exit code `0`，0 skipped，0 warnings；新增 B2-R2 部分重疊回歸測試：模擬 1 筆重疊 100ms + 99 筆未重疊 1ms → `overlapping_reads=1`、`non_overlapping_reads=99`、`p50_ms=100.0`、`p95_ms=100.0`、`mean_ms=100.0`）
  2. `PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite all --runs 5 --format json --out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5-r3.json`
     - 結果：exit code `0`
     - `hook_no_deadline`（5 runs）：`p50_ms=243.677`、`p95_ms=295.632`、`min_ms=228.137`、`max_ms=295.632`、`mean_ms=255.781`、`valid_runs=5`、`failed_runs=0`、`injected_count=5`；gate `hook_no_deadline_p95` = `fail`（report-only 5 runs 瞬時本機負載波動）
     - `hook_deadline`（5 runs）：`p50_ms=218.352`、`p95_ms=227.95`、`min_ms=212.485`、`max_ms=227.95`、`mean_ms=219.394`、`valid_runs=5`、`nonzero_exits=0`、`injected_count=5`、`technical_skips=0`；gate `hook_deadline_technical_skip_rate` = `n/a`（`runs=5 < 100`）
     - `search_cold`（5 runs）：`p50_ms=223.263`、`p95_ms=235.051`、`min_ms=211.739`、`max_ms=235.051`、`mean_ms=222.11`
     - `reader_under_writer`（5 runs）：`p50_ms=3.319`、`p95_ms=4.916`、`min_ms=2.473`、`max_ms=4.916`、`mean_ms=3.405`、`valid_runs=5`、`errors=0`、`writer_iterations=3`、`overlapping_reads=5`、`non_overlapping_reads=0`；gate `reader_under_writer_validity` = `pass`；明示 `measurement_boundary`
  3. `PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite deadline --runs 100 --format json --out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100-r3.json`
     - 結果：exit code `0`
     - `hook_deadline`（100 runs, `hook_mode="on"`, `deadline_ms=300`）：`p50_ms=215.607`、`p95_ms=227.002`、`min_ms=204.524`、`max_ms=241.124`、`mean_ms=216.262`、`valid_runs=100`、`nonzero_exits=0`、`injected_count=100`、`expected_skips=0`、`technical_skips=0`、`technical_skip_rate=0.0`
     - gate `hook_deadline_technical_skip_rate`：`status="pass"`（`observed=0.0 <= 0.01`）
  4. `git status --porcelain`：空（工作區乾淨，`.scratch/bench-latency/` 不污染追蹤工作目錄）。
  5. 路徑洩漏與範圍檢查：`git diff --name-only 3c515260fc119f20c06bc49fc28531894d36b2a8` 僅含 `src/agent_context/evalkit/bench.py`、`scripts/bench_latency.py`、`tests/evalkit/test_bench.py`，均無 `/Users/` 或本機使用者名稱，`src/agent_context/hooks/*` 未修改。
- **歷史紀錄（r2）**（SHA：`8e4cbfddd70363624eef1e62ed3faa6e03abf1ae`）：69 passed（見 `evidence/p4/pytest-p4-r2.log`）。
- **歷史紀錄（r1）**（SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`）：63 passed（見 `evidence/p4/pytest-p4.log`）。
- **未驗證**：
  - 全域整合（需 M2–M6 合併後於 `feat/plan4-plan5-mvp` 執行）。
  - 真實語料與真實 host（超出合成 benchmark 範圍）。

## 4. 證據檔案與 SHA-256

### r3（最新，SHA：`b7b7f451f3554761d67fb771709d8a86ff6ed1f4`）
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4-r3.log`
  - SHA-256：`cf893100670c4f6a201b353c76782e48db8ac0ce327308f284006b35376ddf6b`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4-r3.xml`
  - SHA-256：`ef3624a9e85ec3117394b29c79caeaacf2ff6cb7db35699b50f0c2f2427c9a85`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5-r3.json`
  - SHA-256：`e8cf326d250f666cfa872797d4d949c6109a2c051331d4a884dbd6c1b654a712`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100-r3.json`
  - SHA-256：`b609cadaf756a8965d8ab2662d7f98ac7530c0906c02336891ff623875eda545`

### r2（歷史，SHA：`8e4cbfddd70363624eef1e62ed3faa6e03abf1ae`）
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4-r2.log`
  - SHA-256：`cffecfc0d63fa1d8e989ffcd0e5410adae37945095b5fcd0018c046d8bf244ba`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4-r2.xml`
  - SHA-256：`86cdd4df5184857e610ad5998f32b49fdf900efa5c6a49ea7bf6637205e58dd7`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5-r2.json`
  - SHA-256：`e49623eec25d92661026e2876d2eedd73f9389bc793b79b0bc5b2ca7d1bf0326`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100-r2.json`
  - SHA-256：`a04215b7dba445731023e50b4718abe831f9c5517cd0a13823986e1da4c89a97`

### r1（歷史，SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`）
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4.log`
  - SHA-256：`1e6beea201f8200ad338ae113e18822f63cbd7ea19e5b295bb45dc86a8b5b6d0`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/pytest-p4.xml`
  - SHA-256：`ed135c63d6b95843022ca4bfb645bdfef96d7df012a0c11b577d84c41d39c32d`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/smoke-all-runs5.json`
  - SHA-256：`c90eb69460635cbcc1868cb4901657292c5e934d5262ee5cdcd256d57fec8bd4`
- `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p4/deadline-runs100.json`
  - SHA-256：`2256856ac9792e6a7253f2774a7d19191a72b02ffda9c2a5cb0a7281104fa8c9`

## 5. 下一步

1. 由整合者呼叫 Codex 對 `feat/plan4-plan5-mvp-p4-bench-latency`（`b7b7f451f3554761d67fb771709d8a86ff6ed1f4`）執行 M4 第 3 輪唯讀審查。
2. 審查通過後依 `git-branch-workflow` 4.5 合併至整合分支 `feat/plan4-plan5-mvp`。
