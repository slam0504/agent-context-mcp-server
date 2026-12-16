## 1. 審查範圍與依據

本輪需修正的是 **AC-3 要求的自動化驗證覆蓋不足**；目前未發現可重現的 `run_get` 語意錯誤。

已讀完指定的需求、160 行里程碑規劃、反偷懶清單、M3 切片及審查包，並核對實際差異、相關呼叫端、快照交易及測試。

受審 HEAD：`fe393888f27b673f9f8b51e217456003ff3fc446`。以 `dbf955a` 為 M3 差異基準，僅變更允許範圍內的三個檔案；工作樹乾淨。全程未修改檔案或執行 Git 寫入。

以下程式路徑相對於目標工作目錄；規劃文件位於相鄰的 `../tw-p3-p5-token-reliability/`。

## 2. 驗收標準逐項核對

- **AC-3：先查目標可見性——靜態符合。**  
  `src/agent_context/query/engine.py:526–539` 先以兩欄主鍵及政策／專案條件查詢，不可見立即回相同的 `not_found`，尚未進行代表排序。

- **AC-3：僅排序同組可見複本——靜態符合。**  
  `src/agent_context/query/engine.py:140–164` 在視窗計算前加入 `content_group_id` 條件；`:541–556` 僅執行一次群組查詢並判定代表文件。

- **AC-3：語意全等——獨立抽驗符合，規定的 repository 測試尚未齊備。**  
  本次以純記憶體 SQLite 對照基準版與受審版，涵蓋 scope、mode、stale、專案及 canonical 組合，816 次完整回應／錯誤比對均一致：成功 144、`not_representative` 256、`not_found` 416。這是合成資料抽驗，不能取代規定的完整自動化矩陣。缺口見第 3 節。

- **Schema 與唯讀交易——符合本次差異邊界。**  
  `src/agent_context/store/schema.py:27` 維持版本 1，該檔未變更。`engine.py:601` 沿用 `read_snapshot`，其單一 `BEGIN`／`ROLLBACK` 邊界見 `src/agent_context/query/snapshot.py:39–67`。

- **測試真實性——未發現刪測試、skip 或核心邏輯 mock。**  
  新增案例透過真實 writer 建立索引，見 `tests/query/test_get.py:494–496`；既有測試未刪改。紅燈紀錄的失敗位於預期 SQL 斷言，而非初始化錯誤，見 `../tw-p3-p5-token-reliability/red-p3.md:28`。

- **執行證據——部分獨立確認。**  
  六個指定測試檔以 `python -B -m pytest -s -p no:cacheprovider … --collect-only -q -W error` 實測 exit 0，收集 167 項。  
  `tests/query/test_get.py::test_get_has_no_parameter_defaults_beyond_search_style` 實測 exit 0，1 passed。  
  既有完整紀錄顯示 167 passed，見 `../tw-p3-p5-token-reliability/logs/m3-r1-verify.log:4`；本次未獨立重跑全部案例。

- **本機記憶引用——查驗通過。**  
  指定唯讀 `workflow auditor --report …/review-pack-m3-r1.md --local-config …` 實測 exit 0；四項引用均有效，無 failures／warnings，亦已記錄於 `context-map.md:36–38`。

## 3. 問題清單

- **[阻塞] 缺少明訂的完整交叉矩陣與全表參考實作比對。**  
  要求見 `../tw-p3-p5-token-reliability/request.md:27`、`milestones.md:80`。現有新增案例在 `tests/query/test_get.py:535–595` 驗證五種不可見情境及固定的代表／複本數結果，沒有逐組對照原全表實作；`:608–669` 補的是 main checkout 與靜態複本案例，也未形成要求的交叉矩陣。既有 `:220–234` 的搜尋比對僅核對單筆 provenance，不能補足此要求。  
  **判定：第一層「規格／AC 未達」**，不需套用第二層重大三條件。請補入可重複執行的參數化矩陣，以固定的舊版全表參考邏輯逐欄比較成功回應及兩類錯誤。本次 816 次獨立抽驗支持程式目前正確，但不是 repository 已具備該驗收保障的證據。

- **[建議] 群組查詢可只回傳代表列。**  
  `src/agent_context/query/engine.py:549–552` 將同組所有列轉成 Python 字典後只使用第一列。可在 SQL 保留完整視窗計數，再篩選 `rn = 1`，降低大量複本時的資料搬移。未證實違反效能門檻，因此不阻塞。

- **[領域提醒] 無新增未決策領域盲點。** 已排除的項目未列為阻塞。

## 4. 未驗證項目與原因

- 完整整合測試需要建立索引、暫存檔及測試用 Git repository，與本次嚴格唯讀限制衝突，未重跑。
- 最初收集測試因 pytest 預設輸出擷取需要暫存檔而 exit 1；改用 `-s` 後收集成功。此環境限制不列為產品測試失敗。
- 紅燈報告已讀取，但其所指 `.scratch/ac-runs/d90c1a32` 不存在，無法複核原始 JUnit／資料來源紀錄或重現歷史執行。
- AC-1、AC-2、AC-4、AC-5 與 M7 全庫／嚴格延遲驗收不屬本輪 M3，未執行；未讀取受保護資料。

審計結論：需修正
