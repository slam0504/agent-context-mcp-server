# 交接紀錄：plan4-plan5-mvp-p7-plan5-docs

- **目前狀態**：已完成 M7 第 1 輪交付文件、host 文件補充、契約測試與雙版本完整回歸，待 Codex 唯讀審計
- **階段 Worktree**：`/Users/eason/playground/project/agent-context-mcp-server-p7`
- **階段分支**：`feat/plan4-plan5-mvp-p7-plan5-docs`（已推送至 `origin/feat/plan4-plan5-mvp-p7-plan5-docs`）
- **起點 Tag**：`plan4-plan5-mvp-base-v5`（`a0580f57cbb77d2e6924095a79ebb98b214659fc`）
- **最終頂端 SHA**：`eac117f8e9afc7f1c98bcfe4f445b7635f136015`
- **`git status --porcelain`**：空（0 行）
- **相關連結**：`Refs: plan4-plan5-mvp-plan-v1` ｜ `Phase: plan4-plan5-mvp-p7` ｜ 規劃書 `milestones.md`（M7）

## 1. 修改／新增檔案清單（嚴格限於 3 檔）

1. `docs/superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md`（新增）
2. `docs/hosts/claude-code-and-codex.md`（修改）
3. `tests/test_plan5_docs.py`（新增）

## 2. 已做的決定與內容摘要

- **Plan 5 交付文件（`docs/superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md`）**：
  - 完整對應 M1–M7 交付成果（含併入 `origin/test/plan4-acceptance-tests` 與 spec 7.5 v3.10 對齊）、`evalkit/{autoeval,gates,shadow,bench,synthetic}.py` 與 5 支工具腳本架構分工，並載明不修改 `src/agent_context/hooks/*` 與維持核心執行期僅依賴 PyYAML。
  - 對照實際程式碼詳列 5 支腳本（`scripts/eval.py`、`scripts/shadow_report.py`、`scripts/bench_latency.py`、`scripts/bench_sync.py`、`scripts/verify_mvp.py`）之所有 CLI 旗標與 exit code（含 `0`／`1`／`2`）。
  - 如實引用 M1–M6 實測輸出，包含 M4 r3 `smoke-all-runs5-r3.json` 中 `hook_no_deadline` p95 觀測到 `295.632 ms > 250 ms` 判 `fail`、M4 r3 `deadline-runs100-r3.json` `100 runs, p95=227.002 ms, technical_skips=0`、以及 M6 r3 `verify-mvp-full-r3.json` `p95=222.44 ms`（`222.438 ms`），並明示不宣稱延遲效能已永久達標。
  - `## 限制` 章節完整涵蓋全部 7 項必要邊界（合成語料不代表真實開啟門檻、`auto_hint.mode: "off"` 與 `config/auto-hint.yaml` `h0-uncalibrated` 不變、至少 60 個確認 shadow 負例與真實 holdout baseline 尚未建立、spec 8.4 現場未執行項目與 G4 r7 未執行、D14 無法偵測之遺失邊界、`reader_under_writer` 不含 JSON-RPC／stdio 開銷、`verify_mvp.py` 預設 5 次 report-only 與 production 100 次壓測差異）。
- **Host 文件更新（`docs/hosts/claude-code-and-codex.md`）**：
  - 保留既有所有章節、驗證總覽、D14 遺失邊界與 `auto_hint.mode: "off"` 限制，新增 `## Plan 5 離線評估與自動化驗收工具` 段落，條列 5 支腳本並連結至 Plan 5 交付文件，重申仍須待真實語料通過 spec 8.6 門檻並經使用者核定後始得開啟 `shadow`／`on`。
- **BDD → TDD 文件契約測試（`tests/test_plan5_docs.py`）**：
  - 先寫測試確認 5 項紅燈，實作文件後全數轉綠；測試不從其他測試或 `src/` 匯入常數，獨立驗證所有腳本名稱、旗標、`auto_hint.mode: "off"`、`## 限制` 7 項條款、如實延遲記錄、host 文件保留限制，以及 3 份檔案均無真實 `Path.home()`、目前使用者名稱與非佔位符系統家目錄路徑。

## 3. 環境準備時間

- **Python 3.13 `.venv`**（`/Users/eason/playground/project/agent-context-mcp-server-p7/.venv`，`Python 3.13.15`）：
  - `uv venv --python 3.13 ... && uv pip install -e "...[dev,mcp]"`：耗時 **1.212 秒**（37 個套件）。
- **Python 3.14 外部 venv**（`/Users/eason/.cache/agent-context-py314-venv`，`Python 3.14.10`）：
  - `uv pip install -e "...[dev,mcp]"` 更新指向 `p7`：耗時 **0.714 秒**。
- **ripgrep**：`ripgrep 16.0.0 (rev 669cb4c755)`。

## 4. 最終 HEAD（`eac117f8e9afc7f1c98bcfe4f445b7635f136015`）雙版本自動化驗收

### 已驗證

1. **文件契約測試（Python 3.13.15）**：
   - 指令：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_plan5_docs.py -q -W error --junitxml=.../junit-plan5-docs.xml`
   - 輸出最後一行：`5 passed in 0.01s`（exit code `0`；JUnit `tests=5 failures=0 errors=0 skipped=0`）。
2. **一鍵完整驗收（Python 3.13.15，含全套 pytest `-W error`）**：
   - 指令：`PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py --json-out .../verify-mvp-py313.json`
   - 輸出最後一行：`SUMMARY: PASS (exit_code=0)`（exit code `0`），8 步實測：
     - `[1/8] pytest: PASS` — `2770 passed in 250.56s (0:04:10); JUnit tests=2770, failures=0, errors=0, skipped=0`
     - `[2/8] synthetic_freeze: PASS` — `froze 38 cases, 19 documents`
     - `[3/8] eval_manual_and_auto: PASS` — `calibration & holdout 的 manual + auto(--gates) 全數通過`
     - `[4/8] shadow_analyze: PASS` — `跨 UTC 午夜配對成功 (files=2, begins=2, decisions=2, loss_detected=False)`
     - `[5/8] bench_latency: REPORT-ONLY` — `hook_no_deadline(p50=203.83ms, p95=222.73ms), hook_deadline(p50=206.78ms, p95=214.57ms), search_cold(p50=202.40ms, p95=205.22ms), reader_under_writer(p50=2.88ms, p95=3.67ms); gates=[hook_no_deadline_p95=pass, hook_deadline_technical_skip_rate=n/a, reader_under_writer_validity=pass]`
     - `[6/8] bench_sync: PASS` — `synthetic 20 files x 3 iterations 報告已產出`
     - `[7/8] path_leak_scan: PASS` — `scanned_files=249, git ls-files`, 0 筆命中
     - `[8/8] auto_hint_default_off: PASS` — `auto_hint.mode="off", log_prompt_text=False, effective_mode="off"`
3. **Python 3.14.10 完整全套回歸（`-W error`）**：
   - 首次執行紀錄（`pytest-full-py314-attempt1.log`）：`1 failed, 2769 passed in 239.71s (0:03:59)`（exit code `1`），失敗位於既有檔案 `tests/query/test_cli_query.py::test_concurrent_writer_snapshot_via_cli`（`assert code == 0`，實得 `1`）；單獨重跑該測試立即通過（`1 passed, 16 deselected in 0.93s`）。
   - 完整重跑（`pytest-full-py314.log`）：
     - 指令：`PYTHONPATH=src ~/.cache/agent-context-py314-venv/bin/python -m pytest tests -q -W error --junitxml=.../junit-full-py314.xml`
     - 輸出最後一行：`2770 passed in 243.82s (0:04:03)`（exit code `0`；JUnit `tests=2770 failures=0 errors=0 skipped=0`）。

### 未驗證

- 真實本機語料評估、spec 8.6 至少 60 個確認 shadow 負例累積與真實 holdout baseline。
- spec 8.4 真實 host 現場未執行項目與 G4 r7 人工現場流程。
- `scripts/verify_mvp.py --strict-latency`（100 次整合壓測；M4 r3 已單獨完成 `scripts/bench_latency.py --suite deadline --runs 100`）。

## 5. 證據檔案清單與 SHA-256（位於 `evidence/p7/`）

| 檔案完整路徑 | 大小 (bytes) | SHA-256 |
|---|---:|---|
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-plan5-docs.log` | 425 | `2a77f84100b516bf6139f618b3186cb8c626b6dd82779ef81db8b3c605c831ec` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/junit-plan5-docs.xml` | 892 | `fd67aebc3745bfdc7e144bd28d8e0d2bb32bcd66abd09e8899ff0a75175c6687` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313.log` | 1,877 | `49c93a642b98ebd0cbcc03c5749802443dde6f3fffb5a78907c42f916fe7965e` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313.json` | 10,439 | `fb4b90b8a5df9bbb4abd843dc43426ff2315bc21cccae1993f552a4ee3ef3689` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-full-py314-attempt1.log` | 7,536 | `9f33760ebf75edc3d36fb52916c4675c8780a6a4f024fb6043ce3b9ce0b0d412` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-full-py314.log` | 4,507 | `9d7922d1611cda11c13278a26815cd8d4f71b25d8a01203e2bfdd48acf83a3cb` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/junit-full-py314.xml` | 400,428 | `d704dfe7c55625bc2dae388a2034976dbe665e99788df7c847faa8873d67157d` |
