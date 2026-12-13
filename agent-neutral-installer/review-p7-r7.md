M7 第 7 輪未發現阻塞問題；前輪 B1 的備份誤刪風險已修正。完整測試重跑受唯讀沙盒限制，以下分開列出既有執行紀錄、本次獨立查證與未驗證項目。

**1. 審查範圍與依據**

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R7-Fix-Builder-self-d60a623d`

以下程式與測試路徑均相對於此目錄。

- 受審 SHA：`b0da51bee1501ccd73c16b821543f7e351ba2909`
- 前輪 SHA：`a044cb2c1f53fc84483f62c57c1b82b83afb59f2`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 已閱讀指定的需求規格、352 行里程碑規劃、反偷懶檢查清單、M7 切片、R7 審查包及前輪審計報告全文。
- 依 `teamwork-workflow` 與 `git-branch-workflow` 唯讀審查規則，核對本輪完整 diff、Step 5 提交／復原、外層清理入口、相關測試及共用安裝步驟。
- 基準至受審版本僅涉及允許的三個檔案；本輪僅修改 `install.sh`、`tests/test_installer_e2e.py`。
- 審查前後 `git status --porcelain=v1 --untracked-files=all` 均無變更項目。未修改檔案或執行 git 寫入。

**2. 驗收標準逐項核對**

本輪既有 `logs/m7-r7-verify.log:1–2` 記載 **17 passed in 114.04s**。本次獨立收集得到 **17 tests collected**，但未能獨立完成測試執行。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動、非互動與無效輸入 | `install.sh:2212–2267` 串接解析與互動選擇；`tests/test_installer_e2e.py:211–301` 核對編號、ID、CLI 偵測及 hooks 選擇；`:437–489` 核對錯誤結束碼與檔案樹不變。 |
| AC-3：選取來源、安全預設及嚴格載入 | `install.sh:2269–2274` 彙整來源種類，`:2361–2384` 傳遞設定參數；測試 `:261–268`、`:295–301`、`:380–387` 使用真實 `load_config`，檢查 required、`mode: off`、`log_prompt_text: false`。 |
| AC-4：安全 MCP 註冊 | 測試 `:184–208` 精確核對 command、唯讀 `mcp` 子命令、設定路徑、環境變數及禁止字串；`:359–378` 套用於三個 Agent。 |
| AC-4：冪等、status、衝突與備份 | 測試 `:402–434` 核對重跑及唯讀 status；`:572–682` 核對無備份時中止、有備份時保留原檔並更新，且保留其他設定。 |
| AC-5：Python、venv、套件及 hooks | `install.sh:2289–2324` 檢查 Python／venv，`:2557–2599` 串接套件與 hooks；測試 `:395–400` 核對 `[mcp]` 與呼叫順序，`:492–569` 核對個別 Agent 及 Claude hooks 合併。 |
| AC-5：真實初始化索引 | 測試 `:2768–2860` 執行真實 rebuild，檢查 AGY 單選及三 Agent 全選的 DB、schema、generation、來源目錄與 MCP 設定。本次未能獨立重跑。 |
| M7：全量預檢與寫入順序 | `install.sh:2289–2496` 在寫入前完成集中預檢；`:2522–2633` 依 sources → venv／套件 → MCP → hooks → rebuild 執行。 |
| M7：dry-run 不寫入 | 測試 `:316–340` 比對 home 雜湊與目錄項目，確認未建立 venv、未呼叫 stub。 |
| M7：個別 Agent、全選與 custom adapter | 測試 `:342–400`、`:492–569`、`:749–808` 涵蓋完整入口、自訂 adapter 註冊及 status。 |
| M7：失敗復原與救援備份 | `install.sh:1469–1537` 執行提交復原；`:1784–1802`、`:2131–2196`、`:2626–2632` 傳遞保留狀態並限制清理。新增測試 `:3394–3553` 涵蓋搬移與標記建立同時失敗。 |
| Bash 3.2 與修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。基準 diff 未涉及禁止目錄。 |

AC-1 的完整 registry 驗收、AC-6 卸載器、AC-7 文件及完整驗收鏈，屬其他里程碑，不在本次完成裁定範圍。

**3. 問題清單與對抗查證**

**[阻塞] 無。**

前輪 B1 不再成立，理由如下：

- `install.sh:1492–1494` 在嘗試建立 manifest 或搬移前，先設定保留狀態；只有成功搬移後才於 `:1522` 解除。
- `:1790–1799` 以內部結束碼 `91` 傳遞保留狀態；`:2626–2628` 在外層設定 `_AC_RB_PRESERVE=1`，並將對外結束碼轉為 `1`。
- `:2131–2148` 同時檢查程序內保留旗標、殘留 staging 目錄及舊標記檔；`:2152–2196` 的清理與復原流程共用此判定。
- `:2503` 新增的 EXIT 清理入口也使用相同保留判定，沒有繞過上述保護。

本次從實際程式抽取復原及外層清理函式，在記憶體內注入復原、manifest、救援目錄及標記建立的 `ENOSPC`，並攔截 `rm`，結果為：

```text
inner: restore/manifest/relocation/marker ENOSPC => preserve_stage_root=True
flag: cleanup_calls=0 preserve=1
rollback_error: cleanup_calls=0 preserve=1
abnormal_exit: cleanup_calls=0 preserve=0
normal_cleanup: cleanup_calls=1 preserve=0
read-only control-flow checks: PASS
```

此查證 **exit 0**，支持前輪問題已修正；它是控制流程檢查，不能代替完整檔案系統測試。

新增案例也確實針對前輪情境：先執行真實 rebuild 並確認 stage DB 已改變，再以非空目錄阻止 WAL 復原、限制目錄權限使搬移與標記建立失敗（測試 `:3458–3478`）；最後檢查對外結束碼、原始 DB／WAL 備份內容、lock inode、檔案樹及錯誤訊息（`:3512–3546`）。

**[建議] S1：約束引用的來源追溯仍未完成。**

本次執行指定的本機記憶 auditor，對 R7 審查包檢查結果為 **exit 1**，兩筆引用均為 `DOC_NOT_FOUND`。其中 design spec 引用也未列於 `context-map.md:42–45`。

RAG approved 查詢 `installer writer rebuild` 回傳 `NO_HITS`，可見索引專案只有 `gas`，因此不能確認本次約束的來源內容或雜湊。建議修復引用與索引對應。這些主要產品限制已直接寫在需求及切片中，故列為追溯性建議，不列產品阻塞。

雙層判定：未發現第一層硬阻塞；S1 亦未符合第二層重大三條件，不提升為阻塞。

**4. 反偷懶檢查與未驗證項目**

- 本次以 AST 比對前輪與本輪測試：原有 17 個測試名稱及既有內容均保留，只有最後一個測試附加新情境；未發現刪除、skip、xfail 或放寬斷言。
- 收集數與既有執行紀錄一致。新增情境附加於既有測試，因此總數仍為 17。
- venv／pip stub 符合規劃；來源設定、MCP、hooks 合併走實際入口，真實 rebuild 案例未被成功 stub 取代。
- 本次另完成 Step 5 內嵌 Python 語法解析。未執行變異測試。

本次完整重跑命令：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -q -s -W error -p no:cacheprovider --basetemp=./.scratch/audit-m7-r7 --maxfail=1 tests/test_installer_e2e.py
```

**exit 1**：fixture 建立 `./.scratch/audit-m7-r7` 時遭 `Operation not permitted`，尚未進入產品測試。此結果屬環境限制，不算產品測試失敗，也不算本次獨立通過。控制流程查證最初使用 heredoc 亦被沙盒拒絕，改用不需暫存檔的 `python -B -c` 後完成。

其他未驗證項目：

- 新增權限故障案例的獨立完整重跑，以及真實磁碟／inode 耗盡。
- 真實 venv／pip 安裝、全套 pytest、`verify_mvp.py` 與 BDD 驗收鏈。
- 真實 AGY／Claude／Codex 載入 MCP，仍屬後續使用者驗收。
- 本機記憶引用內容與來源雜湊，因 `DOC_NOT_FOUND` 未完成驗證。

本次通過裁定限於上述受審 SHA 的 M7，依據為程式與測試查核、本輪既有執行紀錄及本次唯讀控制流程實測。

審計結論：通過