M7 第 5 輪仍需修正。本輪已處理前輪兩項具體問題，但新增的 staged rebuild 在提交結果途中失敗時，仍會留下部分更新，違反失敗後檔案樹一致的要求。

## 1. 審查範圍與依據

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R5-Fix-Builder-self-f9ee0ce5`

以下程式與測試路徑均相對於此目錄。

- 受審 SHA：`c19b6b2574fda4a1b6d328eb7a14bacf6a96c4e3`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 前輪 SHA：`eed2169ba9cad8d2f4f4a03f10e2d65b12b4e9e1`
- 已完整閱讀指定的需求、352 行里程碑規劃、反偷懶檢查清單、M7 切片、R5 審查包與 R4 審計報告。
- 已分段讀完 `install.sh`（2387 行）、`tests/test_installer_e2e.py`（2944 行）與測試清單，並追查來源產生器、安裝步驟、runtime coordinator、writer lock 與 SQLite 開啟／發布流程。
- 基準至受審版本僅修改允許的三個檔案；審查前後 `git status --porcelain` 均無項目輸出。
- 全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

既有 `logs/m7-r5-verify.log:1–2` 記載 **16 passed in 100.50s**。本次獨立收集也得到 16 個測試；完整重跑受唯讀限制，以下不將既有 log 寫成本次獨立測試通過。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動及非互動入口 | `install.sh:1964–2025` 串接解析、Agent 與 hooks 選擇。`tests/test_installer_e2e.py:203–293` 核對編號、ID、CLI 偵測及互動輸入。 |
| AC-2：無效輸入不寫入 | `tests/test_installer_e2e.py:429–481` 涵蓋未知 Agent、空輸入、EOF、未知旗標及未指定 Agent，核對結束碼、檔案雜湊與目錄項目。 |
| AC-3：來源選擇、安全預設及 schema | `install.sh:2021–2025`、`:2113–2136` 傳遞來源選擇與覆寫參數。測試於 `:253–260`、`:287–293`、`:372–379` 使用真實 `load_config` 檢查 required、`mode: off` 與 `log_prompt_text: false`。 |
| AC-4：安全 MCP 註冊 | `tests/test_installer_e2e.py:176–200` 精確核對 Python command、唯讀 `mcp` 子命令、`--config-dir`、`--local-config`、環境變數與禁止字串。 |
| AC-4：冪等、衝突、備份及 status | `tests/test_installer_e2e.py:394–426`、`:564–674` 核對重跑、唯讀 status、衝突中止、原檔備份與其他設定保留。 |
| AC-5：Python、venv、套件與 hooks | `install.sh:2041–2076` 檢查 Python／venv；`:2307–2349` 串接套件及 hooks。測試於 `:387–392` 核對 `[mcp]` 與呼叫順序，`:484–561` 核對 hooks 能力限制及合併結果。 |
| AC-5：全新安裝初始化索引 | 前輪缺口已有對應修正。`install.sh:752–828` 初始化必要來源；`tests/test_installer_e2e.py:2760–2852` 新增 AGY 單選及三 Agent 全選的真實 rebuild，檢查 DB、schema、generation 與來源目錄。本次未能獨立重跑。 |
| M7：完整預檢與寫入順序 | `install.sh:2041–2248` 集中預檢；`:2272–2379` 依 sources／來源初始化 → venv／套件 → MCP → hooks → rebuild 執行。提交失敗的復原仍有 B1。 |
| M7：dry-run 不寫入 | `tests/test_installer_e2e.py:308–332` 比對 home 雜湊、目錄項目、venv 與 stub log，並新增來源初始化預覽斷言。 |
| M7：各 Agent、全選及 custom adapter | `tests/test_installer_e2e.py:334–392`、`:484–561`、`:741–800` 涵蓋個別安裝、全選，以及 custom adapter 經入口註冊和 status 查詢。 |
| M7：失敗前後檔案樹一致 | `tests/test_installer_e2e.py:922–1198`、`:1375–1824` 覆蓋多階段失敗與既有資料保留；**尚未涵蓋 staged outputs 提交途中失敗，且實作不符合要求，詳見 B1。** |
| R4 B1：覆蓋其他 writer 已提交更新 | 原具體問題已有修正。`install.sh:1386–1466` 持續持有 live writer lock，失敗時丟棄 stage；`:1595–1607` 才釋放。測試於 `:2258–2343` 覆蓋 writer 更新後正常釋放鎖，`:2345–2498` 覆蓋持鎖探測與 concurrent dirty 檔案保留。 |
| R4 B2：缺少必要來源 | 原具體問題已有修正，且新增真實 rebuild 成功及來源初始化復原案例，見 `tests/test_installer_e2e.py:2760–2944`。 |
| Bash 3.2 與修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。新增內嵌 Python 使用標準函式庫，未修改禁止目錄。 |

AC-1 的完整 registry 驗收、AC-6 卸載器、AC-7 文件與整合驗收不屬本次 M7 完成範圍，本報告不代替後續里程碑驗收。

## 3. 問題清單

### [阻塞] B1：staged rebuild 提交途中失敗，已寫入的 DB／state 不會復原

證據：

- `install.sh:1516–1517`：先建立正式 runtime 目錄。
- `install.sh:1519–1532`：依序替換正式 DB 與 sidecar 檔案。
- `install.sh:1534–1537`：之後才替換正式 `status.json`。
- `install.sh:1539–1559`：最後提交 logs，包含可能失敗的 append。
- `install.sh:1578–1594`：例外處理沒有還原已提交的 DB、sidecar、status 或 logs。
- `install.sh:1595–1597`：無論成功失敗均刪除 staging。
- `install.sh:1611–1706`：外層復原快照只有 Steps 1–4，沒有 Step 5 已提交輸出的原始內容。
- `install.sh:2376–2378`：Step 5 失敗後只呼叫上述外層復原。

具體失敗順序：

1. 隔離 rebuild 成功。
2. 正式 DB 已被新版本替換。
3. 後續 sidecar、status 或 log 提交發生權限錯誤、磁碟空間不足或其他 I/O 錯誤。
4. helper 回傳非 0，staging 被刪除。
5. 外層還原設定與 venv，但正式 DB／state 留在部分更新狀態。

例如，既有 `worker.log` 不可寫、既有 status 損毀而在 stage 中修復並產生日誌時，預檢只確認 state 根目錄可寫及沒有禁止的 symlink，未檢查 log append 權限。正式 DB 與 status 提交後，`install.sh:1549` 的 log append 仍可能失敗。

**對抗查證：**每個 `_atomic_copy_file` 的確使用個別原子替換，但這不代表整個提交序列具備失敗復原能力。持續持有 writer lock 解決的是其他 writer 的協調，也不能還原本程序已替換的內容。

本次另以實際程式抽取出的提交區段與例外處理，在記憶體內注入 status 提交失敗，得到：

```text
extracted_handler_exit=1
DB=new-db
status=old-status
```

此輔助查證使用記憶體中的檔案系統替身，僅確認控制流程；不是實際安裝或檔案系統整合測試。

現有失敗案例主要讓 rebuild 子程序在提交前回傳非 0，例如 `tests/test_installer_e2e.py:2191–2208`、`:2292–2304`，無法攔截這項缺陷。

此項屬**第一層驗收標準未達**：違反 M7「失敗案例前後檔案樹雜湊相同」及切片「任何非 0 結束都代表沒有寫入任何檔案」的契約。應補齊提交期間的復原機制，並加入 DB 提交後，sidecar／status／log 分別失敗的測試；復原失敗時須保留救援資料。

### [建議] S1：修復約束來源引用，避免把無關來源驗證視為本次查核通過

本次執行 `agent_context.cli workflow auditor --report …/review-pack-m7-r5.md --local-config …`，exit 1，兩筆引用均回傳 `DOC_NOT_FOUND`。

另外，審查包的 design spec 引用未出現在目前 `context-map.md:43–45` 的引用清單中。

RAG auditor exit 0，但實際只驗證 `gas` 專案的一筆 draft；以 installer／writer／rebuild 關鍵字查詢 approved 裁示得到 `NO_HITS`。因此無法據此確認本次約束來源與雜湊有效。

相關要求亦直接存在於本次需求及切片，故此項列為追溯性建議，不另列產品阻塞。

**雙層判定：**B1 是第一層契約未達；S1 列建議。未以第二層設計偏好增加阻塞。

## 4. 反偷懶檢查與未驗證項目

- 本次收集 16 個測試，與既有 log 數量一致。
- 已檢查本輪測試差異：原失敗注入改為依傳入設定操作 stage，仍保留正式資料的雜湊、目錄、權限及 inode 斷言；未發現藉刪除案例、skip 或 xfail 湊通過。
- venv／pip／部分 rebuild stub 符合核定規劃；本輪新增真實 rebuild 與 DB 終點檢查，不能再沿用前輪「只有成功 stub」的批評。
- 設定生成、MCP 與 hooks 合併實際經入口呼叫；未發現硬編碼案例結果或未實作佔位符。
- 審查包的 `SystemExit` 紅旗對應錯誤處理、鎖探測及比較結果，未發現用提前成功退出掩蓋未實作功能。
- 未執行修改程式碼的變異測試；只能靜態檢查斷言是否能攔截目標行為破壞。

本次完整 E2E 重跑命令：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -s -W error -p no:cacheprovider --basetemp=./.audit-m7-r5-pytest --maxfail=1 tests/test_installer_e2e.py
```

**exit 1**，在 fixture 建立測試目錄時遭 `Operation not permitted` 拒絕，尚未進入產品測試。此結果是環境限制，不算產品測試失敗，也不算通過。

其他未驗證項目：

- B1 的真實檔案系統失敗重現、權限與磁碟錯誤注入。
- 真實 venv／pip 安裝、全套 pytest、`verify_mvp.py` 與 BDD 驗收鏈。
- 真實 AGY／Claude／Codex 載入 MCP，仍須後續使用者驗收。
- 本機記憶引用內容與來源雜湊，因 `DOC_NOT_FOUND` 未完成驗證。

Git 執行期間曾回報無法建立 xcrun 快取，但仍取得 SHA、差異與工作樹狀態；未為此放寬唯讀權限。

審計結論：需修正