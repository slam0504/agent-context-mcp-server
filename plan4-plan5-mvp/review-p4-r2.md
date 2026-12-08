M4 第 2 輪仍需修正：併發量測已能偵測完全沒有重疊的情況，但 p50／p95 仍混入未與 writer 重疊的查詢，無法準確代表寫入期間的 reader 延遲。

**1. 審查範圍與依據**

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p4`
- 受審 SHA：`8e4cbfddd70363624eef1e62ed3faa6e03abf1ae`
- M4 基準 SHA：`3c515260fc119f20c06bc49fc28531894d36b2a8`
- 第 1 輪 SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`
- 依據：指定的 `request.md:31`（AC-4）、`milestones.md:78`（C5）、`milestones.md:196`（M4）、`audit-checklist.md`，以及專案 spec 8.6。
- 已閱讀三個 M4 檔案、第 1 輪報告、修正 diff，以及 hook 入口、MCP 搜尋呼叫與既有 benchmark 測試。

相較 M4 基準，僅新增允許範圍內的 `bench.py`、`bench_latency.py`、`test_bench.py`。未修改既有測試、hooks、query 或依賴設定。審計未修改檔案、未執行 git 寫入；結束時 HEAD 相同，工作樹乾淨。

**2. 驗收標準逐項核對**

以下程式碼路徑皆相對於目標工作目錄；本輪只判定 M4／AC-4。

| 驗收項目 | 結果與證據 |
|---|---|
| 外部方式解除 production 300ms 截止 | 靜態符合。`src/agent_context/evalkit/bench.py:83` 在子程序將截止放寬至 60 秒，再走正式 CLI；未修改 hooks。仍保留安全上限。 |
| 自行建立隔離合成環境 | 靜態符合。`bench.py:351`、`:425`、`:453` 建立設定、語料與索引；`:339` 隔離 HOME、設定及子程序 TMPDIR。整合執行受沙盒限制。 |
| percentile 與門檻判定 | 已實測相關單元測試，涵蓋 nearest-rank、250ms、1%、99／100 次邊界。見 `tests/evalkit/test_bench.py:28`、`:90`。 |
| 預期／技術性略過分類 | 注入樣本測試通過，涵蓋短 prompt、slash command、功能關閉、非 clean、逾時、例外與資源不足。見 `test_bench.py:44`。 |
| 無截止 hook 延遲及執行有效性 | 第 1 輪 B1 的錯誤通過路徑已修正：`bench.py:549` 分離成功樣本與失敗次數，`:190` 在有失敗或無有效樣本時判 fail。新增回歸測試位於 `test_bench.py:308`，但本次未能執行其整合流程。 |
| production 300ms、至少 100 次 | `bench.py:606` 使用正式 hook CLI；`:239` 起處理全數失敗、樣本不足與技術性略過比例。門檻單元測試通過；真實 100 次執行未獨立驗證。 |
| search 冷啟動 p50／p95 | 靜態符合。`bench.py:734` 每次啟動新 CLI 子程序，檢查退出碼與非空結果。實際延遲未驗證。 |
| writer 期間 reader p50／p95 | **未符合，見 B2-R2。** 已新增重疊計數，但統計仍包含非重疊樣本。 |
| JSON／Markdown 與退出碼 | `scripts/bench_latency.py:63` 實作輸出、錯誤 exit 1、`--enforce` 失敗 exit 2；相關唯讀測試通過。真實四套件輸出未完成驗證。 |
| 暫存位置 | 第 1 輪 B3 已靜態修正。`bench.py:905` 明確指定工作目錄內位置，`:909` 傳入 `TemporaryDirectory(dir=...)`；`git check-ignore` 確認該位置已排除追蹤。 |
| 量測邊界與合成限制 | 第 1 輪 S1 已修正。`bench.py:56`、`:886`、`:1000` 明示使用搜尋核心、不含 MCP 傳輸序列化；各 gate 保留合成資料限制。既有 `bench_sync.py` 未修改。 |
| 完整自動化驗收 | 尚未完成。本次可執行部分通過，18 項因暫存目錄建立遭拒而未進入測試本體；另有下列量測問題。 |

未發現刪除或 skip 既有測試、硬編碼案例答案或未實作 stub。新增故障注入測試有具體狀態斷言，但尚缺少「部分重疊」的統計正確性測試。

**3. 問題清單**

**[阻塞] B2-R2：併發延遲統計混入非重疊樣本**

[bench.py:862](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:862) 將所有成功查詢加入延遲樣本；[bench.py:878](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:878) 只另行計算重疊數，未據此篩選統計樣本。有效性判定在 [bench.py:305](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:305) 僅要求至少一筆重疊。

本次以記憶體內替換設定讀取、程序與時鐘，執行實際 `_bench_reader_under_writer()` 的統計路徑，取得：

```text
模擬查詢：100 筆
與 writer 重疊：1 筆，耗時 100ms
未重疊：99 筆，各耗時 1ms

報告 p50：1ms
報告 p95：1ms
reader_under_writer_validity：pass
```

這是**注入樣本的邏輯重現**，不是實際效能數據。它證明目前可把主要由非重疊查詢構成的分位數，呈現為 writer 期間的查詢延遲。

應保留查詢區間與耗時的對應，只用已確認重疊的樣本計算併發 p50／p95；或確保所有納入統計的樣本均重疊。補上部分重疊案例，驗證報告的樣本數與分位數。此問題是第 1 輪 B2 的剩餘部分。

**[建議] S2：保存可對應受審 SHA 的原始執行輸出**

`progress.md:14` 記錄「69 passed、overlapping_reads=5、100 runs p95=188.8ms」，目前取得的是摘要，未取得對應的 pytest 原始輸出與 benchmark JSON。建議提供持久證據位置及受測 SHA，供獨立重核；本報告不將該摘要視為已確認結果。

**4. 實測結果與未驗證項目**

本次使用 Python **3.13.15**，關閉 bytecode、pytest cache 與全域輸出擷取。

- M4 純函式、分類、門檻與 import 檢查：**38 passed、10 deselected**。
- 重跑完整 `test_bench.py` 與 `test_bench_sync.py`：

  ```text
  41 passed, 18 errors
  ```

  18 個 error 均發生於 fixture 建立工作目錄內的 `.audit-readonly-m4-r2` 時，原因為 `PermissionError: Operation not permitted`，不是已確認的產品測試失敗。
- 部分重疊的記憶體內重現：成功，結果如 B2-R2。
- `git diff --check` 通過。Git 另輸出無法建立系統快取的沙盒警告，但有正常回傳 diff、SHA 與狀態結果。

尚未驗證：

- 四套件真實整合輸出、100 次 production deadline 壓測，以及新增故障注入與隔離整合測試：需要可寫的合成工作區，本次嚴格唯讀環境無法完成。
- AC-4 指定的整份 `tests/evalkit`、全套回歸：本輪未執行，不宣稱通過。
- Python 3.14：目標工作目錄沒有 `.venv314`，本次未建立或驗證。
- BDD→TDD 的實際先後順序：成果 commit 與現有摘要不足以證明。

上述限制未以提權繞過。結論依據為已重現的 B2-R2；未將沙盒造成的測試錯誤誤判為產品缺陷。

審計結論：需修正