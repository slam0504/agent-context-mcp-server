## 1. 審查範圍與依據

本輪未發現 M8 程式功能缺陷，但審查包有一筆本機記憶引用未通過必要的唯讀驗證，依第一層硬阻塞規則判定需修正。

- 基準 SHA：`89dbed0b999ff8a16b4e7c5736cc5d969f507538`
- 受審 SHA：`47631f443221ec0bb032a46dc1b732dc1698c105`
- 已讀需求、381 行里程碑規劃、切片、審查包與反偷懶清單，以及三個變更檔案全文、Domain 相關介面與呼叫端。
- 本文程式路徑相對於目標工作目錄；審計文件路徑相對於本次 `tw-loop-hardening` 執行目錄。
- 全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| 同次 CLI 執行僅讀庫一次 | 符合。`cli.py:210` 讀取後於 `cli.py:217` 注入結果；`use_case.py:461–468` 在已有結果時不再讀庫。新增計數包裝仍呼叫真實 SQLite reader，沒有 mock 核心邏輯：`tests/test_memory_lifecycle.py:1303–1310`。 |
| 行為與輸出不變 | 符合本次實測範圍。以 `git show 89dbed0:<path>` 載入舊版程式，在記憶體中比較六種情境：DB 存在、未指定、DB 缺失、完整評測、低於門檻、空樣本。逐位元組輸出與退出碼皆一致，每次 reader 呼叫數均為 1；實測 Python `-B -W error -c …` exit 0。 |
| 測試能攔截重複讀取 | 符合。計數斷言位於 `tests/test_memory_lifecycle.py:1356`、`:1398`、`:1428`。另以記憶體內替換移除預載結果，實測呼叫數變為 2，確認計數能辨識回歸；exit 0。 |
| 保留既有呼叫方式與降級行為 | 符合。新增參數為可選 keyword-only 參數；舊呼叫、無 RAG 與預載結果相等性均有斷言：`use_case.py:450–475`、`tests/test_memory_lifecycle.py:1454–1481`。 |
| 明確輸出布林 `rag_available` | 符合。`use_case.py:651`；正反情境型別斷言位於 `tests/test_memory_lifecycle.py:1359–1360`、`:1430–1431`。 |
| Domain 與唯讀邊界 | 符合本輪變更範圍。Domain 相對基準未變；仍接收純資料，見 `domain.py:1219–1269`。SQLite 保留 `mode=ro`、`query_only=ON` 及關閉連線：`use_case.py:330–335`、`:423–425`。六情境執行後 fixture 雜湊未變。 |
| 無刪改既有測試或越界修改 | 符合。AST 比較確認原有 18 項測試函式完全保留，新增 2 項；實測 exit 0。`git diff 89dbed0 --stat` 僅列三個允許檔案；工作樹無未提交或未追蹤檔案。 |
| `-W error` 驗收 | 本次獨立重跑免寫檔子集：`pytest -p no:cacheprovider --capture=sys tests/test_memory_lifecycle.py -q -W error -k …`，exit 0，**11 passed、9 deselected**。另已讀完整既有紀錄：`logs/m8-r1-verify.log:1–2` 為 **20 passed**；不將該紀錄冒稱本次完整重跑。 |
| 約束來源有效性 | RAG Auditor exit 0；`aal-001`、`aal-004` 的 `rag_verify` 均為 approved、effective、source_verified，無來源雜湊不符。本機記憶 Auditor exit 1，詳見阻塞項目。 |

AC-4 的其他部分分屬 M9、M11；本輪沒有將其視為 M8 尚未完成的功能。

## 3. 問題清單

- **[阻塞] B1：審查包的一筆本機記憶引用未通過必要驗證。**  
  定位：`review-pack-m8-r1.md:46`，引用 `claude-auto-memory/-Users-eason-playground/memory/review-loop-tool.md`；該引用也記錄於 `context-map.md:127`。

  證據：依提供的執行器、設定目錄與 local config 執行  
  `python -B -m agent_context.cli workflow auditor --report <本次 review-pack-m8-r1.md> --config-dir <提供的設定目錄> --local-config <提供的本機設定>` **exit 1**，回報該文件 `DOC_NOT_FOUND`；另兩筆 approved-memory 引用驗證成功。

  對抗查證結果：原始文件確實存在，且第 10–12 行支持審查包敘述，因此**不能推論引用內容錯誤或原檔不存在**；目前失敗的是指定唯讀介面的引用解析／可見性驗證。依清單「自動化驗證失敗」屬第一層硬阻塞。需釐清引用對應並讓同一驗證通過；此發現不要求修改 M8 功能程式碼。

- **[建議]** 保留可定位的 TDD 紅燈紀錄。本次材料足以確認測試具有回歸辨識能力，但未找到能證明「先紅後綠」執行順序的紀錄，不能據此宣稱已核實歷史順序。

- **[領域提醒]** 無新增項目。未發現符合第二層重大三條件的其他問題。

## 4. 未驗證項目與原因

- 完整 20 項測試未於本次重新執行：其中 9 項需要建立或修改暫存 fixture，與本次嚴格唯讀限制衝突；未要求提升寫入權限。
- 新增 CLI 測試中的動態 W004 fixture 情境未獨立重跑；已讀斷言，並讀取既有完整通過紀錄。
- TDD 首次失敗是否發生於目標斷言、實際先後順序：缺少歷史執行證據。
- 本機記憶引用驗證失敗的根因尚未確認；未執行 rebuild、reconcile、index 或修改全域設定。
- M9、M11 與跨倉最終回歸不屬本輪審計範圍。

審計結論：需修正