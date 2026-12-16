## 1. 審查範圍與依據

已讀完需求規格、160 行里程碑規劃、M4 切片、審查包與反偷懶檢查清單，並完整檢查五個變更檔案及相關呼叫流程。

- 基準 SHA：`c3f549ccd779eb639985e014cbc14d6a25f9990f`
- 受審 SHA：`c83405cece40398e057b9cf986c9ac6621c6584a`
- 基準至受審版本僅變更允許的五個檔案，diff 統計與審查包一致；工作樹乾淨。
- 本輪僅驗收 AC-4 的 M4 部分；匯出與分析功能依 `../tw-p3-p5-token-reliability/milestones.md:101` 留待 M5。

全程未修改檔案或執行 Git 寫入。

## 2. 驗收標準逐項核對

| 項目 | 結果與證據 |
|---|---|
| 單筆上限 8192 bytes、日上限維持 5 MiB | 符合：`src/agent_context/hooks/shadowlog.py:27`、`:28`。 |
| 20 筆長路徑候選、3 筆入選且不截斷 | 測試經真實索引與搜尋，核對候選數、路徑長度、入選數及位元組大小：`tests/hooks/test_prompt.py:613`、`:640`、`:664`、`:697`。既有驗收 log 顯示 249 passed。另以本輪記憶體探針驗證 20 筆候選，編碼後 6493 bytes、未截斷。 |
| 入選候選保留完整七項評分明細 | 符合：直接保留 `r.score_breakdown`，見 `src/agent_context/hooks/prompt.py:205`；測試逐項核對欄位、原始結果及加權總分，見 `tests/hooks/test_prompt.py:672`。 |
| 未入選候選保留識別、拒絕原因及精簡分數 | 符合：`src/agent_context/hooks/prompt.py:210`；欄位驗證見 `tests/hooks/test_prompt.py:687`。 |
| 裁切前統計完整保留 | 統計先於寫入計算，見 `src/agent_context/hooks/prompt.py:100`；裁切僅移除候選及提示文字，見 `src/agent_context/hooks/shadowlog.py:73`。測試見 `tests/hooks/test_prompt.py:699`、`:719` 與 `tests/hooks/test_shadowlog.py:338`。本輪另驗證三階段裁切及統計保留，探針 exit 0。 |
| 非 clean 狀態不搜尋 | `src/agent_context/hooks/prompt.py:236` 在搜尋前處理通知。對 `requested`、`running` 執行本輪探針，搜尋呼叫次數均為 0，exit 0。 |
| 輕量匯入邊界 | 搜尋模組維持延遲匯入：`src/agent_context/hooks/prompt.py:157`。本輪新程序匯入後確認未載入 `query.engine`。 |
| 測試品質與紅燈證據 | 新測試包裝真實搜尋，未替換受測核心。紅燈 XML 顯示失敗發生於 `test_prompt.py:664` 的截斷斷言，非初始化錯誤：`.scratch/ac-runs/94bbfcb1/junit.xml:1`。後續綠燈見 `.scratch/ac-runs/b3536911/junit.xml:1`。 |
| 執行證據與來源有效性 | 已讀既有完整 log：`../tw-p3-p5-token-reliability/logs/m4-r1-verify.log.ceykD5:5`，為 249 passed。本輪收集亦為 249 筆。唯讀 `workflow auditor --report … --local-config …` 實測 exit 0，四份引用來源均有效，無 failures／warnings。 |

## 3. 問題清單

- **[阻塞] 無。** 第一層未發現規格未達、假測試、越界修改或安全缺陷；第二層未發現同時符合重大三條件的問題。
- **[建議]** 在三階段統計保留測試中，增加各階段實際裁切結果的斷言。目前主要驗證統計不變，尚未逐段確認候選如何減少；既有其他測試已覆蓋裁切順序，因此不構成阻塞。見 `tests/hooks/test_shadowlog.py:338`。
- **[建議]** 非 clean 的整合測試可直接斷言搜尋未被呼叫，目前由空候選及通知欄位間接驗證。本輪已另以探針確認呼叫次數為 0。見 `tests/hooks/test_prompt.py:726`。
- **[領域提醒]** 若極端長來源識別使頂層統計本身超過上限，整筆紀錄仍可能被捨棄並寫入診斷訊息；目前沒有任意長路徑皆可保留的保證。見 `src/agent_context/hooks/shadowlog.py:104`、`:113`。

## 4. 未驗證項目與原因

- **完整 249 筆測試未於本輪重跑。** 預設 pytest 捕捉輸出因沙盒無可寫暫存目錄而退出 1；停用捕捉後已成功收集 249 筆。完整測試會建立合成索引、檔案及測試 Git 工作樹，與本次嚴格唯讀限制不符。既有 249 passed 已核閱，與本輪獨立探針結果分開記錄。
- 未重建紅燈歷程或執行檔案變異測試；本輪核對既有紅／綠 XML 與測試斷言，未將回放證據視為完整歷史操作證明。
- M5 匯出／分析、M7 全庫回歸及嚴格延遲驗收不屬本輪範圍。
- 未讀取正式索引內容、凍結評估集或 G4 r7 受保護資料。

審計結論：通過
