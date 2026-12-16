## 1. 審查範圍與依據

本輪發現一項完整性摘要的隱私阻塞，M2 需修正。

- 工作目錄：`/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/wt-m2`。以下程式路徑皆相對於此目錄。
- 比對基準：`bd74aef484c7cb01354b8deb94acec776dedf05a`
- 受審版本：`6bf297017e7f8da4ce1082abcff10b1ddc34a7ab`
- 已讀完指定的需求、221 行規劃、93 行切片、55 行審查包與反偷懶清單，並核對實作、測試及直接相依。
- 七個變更檔案均在允許範圍內；未發現刪除或改弱既有測試、核心邏輯被 mock、未實作佔位符。全程未修改檔案或執行 git 寫入。

## 2. 驗收標準逐項核對

| M2 驗收項目 | 核對結果與證據 |
|---|---|
| AC-4：截斷後重算行號 | 符合。`src/agent_context/query/engine.py:542` 重算 `end_line`，`:549` 重算涵蓋範圍。獨立記憶體 SQLite 實測首行部分文字、恰好換行、第二行部分文字三種情況均通過，程序 exit 0。新增整合測試見 `tests/query/test_get.py:335`。 |
| AC-2：搜尋狀態與全短詞零 SQL | 功能案例符合。`src/agent_context/query/engine.py:100` 計算狀態，`:308` 保留提前回傳。獨立實測四種狀態及全短詞零 SQL 均通過；介面契約差異列於建議。 |
| AC-1：專案與全域完整性摘要 | **未完全符合**。一般專案隔離、來源篩選及 override 排除已有測試，但 Claude slug 別名會略過歸屬衝突，詳見阻塞項。證據：`src/agent_context/query/integrity.py:42`、`tests/query/test_integrity.py:156`。 |
| AC-1：隱藏、跨專案、不存在文件取文一致 | 實作維持相同資格檢查與錯誤：`src/agent_context/query/engine.py:514`。新增測試比較五種情況的完整錯誤碼與訊息，見 `tests/query/test_integrity.py:194`、`:229`；該整合測試本輪未重跑。 |
| 摘要位於 facade、共用唯讀快照 | 符合靜態檢查。摘要在 `src/agent_context/query/engine.py:439` 呼叫，使用同一連線；交易邊界見 `src/agent_context/query/snapshot.py:59`，唯讀設定見 `src/agent_context/store/schema.py:267`。 |
| CLI JSON 相容 | 獨立使用實際 `_dump_json` 序列化四種搜尋狀態均通過，程序 exit 0。入口見 `src/agent_context/cli.py:236`。 |
| 匯入邊界 | 實測：`PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -s -p no:cacheprovider tests/query/test_import_boundary.py -q -W error` exit 0，2 passed。 |
| 既有完整驗收紀錄 | 已讀取 `../tw-p0-p2-token-reliability/logs/m2-r1-verify.log:1`，記載 168 passed；這是既有紀錄，不是本輪完整重跑結果。 |

另以記憶體 SQLite 執行兩個既有摘要單元測試，均通過，程序 exit 0。本機記憶引用檢查 CLI 亦 exit 0，四項引用均有效，無 failures 或 warnings。

## 3. 問題清單

- **[阻塞] Claude slug 別名略過歸屬衝突，向未確認有權查看的專案揭露錯誤統計。**

  證據：`src/agent_context/query/integrity.py:42` 在別名存在時立即回傳，因而略過 `:58` 的衝突檢查。既有解析規則明定別名不得覆蓋相反證據，見 `src/agent_context/ownership/resolver.py:172`；對應測試見 `tests/ownership/test_resolver.py:87`。

  獨立對抗實測在記憶體 SQLite 建立同一 slug 的衝突文件及一筆 `too_large`：無別名時摘要為 `count=0`；加入指向專案 A 的別名後，A 的 `scope="default", mode="auto"` 查詢得到 `count=1`。要求衝突仍不可見的斷言失敗，程序 exit 1。

  此為第一層「隱私／可見範圍驗收未達」，不以第二層重大三條件取代判定。現有測試分別涵蓋別名與衝突，未涵蓋兩者同時存在。修正須保留衝突時預設拒絕的行為，並補上交叉案例；不能只移動提前回傳，仍須處理沒有成功收錄文件可供佐證的情況。

- **[建議] 統一 `query_status` 契約。**

  `../tw-p0-p2-token-reliability/slice-m2.md:11` 定義三個值並另設無命中訊號，但 `src/agent_context/query/engine.py:82` 定義四個值。切片 `:60` 又明列 `no_match`，依據本身存在歧義，因此不另列阻塞；應於 M4 串接前統一型別、文件與測試。

- **[領域提醒]** 無額外未決策項目。未將需求已排除的上限調整、正式索引寫入或 P3–P5 列為阻塞。

## 4. 未驗證項目與原因

- 未完整重跑 168 項測試：測試 fixture 需要建立檔案、索引及測試 Git repository，不符合本次嚴格唯讀限制。
- 初次 pytest 因輸出擷取需要暫存檔，在啟動階段 exit 1；改用 `-s` 後匯入邊界測試通過。此環境失敗不列為產品缺陷。
- 未重現歷史 TDD 紅燈：提交順序不能證明當時失敗發生於目標斷言，指定資料未提供該原始輸出。
- doctor、MCP 最終回應、凍結集 recall／截斷率及全庫 MVP 驗收分屬後續里程碑，本輪未驗證，也不宣稱完整 AC-1、AC-4 已完成。
- Git 唯讀查詢有系統快取建立遭拒警告，但成功取得版本、diff 與空白工作樹狀態；未提升權限。

審計結論：需修正
