M6 第 2 輪的兩項原阻塞已修正，但仍有一項阻塞：預設驗收會把 reader benchmark 的有效性失敗當成僅供參考，最終仍回傳 exit 0。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p6`
- 基準 SHA：`17d9944`
- 受審 SHA：`8d5bb2952a4a82788de9f434bfc2e136ad65fd02`
- 依據：指定 `request.md` 的 AC-5、`milestones.md` 第 94–106 行契約 C6 與第 248–270 行 M6，以及指定反偷懶檢查清單。
- 補充證據：[M6 交接紀錄](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/handoff-p6.md:1)、第 1 輪審計報告及 `evidence/p6/` 第 2 輪結果。

基準至受審版本僅新增 `scripts/verify_mvp.py`、`tests/test_verify_mvp.py`，符合修改邊界。未發現刪改或 skip 既有測試；`git diff --check` 無輸出，工作樹狀態無變更。

本次未修改檔案，亦未執行 git 寫入。

## 2. 驗收標準逐項核對

下表程式碼路徑均相對於目標工作目錄。

| 驗收項目 | 核對結果與證據 |
|---|---|
| 全套 pytest、`-W error`、零 skip | `scripts/verify_mvp.py:182–262` 讀取 JUnit，要求 tests > 0、失敗／錯誤／skip 均為 0。保存結果記載 **2,757 passed**；本次記憶體探針確認 skipped=1 時為 FAIL。原 B2 已修正。 |
| 合成環境 → freeze | `scripts/verify_mvp.py:269–317` 呼叫正式建置與 freeze CLI，檢查 manifest。保存結果為 **38 cases、19 documents**。 |
| manual／auto 評估 | `scripts/verify_mvp.py:320–381` 對 calibration、holdout 各執行 manual 與 auto；auto 帶 `--gates`，非零結束碼判失敗。保存結果四次均成功。 |
| 合成 shadow → analyze | `scripts/verify_mvp.py:384–522` 使用正式寫入及分析介面，檢查跨 UTC 午夜配對與遺失狀態。保存結果為 2 begins、2 decisions、無遺失。 |
| 延遲 benchmark 與 strict 模式 | `scripts/verify_mvp.py:546–670、935` 已檢查必要 suite、數值摘要與 gate；strict 預設 100 次並拒絕 `n/a`。本次探針確認空報告失敗、strict 遇 `n/a` 失敗。但預設模式仍有 B1。 |
| synthetic sync benchmark | `scripts/verify_mvp.py:673–708` 呼叫 synthetic 模式並要求非空報告。保存結果為 **20 files × 3 iterations** 成功。 |
| 路徑洩漏掃描 | `scripts/verify_mvp.py:711–816` 支援 git 清單與非 git 走訪；歷史例外改為檔案路徑加逐行 SHA-256。本次核對 **36/36** 雜湊吻合；歷史檔新增其他使用者路徑的探針結果為 FAIL。原 B1 已修正。 |
| 出貨設定維持 off | `scripts/verify_mvp.py:819–873` 檢查 mode、prompt logging 與預設 effective mode；本次直接呼叫結果為 PASS。非 off／logging 開啟測試見 `tests/test_verify_mvp.py:163–183`。 |
| 各步輸出與整體結束碼 | `scripts/verify_mvp.py:951–969` 彙整八步並輸出狀態；一般失敗測試見 `tests/test_verify_mvp.py:297–336`。reader 有效性失敗未正確傳遞，見 B1。 |
| 避免無限遞迴 | `tests/test_verify_mvp.py:339–395` 的內層驗收將 pytest 目標限定為 `tests/test_smoke.py`，呼叫鏈有終止點。 |
| 合成資料限制聲明 | `scripts/verify_mvp.py:52–55、968` 明列不代表真實語料達開啟門檻，出貨仍為 off。 |
| 自動化測試證據 | 本次成功收集 **28 項測試**。保存 JUnit 為 **28 tests、0 failures、0 errors、0 skipped**。四份 r2 證據 SHA-256 均與交接紀錄一致。 |

保存結果來自[腳本測試 log](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/pytest-verify-mvp-r2.log:1)及[完整驗收 log](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full-r2.log:1)，均標記受審 SHA。這些是本次核對的保存證據，並非本次完整重跑結果。

測試包含真實端到端 smoke，也有針對結束碼、錯誤報告及設定的受控測試；未發現以 mock 取代全部核心流程的情況。

## 3. 問題清單

### [阻塞] B1：reader 有效性失敗仍可使整體驗收通過

位置：[verify_mvp.py:657](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:657)、[verify_mvp.py:665](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:665)、[verify_mvp.py:963](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:963)。

預設模式在 benchmark 程序回傳 0、報告結構完整時，直接回傳 `REPORT-ONLY`，沒有區分時序門檻與量測有效性。

`reader_under_writer_validity` 檢查的是：

```text
errors == 0 and overlapping_reads >= 1
```

其定義見 [bench.py:303](/Users/eason/playground/project/agent-context-mcp-server-p6/src/agent_context/evalkit/bench.py:303)。查詢發生錯誤或沒有任何讀寫重疊，代表量測有效性未達標，並非延遲超標；M6 第 258 行的 report-only 例外僅針對時序門檻。

本次使用保存報告作為結構範本，在記憶體內注入 `errors=1`、`reader_under_writer_validity=fail`，保留必要數值欄位並模擬上游 exit 0。正式判定函式與 `main()` 的結果為：

```text
bench_latency: REPORT-ONLY
reader_under_writer_validity=fail
SUMMARY: PASS (exit_code=0)
```

其他步驟及檔案操作均由記憶體替身控制；這證明失敗判定缺口，不表示保存的實際 benchmark 曾發生 reader 錯誤。

應讓 reader 有效性失敗在預設模式也回傳 `FAIL`、整體 exit 1；僅將規劃允許的時序門檻保留為 report-only，並補上對應回歸測試。

### [建議]

無其他獨立建議。前輪 S1 的 strict 預設樣本數與 `n/a` 處理、S2 的空報告檢查均已有修正。

## 4. 未驗證項目與原因

- **未重跑完整 28 項測試及一鍵驗收**：需要建立 `tmp_path`、合成索引與報告，與嚴格唯讀限制不相容。本次僅執行測試收集、唯讀設定／路徑檢查及記憶體探針。
- **完整全套 JUnit 原始 XML未獨立取得**：2,757 項結果來自保存 log 與 JSON 的 JUnit 彙整；28 項腳本測試另有保存的原始 JUnit XML。
- **Python 3.14、strict 模式實際 100 次壓測未驗證**：本輪保存證據僅涵蓋 Python 3.13.15 預設模式；strict 判定僅以受控輸入核對。
- **BDD → TDD 歷史順序未驗證**：未取得實作前測試失敗的原始紀錄。
- **真實語料、付費 host CLI、G4 r7 與 spec 8.4 現場驗證未執行**：均屬明確非目標。
- 首次探針的 shell heredoc 因暫存檔寫入遭沙盒拒絕；改用 `python -c` 後完成。git 查詢亦出現暫存快取寫入遭拒警告，但仍取得 SHA、diff 與狀態結果；未提升權限。

審計結論：需修正