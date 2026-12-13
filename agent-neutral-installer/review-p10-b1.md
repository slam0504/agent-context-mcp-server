自訂 `--config-dir` 的卸載修正已有程式碼與唯讀實測支持；但前輪完整 BDD 驗收失敗仍未解除，依本次第一層硬阻塞規則，結論為需修正。

**1. 審查範圍與依據**

受審工作目錄為使用者指定的 `subagent-M10-B1-Fix-Builder-self-075a843d`。以下相對路徑均以此目錄為根。

- 基準 SHA：`8133da9834ed1ec781cd3a46d4ed655de4f4c2d5`
- 受審 SHA：`77a102bc199ac8f1b32ca7e66a06467542b50fc6`，與實際 HEAD 相符。
- 已讀完指定的 request、352 行 milestones、反偷懶檢查清單、review pack 與前輪 audit-final。
- 本輪僅審指定 diff 的四個檔案及直接相關路徑；前輪硬阻塞另作必要查證，未重新展開其他里程碑。
- 全程未修改檔案、未執行 git 寫入。前後 `git status --porcelain --untracked-files=all` 均無變更輸出。

**2. 驗收標準逐項核對**

| 核對項目 | 結果與證據 |
|---|---|
| 自訂設定目錄可明確傳入 | `uninstall.sh:743`、`:784` 支援兩種參數語法；`:858` 驗證路徑並保留原預設值。本輪實測八種無效輸入，均 exit 2 且 stderr 非空。 |
| MCP 所有權依指定目錄判定 | `uninstall.sh:227`、`:336`、`:366`、`:1004` 將目錄傳入真正的所有權判定。本輪從原始碼擷取函式，在記憶體內驗證自訂／預設目錄相符及交叉不相符，全部通過。 |
| hooks 預檢與移除使用相同目錄 | `uninstall.sh:1059`、`:1245` 均傳入 `$config_dir`。本輪呼叫真正的 `remove_installer_hooks`，確認移除自訂目錄項目、保留另外兩個目錄的項目，通過。 |
| AC-6：預設預覽不改檔 | `uninstall.sh:931`、`:1095` 保留寫入條件與預覽分支。新增測試在 `tests/test_installer_uninstall.py:2474` 比較預覽前後雜湊；完整寫檔測試本輪未重跑。 |
| AC-6：只移除對應 MCP／hooks，保留其他設定 | 新增測試 `:2485` 驗證省略參數時保留自訂安裝；`:2531` 起檢查三個 Agent 的其他 server；`:2558` 起檢查使用者及其他目錄 hooks。核心判定另有上述唯讀實測支持。 |
| AC-6：purge 必須搭配 `--yes` | `uninstall.sh:824` 仍於預檢前拒絕；`:1271` 才進入實際刪除。此路徑未被 diff 修改。 |
| AC-6：重跑冪等 | 新增測試 `tests/test_installer_uninstall.py:2567` 比較雜湊、目錄與 mtime；本輪未重跑該整合測試。 |
| 文件與實際旗標一致 | `README.md:148`、`docs/hosts/README.md:111` 已補充。實際 `--help` 包含旗標；文件測試本輪 **1 passed，exit 0**。 |
| 修改邊界與反偷懶檢查 | diff 僅含明確受審四檔，沒有修改禁止的實作檔。既有測試僅新增缺值旗標案例，另新增完整測試，未刪除或放寬斷言。Python stub 用於略過環境建立；MCP／hooks 核心仍走真正 helper，未發現 mock 取代受審邏輯。 |
| AC-7：完整驗收全數通過 | **仍未成立，見阻塞 B2。** AC-1～AC-5 非本輪修正內容，不重新作全面通過判定。 |

本輪另實測：

- 逐檔 `/bin/bash -n` 與禁用語法檢查：exit 0；Bash 為 **3.2.57**。
- `git diff --check 8133da9834ed1ec781cd3a46d4ed655de4f4c2d5 HEAD`：exit 0。
- 文件測試使用 `-s -p no:cacheprovider`：**1 passed in 0.09s**。
- 審查包所載 **40 passed** 為提交方執行紀錄，未當成本輪獨立重跑結果。

**3. 問題清單**

**[阻塞] B2：完整 BDD 驗收失敗仍未解除。**

已直接查閱[原始驗收報告第 5 行](/Users/eason/playground/project/agent-context-mcp-server-records/agent-neutral-installer/acceptance-run-final.md:5)，結論仍為「不通過」；第 27–45 行記錄紅燈 commit 缺少有效 `Phase` trailer，第 49 行記錄沒有核准例外。

對抗查證取得一致證據：

- `git show -s --format=%B 27760be1390fda446ddfa24cf715594b9b3af471` 的實際訊息沒有 `Phase` trailer。
- [ac_trace.py:1304](/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py:1304) 確實查核該 trailer，缺少時拒絕追溯。
- 本輪 diff 未處理此驗收問題；提供的 review pack 僅記載局部 pytest 通過，沒有完整驗收成功結果。

這是**驗收追溯失敗**，不能誤稱產品測試失敗；但也不能用案例通過取代 AC-7 要求的完整驗收通過。依本次「仍存在第一層硬阻塞即需修正」的明確指示，保留阻塞，不適用第二層三條件降級。

**前輪 B1：修正方向成立。** 本輪未再現原先固定使用 `<repo>/config` 的判定缺口；完整安裝後卸載的獨立重跑仍受唯讀限制。

**[建議]** 本輪沒有另列範圍外的品質或邊角建議。

**4. 未驗證項目與原因**

- **完整卸載／安裝整合測試及 40 案例批次：**需要建立隔離 home、設定與 rollback 檔案，與嚴格唯讀要求不相容，未重跑。
- **完整 pytest、`verify_mvp.py`、`ac_trace.py --run`／`--verify-chain`：**未於本輪重新執行；沒有宣稱最新 SHA 已通過完整驗收。
- **pytest 原始啟動方式：**因預設輸出擷取需要暫存檔，於測試執行前 exit 1；改用 `-s` 關閉擷取後，文件測試通過。此為環境限制，未列產品阻塞。
- **動態變異測試、Linux 與真實 Agent MCP 載入：**未執行；本輪以原始函式正反例及測試斷言審查補充，不能取代上述驗證。
- **本機記憶引用：**允許的唯讀 `workflow auditor --report context-map.md` 回傳 exit 1，兩筆引用為 `DOC_NOT_FOUND`。未以失效引用作產品判定依據。
- Git 指令伴隨 xcrun 暫存快取遭拒訊息，但上述 SHA、diff 與狀態指令仍成功回傳；未提權繞過唯讀限制。

審計結論：需修正