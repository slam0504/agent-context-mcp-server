# 交接紀錄：plan4-plan5-mvp-p6-verify-mvp

- **目前狀態**：已完成第 2 輪修正（解決 Codex r1 阻塞 B1、B2 與建議 S1、S2）與全量驗收待複審（分支：`feat/plan4-plan5-mvp-p6-verify-mvp`，最新 SHA：`8d5bb2952a4a82788de9f434bfc2e136ad65fd02`）
- **基準起點**：`plan4-plan5-mvp-base-v4`（`17d9944`）
- **相關連結**：規劃書 `milestones.md`（M6 / C6） ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 `audit-m6-r1.md`（r2 待 Codex 複審）

## 1. 已做的決定
- **`path_leak_scan` 規則依整合者裁決採方案 B**：
  1. 真實家目錄路徑（零例外）：`re.escape(str(home_dir))` 後接路徑／標點／行尾邊界 `(?=$|[/\\:\s'"`)\],;])` 一律 `FAIL`。
  2. 獨立使用者名稱（零例外）：使用含連字號與底線的識別字邊界 `(?<![A-Za-z0-9_-])` + `re.escape(username)` + `(?![A-Za-z0-9_-])`，單獨出現、email、引號包覆或 `/Users/<username>/` 皆 `FAIL`，避免將 9 個 M1 既有歷史檔案的複合 slug（`-Users-...-tseng-...`）及 `reason_code` 等複合詞誤判為當前使用者。
  3. 非佔位符 `/Users/` 路徑（B1 r2 修正）：排除標準匿名佔位符（`example`、`me`、`someone`、`x/`），並移除整份歷史檔豁免；改以不可變集合 `HISTORICAL_USERS_PATH_LINE_SHA256` 依 `(relpath, sha256(line.rstrip("\r\n").encode("utf-8")).hexdigest())` 精準鎖定 repo 既有基線 36 行舊機範例（程式碼不含任何明文真實人名或路徑），任何新增或修改行均判 `FAIL`；規則 1 與規則 2 永遠零例外。
- **`step_pytest` 零 skip／零失敗強制驗收（B2 r2 修正）**：於隔離 scratch 目錄產生 `pytest-step1.xml`（`--junitxml`），並以 `xml.etree.ElementTree` 加總所有 `<testsuite>` 之 `tests`、`failures`、`errors`、`skipped`；同時要求 `returncode == 0`、`tests > 0`、`failures == 0`、`errors == 0`、`skipped == 0`（缺少或無法解析 XML、或 `skipped > 0` 一律判 `FAIL` 並回傳 exit `1`）。
- **時序門檻與結構檢查（S1 + S2 r2 修正）**：`bench_latency` 預設執行 `--suite all --runs 5 --format json` 並輸出 `REPORT-ONLY`；強制驗證 4 個必要 suite（`hook_no_deadline`、`hook_deadline`、`search_cold`、`reader_under_writer`，各具有效 `runs`、`p50_ms`、`p95_ms`）與 3 個必要 gate（`hook_no_deadline_p95`、`hook_deadline_technical_skip_rate`、`reader_under_writer_validity`），空報告或缺漏欄位一律 `FAIL`。加上 `--strict-latency` 且未顯式指定 `--bench-runs` 時預設改用 `100` 次（達 spec 8.6 樣本門檻），並要求全部必要 gate `status == "pass"`（任何 `fail` 或 `n/a` 皆判 `FAIL` 回傳 exit `1`）。
- **暫存目錄隔離與 `pytest` `TMPDIR` 邊界**：步驟 2–6 所有暫存皆置於 `<repo_root>/.scratch/verify-mvp/run-*`（結束自動清理並移除空 `.scratch` 目錄，維持 `git status --porcelain` 為空）；步驟 1 `pytest` 不將 `TMPDIR` 覆寫進 git repo 內部，避免 `tmp_path` 位於 `.git` 祖先樹下導致 `tests/test_pipeline.py` 等 38 項 git-discovery 邊界測試誤判。
- **不靜默略過步驟**：8 個步驟依序全部執行並各自輸出 `PASS`／`FAIL`／`REPORT-ONLY` 與總摘要（含合成資料免責聲明）。

## 2. 已驗證／未驗證
- **環境準備時間**：`uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev,mcp]"` → `1s`（Python 3.13.15）。
- **已驗證（r2 最新，受測 SHA：`8d5bb2952a4a82788de9f434bfc2e136ad65fd02`）**：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/test_verify_mvp.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/junit-verify-mvp-r2.xml` → `28 passed in 3.66s`（exit code `0`）
  - `PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py --json-out /Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full-r2.json` → `SUMMARY: PASS (exit_code=0)`，8 步實測摘要如下：
    1. `pytest`: `PASS` — `2757 passed in 241.88s (0:04:01); JUnit tests=2757, failures=0, errors=0, skipped=0`（`-W error`）
    2. `synthetic_freeze`: `PASS` — `froze 38 cases, 19 documents`
    3. `eval_manual_and_auto`: `PASS` — `calibration` & `holdout` 的 `manual` + `auto --gates` 全數通過
    4. `shadow_analyze`: `PASS` — 跨 UTC 午夜配對成功（`files=2, begins=2, decisions=2, loss_detected=False`）
    5. `bench_latency`: `REPORT-ONLY` — `hook_no_deadline(p50=208.31ms, p95=211.30ms)`, `hook_deadline(p50=207.98ms, p95=212.94ms)`, `search_cold(p50=212.12ms, p95=213.85ms)`, `reader_under_writer(p50=2.75ms, p95=3.38ms)`; `gates=[hook_no_deadline_p95=pass, hook_deadline_technical_skip_rate=n/a, reader_under_writer_validity=pass]`
    6. `bench_sync`: `PASS` — `synthetic 20 files x 3 iterations` 報告已產出（`bench-2026-12-08-synthetic.md`）
    7. `path_leak_scan`: `PASS` — `scanned_files=247`（`git ls-files`），0 筆命中（既有基線歷史檔案僅依逐行 SHA-256 放行已核定之舊機範例行，不豁免新增或修改行、亦不豁免當前 `$HOME` 或使用者名稱）
    8. `auto_hint_default_off`: `PASS` — `auto_hint.mode="off"`, `log_prompt_text=False`, `effective_mode="off"`
  - `git status --porcelain` → 空（0 行）
- **未驗證**：
  - Python 3.14 環境（本階段僅依 `.venv` Python 3.13.15 驗證）。
  - `verify_mvp.py --strict-latency` 實際執行 100 次（M6 預設 `--bench-runs 5` 時 `hook_deadline_technical_skip_rate` 為 `n/a`；`--strict-latency` 預設 100 次與拒絕 `n/a` 邏輯已於單元測試以受控子程序驗證）。
- **原始證據與 SHA-256（r2 最新）**：
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/junit-verify-mvp-r2.xml`: `c5df0c16c7bb9d81fc8ec8ef5addc76f11dd993457603829befa7c242b20c276`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/pytest-verify-mvp-r2.log`: `2478a28280f87d44d2c4a949048081d3ac40746983c0728c5db56b46aa871379`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full-r2.json`: `96f5f2b3303b21156c3808bf5886b590aeea87bb19f6c99c5093fadc81ff8684`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full-r2.log`: `b6428eae447efe3dae097727d211cf00490fb29c74771089ba599509848d42ed`
- **r1 歷史紀錄（受審 SHA：`ae4343d5c47d8853f474dad09b38936344bd5665`）**：
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/junit-verify-mvp.xml`: `c641c5309cba3c00c97db3d7800dbb3b7e1bb2e71996b993417c2b55f51a283a`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/pytest-verify-mvp.log`: `827d759cba6538b0078df29cbd267adad6fccfe46b08928ff72a5905a5549697`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.json`: `38275c36300712ea7ae4c9566efa2777ed8a608baed928c385ab481430f029a7`
  - `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.log`: `3d1b81ebc7e1fbf99d154f62918eac7e836b29ab7631fdf07ac2e153b72812c9`

## 3. 下一步
1. 整合者呼叫 Codex（`-s read-only`）複審 `feat/plan4-plan5-mvp-p6-verify-mvp`（受審 SHA `8d5bb2952a4a82788de9f434bfc2e136ad65fd02`）。
2. 審查通過後依 `git-branch-workflow` 4.5 / 4.6 squash 合併至整合分支並執行整合驗證，再進入 M7。

## 4. 環境設定（嚴禁寫入密碼或 Token）
- 階段 worktree：`/Users/eason/playground/project/agent-context-mcp-server-p6`
- 虛擬環境：`.venv`（`uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e ".[dev,mcp]"`）
