M8 第 1 輪發現 **2 項阻塞問題**：卸載器尚無法確保只刪除本安裝器寫入的 MCP／hooks，AC-6 未完全達成。

**1. 審查範圍與依據**

目標工作目錄為指定的 `subagent-M8-Builder-self-fdb19b54`。本報告內程式路徑皆相對於該目錄。

- 基準 SHA：`097fa8ea5fd56c1653431e2f535fd063c930edc4`
- 受審 SHA：`d143e17dc6e78977faed4dee1436d7c61bbc58d0`
- 已完整閱讀：`request.md`、`milestones.md`、`audit-checklist.md`、`slice-m8.md`、`review-pack-m8-r1.md`。
- 已完整閱讀四個變更檔案，並查閱 MCP remove helper、hooks 安裝端、測試共用工具及驗收規格。
- 實際 diff 僅包含允許的四個檔案；禁止修改的三個檔案未變更。審查前後工作樹乾淨，未執行任何檔案修改或 git 寫入。

**2. 驗收標準逐項核對**

| 項目 | 判定與證據 |
|---|---|
| 確認 hooks 安裝工具無 remove 模式 | 符合。`scripts/apply_claude_hooks.py:24–43` 未提供 remove；M8 新增獨立移除 helper。 |
| 預設只預覽、不寫入 | 程式與既有測試支持。`uninstall.sh:613–615、755–813` 在預覽模式於建立快照前結束；`tests/test_installer_uninstall.py:265–310` 比對檔案樹雜湊與目錄。本次以不存在的隔離 home 執行預覽，exit 0。 |
| `--yes` 只移除安裝器寫入的 MCP／hooks | **未達成**。見阻塞 B1、B2。 |
| 保留其他 server 與自訂 hooks | 一般案例有涵蓋，邊界案例失敗。`tests/test_installer_uninstall.py:350–398` 驗證其他名稱的 server 與不同命令的 hooks；未涵蓋同名 MCP 或另一組設定路徑的同類 hook。 |
| `--purge-config` 必須搭配 `--yes` | 符合。`uninstall.sh:556–558` 拒絕單獨使用；本次實際執行回傳 exit 2，提示須加 `--yes`。 |
| 僅於 purge 時刪除本機設定 | 程式與既有測試支持。`uninstall.sh:916–930`；`tests/test_installer_uninstall.py:426–470` 驗證保留相鄰設定、記憶與 DB。完整寫入流程本次未重跑。 |
| 缺檔、重複卸載維持冪等 | 有對應測試。`tests/test_installer_uninstall.py:404–423、462–470` 比對雜湊、mtime 及不存在的 home；本次另確認缺檔預覽正常。 |
| 前後檔案樹比對、失敗回復 | 已實作相關測試。預覽與錯誤案例見 `:276–310、584–629`；權限失敗及回復見 `:668–776`。本次無法獨立重跑寫入測試。 |
| Bash 3.2、stdlib 與變更邊界 | `/bin/bash` 為 3.2.57；語法及禁用語法檢查通過。新 helper 的 imports 均為 stdlib，未變更核心相依或出貨設定。 |

已讀取原始驗收 log：`logs/m8-r1-verify.log:1–2` 記錄 **11 passed in 45.76s**。這是既有執行證據，並非本次獨立重跑結果。

本次使用 `--collect-only -s -p no:cacheprovider` 成功收集 **11 項測試**，與 log 數量一致。未發現刪改既有測試、skip、未實作 stub 或把移除核心邏輯 mock 掉的情況；Python stub 用於略過環境安裝，卸載測試仍呼叫實際腳本。

**3. 問題清單**

**[阻塞] B1：MCP 僅依名稱刪除，未確認是否由本安裝器寫入。**

- 定位：`uninstall.sh:686–691、862–872`。
- 卸載端只傳入 `--server-name agent-context --remove`，沒有檢查 entry 的 command、args 或安裝歸屬。
- 被呼叫的 `lib/ac_mcp_config.py:669–675` 對任何同名 JSON entry 直接刪除；TOML 路徑亦依名稱處理，見 `:1731–1747`。

對抗查證時，已確認 M2 helper 本來就是通用的依名稱移除工具；問題在 M8 呼叫端沒有加上 AC-6 所要求的刪除範圍限制。

本次以記憶體輸入執行實際 JSON remove 函式，只攔截檔案讀寫。輸入中的同名 entry 執行 `/opt/user-owned/custom-mcp`，結果仍回傳 `removed`，待寫入內容已刪除該 entry。**這是移除邏輯的唯讀反例，未執行磁碟刪除。**

應在刪除前確認安裝歸屬；無法確認時保留並回報，並補上同名但不同 command／args 的保留測試。此項屬第一層「AC 未達／資料誤刪」阻塞。

**[阻塞] B2：hooks 辨識只檢查命令形狀，會刪除使用者另一組設定的 hook。**

- 定位：`lib/ac_hooks_remove.py:200–280、314–318`。
- `--config-dir`、`--local-config` 只需存在且有值即可，未比對目標安裝路徑。
- 呼叫端 `uninstall.sh:719–721、891–899` 也未傳入可供比對的安裝資訊。

本次直接呼叫實際 `remove_installer_hooks()`，輸入為使用者自訂的 SessionStart hook，指向 `/opt/user-ac`、`/opt/user-config`、`/opt/user-sources.yaml`。輸出為：

```text
custom_hook_recognized_as_installer: true
changed: true
after: {}
```

對照安裝端 `lib/installer-steps.sh:240–246`，實際安裝會使用特定 Python、repo 與設定路徑；移除端卻未保留這項區別。既有測試 `tests/test_installer_uninstall.py:879–920` 僅驗證 shell 串接命令會保留，無法攔截此反例。

應依可驗證的安裝資訊精確辨識，保留另一組路徑的自訂 hook，並加入混合案例。此項亦屬第一層「AC 未達／資料誤刪」阻塞。

**[建議] S1：補正審查包的本機記憶引用。**

唯讀 AC auditor 查證回傳 exit 1，兩筆引用皆為 `DOC_NOT_FOUND`：Plan 3 與 MCP server design。`context-map.md` 有記錄 Plan 3，但未記錄審查包引用的 design 文件。應修正來源識別後重新查證；目前只能依已讀取的需求、程式與設定核對相關限制。

雙層判定結果：B1、B2 均直接違反 AC-6，適用第一層硬阻塞；S1 為證據完整性建議，不據此另判產品缺陷。

**4. 未驗證項目與原因**

- **完整 pytest 寫入測試未獨立重跑**：本次唯讀沙盒無可寫暫存目錄。首次測試收集即因 pytest capture 建立暫存檔失敗，exit 1；改用 `-s` 關閉 capture 後成功收集 11 項。此環境失敗不算產品測試失敗。
- **磁碟上的實際誤刪、備份與回復流程未執行**：遵守嚴格唯讀限制；上述反例僅執行記憶體轉換，MCP 案例僅替換 I/O 邊界。
- **變異測試與 TDD 原始失敗原因未驗證**：未修改實作，也未取得原始紅燈 log。已完成案例數與終點斷言的靜態核對。
- **本專案 RAG 裁示完整性未確認**：approved 查詢沒有命中；指定 DB 的 auditor 雖 exit 0，但只核對到 `gas/acceptance` draft，不能據此宣稱本專案所有裁示均已驗證。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入未執行**：不以本次 M8 的局部審計代替 M10 整合驗收或使用者驗收。

審計結論：需修正