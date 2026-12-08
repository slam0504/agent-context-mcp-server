# 交接紀錄：plan4-plan5-mvp-p7-plan5-docs

- **目前狀態**：已完成 M7 第 2 輪修正（解決 Codex r1 審計報告 `audit-m7-r1.md` 之阻塞 B1、B2 與建議 S1、S2），並於最終 HEAD 完成 Python 3.13 與 Python 3.14 雙版本完整 `scripts/verify_mvp.py` 驗收，待 Codex 第 2 輪唯讀審計
- **階段 Worktree**：`/Users/eason/playground/project/agent-context-mcp-server-p7`
- **階段分支**：`feat/plan4-plan5-mvp-p7-plan5-docs`（已推送至 `origin/feat/plan4-plan5-mvp-p7-plan5-docs`）
- **起點 Tag**：`plan4-plan5-mvp-base-v5`（`a0580f57cbb77d2e6924095a79ebb98b214659fc`）
- **第 1 輪受審 SHA**：`eac117f8e9afc7f1c98bcfe4f445b7635f136015`
- **最終頂端 SHA（r2）**：`e26cb119bc62b218b92237e5d35a60f5a9375701`
- **`git status --porcelain`**：空（0 行）
- **相關連結**：`Refs: plan4-plan5-mvp-plan-v1` ｜ `Phase: plan4-plan5-mvp-p7` ｜ 規劃書 `milestones.md`（M7）｜ 前輪審計 `audit-m7-r1.md`

## 1. 修改／新增檔案清單（嚴格限於 3 檔）

1. `docs/superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md`（新增，r2 修正）
2. `docs/hosts/claude-code-and-codex.md`（修改，r1 定稿未動）
3. `tests/test_plan5_docs.py`（新增，r2 修正）

## 2. r2 針對 `audit-m7-r1.md` 逐項修正摘要

- **[阻塞 B2] 修正暫存位置過度承諾敘述**：將 Plan 5 文件第 166 行從「全部暫存皆置於 `<repo_root>/.scratch/verify-mvp/run-*` ... 不污染系統 `/tmp`」精準限縮為「腳本自身建立的合成驗收工作區位於 `<repo_root>/.scratch/verify-mvp/run-*`（結束後自動清理以維持工作樹整潔），而 Step 1 `pytest` 的測試暫存目錄則由 pytest 的暫存環境／`tmp_path` fixture 管理，未覆寫 `TMPDIR`，以便須位於 `.git` 外部的測試正常執行」。未修改 `scripts/verify_mvp.py`。
- **[建議 S2] 簡述 Python 3.14 首次失敗與 r2 雙版本驗收指令**：於 Plan 5 文件 `### B. M7 整體雙版本自動化回歸與一鍵驗收指令` 如實記錄 r1 在 Python `3.14.10` 首次全套回歸曾於既有測試 `tests/query/test_cli_query.py::test_concurrent_writer_snapshot_via_cli` 出現單例瞬時失敗（`1 failed, 2769 passed`，`assert code == 0` 實得 `1`，原因尚未獨立釐清，保留原始紀錄 `evidence/p7/pytest-full-py314-attempt1.log`）與隨後重跑 `2770 passed`，並更新指令清單為 Python 3.13 與 3.14 雙版本各自執行完整 `scripts/verify_mvp.py`。
- **[建議 S1] 收緊 `tests/test_plan5_docs.py` 檢查**：
  - `test_plan5_doc_records_honest_observed_latency_numbers` 改以 `_extract_section` 定位 `自動化驗證方式與實測紀錄` 與 `限制` 兩章節，檢查兩章節皆包含 `295.632` 且具明確否定語意（`不宣稱[^。\n]*(?:已永久達標|效能已達標)`）。
  - 新增 `test_plan5_doc_verify_mvp_scratch_scope_does_not_overclaim_pytest_tmpdir`，確認 `scripts/verify_mvp.py` 段落包含 `.scratch/verify-mvp/run-*`、`tmp_path`、`未覆寫 \`TMPDIR\``，且不再包含「全部暫存」或「不污染系統」。先執行測試觀察紅燈（`1 failed, 5 passed`），修改文件後雙版本皆轉綠（`6 passed`）。
- **[阻塞 B1] 在最終頂端 SHA（`e26cb119bc62b218b92237e5d35a60f5a9375701`）執行雙版本完整 `verify_mvp.py`**：已分別以 Python `3.13.15` 與 Python `3.14.10` 完成全部 8 步一鍵驗收並保存原始 log 與 JSON 報告至 `evidence/p7/*-r2.*`。

## 3. 環境準備時間

- **Python 3.13 `.venv`**（`/Users/eason/playground/project/agent-context-mcp-server-p7/.venv`，`Python 3.13.15`）：
  - `uv venv --python 3.13 ... && uv pip install -e "...[dev,mcp]"`：耗時 **1.212 秒**（37 個套件）。
- **Python 3.14 外部 venv**（`/Users/eason/.cache/agent-context-py314-venv`，`Python 3.14.10`）：
  - `uv pip install -e "...[dev,mcp]"` 更新指向 `p7`：耗時 **0.714 秒**。
- **ripgrep**：`ripgrep 16.0.0 (rev 669cb4c755)`。

## 4. 最終 HEAD（`e26cb119bc62b218b92237e5d35a60f5a9375701`）r2 雙版本自動化驗收

### 已驗證

1. **文件契約測試（Python 3.13.15）**：
   - 指令：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_plan5_docs.py -q -W error --junitxml=.../junit-plan5-docs-r2.xml`
   - 輸出最後一行：`6 passed in 0.02s`（exit code `0`；JUnit `tests=6 failures=0 errors=0 skipped=0`）。
2. **一鍵完整驗收（Python 3.13.15，含全套 pytest `-W error`）**：
   - 指令：`PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py --json-out .../verify-mvp-py313-r2.json`
   - 輸出最後一行：`SUMMARY: PASS (exit_code=0)`（exit code `0`），8 步實測：
     - `[1/8] pytest: PASS` — `2771 passed in 242.26s (0:04:02); JUnit tests=2771, failures=0, errors=0, skipped=0`
     - `[2/8] synthetic_freeze: PASS` — `froze 38 cases, 19 documents`
     - `[3/8] eval_manual_and_auto: PASS` — `calibration & holdout 的 manual + auto(--gates) 全數通過`
     - `[4/8] shadow_analyze: PASS` — `跨 UTC 午夜配對成功 (files=2, begins=2, decisions=2, loss_detected=False)`
     - `[5/8] bench_latency: REPORT-ONLY` — `hook_no_deadline(p50=199.73ms, p95=205.52ms), hook_deadline(p50=197.02ms, p95=203.01ms), search_cold(p50=198.07ms, p95=202.40ms), reader_under_writer(p50=2.73ms, p95=4.75ms); gates=[hook_no_deadline_p95=pass, hook_deadline_technical_skip_rate=n/a, reader_under_writer_validity=pass]`
     - `[6/8] bench_sync: PASS` — `synthetic 20 files x 3 iterations 報告已產出`
     - `[7/8] path_leak_scan: PASS` — `scanned_files=249, git ls-files`, 0 筆命中
     - `[8/8] auto_hint_default_off: PASS` — `auto_hint.mode="off", log_prompt_text=False, effective_mode="off"`
3. **一鍵完整驗收（Python 3.14.10，含全套 pytest `-W error`）**：
   - 指令：`PYTHONPATH=src ~/.cache/agent-context-py314-venv/bin/python scripts/verify_mvp.py --json-out .../verify-mvp-py314-r2.json`
   - 輸出最後一行：`SUMMARY: PASS (exit_code=0)`（exit code `0`），8 步實測：
     - `[1/8] pytest: PASS` — `2771 passed in 237.19s (0:03:57); JUnit tests=2771, failures=0, errors=0, skipped=0`
     - `[2/8] synthetic_freeze: PASS` — `froze 38 cases, 19 documents`
     - `[3/8] eval_manual_and_auto: PASS` — `calibration & holdout 的 manual + auto(--gates) 全數通過`
     - `[4/8] shadow_analyze: PASS` — `跨 UTC 午夜配對成功 (files=2, begins=2, decisions=2, loss_detected=False)`
     - `[5/8] bench_latency: REPORT-ONLY` — `hook_no_deadline(p50=216.97ms, p95=222.56ms), hook_deadline(p50=214.36ms, p95=217.41ms), search_cold(p50=215.18ms, p95=218.87ms), reader_under_writer(p50=3.10ms, p95=4.03ms); gates=[hook_no_deadline_p95=pass, hook_deadline_technical_skip_rate=n/a, reader_under_writer_validity=pass]`
     - `[6/8] bench_sync: PASS` — `synthetic 20 files x 3 iterations 報告已產出`
     - `[7/8] path_leak_scan: PASS` — `scanned_files=249, git ls-files`, 0 筆命中
     - `[8/8] auto_hint_default_off: PASS` — `auto_hint.mode="off", log_prompt_text=False, effective_mode="off"`

### 未驗證

- 真實本機語料評估、spec 8.6 至少 60 個確認 shadow 負例累積與真實 holdout baseline。
- spec 8.4 真實 host 現場未執行項目與 G4 r7 人工現場流程。
- `scripts/verify_mvp.py --strict-latency`（100 次整合壓測；M4 r3 已單獨完成 `scripts/bench_latency.py --suite deadline --runs 100`）。
- r1 Python 3.14 首次執行 `tests/query/test_cli_query.py::test_concurrent_writer_snapshot_via_cli` 瞬時失敗之根因（保留於 `evidence/p7/pytest-full-py314-attempt1.log`，尚未獨立重現釐清）。

## 5. 證據檔案清單與 SHA-256（位於 `evidence/p7/`）

### r2 最終 HEAD（`e26cb119bc62b218b92237e5d35a60f5a9375701`）證據

| 檔案完整路徑 | 大小 (bytes) | SHA-256 |
|---|---:|---|
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-plan5-docs-r2.log` | 428 | `34cc7e412a5c7050d213e8e9ccd056925db24a7459fdcc04df88260bc16937d0` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/junit-plan5-docs-r2.xml` | 1,031 | `dbed53d215f9bb8c76e8e5d66905ec20b3a2ece4741502e817a8a8ba4347e613` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313-r2.log` | 1,880 | `6fddfbc9c30fd7c354d764b2bf07d62dac11ca56a3f28c08162f3401babf58e5` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313-r2.json` | 10,441 | `fe45932b4c213b1fa67e0ffd80df81b229e0e9b0c91cf2bf4bb06f0e1385c29d` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py314-r2.log` | 1,908 | `af894c6b1edd2a36ddbbffabbd0eba0752dd0ee0d5a4433eb0ddf55cb88accfd` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py314-r2.json` | 10,444 | `c1096e31fb8d8a9c369d8dc202934c96b44bc41432744f7ea81180976c9c336f` |

### r1 歷史證據（`eac117f8e9afc7f1c98bcfe4f445b7635f136015`，含 Py 3.14 首次瞬時失敗紀錄）

| 檔案完整路徑 | 大小 (bytes) | SHA-256 |
|---|---:|---|
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-plan5-docs.log` | 425 | `2a77f84100b516bf6139f618b3186cb8c626b6dd82779ef81db8b3c605c831ec` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/junit-plan5-docs.xml` | 892 | `fd67aebc3745bfdc7e144bd28d8e0d2bb32bcd66abd09e8899ff0a75175c6687` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313.log` | 1,877 | `49c93a642b98ebd0cbcc03c5749802443dde6f3fffb5a78907c42f916fe7965e` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/verify-mvp-py313.json` | 10,439 | `fb4b90b8a5df9bbb4abd843dc43426ff2315bc21cccae1993f552a4ee3ef3689` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-full-py314-attempt1.log` | 7,536 | `9f33760ebf75edc3d36fb52916c4675c8780a6a4f024fb6043ce3b9ce0b0d412` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/pytest-full-py314.log` | 4,507 | `9d7922d1611cda11c13278a26815cd8d4f71b25d8a01203e2bfdd48acf83a3cb` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p7/junit-full-py314.xml` | 400,428 | `d704dfe7c55625bc2dae388a2034976dbe665e99788df7c847faa8873d67157d` |
