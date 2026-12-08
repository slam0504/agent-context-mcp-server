# 交接紀錄：plan4-plan5-mvp-p6-verify-mvp

- **目前狀態**：已完成實作與全量驗收待審查（分支：`feat/plan4-plan5-mvp-p6-verify-mvp`，最新 SHA：`ae4343d5c47d8853f474dad09b38936344bd5665`）
- **基準起點**：`plan4-plan5-mvp-base-v4`（`17d9944`）
- **相關連結**：規劃書 `milestones.md`（M6 / C6） ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 待 Codex 審查

## 1. 已做的決定
- **`path_leak_scan` 規則依整合者裁決採方案 B**：
  1. 真實家目錄路徑（零例外）：`re.escape(str(home_dir))` 後接路徑／標點／行尾邊界 `(?=$|[/\\:\s'"`)\],;])` 一律 `FAIL`。
  2. 獨立使用者名稱（零例外）：使用含連字號與底線的識別字邊界 `(?<![A-Za-z0-9_-])` + `re.escape(username)` + `(?![A-Za-z0-9_-])`，單獨出現、email、引號包覆或 `/Users/<username>/` 皆 `FAIL`，避免將 9 個 M1 既有歷史檔案的複合 slug（`-Users-...-tseng-...`）及 `reason_code` 等複合詞誤判為當前使用者。
  3. 非佔位符 `/Users/` 路徑：排除標準匿名佔位符（`example`、`me`、`someone`、`x/`）與 M1 明列 5 份歷史基線檔案（`docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md`、`docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`、`docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`、`tests/adapters/test_codex.py`、`tests/ownership/test_slug.py`）；該 5 份歷史檔仍不豁免規則 1 與規則 2。
- **時序門檻預設 `REPORT-ONLY`**：`bench_latency` 預設執行 `--suite all --runs 5 --format json` 並輸出 `REPORT-ONLY`（印出實測 p50/p95 與各 gate 狀態），加上 `--strict-latency` 才帶 `--enforce` 使門檻失敗回傳 exit 1；script crash 或無效 JSON 一律 `FAIL`。
- **暫存目錄隔離與 `pytest` `TMPDIR` 邊界**：步驟 2–6 所有暫存皆置於 `<repo_root>/.scratch/verify-mvp/run-*`（結束自動清理並移除空 `.scratch` 目錄，維持 `git status --porcelain` 為空）；步驟 1 `pytest` 不將 `TMPDIR` 覆寫進 git repo 內部，避免 `tmp_path` 位於 `.git` 祖先樹下導致 `tests/test_pipeline.py` 等 38 項 git-discovery 邊界測試誤判。
- **不靜默略過步驟**：8 個步驟依序全部執行並各自輸出 `PASS`／`FAIL`／`REPORT-ONLY` 與總摘要（含合成資料免責聲明）。

## 2. 已驗證／未驗證
- **環境準備時間**：`uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev,mcp]"` → `1s`（Python 3.13.15）。
- **已驗證**（受測 SHA：`ae4343d5c47d8853f474dad09b38936344bd5665`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/test_verify_mvp.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/junit-verify-mvp.xml` → `21 passed in 3.49s`（exit code `0`）
  - `PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py --json-out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.json` → `SUMMARY: PASS (exit_code=0)`，8 步實測摘要如下：
    1. `pytest`: `PASS` — `2750 passed in 240.67s (0:04:00)`（`-W error`）
    2. `synthetic_freeze`: `PASS` — `froze 38 cases, 19 documents`
    3. `eval_manual_and_auto`: `PASS` — `calibration` & `holdout` 的 `manual` + `auto --gates` 全數通過
    4. `shadow_analyze`: `PASS` — 跨 UTC 午夜配對成功（`files=2, begins=2, decisions=2, loss_detected=False`）
    5. `bench_latency`: `REPORT-ONLY` — `hook_no_deadline(p50=205.13ms, p95=211.14ms)`, `hook_deadline(p50=203.95ms, p95=209.20ms)`, `search_cold(p50=206.64ms, p95=211.11ms)`, `reader_under_writer(p50=2.44ms, p95=3.28ms)`; `gates=[hook_no_deadline_p95=pass, hook_deadline_technical_skip_rate=n/a, reader_under_writer_validity=pass]`
    6. `bench_sync`: `PASS` — `synthetic 20 files x 3 iterations` 報告已產出（`bench-2026-12-08-synthetic.md`）
    7. `path_leak_scan`: `PASS` — `scanned_files=247`（`git ls-files`），0 筆命中（既有基線歷史檔案僅排除舊佔位符／歷史路徑，不豁免當前 `$HOME` 或使用者名稱）
    8. `auto_hint_default_off`: `PASS` — `auto_hint.mode="off"`, `log_prompt_text=False`, `effective_mode="off"`
  - `git status --porcelain` → 空（0 行）
- **未驗證**：
  - Python 3.14 環境（本階段僅依 `.venv` Python 3.13.15 驗證）。
  - `verify_mvp.py --strict-latency` 配合 `--bench-runs 100`（M6 預設 `--bench-runs 5` 時 `hook_deadline_technical_skip_rate` 為 `n/a`）。
- **原始證據與 SHA-256**：
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/junit-verify-mvp.xml`: `c641c5309cba3c00c97db3d7800dbb3b7e1bb2e71996b993417c2b55f51a283a`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/pytest-verify-mvp.log`: `827d759cba6538b0078df29cbd267adad6fccfe46b08928ff72a5905a5549697`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.json`: `38275c36300712ea7ae4c9566efa2777ed8a608baed928c385ab481430f029a7`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.log`: `3d1b81ebc7e1fbf99d154f62918eac7e836b29ab7631fdf07ac2e153b72812c9`

## 3. 下一步
1. 整合者呼叫 Codex（`-s read-only`）審查 `feat/plan4-plan5-mvp-p6-verify-mvp`（受審 SHA `ae4343d5c47d8853f474dad09b38936344bd5665`）。
2. 審查通過後依 `git-branch-workflow` 4.5 / 4.6 squash 合併至整合分支並執行整合驗證，再進入 M7。

## 4. 環境設定（嚴禁寫入密碼或 Token）
- 階段 worktree：`/Users/eason/playground/project/agent-context-mcp-server-p6`
- 虛擬環境：`.venv`（`uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev,mcp]"`）
