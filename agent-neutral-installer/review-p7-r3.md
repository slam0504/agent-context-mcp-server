M7 第 3 輪仍需修正。前輪的兩個具體失敗情境已有修正及對應測試，但目前復原流程仍可能破壞執行中的 writer 協調，且未涵蓋經 state 子目錄 symlink 寫入的外部檔案。

**1. 審查範圍與依據**

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R3-Fix-Builder-self-491beff8`

以下程式路徑皆相對於此目錄。

- 受審 SHA：`af4958b468132c44a3d372bbab4ab4ea63af95e8`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 前輪 SHA：`77bc58541c48e1cd3cc0879346a07bca23ac71e6`
- 已閱讀指定的需求、里程碑規劃、M7 切片、R3 審查包、R2 報告與反偷懶檢查清單。
- 已完整閱讀 `install.sh`、`tests/test_installer_e2e.py`、測試清單，並追查直接相關的安裝步驟、runtime request、writer lock 與狀態寫入程式。
- 基準至受審版本僅修改允許的三個檔案；R3 相較 R2 僅修改入口與 E2E 測試。工作樹狀態沒有項目輸出。
- 全程未修改檔案、未執行 git 寫入。Git 曾回報無法建立 xcrun 快取，但仍取得 SHA、diff 與狀態結果。

**2. 驗收標準逐項核對**

既有 `logs/m7-r3-verify.log:1–2` 記載 `13 passed in 64.76s`。本次收集測試確認為 13 個；完整執行則受唯讀限制，不能宣稱本次重跑通過。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動選單與非互動旗標 | `install.sh:1010–1065` 串接解析與選單；`tests/test_installer_e2e.py:198–288` 核對編號、ID、CLI 偵測及 hooks 選擇。 |
| AC-2：無效輸入不寫入 | `tests/test_installer_e2e.py:415–467` 涵蓋五種錯誤輸入，檢查結束碼、錯誤訊息、檔案雜湊及目錄項目。 |
| AC-3：來源選擇、預設與嚴格載入 | `install.sh:1067–1072`、`:1159–1188` 傳遞來源與覆寫選項；測試於 `:248–255`、`:282–288`、`:365–372` 使用真實 `load_config` 核對 required、`mode: off` 與 `log_prompt_text: false`。 |
| AC-4：安全 MCP 註冊 | `tests/test_installer_e2e.py:171–195` 精確檢查 command、唯讀 `mcp` 子命令、`--config-dir`、`--local-config` 及禁止字串。 |
| AC-4：冪等、衝突、備份、status | 測試於 `:380–412`、`:550–660` 核對重跑、唯讀 status、衝突中止、原檔備份與其他設定保留。 |
| AC-5：Python、venv、pip、hooks、rebuild | `install.sh:1087–1122` 執行 Python／venv 預檢；`:1290–1345` 串接後續步驟。測試於 `:374–378` 檢查呼叫順序與 `[mcp]`，`:490–547` 核對真實 hooks 合併與能力限制。 |
| M7：完整預檢及寫入順序 | `install.sh:1087–1246` 集中預檢；`:1268–1345` 依 sources → venv／套件 → MCP → hooks → rebuild 執行。整體失敗復原仍有下述 B1、B2。 |
| M7：dry-run 不寫入 | `tests/test_installer_e2e.py:303–325` 比對 home 雜湊、目錄項目、venv 與 stub log。 |
| M7：各 Agent、全選及自訂 adapter | 分別由 `tests/test_installer_e2e.py:470–547`、`:327–378`、`:727–786` 覆蓋；自訂 adapter 確實經入口完成註冊與 status。 |
| 前輪 B1：既有 venv 復原 | `install.sh:576–612`、`:688–695`、`:810–868` 已改為完整目錄快照與復原。測試於 `:941–1014`、`:1345–1455` 實際修改、刪除、新增檔案並比對完整內容及 symlink。前輪具體缺口已有修正。 |
| 前輪 B2：runtime／DB 副作用 | `install.sh:732–767` 已涵蓋 DB、sidecar、暫存 DB 與完整 state。`tests/test_installer_e2e.py:1458–1532` 真正執行 rebuild 並證明 request／子目錄已建立；`:1534–1764` 覆蓋既有內外部 DB、state 與不可讀 DB。一般目錄情境已補足，symlink 子目錄仍有 B2。 |
| Bash 3.2、依賴及修改邊界 | `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。新增內嵌 Python 僅使用標準函式庫，未修改禁止目錄。 |

**3. 問題清單**

**[阻塞] B1：未協調既有 writer，就替換整個 state 目錄及鎖檔**

證據：`install.sh:762`、`:836`、`:177–184`、`:1294`；`src/agent_context/store/lock.py:85–104`。

安裝器在執行前保存完整 state；任何後續步驟失敗，都會還原該快照。既有 state 的復原直接將原目錄移走，再換入解壓後的目錄，包含新的 `writer.lock` 檔案。整個快照與復原期間，入口沒有取得 runtime 的 writer lock，也沒有要求既有 writer 停止。

具體失敗路徑是：

1. 既有 writer 持有 `writer.lock` 的 `flock`。
2. 安裝器保存 state，之後 pip 失敗。
3. 即使尚未執行 rebuild，入口仍復原整個 state。
4. 原 writer 持有舊鎖檔的檔案描述符；路徑上卻已換成另一個檔案。其他 writer 可對新檔取得鎖，破壞單一 writer 的保證。快照後新增的 runtime 狀態也會被舊快照覆蓋。

對抗查證：runtime 的鎖確實存在，見 `src/agent_context/runtime/coordinator.py:378–396`；但它只保護 runtime 自己的執行，不能保護安裝器在 pip 失敗時執行的復原。完整檔案雜湊相同也不能證明鎖檔身分及執行中程序仍安全。

此項屬第一層安全／資料損毀缺陷。應建立與 runtime 協調的維護機制，避免替換有效鎖檔及覆蓋其他程序的新狀態，並補上持鎖 writer 與安裝失敗同時發生的測試。本次未執行寫入式重現，判定依上述程式路徑。

**[阻塞] B2：state 子目錄 symlink 的外部寫入不會復原**

證據：`install.sh:116–117`、`:245–263`、`:762`；`src/agent_context/runtime/statefiles.py:95–108`、`:193–205`；`src/agent_context/runtime/pending.py:249–261`。

目錄快照使用 `dereference=False`，只保存 symlink 本身；預檢也沒有拒絕 state 內部的 symlink 目錄。runtime 則會透過這些目錄建立 request。

可由程式追查的具體情境：

- 既有 `<state>/requests/pending` 指向 state 外的目錄。
- 執行安裝並指定無法辨識的既有 DB。
- 真實 rebuild 先建立 manual request，之後因 DB 問題失敗。
- 復原只恢復 state 內的 symlink，外部目錄新增的 request 仍然存在。

request 先於 DB 判定建立，分別見 `src/agent_context/runtime/coordinator.py:371–373`、`:431–443`。目前測試的 state symlink 是一般檔案連結（`tests/test_installer_e2e.py:1607`），沒有覆蓋會承接 runtime 寫入的目錄連結。

此項違反 `slice-m7.md:29` 的失敗不留寫入契約，屬第一層規格未達。應在寫入前拒絕此類目錄配置，或將實際外部寫入目標納入保護；補測時須同時比較 state 與外部目錄。本次未執行寫入式重現。

**[建議] S1：修正本機記憶引用與知識庫驗證範圍**

唯讀 `agent_context.cli workflow auditor --report …/review-pack-m7-r3.md --local-config …` exit 1，審查包第 57、58 行兩筆引用均回傳 `DOC_NOT_FOUND`。

RAG auditor exit 0，但實際只驗證其他專案的一筆 draft；另查 `status=approved` 的相關約束回傳 `NO_HITS`。因此不能將該 exit 0 解讀為本次約束及來源雜湊已驗證。

雙層判定：B1、B2 分別屬第一層安全缺陷與規格未達；S1 為追溯性問題，列建議。未以第二層品質偏好增加阻塞。

**4. 反偷懶檢查與未驗證項目**

- R3 保留既有斷言並加強副作用比較，未發現刪除測試、skip、xfail 或硬編碼案例結果。
- 13 個測試函式與本次收集數、既有 log 數量一致。
- venv／pip stub 符合核定的隔離策略；新增真實 rebuild 案例會檢查 request 與 runtime 子目錄確實出現，並非只檢查非零結束碼。
- 審查包列出的 `SystemExit` 均用於錯誤處理或快照比對，未發現未實作佔位符。
- 未執行修改程式碼的變異測試，因本次嚴格唯讀。
- 本次 E2E 重跑命令：

  ```text
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error -s -p no:cacheprovider --basetemp=./.audit-m7-r3-pytest --maxfail=1 tests/test_installer_e2e.py
  ```

  exit 1，在 fixture 建立暫存目錄時遭 `Operation not permitted` 拒絕，尚未進入產品測試。較早使用 `.scratch/…` 的嘗試則因父目錄不存在而失敗；兩者均不當作產品測試失敗，也不當作通過證據。

- B1 的並行程序重現、B2 的外部目錄寫入重現尚未執行。
- 真實 pip／venv 安裝成功路徑、全套 pytest、`verify_mvp.py`、BDD 驗收鏈與真實 Agent MCP 載入未執行；不將既有 M7 測試紀錄當作整合驗收或使用者驗收。

審計結論：需修正