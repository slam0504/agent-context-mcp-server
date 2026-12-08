M6 第 1 輪審計發現兩項阻塞問題：路徑掃描對歷史檔案的豁免過廣，以及 pytest 步驟未落實零 skip 要求。保存的成功執行證據完整，但不足以排除這兩項缺口。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p6`
- 基準 SHA：`17d9944`
- 受審 SHA：`ae4343d5c47d8853f474dad09b38936344bd5665`
- 需求：指定 `request.md`，重點為第 21–25 行及 AC-5（第 32 行）。
- 規劃：指定 `milestones.md`，重點為共用規範、C6（第 94–106 行）及 M6（第 248–270 行）。
- 檢查清單：指定 `audit-checklist.md` 全文。
- 補充證據：[M6 交接紀錄](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/handoff-p6.md:1)、`evidence/p6/` 的 log、JSON 與 JUnit。

本次 diff 僅新增 `scripts/verify_mvp.py`、`tests/test_verify_mvp.py`，符合 M6 檔案邊界；未發現刪除、修改或 skip 既有測試。`git diff --check` 無輸出，工作樹狀態無變更。

本次未修改任何檔案，亦未執行 git 寫入。

## 2. 驗收標準逐項核對

下表程式碼路徑均相對於受審工作目錄。

| 驗收項目 | 結果與證據 |
|---|---|
| 執行全套 pytest，使用 `-W error` | `scripts/verify_mvp.py:110–127` 已實作。保存 log 記錄 **2750 passed**，但未檢查 skip，見 B2。 |
| 合成環境 → freeze | `scripts/verify_mvp.py:130–178` 呼叫正式合成環境建置及 freeze CLI，檢查 manifest。保存結果為 **38 cases、19 documents**。 |
| manual／auto 評估 | `scripts/verify_mvp.py:181–242` 對 calibration、holdout 各執行 manual 與 auto；auto 帶 `--gates`，非零結束碼判失敗。保存結果四次均成功。 |
| 合成 shadow → analyze | `scripts/verify_mvp.py:245–383` 使用正式寫入與分析介面，檢查跨 UTC 午夜配對、begin／decision 數量及遺失狀態。保存結果符合。 |
| 延遲 benchmark、report-only／strict | `scripts/verify_mvp.py:403–480` 已實作兩種模式；`tests/test_verify_mvp.py:227–275` 涵蓋門檻失敗與程序錯誤。保存執行為 `REPORT-ONLY`；deadline 僅 5 次，該門檻為 `n/a`，見 S1。 |
| synthetic sync benchmark | `scripts/verify_mvp.py:483–518` 呼叫 synthetic 模式，檢查非空報告。保存結果為 **20 files × 3 iterations** 成功。 |
| 路徑洩漏掃描 | `scripts/verify_mvp.py:521–623` 支援 git 清單與非 git 走訪。但歷史檔案豁免會放過新增洩漏，見 B1。 |
| 出貨設定維持 off | `scripts/verify_mvp.py:626–680` 檢查 mode、prompt logging 及預設 effective mode。本次直接呼叫正式檢查函式，結果為 **PASS**；非 off／logging 開啟案例見 `tests/test_verify_mvp.py:163–183`。 |
| 任一步失敗回傳 exit 1，各步明示結果 | `scripts/verify_mvp.py:757–775` 彙整 FAIL；`tests/test_verify_mvp.py:278–317` 涵蓋各步失敗的總結束碼與輸出順序。 |
| 避免無限遞迴驗證 | smoke test 明確改以 `tests/test_smoke.py` 為內層 pytest 目標（`tests/test_verify_mvp.py:320–345`），呼叫鏈有終止點。 |
| 合成資料限制聲明 | `scripts/verify_mvp.py:47–50、774` 明列不代表真實語料達開啟門檻，且出貨仍為 off。 |
| 自動化測試與執行證據 | 本次成功收集 **21 tests**。保存 JUnit 記錄 **21 tests、0 failures、0 errors、0 skipped**；保存一鍵驗證記錄 exit 0。四份證據 SHA-256 均與交接第 34–37 行一致。 |
| BDD → TDD 先後順序 | 現有提交與成功結果不足以獨立確認「先失敗再實作」的歷史順序，列為未驗證。 |

保存執行結果可追溯至[單元測試 log](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/pytest-verify-mvp.log:1)與[完整驗證 log](/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p6/verify-mvp-full.log:1)。兩者均標記受審 SHA；這些是本次讀取並核對的保存證據，並非本次重跑結果。

## 3. 問題清單

### [阻塞] B1：歷史檔案整份豁免，會放過新增的真實路徑

位置：[verify_mvp.py:597](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:597)、[verify_mvp.py:603](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:603)。

交接第 8–11 行記載整合者允許排除既有歷史路徑；目前實作卻依檔名停用整份檔案的非佔位符 `/Users/` 檢查。這會連未來新增的其他使用者路徑一起豁免。

本次以記憶體檔案替身呼叫正式掃描函式，指定目前家目錄為 `/Users/current-user`：

| 檔案及內容 | 實測結果 |
|---|---|
| `new.py`：`/Users/alice/secret` | FAIL |
| `tests/adapters/test_codex.py`：`/Users/alice/NEW_SECRET` | **PASS** |

第二例是新增的真實路徑，不是既有歷史命中；目前的家目錄與使用者名稱檢查也抓不到其他人的路徑。

應將豁免限制在核定的既有命中內容，新增或變更的非佔位符路徑仍須失敗，並補上對應回歸測試。

### [阻塞] B2：pytest 有 skip 仍會被判定為 PASS

位置：[verify_mvp.py:115](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:115)。

需求第 21 行與規劃第 35 行要求零 skip；目前僅以 pytest 結束碼為判準，而 pytest 含 skipped tests 時仍可回傳 0。

本次以受控子程序結果呼叫正式 `step_pytest`：

```text
returncode=0
stdout="1 passed, 1 skipped in 0.01s"
結果：PASS
```

保存的本輪執行沒有 skip，但腳本尚未把這項要求變成可重複執行的驗收條件。應檢查 pytest 的結構化測試結果，並加入「含 skip 時整體 exit 1」的測試。

### [建議] S1：預設驗證未取得 deadline 門檻所需樣本

位置：[verify_mvp.py:718](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:718)、[verify_mvp.py:452](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:452)。

預設只執行 5 次，保存報告的 `hook_deadline_technical_skip_rate` 因不足 100 次而為 `n/a`。目前 strict 模式也只拒絕 `fail`，不要求必要門檻已完成判定。

建議預設取得至少 100 次樣本，或明確定義 strict 模式遇到必要門檻 `n/a` 的處理方式。現有成功結果不能用來宣稱 production deadline 門檻已通過。

### [建議] S2：benchmark JSON 結構檢查可接受空報告

位置：[verify_mvp.py:434](/Users/eason/playground/project/agent-context-mcp-server-p6/scripts/verify_mvp.py:434)。

本次受控探針提供 exit 0 與 `{"suites": {}, "gates": []}`，strict 模式仍回傳 PASS。建議確認必要 suite、gate 及量測欄位存在，避免上游輸出退化時產生錯誤成功結果。

## 4. 未驗證項目與原因

- **未重跑完整 21 項測試及一鍵驗證**：測試需要 `tmp_path`，腳本需要建立合成環境、索引與報告；與本次嚴格唯讀限制不相容。
- **首次 pytest 收集失敗**：預設輸出擷取需要暫存檔，沙盒回報 `No usable temporary directory`，並伴隨清理時的 `ResourceWarning`。改用 `-s -p no:cacheprovider` 且停用 bytecode 後，成功收集 21 項；收集成功不等於測試通過。
- **Python 3.14、strict latency 真實執行與 ≥100 次 deadline 壓測未驗證**：保存的 M6 證據僅涵蓋 Python 3.13.15 預設模式。
- **BDD／TDD 歷史順序未驗證**：未取得可證明先行失敗的原始紀錄。
- **真實語料、付費 host CLI、G4 r7 與 spec 8.4 現場驗證未執行**：屬明確非目標。
- git 讀取曾出現 `xcrun` 暫存快取寫入遭拒警告，但 SHA、diff 與狀態查詢仍取得結果；未提升權限執行。

審計結論：需修正