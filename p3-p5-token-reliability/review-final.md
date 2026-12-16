## 1. 審查範圍與依據

本次未發現阻塞問題；前次缺少完整核准鏈證據的問題已解除。

- 已完整閱讀指定的需求、160 行里程碑規劃、48 行檢查清單及108 行審查包，並核對實作、測試差異與保存結果。
- 基準：`ee05b57`；受審 HEAD：`db49fd5cda8237b8d3428fe1f21ad0fd4c6b797a`。工作樹乾淨。
- 全程未修改檔案、未執行 git 寫入，未存取禁止讀取的受保護目錄。
- 以下程式路徑相對於目標工作目錄；`R` 代表 `/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability`。

## 2. 驗收標準逐項核對

| 驗收項目 | 核對結果與證據 |
|---|---|
| **AC-1：掃描等價性、FD 安全與錯誤處理** | 符合。`src/agent_context/ownership/slug.py:219` 使用 `scandir`，`:225` 明確執行不追蹤符號連結的 stat，`:241` 在 iterator 關閉後才處理遞迴。`tests/ownership/test_slug_scandir.py:257` 驗證不呼叫 `Path.iterdir`、同時開啟數為 1；`:273` 驗證錯誤及 `ownership_complete=False`。抽查跨模組差異，錯誤注入遷移未降低既有斷言。保存通過證據：`R/acceptance-run-final.md:48`。 |
| **AC-2：最多三執行緒、失敗整組撤銷信任** | 符合。`src/agent_context/ownership/resolver.py:301` 保留單層直接執行，`:306` 限制最多三個 worker，`:314` 在全部任務結束後處理錯誤，`:325` 回傳空集合及不可信狀態。測試 `tests/ownership/test_resolver.py:961`、`:1085` 覆蓋併發、收斂與首／中／末層失敗。保存通過證據：`R/acceptance-run-final.md:51`、`:54`。 |
| **AC-3：目標可見性先查、單群組排序** | 符合。`src/agent_context/query/engine.py:531` 先查主鍵及可見性，`:547` 限定群組，再判定代表文件。`tests/query/test_get.py:826` 逐欄比較原全表查詢語意，`:992` 核對組合總數。本次獨立重跑記憶體內交叉矩陣，共 **2,560 組**符合參考結果；連同匯入邊界與三方契約測試，**9 passed、exit 0**。 |
| **AC-4：Shadow 瘦身、完整統計與匯出** | 符合。`src/agent_context/hooks/prompt.py:201` 原樣保留入選評分，`:210` 精簡未入選資料，`:114` 保存截斷前統計。`src/agent_context/hooks/shadowlog.py:64` 保留裁切順序；`src/agent_context/evalkit/shadow.py:227` 優先使用完整統計，`:518` 補齊 `truncated`。20 筆候選、七項評分及同步期間不搜尋的斷言見 `tests/hooks/test_prompt.py:664`、`:678`、`:729`；匯出權限及新舊格式見 `tests/evalkit/test_shadow_report_cli.py:364`。保存通過證據：`R/acceptance-run-final.md:60`、`:63`。 |
| **AC-5：唯讀校準診斷與保留集隔離** | 符合。`scripts/calibration_autohint_diag.py:374` 使用 immutable 唯讀 URI，`:380`、`:384` 設定 PRAGMA，`:389`、`:421` 維持單一讀取交易；`:522` 拒絕非 calibration，`:539`、`:545` 防止輸出破壞凍結集。本次直接唯讀執行 `_run_diagnostics`，**exit 0**：16 筆案例、4 筆漏失，全部檔案雜湊與目錄 `0700`／檔案 `0600` 權限前後相同。CLI 保存通過證據：`R/acceptance-run-final.md:66`。 |
| **AC-6：全庫回歸與嚴格延遲** | 保存結果符合。`R/verify-mvp-strict.json:14` 記錄 **3073 passed，0 failures／errors／skipped**；`:634` 記錄無 deadline p95 **147.302ms**；`:643` 記錄技術性略過 **0/100**；`:672` 無路徑洩漏；`:680` 預設 `off`。八步全部通過及 exit 0 見 `R/logs/m7-r3-verify.log:1` 至 `:10`。 |

另完成以下核對：

- **核准鏈**：本次直接重跑 `ac_trace.py --verify-chain`，輸入本次提供的 v1、v2 核准紀錄，**exit 0，兩版均通過**；保存結果見 `R/verify-chain-final.md:3`。前次阻塞已解除。
- **修改邊界**：基準至 HEAD 的 `config/`、schema、三方契約及指定匯入測試無差異；原生 git 比較 **exit 0**，`git diff --check ee05b57 HEAD` **exit 0**。
- **本機記憶引用**：授權的 `workflow auditor --report R/context-map.md --local-config …` 實測 **exit 0**，六個引用有效，無 failures／warnings。

## 3. 問題清單

- **[阻塞] 無。** 已依雙層規則判定，未發現第一層硬阻塞，亦未發現同時符合重大三條件的未決策缺陷。
- **[建議]** 校準診斷測試可直接追蹤 SQLite 連線 URI、PRAGMA 與交易次數，提高回歸偵測能力。目前 `tests/evalkit/test_calibration_diag.py:188` 主要核對報告旗標；本次另以實作及真實唯讀執行補充查證。
- **[領域提醒]** 真實 calibration 仍僅 **2/6 正例命中**，且缺少人工確認 shadow 負例及過期配對。這些是工具應揭露的啟用缺口，本次通過不代表可開啟 `auto_hint`；依需求的非目標決策，不列為阻塞。

## 4. 未驗證項目與原因

- 未重新執行完整 3073 項測試、嚴格延遲基準及會寫入檔案的 Hook／匯出 CLI；這些流程需要建立測試資料與輸出，違反本次嚴格唯讀限制。完整結果依據已開啟核對的保存紀錄。
- 未執行會修改實作的變異測試。
- 標示「事後回放」的紅燈紀錄僅用於核對失敗內容，未視為歷史 TDD 執行順序的獨立證明。
- 本次凍結集不變檢查證明本次唯讀診斷前後一致，未據此推論所有歷史操作均未修改資料。
- MCP 查驗曾因工具核准介面不可用而取消；後續已透過使用者允許的唯讀 CLI 完成引用查驗。

審計結論：通過