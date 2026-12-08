M7 第 1 輪需修正：文件與修改範圍大致符合要求，但尚缺 Python 3.14 完整一鍵驗收證據，另有一處暫存檔位置的文件敘述與程式碼不符。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p7`
- 基準 SHA：`a0580f57cbb77d2e6924095a79ebb98b214659fc`
- 受審 SHA：`eac117f8e9afc7f1c98bcfe4f445b7635f136015`
- 依據：指定的 `request.md`（AC-6、AC-1 整體回歸）、[milestones.md:272–301](/Users/eason/.gemini/antigravity-cli/brain/10c3c586-62c0-4476-b018-c5c134270146/scratch/teamwork-run/milestones.md:272)、反偷懶檢查清單，以及 M7 交接紀錄與保存證據。
- 套用 `teamwork-workflow`、`git-branch-workflow` 的獨立唯讀審查規則。

基準至受審版本只變更三個允許檔案：Plan 5 文件、host 文件、文件測試。未修改既有測試或範圍外程式碼；`git diff --check` 無問題，工作樹狀態查詢為空。全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

以下程式碼路徑均相對於目標工作目錄。「保存結果」表示本次讀取並核對既有證據，不代表本次完整重跑。

| 驗收項目 | 結果與證據 |
|---|---|
| 架構、工具分工與 CLI 用法 | **大致符合。** Plan 5 文件第 25–193 行涵蓋架構、四支工具及一鍵驗收腳本、參數與結束碼；另有下述暫存位置敘述錯誤。 |
| 補充 host 文件 | **符合。** `docs/hosts/claude-code-and-codex.md:152–162` 新增工具說明、文件連結及使用者核定條件，保留原有限制。 |
| 合成資料不代表真實語料可開啟 | **符合。** Plan 5 文件第 253 行明確聲明。 |
| 出貨預設維持 off | **符合。** 文件第 254 行；本次直接執行 `step_auto_hint_default_off` 得到 PASS：mode=`off`、logging=`False`、effective mode=`off`。 |
| 60 個 shadow 負例與真實 holdout baseline 尚未建立 | **符合。** 文件第 255 行明列。 |
| spec 8.4、G4 r7 尚未執行 | **符合。** 文件第 256 行標示未驗證、未執行。 |
| D14 無法偵測的遺失邊界 | **符合。** 文件第 257 行列出未寫成 begin、超過保留天數刪除，並禁止將紀錄數當成實際呼叫數。 |
| M1–M6 結果來自實際輸出 | **主要數值吻合。** 原始 JUnit 核對 M1 兩版本各 2,636 項、M2 84／171 項、M3 36 項、M4 70 項、M5 102 項、M6 腳本測試 36 項，均無 failures／errors／skipped。M4 JSON 確認 p95=`295.632 ms` 的失敗與 100 次 deadline 壓測結果，文件未隱藏該次效能失敗。 |
| 文件內容測試 | **符合。** `tests/test_plan5_docs.py:62–182` 檢查腳本、參數、限制、預設與敏感路徑。本次在 Python 3.13、3.14 各重跑，均為 **5 passed**。 |
| Python 3.13 整體回歸、一鍵驗收 | **保存證據符合。** `evidence/p7/verify-mvp-py313.log:1–15` 綁定受審 SHA，記錄 **2,770 passed**、零 failures／errors／skipped；八步皆執行，延遲為 REPORT-ONLY，整體 exit 0。 |
| Python 3.14 整體回歸 | **保存證據符合，但有首次失敗。** 首次為 **1 failed、2,769 passed**；完整重跑為 **2,770 passed**，原始 JUnit 確認零 failures／errors／skipped。首次失敗紀錄有保留，不能認定原因已查明。 |
| Python 3.14 一鍵驗收 | **未達充分證據，見阻塞 B1。** 交接與證據僅涵蓋完整 pytest。 |
| 路徑洩漏檢查 | **依既核定掃描規則通過。** 本次直接呼叫掃描，249 個檔案、零命中。此規則保留 M6 已核定的匿名範例及歷史逐行雜湊例外，不能等同原始字面 `git grep` 完全無命中。 |
| 修改邊界與反偷懶檢查 | **符合。** 未刪改既有測試，新增測試無 skip／xfail 或 mock；未發現未實作佔位內容。 |

[M7 交接紀錄](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/handoff-p7.md:67)列出的七份證據，檔案大小與 SHA-256 均經本次重新計算，全部吻合。

## 3. 問題清單

### [阻塞] B1：缺少 Python 3.14 完整一鍵驗收證據

- **要求：** `milestones.md:284` 明定全套測試與 `verify_mvp.py` 在 Python 3.13、可用時的 3.14 各執行一次。
- **現況：** [handoff-p7.md:41–59](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/handoff-p7.md:41)只有 Python 3.13 一鍵驗收，以及 Python 3.14 全套 pytest。Plan 5 文件第 234–247 行也只列這些指令，卻於第 3、21 行宣稱完成 M7 與雙版本完整回歸驗收。
- **影響：** 無法據此確認 Python 3.14 的完整八步流程。
- **修正：** 在受審版本以 Python 3.14 執行完整 `verify_mvp.py`，保存 SHA、版本、輸出及結束碼，再同步文件與交接紀錄。規劃的指令區塊雖只列 3.14 pytest，但未撤銷第 284 行的明確目標，本次依該目標核對。

### [阻塞] B2：文件錯誤保證所有暫存都位於 repo 內

- **位置：** [Plan 5 文件第 166 行](/Users/eason/playground/project/agent-context-mcp-server-p7/docs/superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md:166)。
- **現況：** 文件宣稱全部暫存皆位於 `.scratch/verify-mvp/run-*`，不使用系統暫存。實際上，[scripts/verify_mvp.py:1004–1008](/Users/eason/playground/project/agent-context-mcp-server-p7/scripts/verify_mvp.py:1004)刻意讓 pytest 繼承外部暫存環境；`_subprocess_env(..., None)` 不覆寫 `TMPDIR`（第 138–146 行）。
- **影響：** 文件對檔案寫入位置的保證超過實作。
- **修正：** 限縮為腳本建立的合成驗收工作區，明列 pytest 暫存由其環境／fixture 管理。此項可只修文件，不必修改 M7 範圍外程式碼。

### [建議]

- 文件測試第 110–111 行以全文出現「不宣稱」即可通過，無法精確驗證效能限制聲明；可限定相關章節與必要語意。
- Plan 5 文件可簡述 Python 3.14 首次失敗及完整重跑結果，讓讀者直接看到尚未釐清的回歸風險，而不必另查交接紀錄。

## 4. 未驗證項目與原因

- **未在本次完整重跑全套 pytest 或 `verify_mvp.py`：** 需要寫入暫存、索引與報告，與嚴格唯讀限制不相容；未要求提升權限。
- **首次文件測試啟動失敗：** pytest 預設輸出擷取需建立暫存檔，遭沙盒拒絕；改用 `-s -p no:cacheprovider` 並關閉 bytecode 寫入後，兩版本均實際通過。
- **Python 3.13 全套原始 JUnit XML：** 保存證據提供 log／JSON 中的 JUnit 彙整，未取得該次完整原始 XML。
- **Python 3.14 首次失敗原因：** 已讀取失敗紀錄，未獨立重現；後續通過不代表原因已排除。
- **BDD → TDD 歷史順序：** 只有交接敘述，未取得先失敗後實作的原始執行證據。
- **strict latency 整合壓測、真實語料、60 個確認負例、真實 baseline、spec 8.4 與 G4 r7：** 本次未執行；文件已揭露，後幾項亦屬明確非目標。
- git 唯讀查詢出現系統暫存快取遭拒警告，但仍取得 SHA、diff 與狀態結果；未提升權限。

審計結論：需修正