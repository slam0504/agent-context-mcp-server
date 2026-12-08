M5 第 1 輪發現 1 項阻塞：兩個 manual 負例雖列入案例集，但沒有可判定錯誤回傳的約束或斷言，搜尋誤回傳內容時仍可能通過測試。

**1. 審查範圍與依據**

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p5`
- 受審 SHA：`185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`
- 基準 SHA：`1f6179b004f99bc88fa7d8733050e747c9a731ed`
- 依據：[request.md](/Users/eason/.gemini/antigravity-cli/brain/10c3c586-62c0-4476-b018-c5c134270146/scratch/teamwork-run/request.md)、[milestones.md](/Users/eason/.gemini/antigravity-cli/brain/10c3c586-62c0-4476-b018-c5c134270146/scratch/teamwork-run/milestones.md) 的 M5／契約 C6，以及[反偷懶檢查清單](/Users/eason/.gemini/config/skills/teamwork-workflow/references/audit-checklist.md)。
- 核對新增模組、案例、11 份新語料、測試，以及直接依賴的設定載入、freeze、評分與門檻邏輯。未修改檔案或執行 git 寫入；審查前後工作樹均無未提交變更。

**2. 驗收標準逐項核對**

以下程式碼路徑均相對於目標工作目錄。

| M5 驗收項目 | 判定與證據 |
|---|---|
| manual／auto 正負例、calibration／holdout 分區 | **部分符合**。實際載入共 38 例；每分區 manual 正例 3、負例 1，auto 正例 5、負例 10。manual 負例缺少有效驗證，見 B1。 |
| `must_not_return`、`must_not_inject` | **具備**。`cases.yaml:13–14、62–63` 等使用 draft 路徑欄位；`synthetic.py:99–109` 解析路徑，再交由正式 freeze 轉換為 content group。 |
| current／superseded 排序約束 | **具備**。`cases.yaml:15–17、64–66、201–203、251–252`；測試於 `test_synthetic_cases.py:95–96、109–119` 檢查排序結果與 gate。 |
| 保留既有 8 份語料、遵守修改邊界 | **符合**。commit 差異僅新增允許範圍內的 15 個檔案；另逐檔比較既有 8 份語料與基準 commit，bytes 全部相同。 |
| 隔離環境與索引建置 | **程式碼及保存紀錄支持**。`synthetic.py:119–154` 將語料、設定、狀態與案例置於指定 root，呼叫正式 `sync.rebuild`，失敗時明確拋錯；`38–64` 指定合成來源、`mode: off`、不記錄 prompt 原文。 |
| 建環境 → freeze → manual／auto 評分，負例注入為 0 | **保存測試紀錄支持**。`test_synthetic_cases.py:45–133` 執行正式流程並檢查 recall、禁回傳違規、負例注入、precision 與 gates；未使用 mock 取代核心邏輯。完整流程本次未獨立重跑。 |
| 刻意失敗案例證明 gate 非恆真 | **符合測試設計，保存紀錄通過**。`test_synthetic_cases.py:136–189` 新增誤注入與反向排序案例，斷言 gate 為 `fail`，且 CLI 回傳 `2`。 |
| 無本機路徑／使用者名稱外洩 | **本次實測通過**。指定範圍的 `git grep` 無命中；另以停用 bytecode、pytest cache 與輸出擷取的方式執行靜態測試，結果 `1 passed in 0.09s`。 |

已讀取 [Builder 測試紀錄與證據目錄](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p5)，確認：

- `pytest-synthetic-cases.txt:1–8`：同一受審 SHA、Python 3.13.15、`-W error`，記錄 `3 passed`、exit `0`。
- `pytest-evalkit.txt:1–9`：同一受審 SHA，記錄 `101 passed`、exit `0`。
- 兩份 JUnit 均為 failures `0`、errors `0`、skipped `0`，且包含三項新增測試。
- 五份證據檔 SHA-256 均與 [handoff-p5.md:47](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/handoff-p5.md:47) 所列一致。

上述完整測試結果屬於已核對的 Builder 保存證據，不是本次審計重新執行的結果。

**3. 問題清單**

**[阻塞] B1：manual 負例沒有驗證「不應回傳結果」**

位置：

- [cases.yaml:43](/Users/eason/playground/project/agent-context-mcp-server-p5/eval/synthetic/cases.yaml:43)：`cal-manual-neg-absent`
- [cases.yaml:229](/Users/eason/playground/project/agent-context-mcp-server-p5/eval/synthetic/cases.yaml:229)：`hold-manual-neg-boundary`
- [test_synthetic_cases.py:91](/Users/eason/playground/project/agent-context-mcp-server-p5/tests/evalkit/test_synthetic_cases.py:91)：manual 評分斷言

兩個負例都沒有 expected、禁回傳清單或排序約束；新增測試也沒有逐例斷言其搜尋結果為空。既有 `run.py:79–109` 對這類案例的 `hit` 記為 `None`，且不納入正例 recall 分母。

本次以唯讀方式將兩個實際案例交給正式 `_score`，刻意提供 `["unexpected-group"]`，兩者均得到：

```text
hit: None
must_not_return_violations: []
rank_constraints_held: []
```

因此，即使這兩個負例誤回傳內容，目前 manual 的 recall、禁回傳及排序斷言仍不會因此失敗。這是驗證缺口；本次沒有證據顯示真實搜尋已發生該錯誤。

修正應限於 M5：對兩個負例逐例斷言搜尋結果為空，或加入完整禁回傳約束；並確認誤回傳時該斷言會失敗。無須修改 M2 的評分模組。

**[建議] S1：既有語料保留測試可檢查內容**

`test_synthetic_cases.py:192–195` 目前只確認檔案存在，無法偵測內容遭修改。本次已透過基準 commit 比較確認八份內容未變，因此不是當前阻塞；後續可用固定雜湊補強。

未發現刪除、skip 或放寬既有測試、以 mock 繞過核心邏輯、硬編碼評分結果或未實作 stub 的情形。

**4. 未驗證項目與原因**

- **完整 M5 與 evalkit 測試未由本次審計獨立重跑**：一般 pytest 啟動即因無可寫暫存目錄而失敗，訊息為 `No usable temporary directory found`；兩項端到端測試亦必須建立索引、資料集與報告。依嚴格唯讀要求未提升權限或建立測試檔案。此限制不判為產品測試失敗。
- **Python 3.14、全套 `tests/`、M6 一鍵驗收未執行**：本次範圍為 M5，保存證據僅涵蓋 Python 3.13.15；不據此宣稱整體 AC-5 或 MVP 已通過。
- **BDD／TDD 的實際先後順序無法確認**：受審階段只有一個成果 commit，現有紀錄不足以證明先測試後實作。
- 未執行真實語料、付費 host CLI、spec 8.4 或 G4 現場驗證，亦未讀取或修改排除範圍。

審計結論：需修正