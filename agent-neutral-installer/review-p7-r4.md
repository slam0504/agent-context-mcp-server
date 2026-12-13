M7 第 4 輪仍需修正。前輪的 state symlink 問題已有對應修正，但 writer 協調仍有資料覆蓋風險；另查到全新安裝缺少必要來源目錄，真實 rebuild 無法成功。

## 1. 審查範圍與依據

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R4-Fix-Builder-self-508a5dd8`

以下程式路徑均相對於此目錄。

- 受審 SHA：`eed2169ba9cad8d2f4f4a03f10e2d65b12b4e9e1`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 前輪 SHA：`af4958b468132c44a3d372bbab4ab4ea63af95e8`
- 已完整閱讀指定的 `request.md`、`milestones.md`、反偷懶檢查清單、M7 切片、R4 審查包及 R3 審計報告。
- 已完整閱讀 `install.sh`（2142 行）、`tests/test_installer_e2e.py`（2515 行）與測試清單（51 行），並追查直接相關的安裝步驟、來源產生器、runtime、writer lock 與 rebuild 判定。
- 基準至受審版本僅修改允許的三個檔案；工作樹狀態無項目輸出。
- 全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

既有 `logs/m7-r4-verify.log:1–2` 記載 `15 passed in 77.87s`。本次獨立收集確認為 15 個測試；完整重跑受唯讀限制，不能宣稱本次測試通過。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動與非互動入口 | `install.sh:1776–1838` 串接解析及選單；`tests/test_installer_e2e.py:201–291` 核對編號、ID、CLI 偵測及 hooks 選擇。 |
| AC-2：無效輸入不寫入 | `tests/test_installer_e2e.py:418–470` 涵蓋未知 Agent、空輸入、EOF、未知旗標及未指定 Agent，核對結束碼、雜湊與目錄項目。 |
| AC-3：來源選擇與安全預設 | `install.sh:1925–1948` 傳遞來源及覆寫選項；測試於 `:251–258`、`:285–291`、`:368–375` 使用真實 `load_config` 檢查 required、`mode: off` 與 `log_prompt_text: false`。 |
| AC-4：安全 MCP 註冊 | `tests/test_installer_e2e.py:174–198` 精確核對 command、唯讀 `mcp` 子命令、`--config-dir`、`--local-config` 及禁止字串。 |
| AC-4：冪等、衝突、備份及 status | 測試於 `:383–415`、`:553–663` 核對重跑、唯讀 status、衝突中止、原檔備份及其他設定保留。 |
| AC-5：Python、venv、套件與 hooks | `install.sh:1853–1888` 檢查 Python／venv；`:2070–2113` 串接套件與 hooks。測試於 `:377–381` 核對 `[mcp]` 及呼叫順序，`:493–550` 核對 hooks 合併與能力限制。 |
| AC-5：初始化索引 | **未達全新安裝成功要求**。入口於 `install.sh:2125–2134` 執行 rebuild，但預設必要來源未建立，詳見 B2。 |
| M7：完整預檢及寫入順序 | `install.sh:1853–2027` 集中預檢；`:2048–2134` 依 sources → venv／套件 → MCP → hooks → rebuild 執行。失敗復原仍有 B1。 |
| M7：dry-run 不寫入 | `tests/test_installer_e2e.py:306–328` 比對 home 雜湊、目錄項目、venv 及 stub log。 |
| M7：各 Agent、全選及自訂 adapter | 分別由 `tests/test_installer_e2e.py:473–550`、`:330–381`、`:730–789` 覆蓋；自訂 adapter 確實經入口註冊並查詢 status。 |
| M7：失敗前後檔案樹一致 | `tests/test_installer_e2e.py:911–1171`、`:1348–1769` 涵蓋多階段失敗、既有 venv、state 與內外部 DB；並行情境仍有 B1。 |
| R3 B1：writer 協調 | **部分修正**。state 快照延後至 Step 5；復原會取得鎖並保留既有鎖檔 inode。但未保護快照至復原之間的已完成更新，詳見 B1。 |
| R3 B2：state symlink 外部寫入 | 原具體情境已有修正。`install.sh:245–318`、`:814–862` 拒絕 runtime symlink、目錄連結與逃出 state 的連結；測試於 `:2259–2515` 比較外部目錄並確認 rebuild 未執行。 |
| Bash 3.2、依賴及修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。新增內嵌 Python 使用標準函式庫，未修改禁止目錄。 |

## 3. 問題清單

### [阻塞] B1：快照與復原分別取得鎖，仍會覆蓋其他 writer 已完成的更新

證據：

- `install.sh:887`：快照程序取得 writer lock。
- `install.sh:1019–1028`：快照完成即釋放鎖並關閉檔案描述符。
- `install.sh:2118–2133`：快照程序結束後，另外執行 rebuild；失敗再呼叫復原。
- `install.sh:1217–1227`：復原只檢查當下是否有 writer 持鎖。
- `install.sh:1310–1331`、`:1394–1397`、`:1417`：刪除快照以外的項目，並還原舊 state／DB。

具體失敗順序：

1. 安裝器保存 state／DB 快照並釋放鎖。
2. 另一個合法 writer 取得同一把鎖，完成更新後釋放。
3. 安裝器的 rebuild 失敗。
4. 復原成功取得鎖，因此不會觸發「active writer」拒絕分支。
5. 復原以舊快照覆蓋第二步已完成的更新，並可能刪除新增 request 或狀態檔。

另一個可能時點是 installer rebuild 釋放鎖後、復原取得鎖之前。runtime 確實會在回傳 CLI 結果前釋放鎖，見 `src/agent_context/runtime/coordinator.py:393–396`、`src/agent_context/cli.py:383–385`。

**對抗查證：**本輪確實修正了「pip 失敗就還原整個 state」及「替換既有 writer.lock inode」兩個具體問題，不能沿用前輪原描述。但保留 inode、復原當下無持鎖者，均不能證明快照後沒有其他已提交更新。新增測試 `tests/test_installer_e2e.py:2186–2256` 讓另一個 writer 持續持鎖，只驗證拒絕覆蓋，沒有覆蓋「完成更新並釋放鎖」的情境。

此項屬第一層資料損毀缺陷。應讓快照、目標操作與復原共享有效的維護協調，或在復原前可靠辨識並保留其他程序的更新；補測須包含 writer 寫入後正常釋放鎖的情境。本次未執行寫入式並行重現，判定依上述程式路徑。

### [阻塞] B2：全新安裝未建立必要來源，真實 rebuild 會失敗

證據：

- `lib/ac_sources_config.py:147`：預設 approved memory 為 `required: true`。
- `lib/ac_sources_config.py:338–346`：預設來源指向 `<home>/playground` 與中立 approved memory 目錄。
- `install.sh:2048–2134`：正式流程沒有建立這些來源目錄，也沒有在寫入前確認它們能被列舉。
- `src/agent_context/pipeline.py:149–154`：不存在的 scan root 會記為 discovery error。
- `src/agent_context/pipeline.py:230–239`：缺少 required root 會產生列舉錯誤。
- `src/agent_context/store/sync.py:303–307`：來源或 discovery 不完整即拒絕 rebuild。

本次以實際 `render_sources_local_yaml` 產生內容，在記憶體中交由實際設定 parser、`plan_run`、`enumerate_source` 與 `_is_clean` 處理，未建立設定檔、DB 或目錄。使用既有工作目錄作為隔離 home，確認預設來源不存在，結果為：

```text
existing_home=True; approved_exists=False; scan_root_exists=False
approved_memory_error=[Errno 2] No such file or directory: ...
discovery_complete=False
rebuild_input_clean=False
```

此唯讀查證命令 exit 0，表示查證程序正常完成；**不代表安裝成功**。完整安裝失敗結論來自此實測結果與上述正式 rebuild 拒絕路徑。

**對抗查證：**核定規劃允許 venv／pip／rebuild stub，因此使用 stub 本身不算作弊。但目前成功案例的 rebuild stub 只記錄呼叫便成功返回（`tests/test_installer_e2e.py:112–117`），無法驗證初始化索引成功。唯一真實 rebuild 案例則手動建立 approved memory，並刻意測試損毀 DB 失敗（`:1464–1488`），沒有證明全新預設安裝可完成。

此項屬第一層 AC-5 未達。應補齊全新預設安裝所需的來源初始化或有效設定，並加入真實 rebuild 成功案例，檢查 DB 與成功結果；新增目錄亦須納入失敗復原。

### [建議] S1：修正審查包的來源引用與驗證範圍

本次唯讀執行 `agent_context.cli workflow auditor --report …/review-pack-m7-r4.md --local-config …`，exit 1，兩筆引用均回傳 `DOC_NOT_FOUND`。這些引用已出現在 `context-map.md`，但本次無法確認其有效內容及雜湊。

RAG auditor exit 0，實際只驗證 `gas` 專案的一筆 draft；另查 approved 的安裝器／writer 約束回傳 `NO_HITS`。因此不能將該 exit 0 當作本次約束已完成來源驗證。

此項屬追溯性問題；相關要求亦直接列於本次需求及切片，故不另列產品阻塞。

**雙層判定：**B1 屬第一層資料損毀缺陷，B2 屬第一層驗收標準未達；S1 列建議。未以第二層品質偏好增加阻塞。

## 4. 反偷懶檢查與未驗證項目

- R4 保留既有測試並加強不可讀 DB 的斷言；未發現刪除測試、skip、xfail、未實作 stub 或硬編碼案例結果。
- 本次收集 15 個測試，與既有 log 一致。
- 設定檔生成、MCP 註冊、hooks 合併與復原流程實際受測；venv／pip／rebuild 的替代符合規劃，但成功的真實 rebuild 缺口已列 B2。
- 審查包列出的 `SystemExit` 用於錯誤處理或比較結果，未發現以提前成功退出掩蓋未實作功能。
- 未執行修改程式碼的變異測試，因本次嚴格唯讀。

本次完整 E2E 重跑命令：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -s -W error -p no:cacheprovider --basetemp=./.audit-m7-r4-pytest --maxfail=1 tests/test_installer_e2e.py
```

exit 1，在 fixture 建立 `.audit-m7-r4-pytest` 時遭 `Operation not permitted` 拒絕，尚未進入產品測試。此結果列為環境限制，不算產品測試失敗，也不算通過。

此外：

- 初次測試收集受 pytest capture 暫存檔限制；改用 `-s -p no:cacheprovider` 後，成功收集 15 個測試。
- B1 的並行寫入重現、B2 的完整安裝與真實 rebuild 成功路徑未執行。
- 真實 venv／pip 安裝、全套 pytest、`verify_mvp.py`、BDD 驗收鏈及真實 Agent MCP 載入未執行；本報告不代替整合驗收或使用者驗收。
- Git 曾回報無法建立 xcrun 快取，但仍取得 SHA、diff、修改清單與工作樹狀態；未為此放寬唯讀權限。

審計結論：需修正