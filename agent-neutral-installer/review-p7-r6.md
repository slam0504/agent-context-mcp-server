M7 第 6 輪仍需修正。本輪已補上提交失敗後的復原，但救援備份的保留仍依賴另一個可能失敗的檔案寫入；該寫入失敗時，外層可能刪除唯一的復原資料。

## 1. 審查範圍與依據

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R6-Fix-Builder-self-20d8df69`

以下程式與測試路徑均相對於此目錄。

- 受審 SHA：`a044cb2c1f53fc84483f62c57c1b82b83afb59f2`
- 前輪 SHA：`c19b6b2574fda4a1b6d328eb7a14bacf6a96c4e3`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 已閱讀指定的需求、里程碑規劃、反偷懶檢查清單、M7 切片、R6 審查包及 R5 審計報告全文。
- 已核對本輪完整 diff、`install.sh`、相關測試、共用步驟及外層復原流程。
- 基準至受審版本僅涉及允許的三個檔案；本輪僅修改 `install.sh` 與 `tests/test_installer_e2e.py`。
- 審查前後工作樹均無變更項目。全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

既有 `logs/m7-r6-verify.log:1–2` 記載 **17 passed in 110.39s**。本次獨立收集得到 **17 tests collected**；完整重跑受沙盒限制，不能將既有紀錄視為本次獨立測試通過。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動、旗標及無效輸入 | `install.sh:2168–2223` 串接解析與選擇；`tests/test_installer_e2e.py:211–301` 核對編號、ID、偵測狀態與 hooks 選擇；`:437–489` 核對無效輸入的結束碼及檔案樹不變。 |
| AC-3：來源選擇、安全預設及嚴格載入 | `install.sh:2225–2230`、`:2317–2346` 傳遞來源種類及覆寫參數；測試於 `:261–268`、`:295–301`、`:380–387` 使用真實 `load_config` 核對 required、`mode: off` 及 `log_prompt_text: false`。 |
| AC-4：安全 MCP 註冊 | `tests/test_installer_e2e.py:184–208` 精確核對 command、唯讀 `mcp` 子命令、設定路徑、環境變數與禁止字串。 |
| AC-4：冪等、status、衝突及備份 | `tests/test_installer_e2e.py:402–434` 核對重跑與唯讀 status；`:572–682` 核對無備份時中止、有備份時更新並保留其他設定。 |
| AC-5：Python、venv、套件與 hooks | `install.sh:2245–2280` 檢查 Python／venv；`:2511–2553` 串接套件與 hooks。測試於 `:395–400` 核對 `[mcp]` 與呼叫順序，`:492–569` 核對各 Agent 及 Claude hooks 合併。 |
| AC-5：真實初始化索引 | `tests/test_installer_e2e.py:2768–2860` 使用真實 rebuild，檢查 AGY 單選與三 Agent 全選的 DB、schema、generation、來源目錄及 MCP 設定。本次未能獨立重跑。 |
| M7：全量預檢與執行順序 | `install.sh:2245–2452` 集中預檢；`:2476–2583` 依 sources → venv／套件 → MCP → hooks → rebuild 執行。 |
| M7：dry-run 不寫入 | `tests/test_installer_e2e.py:316–340` 比對 home 雜湊、目錄項目、venv 及 stub log。 |
| M7：個別 Agent、全選與 custom adapter | `tests/test_installer_e2e.py:342–400`、`:492–569`、`:749–808` 涵蓋完整入口、custom 註冊與 status。 |
| M7：提交途中失敗的復原 | `install.sh:1469–1535` 新增反向復原與救援備份；`:1722–1781` 在寫入前登記復原動作。新增測試涵蓋 sidecar、status、log 提交失敗及復原失敗，但仍有下述 B1。 |
| Bash 3.2 與修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。未發現本輪修改禁止目錄。 |

AC-1 的完整 registry 驗收、AC-6 卸載器及 AC-7 文件／完整驗收鏈不屬本次 M7 完成範圍。

## 3. 問題清單

### [阻塞] B1：保留標記建立失敗時，外層仍可能刪除救援備份

**證據定位：**

- `install.sh:1512–1523`：救援目錄建立或搬移失敗後，設定 Python 程序內的 `preserve_stage_root = True`。
- `install.sh:1524–1529`：另以 `.preserve-rescue` 檔案通知外層；建立標記失敗時直接略過。
- `install.sh:1796–1798`：上述布林值只能阻止內層清理。
- `install.sh:2143–2151`：外層若其他快照復原成功，只檢查標記是否存在；不存在便執行 `rm -rf "$rollback_dir"`。
- `install.sh:2580–2582`：Step 5 失敗後確實會進入此外層流程。

具體情境是：DB 已提交，後續提交與 DB 復原失敗；救援目錄因空間或 inode 耗盡而無法建立，保留標記也無法建立。若這是既有安裝重跑、跳過 venv 且 Steps 1–4 設定原本就相同，外層可以不需新增檔案便完成核對，接著刪除整個 rollback 目錄，連同仍在其中的提交前備份。

**對抗查證：**內層確實有保留布林值，因此不能說「完全未保留備份」；問題在於這個狀態沒有可靠地傳到外層。錯誤訊息甚至已印出「preserved」，外層仍可能刪除該路徑。

本次從實際程式抽取 `_rollback_step5_commit`，在記憶體內注入復原、救援目錄及標記建立的 `ENOSPC`，再執行實際外層函式並以無副作用函式攔截 `rm`，得到：

```text
inner_preserve_stage_root= True
marker_creation=ENOSPC; rescue_relocation=ENOSPC
OUTER_CLEANUP_REQUESTED: -rf -- /nonexistent-audit-rescue-path
outer_rc= 0
```

此輔助查證 exit 0，確認控制流程；**不是實際磁碟耗盡或完整安裝測試**。

新增的救援案例 `tests/test_installer_e2e.py:3280–3392` 只驗證救援目錄成功建立的情況，未涵蓋搬移與標記同時失敗。

應讓外層在 Step 5 復原不完整時預設保留備份，不依賴失敗後新增檔案才能阻止刪除，並補上對應回歸案例。

**雙層判定：**此項會刪除尚需救援的原始資料，屬第一層資料遺失缺陷，無須套用第二層重大三條件。

### [建議] S1：約束引用仍無法完成來源驗證

本次執行本機記憶 auditor，指定 R6 審查包及提供的 local config，**exit 1**，兩筆引用均為 `DOC_NOT_FOUND`。

此外，審查包的 design spec 引用仍未列於 `context-map.md:42–45`。RAG approved 查詢 `installer writer rebuild` 得到 `NO_HITS`，索引列出的專案只有 `gas`，不能據此確認本次 installer 約束來源有效。

這些主要限制也直接載於需求與切片，因此列為追溯性建議，不另列產品阻塞。

## 4. 反偷懶檢查與未驗證項目

- 本次收集 17 個測試，與既有執行紀錄一致。
- 本輪保留原有測試，新增一個含多種故障情境的測試；未發現刪除、skip、xfail 或放寬原有斷言來湊通過。
- 新增案例會執行真實 rebuild，確認 stage DB 已改變，再觸發提交失敗；復原斷言涵蓋內容、權限、目錄與 writer lock inode。不能沿用「僅測成功 stub」的批評。
- venv／pip stub 符合核定規劃；設定生成、MCP 與 hooks 合併仍經實際入口執行。
- 前輪「提交途中沒有復原」已獲修正；本輪 B1 是救援失敗後的清理缺口。
- 未執行修改程式碼的變異測試。

本次完整重跑命令：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -s -W error -p no:cacheprovider --basetemp=./.scratch/audit-m7-r6 --maxfail=1 tests/test_installer_e2e.py
```

**exit 1**，fixture 建立測試目錄時遭 `Operation not permitted`，尚未進入產品測試。此結果屬環境限制，不算產品測試失敗，也不算通過。最初未加 `-s` 的嘗試亦因 pytest capture 無法建立暫存檔而停止。

其他未驗證項目：

- 真實磁碟／inode 耗盡及 B1 的完整檔案系統重現。
- 真實 venv／pip 安裝、全套 pytest、`verify_mvp.py` 與 BDD 驗收鏈。
- 真實 AGY／Claude／Codex 載入 MCP，仍屬後續使用者驗收。
- 本機記憶引用內容與來源雜湊，因 `DOC_NOT_FOUND` 未完成驗證。

審計結論：需修正