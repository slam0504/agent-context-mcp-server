# agent-context Plan 5：離線評估、Shadow 分析與延遲 Benchmark 交付文件

**狀態：** 已完成 MVP 工程交付（M1–M7）；`auto_hint.mode` 維持出貨預設 `"off"`，尚未進入真實語料校準與開啟程序。

**目標：** 補齊 spec 8.5 與 8.6 定義的離線評估工具（含 `auto` 模式與門檻自動判定）、shadow log 分析與 D14 遺失檢查、合成延遲與 hook deadline benchmark、合成評估資料集、一鍵自動化驗收腳本，以及完整的雙版本（Python 3.13 / 3.14）自動化回歸驗證。

**規格依據：** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.10，8.5、8.6、7.5 與 D14 相關條款）。

---

## 交付總覽與 M1–M7 成果對應

| 里程碑 | 交付項目 | 主要產出與說明 |
|---|---|---|
| **M1** | 併入 Plan 4 驗收分支與雙版本環境 | 以 fast-forward 併入 `origin/test/plan4-acceptance-tests`（3 個 commit：`162fa22`、`c3c862a`、`896002d`），完成 spec 7.5 v3.10 與 Plan 4 D20 對齊、+10 項 Plan 4 自動化驗收測試、D14 shadow log 遺失界限文件；建立 Python 3.13 與 3.14 測試環境並通過 `-W error` 全套回歸。 |
| **M2** | Auto 模式評估與 spec 8.6 門檻判定 | 新增 `evalkit/autoeval.py` 與 `evalkit/gates.py`，擴充 `evalkit/{cases,freeze,run}.py`、`scripts/eval.py` 與 `eval/schema/cases.schema.md`；支援 `must_not_inject`、凍結 `config/auto-hint.yaml`（5 個設定檔）與 5 項評分類門檻判定，並維持預設 `manual` 輸出格式向後相容。 |
| **M3** | Shadow log 分析與負例審查匯出 | 新增 `evalkit/shadow.py` 與 `scripts/shadow_report.py`，跨 UTC 午夜依 `invocation_id` 配對 `begin`/`decision`，統計決策／候選／延遲、回報 D14 三類可偵測遺失，固定列出 D14 無法偵測之遺失邊界，並提供 `0600` 權限負例匯出。 |
| **M4** | 延遲與 Hook Benchmark 工具 | 新增 `evalkit/bench.py` 與 `scripts/bench_latency.py`（與 `scripts/bench_sync.py` 互補），於隔離 `./.scratch/bench-latency/` 合成環境量測 `hook_no_deadline`、`hook_deadline`、`search_cold` 與 `reader_under_writer`，在不修改 `src/agent_context/hooks/*` 的前提下量測無 deadline 與 300 ms deadline 壓測。 |
| **M5** | 合成評估案例與隔離建置輔助 | 新增 `eval/synthetic/cases.yaml`（38 例：`calibration` 19 例 + `holdout` 19 例）、11 份合成語料（保留既有 8 份檔案位元組不變，共 19 份文件）與 `evalkit/synthetic.py`（`build_synthetic_env`），並以反證測試鎖定門檻非恆真。 |
| **M6** | 一鍵自動化驗收腳本 | 新增 `scripts/verify_mvp.py` 與 `tests/test_verify_mvp.py`，串聯 pytest（`-W error` 與 JUnit 零 skip 強制檢查）、合成 freeze、manual/auto 評估、shadow 分析、延遲 benchmark、sync benchmark、路徑洩漏掃描與 `auto_hint.mode: "off"` 檢查共 8 個步驟。 |
| **M7** | Plan 5 交付文件與整體雙版本回歸 | 撰寫本交付文件、補充 `docs/hosts/claude-code-and-codex.md` 的 Plan 5 工具說明、建立文件契約測試 `tests/test_plan5_docs.py`，並於最終 HEAD 執行 Python 3.13 與 3.14 完整回歸驗收。 |

---

## 架構與模組分工

### 核心邊界與依賴原則

- **不修改 hook 實作**：`src/agent_context/hooks/*` 在 Plan 5 期間維持原狀。`evalkit/autoeval.py` 單向匯入 `hooks.inject`、`hooks.prompt._prompt_skip_reason` 與 `hooks.settings`，`evalkit/bench.py` 透過子程序外部覆寫 `entry.PROMPT_DEADLINE_MS = 60000` 量測無 deadline 路徑，確保既有的 `test_hook_import_weight.py` 邊界維持成立。
- **核心執行期依賴不變**：`pyproject.toml` 核心依賴維持僅 `PyYAML>=6`；MCP SDK 維持於 optional extra `mcp>=2.3,<3`，且僅 `agent_context.mcp_server` 允許匯入 `mcp`。`evalkit/bench.py` 直接呼叫與 `mcp_server.py` 共用的 `query.engine.search` 核心量測 writer 併發期間讀取延遲，不直接匯入 `mcp` 或 `mcp_server`。
- **不改動預設門檻常數**：`config/auto-hint.yaml` 維持 `hint_version: h0-uncalibrated` 起始常數，出貨範本 `config/sources.local.example.yaml` 維持 `auto_hint.mode: "off"` 與 `log_prompt_text: false`。

### `src/agent_context/evalkit/` 模組與五支工具腳本對照

| 元件 | 檔案路徑 | 職責 |
|---|---|---|
| **Auto 模擬與評分** | `src/agent_context/evalkit/autoeval.py` | 讀取凍結資料集內的 `config/auto-hint.yaml` 與 `ranker.yaml`，套用 `_prompt_skip_reason` → `run_search(mode="auto", limit=hint_cfg.search_limit)` → `eligible_hints` → `_choose_hints`（`max_hints`、`max_total_chars`，新 session 無去重），計算 `positive_prompt_hit_rate`、`prompt_level_clean_precision`、負例錯誤注入、`must_not_inject` 違規與 `rank_constraints`。 |
| **Spec 8.6 門檻引擎** | `src/agent_context/evalkit/gates.py` | 統一輸出 `{"name", "threshold", "observed", "status", "detail"}` 門檻紀錄（`status` 為 `"pass"`、`"fail"` 或 `"n/a"`，缺少前置樣本或未達最小樣本門檻時回傳 `"n/a"` 並附原因），實作 `manual_recall_drop`、`negative_false_injection`、`positive_prompt_hit_rate`、`prompt_level_clean_precision` 與 `superseded_rank_order`。 |
| **Shadow 分析模組** | `src/agent_context/evalkit/shadow.py` | 掃描 `shadow-YYYYMMDD.(jsonl|overflow)`，跨檔依 `invocation_id` 配對 `begin` 與 `decision`（涵蓋跨 UTC 午夜），統計決策、候選與延遲（nearest-rank p50／p95），回報 D14 可偵測遺失與固定無法偵測邊界，並支援 `0600` 權限負例匯出。 |
| **合成延遲 Benchmark** | `src/agent_context/evalkit/bench.py` | 於 `./.scratch/bench-latency/`（或呼叫端指定 `workdir`）建立隔離合成工作區與子程序環境（覆寫 `HOME`、`XDG_CONFIG_HOME`、`TMPDIR`），執行四項 benchmark 套件並以 `evaluate_latency_gates` 判定延遲與量測有效性門檻。 |
| **合成環境建置器** | `src/agent_context/evalkit/synthetic.py` | 將 `eval/synthetic/corpus/`（19 份文件）與 repo `config/` 複製到隔離目錄 `root`，產生 `auto_hint.mode: "off"` 的 `sources.local.yaml`、執行 `sync.rebuild`，並將 `eval/synthetic/cases.yaml` 的相對路徑解析為隔離索引內的 `canonical_path`。 |
| **離線評估 CLI** | `scripts/eval.py` | `freeze` 凍結案例、索引快照與 5 個設定檔；`run` 依 `--modes`、`--baseline`、`--gates` 執行評分與報告產出。 |
| **Shadow 報告 CLI** | `scripts/shadow_report.py` | 輸出 JSON／Markdown 分析報告、匯出負例審查檔，並透過 `--fail-on-loss` 檢查 D14 可偵測遺失。 |
| **延遲 Benchmark CLI** | `scripts/bench_latency.py` | 執行指定合成延遲套件並輸出 JSON／Markdown 報告，支援 `--enforce` 強制門檻。 |
| **索引同步 Benchmark CLI** | `scripts/bench_sync.py` | 量測 `first rebuild`、`reconcile` 與 `index --paths`（附 cProfile），與 `bench_latency.py` 互補。 |
| **一鍵自動化驗收 CLI** | `scripts/verify_mvp.py` | 依序執行 8 個驗收步驟並輸出人類可讀摘要與選用 JSON 報告。 |

---

## 各工具 CLI 用法、實際旗標與 Exit Code

範例路徑均使用 `/Users/example/...` 或專案相對路徑；執行時請確保 `PYTHONPATH=src` 且 `PATH` 包含真正的 `rg`（ripgrep）執行檔（`scripts/eval.py` 的基線比對與對應測試需要）。

### 1. `scripts/eval.py`（離線評估）

#### `freeze` 子命令

```bash
PYTHONPATH=src .venv/bin/python scripts/eval.py freeze \
  --cases eval/local/drafts/<draft>/cases.yaml \
  --out eval/local/<dataset-name> \
  [--config-dir config] \
  [--local-config /Users/example/.config/agent-context/sources.local.yaml]
```

- `--cases`（必填）：草稿 `cases.yaml` 路徑。
- `--out`（必填）：新建凍結資料集目錄（必須尚不存在，權限 `0700`／檔案 `0600`；含 `raw/`、`index.sqlite3`、`config/` 五檔、`cases.yaml`、`manifest.yaml`）。
- `--config-dir`：預設使用 repo 預設設定目錄（`cli._default_config_dir()`）。
- `--local-config`：預設使用使用者本機預設設定路徑（`cli._default_local_config_path()`）。
- Exit code：`0` = 成功；`1` = 路徑、設定、索引或驗證錯誤（例如草稿路徑無法對應索引、缺少 `FROZEN.sha256` 吻合或 `auto-hint.yaml` 無效）。

#### `run` 子命令

```bash
PYTHONPATH=src .venv/bin/python scripts/eval.py run \
  --dataset eval/local/<dataset-name> \
  --partition calibration \
  [--workdir /Users/example/work/eval-scratch] \
  [--modes manual|auto|all] \
  [--baseline /Users/example/work/prior-manual-report.json] \
  [--gates]
```

- `--dataset`（必填）：凍結資料集目錄。
- `--partition`（必填）：`calibration` 或 `holdout`。
- `--workdir`：暫存工作目錄（未指定時由 `tempfile.TemporaryDirectory` 建立並清理）。
- `--modes`：`manual`（預設，維持向後相容格式、其餘案例列入 `not_evaluated`）、`auto`（僅評 `auto` 案例並依凍結的 `config/auto-hint.yaml` 模擬注入）、`all`（同時評分 `manual` 與 `auto`）。
- `--baseline`：選用，指定先前 `manual` 報告 JSON 路徑；僅於 `--partition holdout` 且報告含合法 `[0, 1]` 有限 `group_recall@5`（或 `null`）時用於判定 `manual_recall_drop`（不得下降超過 0.05）。
- `--gates`：啟用 spec 8.6 評分類門檻強制判定。
- Exit code：
  - `0`：評分成功（未帶 `--gates`，或帶 `--gates` 且無任何 gate 為 `fail`；`n/a` 不視為失敗）。
  - `1`：輸入、manifest 雜湊驗證、設定或執行期錯誤（含 `--baseline` JSON 格式／數值不合法）。
  - `2`：評分完成且帶 `--gates` 時，至少一個 gate 的 `status` 為 `"fail"`。

---

### 2. `scripts/shadow_report.py`（Shadow Log 分析）

```bash
PYTHONPATH=src .venv/bin/python scripts/shadow_report.py \
  --shadow-dir /Users/example/.local/state/agent-context/shadow \
  --format md \
  [--out /Users/example/work/shadow-report.md] \
  [--export-negatives /Users/example/work/shadow-negatives.json] \
  [--fail-on-loss]
```

- `--shadow-dir`（必填）：`state/shadow` 目錄路徑（必須存在且為目錄；允許空目錄）。
- `--format`（必填）：`json` 或 `md`。
- `--out`：寫入報告檔案路徑（以嚴格 `0600` 權限寫入；未指定時輸出至 stdout）。
- `--export-negatives`：匯出非略過且非 dirty-index notice（`would_notify=False`）的評估 `decision` 紀錄至指定 JSON 檔（權限 `0600`；僅當來源紀錄已含 `prompt_text` 時才保留該欄位）。
- `--fail-on-loss`：若偵測到任一 D14 可偵測遺失（`overflow_count > 0`、`corrupt_lines > 0` 或 `unmatched_begins > 0`），改以 exit code `2` 結束。
- Exit code：
  - `0`：分析成功（未帶 `--fail-on-loss`，或無可偵測遺失）。
  - `1`：目錄不存在、非目錄或 I/O／參數錯誤。
  - `2`：帶 `--fail-on-loss` 且 `loss_detected == true`。

---

### 3. `scripts/bench_latency.py`（合成延遲與 Hook Deadline Benchmark）

```bash
PYTHONPATH=src .venv/bin/python scripts/bench_latency.py \
  --suite all \
  --runs 20 \
  --format json \
  [--out /Users/example/work/bench-latency.json] \
  [--enforce]
```

- `--suite`：`hook`（`hook_no_deadline`）、`deadline`（`hook_deadline`）、`search`（`search_cold`）、`reader`（`reader_under_writer`）或 `all`（預設，依序執行全部四套件）。
- `--runs`：每項選取套件的執行次數（預設 `20`，必須 `>= 1`；執行 spec 8.6 production 300 ms deadline 壓測時須傳入 `--suite deadline --runs 100`）。
- `--format`：`json`（預設）或 `md`。
- `--out`：將報告寫入指定檔案（未指定時輸出至 stdout）。
- `--enforce`：啟用 gate 強制判定（預設為 report-only，`report_only: true`）。
- Exit code：
  - `0`：執行完成且未帶 `--enforce`，或帶 `--enforce` 且沒有任何 gate 為 `fail`（註：`n/a` 不會觸發 `bench_latency.py --enforce` 的 exit 2）。
  - `1`：`--runs < 1` 或執行過程發生未預期錯誤。
  - `2`：帶 `--enforce` 且至少一個 gate 的 `status` 為 `"fail"`（例如 `hook_no_deadline_p95 > 250.0 ms`、`hook_deadline_technical_skip_rate > 0.01` 或 `reader_under_writer_validity` 未通過）。

---

### 4. `scripts/bench_sync.py`（索引同步 Benchmark，與 `bench_latency.py` 互補）

`bench_latency.py` 專注於 hook 端到端延遲、300 ms deadline 壓測、search 冷啟動與 writer 併發期間 reader 查詢延遲；`bench_sync.py` 則專注於 `first rebuild`、`reconcile`（無變更／3 檔變更）與 `index --paths`（變更／未變更）之同步吞吐與 `cProfile` 熱點統計，兩者互補且皆不修改彼此。

```bash
PYTHONPATH=src .venv/bin/python scripts/bench_sync.py \
  --mode synthetic \
  --files 200 \
  --iterations 100 \
  --output-dir eval/local
```

- `--mode`：`synthetic`（預設，在暫存目錄自動生成語料，不允許 `--local-config`）或 `real-source`（唯讀來源模式，必須同時提供 `--local-config` 與 `--authorized-by-user`）。
- `--iterations`：每項同步案例樣本數（預設：`synthetic` 為 `100`，`real-source` 為 `5`）。
- `--files`：`synthetic` 模式產生的 Markdown 文件數（預設 `200`）。
- `--output-dir`：輸出 `bench-YYYY-MM-DD-<mode>.md` 的目錄（預設 `eval/local`）。
- `--config-dir`、`--local-config`、`--authorized-by-user`：僅供 `real-source` 模式使用。
- Exit code：`0` = 成功；`2` = 參數錯誤（argparse）或 `real-source` 設定檔載入失敗（`ConfigError`）。

---

### 5. `scripts/verify_mvp.py`（一鍵自動化驗收腳本）

依序執行以下 8 個自動化驗收步驟（腳本自身建立的合成驗收工作區位於 `<repo_root>/.scratch/verify-mvp/run-*`，結束後自動清理以維持工作樹整潔；而 Step 1 `pytest` 的測試暫存目錄則由 pytest 的暫存環境／`tmp_path` fixture 管理，未覆寫 `TMPDIR`，以便須位於 `.git` 外部的測試正常執行；絕不靜默略過任何步驟）：

1. `pytest`：執行目標 pytest（預設 `tests`）並帶 `-q -W error --junitxml`，強制 `tests > 0`、`failures == 0`、`errors == 0`、`skipped == 0`。
2. `synthetic_freeze`：呼叫 `build_synthetic_env` 建立隔離合成語料與索引，再以 `scripts/eval.py freeze` 凍結 38 個案例、19 份文件。
3. `eval_manual_and_auto`：對 `calibration` 與 `holdout` 分區各別執行 `scripts/eval.py run --modes manual` 與 `--modes auto --gates`。
4. `shadow_analyze`：寫入跨 UTC 午夜的合成 `begin`/`decision` shadow log，執行 `scripts/shadow_report.py --format json --fail-on-loss` 並驗證 `loss_detected is False` 與 `unmatched_begins == 0`。
5. `bench_latency`：執行 `scripts/bench_latency.py --suite all --runs <bench_runs> --format json`（加 `--strict-latency` 時附帶 `--enforce`）。無論是否帶 `--strict-latency`，只要量測有效性或執行健康失敗（如 `reader_under_writer_validity != "pass"`、`errors > 0`、`overlapping_reads < 1`、`hook_no_deadline.failed_runs > 0`、`valid_runs == 0` 或 `hook_deadline.nonzero_exits > 0`）即直接判 `FAIL`；純時序／門檻欄位在預設模式標記為 `REPORT-ONLY`，於 `--strict-latency` 模式要求全部 gate 皆為 `pass`。
6. `bench_sync`：執行 `scripts/bench_sync.py --mode synthetic --files 20 --iterations <sync_iterations>` 並確認產出非空報告。
7. `path_leak_scan`：掃描 `git ls-files`（非 git 目錄則退回目錄走訪），檢查是否洩漏真實 `Path.home()`、具識別字邊界之目前使用者名稱，或未列入既核定基線雜湊的非佔位符系統家目錄路徑（`/Users/example` 等標準佔位符除外）。
8. `auto_hint_default_off`：解析 `config/sources.local.example.yaml` 並呼叫 `hooks.settings.effective_mode`，斷言 `auto_hint.mode == "off"`、`log_prompt_text is False` 與 `effective_mode == "off"`。

```bash
PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py \
  [--strict-latency] \
  [--repo-root .] \
  [--pytest-target tests] \
  [--bench-runs 5] \
  [--sync-iterations 3] \
  [--json-out .scratch/verify-mvp-summary.json]
```

- `--strict-latency`：強制 `bench_latency` 所有門檻皆須為 `pass`（未指定 `--bench-runs` 時預設自動設為 `100`；預設無 `--strict-latency` 時 `--bench-runs` 為 `5`）。
- `--repo-root`：指定受測 repo 根目錄（預設為 `scripts/verify_mvp.py` 所在 repo 根目錄）。
- `--pytest-target`：步驟 1 傳給 pytest 的目標路徑（預設 `tests`）。
- `--bench-runs`：傳給 `scripts/bench_latency.py --runs` 的次數（預設 `5`，帶 `--strict-latency` 時預設 `100`）。
- `--sync-iterations`：傳給 `scripts/bench_sync.py --iterations` 的迭代次數（預設 `3`）。
- `--json-out`：選用，寫出結構化 JSON 驗證摘要路徑。
- Exit code：`0` = 零個步驟為 `FAIL`（允許 `bench_latency` 於預設模式回報 `REPORT-ONLY`）；`1` = 任一步驟為 `FAIL`。

---

## 自動化驗證方式與實測紀錄

以下全部引用實際執行觀測輸出，並標註測試環境與受測對象。**本文件不宣稱延遲效能已永久達標，亦不以合成資料通過結果代表真實語料品質。**

### A. 各階段重點驗收紀錄（M1–M6）

- **環境條件**：macOS（`macOS-27.2.1-arm64-arm-64bit-Mach-O`）、`ripgrep 16.0.0`、`uv` 建立之隔離虛擬環境。
- **M1（`896002d`）**：
  - Python `3.13.18` 全套回歸（`-W error`）：`2636 passed in 232.35s`，JUnit `tests=2636, failures=0, errors=0, skipped=0`，exit code `0`。
  - Python `3.14.10` 全套回歸（`-W error`）：`2636 passed in 220.41s`，JUnit `tests=2636, failures=0, errors=0, skipped=0`，exit code `0`。
- **M2（`a6530af`）**：
  - Python `3.13.15` `tests/evalkit`：`84 passed in 22.18s`（`-W error`）；邊界與設定測試：`171 passed in 1.33s`（`-W error`）。
- **M3（`fd8267f`）**：
  - Python `3.13.15` `tests/evalkit/test_shadow.py`、`test_shadow_report_cli.py`、`tests/hooks/test_shadowlog.py`、`test_hook_import_weight.py`：`36 passed in 1.60s`（`-W error`）。
- **M4（`b7b7f45`，受測環境 Python `3.13.15`，合成隔離環境）**：
  - `tests/evalkit/test_bench.py` 與邊界測試：`70 passed in 7.54s`（`-W error`）。
  - `scripts/bench_latency.py --suite all --runs 5 --format json`（`smoke-all-runs5-r3.json`，exit code `0`，report-only）：
    - `hook_no_deadline`（5 runs）：`p50_ms=243.677`、`p95_ms=295.632`、`min_ms=228.137`、`max_ms=295.632`、`mean_ms=255.781`、`valid_runs=5`、`failed_runs=0`、`injected_count=5`；gate `hook_no_deadline_p95`（`<= 250.0 ms`）因實測 `295.632 ms > 250 ms` 而**正確判定為 `fail`**，顯示本機瞬間冷啟動／排程負載波動確實可能超過 250 ms。
    - `hook_deadline`（5 runs, `deadline_ms=300`）：`p50_ms=218.352`、`p95_ms=227.95`、`technical_skips=0`；gate `hook_deadline_technical_skip_rate` = `n/a`（`runs=5 < 100`）。
    - `search_cold`（5 runs）：`p50_ms=223.263`、`p95_ms=235.051`。
    - `reader_under_writer`（5 runs）：`p50_ms=3.319`、`p95_ms=4.916`、`overlapping_reads=5`、`non_overlapping_reads=0`、`errors=0`、`writer_iterations=3`；gate `reader_under_writer_validity` = `pass`。
  - `scripts/bench_latency.py --suite deadline --runs 100 --format json`（`deadline-runs100-r3.json`，exit code `0`）：
    - `hook_deadline`（100 runs, `hook_mode="on"`, `deadline_ms=300`）：`p50_ms=215.607`、`p95_ms=227.002`、`min_ms=204.524`、`max_ms=241.124`、`mean_ms=216.262`、`valid_runs=100`、`nonzero_exits=0`、`injected_count=100`、`expected_skips=0`、`technical_skips=0`、`technical_skip_rate=0.0`；gate `hook_deadline_technical_skip_rate` = `pass`（`0/100 <= 0.01`）。
- **M5（`2537062`）**：
  - Python `3.13.15` `tests/evalkit`：`102 passed in 26.51s`（`-W error`）；38 個合成案例（`calibration` 19 例 + `holdout` 19 例）通過冷凍與評分，並含刻意失敗案例反證門檻非恆真。
- **M6（`2f95d3d`，受測環境 Python `3.13.15`，`verify-mvp-full-r3.json`）**：
  - `tests/test_verify_mvp.py`：`36 passed in 10.69s`（`-W error`）。
  - `scripts/verify_mvp.py`：8 步全部執行，`SUMMARY: PASS (exit_code=0)`：
    - `pytest`: `2765 passed in 235.84s (0:03:55)`（JUnit `tests=2765, failures=0, errors=0, skipped=0`）。
    - `synthetic_freeze`: `froze 38 cases, 19 documents`。
    - `eval_manual_and_auto`: `calibration` 與 `holdout` 的 `manual` + `auto --gates` 全數通過。
    - `shadow_analyze`: 跨 UTC 午夜配對成功（`files=2, begins=2, decisions=2, loss_detected=False`）。
    - `bench_latency`（5 runs, `REPORT-ONLY`）：`hook_no_deadline` `p50=212.25ms`、`p95=222.44ms`（精確值 `222.438 ms`，gate `hook_no_deadline_p95=pass`）；`hook_deadline` `p50=213.57ms`、`p95=216.70ms`（gate `hook_deadline_technical_skip_rate=n/a`）；`search_cold` `p50=207.98ms`、`p95=214.06ms`；`reader_under_writer` `p50=2.82ms`、`p95=4.46ms`（`overlapping_reads=5, writer_iterations=2`，gate `reader_under_writer_validity=pass`）。
    - `bench_sync`: `synthetic 20 files x 3 iterations` 通過。
    - `path_leak_scan`: `scanned_files=247`（`git ls-files`），0 筆命中。
    - `auto_hint_default_off`: `auto_hint.mode="off"`, `log_prompt_text=False`, `effective_mode="off"`。

### B. M7 整體雙版本自動化回歸與一鍵驗收指令

```bash
# 1. Plan 5 文件契約測試（Python 3.13）
PYTHONPATH=src .venv/bin/python -m pytest tests/test_plan5_docs.py -q -W error

# 2. 完整一鍵驗收（內含 Python 3.13 全套 pytest -W error 與全部 8 步）
PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py

# 3. 完整一鍵驗收（內含 Python 3.14 全套 pytest -W error 與全部 8 步）
PYTHONPATH=src /Users/example/.cache/agent-context-py314-venv/bin/python scripts/verify_mvp.py
```

- **Python 3.14 r1 瞬時失敗與完整重跑註記**：M7 第 1 輪於 Python `3.14.10` 首次執行全套回歸（`pytest tests -q -W error`）時，既有測試 `tests/query/test_cli_query.py::test_concurrent_writer_snapshot_via_cli` 曾出現單例瞬時失敗（`1 failed, 2769 passed`，`assert code == 0` 實得 `1`，原因尚未獨立釐清，保留原始紀錄於 `evidence/p7/pytest-full-py314-attempt1.log`）；隨後完整重跑獲得 `2770 passed`（exit code `0`，JUnit 零 failures／errors／skipped）。
- **r2 最終 HEAD 雙版本完整驗收**：於最終提交之 HEAD SHA 以 Python 3.13 與 Python 3.14 各別執行上述完整 `scripts/verify_mvp.py` 8 步驗收（各含全套 `pytest -W error` 與 JUnit 零 skip 強制檢查）；最終實測輸出、JSON 報告、JUnit XML 與確切 SHA-256 紀錄於交接紀錄 `handoff-p7.md` 與 `evidence/p7/`。真實語料、現場 host 驗證及尚未執行的 `verify_mvp.py --strict-latency` 100 次實測皆列於下方「限制」。

---

## 限制

1. **合成語料不代表真實語料品質**：`eval/synthetic/` 通過 spec 8.6 機制檢查與門檻，僅驗證離線評估、門檻計算與報告管線運作正常，**不代表**真實語料已達開啟 `auto_hint` 的門檻。
2. **出貨預設維持關閉且門檻未校準**：出貨預設維持 `auto_hint.mode: "off"` 與 `log_prompt_text: false`，本次未調整 `config/auto-hint.yaml`（仍為 `h0-uncalibrated` 起始常數）。
3. **真實負例累積與 Holdout Baseline 尚未建立**：spec 8.6 要求的「至少 60 個人工確認 shadow 負例累積」與真實語料 `holdout` baseline 均尚未建立；僅在真實語料通過全部 8.6 門檻並經使用者明確核定後，始得評估開啟 `shadow` 或 `on`。
4. **現場驗證項目尚未執行（未驗證）**：spec 8.4 真實 host 現場驗證未執行項目（包含產品 hooks 實機執行、Claude Code `process cwd`／`additionalContext`／`timeout` 行為、互動介面及使用者 scope 註冊）與先前卡住的 G4 r7 人工現場申請流程均**未驗證**（未執行）。
5. **D14 Shadow Log 無法偵測之遺失邊界**：`scripts/shadow_report.py` 可偵測 `.overflow` 標記、壞行與未配對 `begin`，但以下兩類遺失**無法偵測**：(a) 連 `begin` 都未寫成的呼叫（例如開檔失敗、磁碟已滿、權限錯誤或寫入失敗，僅 best-effort 寫入 `log_event`）；(b) 超過保留天數（14 天 retention）而被刪除的 shadow log 檔案。分析時**不得把紀錄數當作實際 hook 呼叫數**。
6. **`reader_under_writer` 量測邊界**：`evalkit/bench.py` 的 `reader_under_writer` 套件直接呼叫與 `mcp_server.py` 共用之 `query.engine.search` 核心並篩選與 writer 寫入區間重疊之樣本，**不含 JSON-RPC／stdio 傳輸序列化開銷**。
7. **`scripts/verify_mvp.py` 預設延遲量測為 Report-Only**：`scripts/verify_mvp.py` 預設以 `--bench-runs 5` 執行延遲 benchmark，純時序門檻屬 `report-only`（`hook_deadline_technical_skip_rate` 為 `n/a`，因未達 100 次下限），且不宣稱延遲效能已永久達標（M4 r3 亦曾於 5 次測試觀測到 `hook_no_deadline` p95 `295.632 ms > 250 ms` 判 `fail`）。進行 spec 8.6 的 production 100 次壓測須執行 `scripts/bench_latency.py --suite deadline --runs 100` 或 `scripts/verify_mvp.py --strict-latency`。
