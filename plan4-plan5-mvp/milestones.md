## 規劃總覽

**依據與限制**：本規劃只依 `request.md`、`context-map.md` 與唯讀查閱的程式碼與規格（`evalkit/run.py`、`scripts/eval.py`、spec 8.5／8.6）撰寫。未查閱的部分已標為「待 Builder 查證」，不以推測代替。

**目標摘要**：先併入 `origin/test/plan4-acceptance-tests` 並建立 `.venv`（M1），再補齊 Plan 5 的四項工具（M2–M4）。接著補合成案例（M5）與一鍵驗收腳本（M6），最後寫交付文件並跑整體回歸（M7）。

**關鍵事實（已讀 code 確認）**
- `run_eval` 目前只對 `c.mode == "manual"` 評分，其餘列入 `not_evaluated`。`tests/evalkit/test_run.py` 鎖定 `not_evaluated == ["auto1"]`。
- spec 8.6 的門檻共 8 列：
  - manual recall@5：holdout 不得下降超過 5 個百分點。
  - 負例錯誤注入：必須為 0。
  - `positive_prompt_hit_rate`：至少 80%。
  - `prompt_level_clean_precision`：holdout 為 100%。
  - 過期內容排序：current／superseded 必須 100% 符合順序。
  - hook 不套 300ms 截止時，p95 ≤ 250ms。
  - production 300ms 截止壓測：至少 100 次，技術性略過 ≤ 1%。
  - 延遲量測：`search` 冷啟動 p50／p95、`index --paths`、reconcile、writer 執行期間 MCP reader 的查詢延遲。

**設計決策（附理由）**
1. **向後相容**：`run_eval` 新增 keyword 參數 `modes: tuple[str, ...] = ("manual",)`，預設行為與 `not_evaluated` 契約不變，`auto` 為選用。
2. **Hook 邊界**：所有新邏輯放在 `evalkit` 與 `scripts/`。`evalkit` 可以 import `hooks.inject`／`hooks.settings`，因為 hook 不會反向 import `evalkit`。**不修改 `src/agent_context/hooks/*`**，以保住 `test_hook_import_weight.py`。
3. **`auto-hint.yaml` 凍結**：納入 `freeze` 的 `CONFIG_FILES`，讓 auto 評分使用凍結當時的門檻，並同步更新 `test_freeze.py` 的四檔斷言與 manifest 雜湊。不改 `config/auto-hint.yaml` 本身（`test_settings.py` 鎖定 `h0-uncalibrated`）。
4. **時序門檻處理**：延遲門檻在 `evalkit` 內是純函式（輸入樣本，輸出 pass／fail／n/a），單元測試用注入樣本驗證，不依賴真實時序。`verify_mvp.py` 預設把時序門檻列為 report-only，並明確標示；加 `--strict-latency` 才會讓時序失敗影響 exit code。**此為需使用者確認的決策**（見風險章節）。
5. **無真實資料**：所有流程只操作 `tmp_path` 或隔離暫存目錄，benchmark 與 verify 用合成資料。

**待驗證假設**
- **H1**：`handle_user_prompt_submit` 的 300ms deadline 可由外部方式繞開，來量「不套截止」的 benchmark。若需 test seam，必須回報整合者決定，不得由 Builder 自行修改 `hooks/`。
- **H2**：uv 可取得 Python 3.14。取不到則依 request 退而求其次，只涵蓋 3.13，並在報告中明列。
- **H3**：以 subprocess 執行 `agent-context hook` 時，可用隔離的 HOME／state 目錄與 config 路徑完成（待 Builder 讀 `cli.py`、`runtime/statefiles.py` 確認注入方式）。

## 介面契約與共用規範

**共用規範（所有里程碑）**
- 流程為 BDD → TDD：先寫測試（紅），再實作（綠）。
- 全套 pytest 以 `-W error` 執行，零 skip、零 warning。
- 新增檔案不得含 `/Users/`、使用者名稱或家目錄路徑。
- 中文文件使用台灣慣用語。
- 不新增執行期依賴（核心仍僅 `PyYAML`）。
- 只有 `mcp_server.py` 可 import `mcp`。
- 不修改、不讀取 `.remember/`、`.scratch/`、`agent-context-home-g4r7` 與使用者本機設定檔。
- 工作暫存放在工作目錄內的 `./.scratch/<任務>/`，不用 `/tmp`。此目錄不屬於 repo 追蹤檔案，已由 `.git/info/exclude` 或既有 `.gitignore` 排除。

**契約 C1：Gate 結果紀錄（`evalkit/gates.py`，M2 定義；M3、M4、M6 沿用同一形狀）**
```json
{"name": "negative_false_injection", "threshold": "== 0",
 "observed": 0, "status": "pass|fail|n/a", "detail": "…"}
```
`n/a` 只用於缺少前置資料時（例如沒有 baseline 就不判 manual recall 下降），且必須帶 `detail` 說明原因。

**契約 C2：`run_eval` 擴充（M2）**
- 簽章：`run_eval(dataset_dir, *, partition, workdir, clock=SYSTEM_CLOCK, modes=("manual",), baseline=None)`。
- `RunReport` 新增欄位（皆有預設值）：`auto: dict | None`、`gates: list[dict]`。
- `modes` 預設 `("manual",)` 時，輸出與現行完全一致，`not_evaluated` 行為不變。
- `modes` 含 `"auto"` 時：
  - 模擬 `run_search(mode="auto", limit=HintConfig.search_limit)` → `eligible_hints` → 與 `prompt._choose` 同規則的挑選（`max_hints`、`max_total_chars`、新 session 無去重）。
  - 輸出每案注入的 `content_group_id` 清單。
  - 計算 `positive_prompt_hit_rate`、`prompt_level_clean_precision`、負例錯誤注入數與 `rank_constraints` 成立率。
- `baseline`：選用，先前 manual 報告 JSON 的路徑，用於「holdout recall 不得下降超過 5pp」判定。缺少時該門檻為 `n/a`，並註明「第一版只建立 baseline」。
- 定義：
  - **正例**：`mode=auto` 且 `expected_content_groups` 非空。
  - **負例**：`mode=auto` 且 `expected_content_groups` 為空。
  - **允許清單**：該案的 `expected_content_groups`（待 Builder 與 spec 8.6 對照確認是否還含 `expected_any_of`，不確定就回報）。

**契約 C3：`scripts/eval.py run` 擴充（M2）**
- 新增 `--modes manual|auto|all`（預設 `manual`）、`--baseline PATH`、`--gates`。
- Exit code：0 = 成功；1 = 錯誤；2 = 評分成功但有 gate 為 `fail`（僅在 `--gates` 時）。

**契約 C4：Shadow 分析（M3）**
- 模組 `evalkit/shadow.py`：`analyze_shadow_dir(shadow_dir: Path) -> ShadowReport`。
- 報告含：
  - 決策分佈、候選統計、延遲摘要（p50／p95）。
  - **D14 可偵測遺失**：`overflow` 標記、壞行計數、未配對 `begin` 計數（以 `invocation_id` 跨檔配對，涵蓋 `begin` 在日期 D 檔、`decision` 在 D+1 檔的情況）。
  - **`undetectable_boundaries`**：固定文字清單，內容取自 M1 併入的 D14 文件，並由測試鎖定。
- CLI：`scripts/shadow_report.py --shadow-dir DIR --format json|md [--out PATH] [--export-negatives PATH] [--fail-on-loss]`。
- Exit code：0 = 成功；1 = 錯誤；2 = 偵測到遺失且帶 `--fail-on-loss`。
- `--export-negatives` 輸出檔權限為 `0600`，預設不含 prompt 原文，除非紀錄本身已記錄。

**契約 C5：Benchmark（M4）**
- 模組 `evalkit/bench.py`，內含自己的 `percentile`（不 import `scripts/`），四套件：

| 套件 | 量測內容 | 對應門檻 |
|---|---|---|
| `hook_no_deadline` | hook 端到端 | p95 ≤ 250ms |
| `hook_deadline` | production 300ms 壓測，runs ≥ 100 | 技術性略過比例 ≤ 1%（排除預期行為） |
| `search_cold` | search 冷啟動 | p50／p95，無門檻 |
| `reader_under_writer` | writer 併發期間 MCP reader 查詢 | p50／p95，無門檻 |

- 「技術性略過」分類：逾時、例外、資源不足才計入；短 prompt、slash command、非 `clean`、無合格候選、功能關閉不計（對照 spec 8.6）。
- CLI：`scripts/bench_latency.py --suite hook|deadline|search|reader|all --runs N --format json|md [--out PATH] [--enforce]`。
- 預設 report-only，帶 `--enforce` 時 `fail` 的 gate 使 exit 2。
- 與 `scripts/bench_sync.py` 互補：不修改它，也不重複量它已涵蓋的 rebuild／reconcile／`index --paths`。
- 報告每個 gate 標明：合成資料量測，不代表真實語料。

**契約 C6：合成環境與驗收腳本（M5、M6）**
- 模組 `evalkit/synthetic.py`（M5）：`build_synthetic_env(root: Path) -> SyntheticEnv`。回傳 `config`、`config_dir`、`local_config_path`、`cases_path`、`state_dir`，皆位於 `root` 內，並完成索引建置。
- `eval/synthetic/cases.yaml`（M5）：提交的合成案例，draft 格式遵循 `eval/schema/cases.schema.md`。
- `scripts/verify_mvp.py`（M6）：依序執行並彙整結果，exit 0 = 全過，1 = 任一步失敗。步驟如下：
  1. pytest 全套（`-W error`）。
  2. 建立合成環境 → freeze。
  3. eval manual、eval auto（`--gates`）。
  4. 產生合成 shadow log → shadow 分析。
  5. 延遲 benchmark。
  6. sync benchmark 的 synthetic 模式。
  7. 路徑洩漏掃描：`git ls-files` 內容不含 `/Users/` 或使用者名稱；非 git 環境退回走訪檔案。
  8. 斷言 `config/sources.local.example.yaml` 解析後的 `auto_hint.mode == "off"`、`log_prompt_text == false`，且 `effective_mode` 預設為 `off`。
- 子步驟不可靜默略過，每步輸出一行 `PASS`／`FAIL`／`REPORT-ONLY`。

## 里程碑清單

### M1: 併入 Plan 4 驗收分支與測試環境

- **目標**：將 `origin/test/plan4-acceptance-tests`（3 個 commit：`162fa22`、`c3c862a`、`896002d`）併入整合分支 `feat/plan4-plan5-mvp`；以 `uv` 建立 `.venv`（3.13，3.14 可取得時另建）；既有與新增測試全數通過。
  - 若併入出現衝突，回報整合者，不自行混合裁決。
  - 時序測試（`test_budget.py`、`test_entry.py`）若因機器負載失敗：先重跑確認，不得放寬門檻；仍失敗則回報整合者。
  - 同時記錄一次基線：以 `git grep` 檢查 `/Users/` 與使用者名稱的既有命中，供 M6 參考，不修改。
- **前置依賴**：無。
- **允許修改檔案**：僅限該 3 個 commit 已觸及的檔案，即 spec 7.5 v3.10 文件、Plan 4 計畫文件的 D20 段、D14 shadow log 遺失界限文件、`tests/hooks/test_entry.py`、`tests/hooks/test_prompt.py`。另有不納入追蹤的本機 `.venv/`。
- **禁止修改檔案**：其餘所有檔案；尤其是 `src/`、`scripts/`、`eval/`、`config/`、`pyproject.toml`。
- **建議 Builder Tier**：`fast`
- **自動化驗收指令**：
  ```
  git merge-base --is-ancestor origin/test/plan4-acceptance-tests HEAD
  uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e '.[dev,mcp]'   # extra 名稱待 Builder 對照 pyproject.toml 確認
  PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error
  # 3.14 若可取得（uv python find 3.14 成功）才執行；否則於報告中明列「3.14 不可用，僅涵蓋 3.13」
  uv venv --python 3.14 .venv314 && PYTHONPATH=src .venv314/bin/python -m pytest tests -q -W error
  ```
- **對應驗收標準**：AC-1

### M2: Auto 模式評估與 spec 8.6 門檻判定

- **目標**：實作契約 C1–C3。
  - **案例與凍結**：
    - `must_not_inject` 於 `freeze` 時由路徑轉為 `content_group_id`（比照 `_to_groups`），並驗證存在性。
    - `auto-hint.yaml` 納入凍結設定。
  - **auto 評分**：`positive_prompt_hit_rate`、`prompt_level_clean_precision`、負例錯誤注入、`rank_constraints`。
  - **門檻判定**：實作 `gates.py` 的 spec 8.6 評分類門檻，輸出可重現的 JSON 與 Markdown 報告。
  - **向後相容**：manual 報告與既有測試契約維持。
  - 先寫測試：為 auto 評分、門檻邊界值（例如 hit rate 恰好 80%、precision 99%）、`not_evaluated` 預設不變補測試，再實作。
  - 同步更新 `tests/evalkit/test_freeze.py` 的 config 檔清單斷言（四檔 → 五檔）與 `eval/schema/cases.schema.md`（`must_not_inject`、`--modes`、gate 語意）。
- **前置依賴**：M1。
- **允許修改檔案**：
  - `src/agent_context/evalkit/run.py`
  - `src/agent_context/evalkit/freeze.py`
  - `src/agent_context/evalkit/cases.py`
  - `src/agent_context/evalkit/__init__.py`
  - `src/agent_context/evalkit/autoeval.py`（新）
  - `src/agent_context/evalkit/gates.py`（新）
  - `scripts/eval.py`
  - `eval/schema/cases.schema.md`
  - `tests/evalkit/test_run.py`
  - `tests/evalkit/test_freeze.py`
  - `tests/evalkit/test_cases.py`
  - `tests/evalkit/test_autoeval.py`（新）
  - `tests/evalkit/test_gates.py`（新）
- **禁止修改檔案**：`src/agent_context/hooks/*`、`src/agent_context/query/*`、`config/*`、`scripts/bench_sync.py`、M3／M4／M5／M6／M7 的允許檔案。
- **建議 Builder Tier**：`high`（涉及評分語意與既有測試契約）
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_run.py tests/evalkit/test_freeze.py tests/evalkit/test_cases.py tests/evalkit/test_autoeval.py tests/evalkit/test_gates.py -q -W error
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error
  PYTHONPATH=src .venv/bin/python -m pytest tests/hooks/test_hook_import_weight.py tests/query/test_import_boundary.py tests/hooks/test_settings.py tests/config -q -W error
  ```
- **對應驗收標準**：AC-2

### M3: Shadow log 分析工具

- **目標**：實作契約 C4。
  - 先讀 M1 併入的 D14 文件與 `hooks/shadowlog.py`、`prompt.py` 的紀錄欄位，據此定義解析欄位。
  - 精確計算三類可偵測遺失（`overflow` 標記、壞行、未配對 `begin`），跨檔以 `invocation_id` 配對。
  - 報告固定列出 D14 無法偵測的遺失邊界，並以測試鎖定文字（避免日後被悄悄刪掉）。
  - 先寫測試，涵蓋：
    - 跨 UTC 午夜配對。
    - `decision` 缺漏。
    - 壞行。
    - `.overflow` 檔存在。
    - 空目錄。
    - 單筆超限裁切（`truncated: true`）。
    - 負例審查匯出的檔案權限。
- **前置依賴**：M1。
- **允許修改檔案**：
  - `src/agent_context/evalkit/shadow.py`（新）
  - `scripts/shadow_report.py`（新）
  - `tests/evalkit/test_shadow.py`（新）
  - `tests/evalkit/test_shadow_report_cli.py`（新）
- **禁止修改檔案**：`src/agent_context/hooks/*`（含 `shadowlog.py`）、`tests/hooks/test_shadowlog.py`（可讀不可改）、`scripts/eval.py`、`evalkit/run.py`／`freeze.py`／`__init__.py`、M2／M4／M5／M6／M7 的允許檔案。
  - 若需要新的讀取 API，一律寫在 `evalkit/shadow.py`，不動 `shadowlog.py`。
- **建議 Builder Tier**：`default`
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_shadow.py tests/evalkit/test_shadow_report_cli.py tests/hooks/test_shadowlog.py -q -W error
  PYTHONPATH=src .venv/bin/python -m pytest tests/hooks/test_hook_import_weight.py -q -W error
  ```
- **對應驗收標準**：AC-3

### M4: 延遲與 Hook Benchmark 工具

- **目標**：實作契約 C5。
  - 先處理 H1、H3：讀 `hooks/entry.py`、`prompt.py`、`cli.py`，決定如何以外部方式量測「不套 300ms 截止」。若確需修改 `hooks/`，停止並回報整合者。
  - 合成資料在 `bench.py` 內自行產生（獨立於 M5，避免相依）。
  - 純函式（percentile、門檻判定、技術性略過分類）有注入樣本的單元測試。
  - 整合測試用小 N（例如 `runs=3`）驗證輸出結構與 exit code，不斷言真實時間值。
  - 測試須涵蓋「略過分類」邊界：短 prompt、slash command、功能關閉不計入技術性略過；逾時、例外計入。
- **前置依賴**：M1。
- **允許修改檔案**：
  - `src/agent_context/evalkit/bench.py`（新）
  - `scripts/bench_latency.py`（新）
  - `tests/evalkit/test_bench.py`（新）
- **禁止修改檔案**：`scripts/bench_sync.py`、`tests/test_bench_sync.py`（可讀不可改）、`src/agent_context/hooks/*`、`src/agent_context/query/*`、`evalkit/run.py`／`freeze.py`／`__init__.py`、`scripts/eval.py`、M2／M3／M5／M6／M7 的允許檔案。
- **建議 Builder Tier**：`high`（外部量測設計、時序與隔離）
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_bench.py tests/test_bench_sync.py -q -W error
  PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite all --runs 5 --format json   # 結構與 exit code 冒煙檢查；--runs 5 僅作冒煙，不代表 ≥100 次的 production 壓測
  PYTHONPATH=src .venv/bin/python scripts/bench_latency.py --suite deadline --runs 100 --format json
  ```
- **對應驗收標準**：AC-4

### M5: 合成評估案例與合成環境輔助模組

- **目標**：實作契約 C6 的前半。
  - 新增 `eval/synthetic/cases.yaml`，涵蓋：
    - manual 與 auto 的正例與負例。
    - `must_not_return`、`must_not_inject`。
    - current／superseded 的 `rank_constraints`。
    - calibration 與 holdout 兩個分區。
  - 必要時新增語料檔，**不修改既有 8 份語料內容**。
  - `evalkit/synthetic.py` 負責在隔離目錄內建立合成 source 設定與索引。
  - 自我驗證測試：在 `tmp_path` 內建立環境 → `freeze` → manual 與 auto 評分。
  - 斷言結果可預期，包含「負例注入 = 0」，並對至少一個刻意設計的案例斷言 gate 為 `fail`，證明門檻不是恆真。
- **前置依賴**：M2。
- **允許修改檔案**：
  - `eval/synthetic/cases.yaml`（新）
  - `eval/synthetic/corpus/` 下的新檔案
  - `eval/synthetic/README.md`（新，選用）
  - `src/agent_context/evalkit/synthetic.py`（新）
  - `tests/evalkit/test_synthetic_cases.py`（新）
- **禁止修改檔案**：`eval/synthetic/corpus/` 既有 8 份檔案的內容、`eval/schema/*`、`evalkit/run.py`／`freeze.py`／`cases.py`／`__init__.py`、`scripts/*`、`src/agent_context/hooks/*`、M2／M3／M4／M6／M7 的允許檔案。
- **建議 Builder Tier**：`default`
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_synthetic_cases.py -q -W error
  PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error
  git grep -nE '/Users/|eason' -- eval/synthetic src/agent_context/evalkit/synthetic.py ; test $? -eq 1   # 無命中才通過
  ```
- **對應驗收標準**：AC-5（案例部分）、AC-2（合成資料上的端到端覆蓋）

### M6: 一鍵自動化驗收腳本

- **目標**：實作契約 C6 的 `verify_mvp.py`。
  - 先寫腳本測試，涵蓋：
    - 各步驟成功與失敗時的 exit code。
    - 某步失敗時不靜默通過。
    - 路徑洩漏掃描對含 `/Users/` 的測試檔會失敗。
    - 對 `auto_hint.mode` 非 `off` 的設定會失敗。
  - 在腳本內執行 pytest 子程序時，必須避免遞迴呼叫自身測試。
  - 路徑洩漏掃描若在既有（M1 之前）檔案發現命中，回報整合者，不修改範圍外檔案。
  - 時序門檻預設 report-only，並在輸出標示；`--strict-latency` 才讓其影響 exit code。
- **前置依賴**：M2、M3、M4、M5。
- **允許修改檔案**：
  - `scripts/verify_mvp.py`（新）
  - `tests/test_verify_mvp.py`（新）
- **禁止修改檔案**：所有 `src/`、`eval/`、`config/`、`docs/`，以及 `scripts/eval.py`、`scripts/shadow_report.py`、`scripts/bench_latency.py`、`scripts/bench_sync.py`。
- **建議 Builder Tier**：`default`
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/test_verify_mvp.py -q -W error
  PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py
  ```
- **對應驗收標準**：AC-5

### M7: Plan 5 交付文件與整體回歸

- **目標**：撰寫 Plan 5 文件，含架構、四個工具的 CLI 用法、自動化驗證方式與結果，以及限制。
  - 限制必須明列：
    - 合成語料通過機制檢查，不代表真實語料可開啟 `auto_hint`。
    - 出貨預設 `auto_hint.mode: "off"` 不變。
    - 負例至少 60 例的 shadow 累積、holdout 的真實 baseline 尚未建立。
    - spec 8.4 現場驗證與 G4 r7 未執行。
    - D14 無法偵測的遺失邊界。
  - 補充 `docs/hosts/claude-code-and-codex.md` 中與評估工具相關的說明。
  - 文件內的結果必須取自本次 M1–M6 實際執行輸出，未執行者標「未驗證」。
  - 以文件內容測試鎖定必要陳述。
  - 完成後跑全套測試與 `verify_mvp.py`，Python 3.13 與（可用時）3.14 各一次。
- **前置依賴**：M6。
- **允許修改檔案**：
  - `docs/superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md`（新）
  - `docs/hosts/claude-code-and-codex.md`
  - `tests/test_plan5_docs.py`（新）
- **禁止修改檔案**：所有 `src/`、`scripts/`、`eval/`、`config/`；spec 檔（`docs/superpowers/specs/*`）；其他既有 plan 文件。
- **建議 Builder Tier**：`default`
- **自動化驗收指令**：
  ```
  PYTHONPATH=src .venv/bin/python -m pytest tests/test_plan5_docs.py -q -W error
  PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error
  PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py
  PYTHONPATH=src .venv314/bin/python -m pytest tests -q -W error   # 僅 M1 確認 3.14 可用時執行
  git grep -nE '/Users/|eason' -- . ':!.remember' ':!.scratch' ; test $? -eq 1
  ```
  `tests/test_plan5_docs.py` 須斷言：文件含 `auto_hint.mode: "off"` 聲明、不含家目錄路徑、列出四個工具的腳本名稱、含「限制」章節與 D14 邊界提示。
- **對應驗收標準**：AC-6、AC-1（整體回歸）

## 平行工作軌與風險控管

**執行順序與平行軌**
```
M1 ──┬── M2 ──┬── M5 ──┐
     ├── M3 ───┼────────┼── M6 ── M7
     └── M4 ───┴────────┘
```
- M1 完成並合併後，M2、M3、M4 可同時在獨立 worktree 進行，三者的允許檔案互不重疊。
- M5 僅依賴 M2，可在 M3、M4 尚未完成時開始。
- M6 需要 M2、M3、M4、M5 全數合併。
- 每個里程碑完成後，由 Codex 唯讀審計通過，再由整合者 squash 合併並跑整合驗證。
- **M2、M3、M4 合併順序**：任意。三者無共用檔案，合併後各跑一次 `tests/evalkit`。

**共用檔案衝突控管**
- `evalkit/__init__.py`、`scripts/eval.py`、`evalkit/run.py`、`evalkit/freeze.py` 只屬於 M2，其他里程碑一律不得修改。
- Shadow 分析另開 `scripts/shadow_report.py`，不加進 `eval.py` 子命令，避免與 M2 衝突。
- M4 與 M5 各自產生合成資料，有少量重複。為避免 M4 依賴 M5，這是刻意取捨，不在本計畫內合併，未來若重複擴大再提案。

**風險與緩解**

| 風險 | 影響 | 緩解 |
|---|---|---|
| `test_run.py` 鎖定 `not_evaluated == ["auto1"]` | M2 改變預設行為會讓既有測試失敗 | `modes` 預設只含 `manual`；auto 為選用；新行為以新測試覆蓋 |
| `test_freeze.py` 鎖定四檔 `config/` | 納入 `auto-hint.yaml` 會破壞斷言 | M2 同步更新該測試，並確認 `_verify_frozen_files` 對新檔雜湊一致 |
| `test_run_touches_nothing_outside_dataset_and_workdir`（audit hook） | auto 模式若讀 repo 的 `config/auto-hint.yaml` 會被擋 | 只讀凍結資料集內的副本（`dataset/config/auto-hint.yaml`），並確認 audit hook 測試對 auto 模式也通過 |
| 無法在不改 `hooks/` 下量「無 300ms 截止」（H1） | M4 可能卡住 | Builder 先驗證可行性；不可行則停止並回報，由整合者決定是否授權最小 test seam |
| Python 3.14 時序波動（`watchdog_sleep` 曾達 55.91ms > 50ms） | `-W error` 全套偶發失敗 | 失敗先重跑確認；不放寬門檻；持續失敗時如實記錄，不宣稱通過 |
| uv 取不到 Python 3.14 | 只能驗證 3.13 | M1 先檢查；取不到依 request 退而涵蓋 3.13，並在 M7 文件與回報中明列 |
| 合成資料時序門檻在不同機器上不穩定 | `verify_mvp.py` 偶發失敗 | 預設 report-only，`--strict-latency` 才強制；**請使用者確認此預設是否可接受** |
| 路徑洩漏掃描命中既有檔案 | M6、M7 無法通過 | M1 先記錄基線；命中範圍外檔案時回報整合者，不擴權修改 |
| 合成案例過於遷就工具而讓 gate 恆真 | 驗收失去意義 | M5 要求至少一個刻意失敗案例，斷言 gate 為 `fail` |
| 把合成語料的通過結果誤解為真實可開啟 | 違反非目標 | M7 文件與 `verify_mvp.py` 輸出都明列限制；`test_plan5_docs.py` 鎖定該聲明 |
| `-W error` 下新檔案引入 ResourceWarning（未關閉的檔案、subprocess） | 全套測試失敗 | 所有 subprocess 與檔案以 context manager 管理；M4 的 subprocess 測試明確 `wait`／`close` |

**需要使用者或整合者決定的事項**
1. `verify_mvp.py` 的時序門檻預設 report-only，是否可接受？（技術上也可預設強制，代價是機器負載時偶發失敗。）
2. M4 若確認需要修改 `hooks/` 才能量無截止 benchmark，是否授權最小 test seam？
3. 合併回 `main` 與刪除遠端分支前，須由整合者詢問使用者確認（request 已要求）。

**驗證責任與狀態**：以上所有驗收指令皆為規劃，**目前均未執行**。各里程碑完成後須附實際輸出，未執行者標「未驗證」。
