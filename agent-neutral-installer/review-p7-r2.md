M7 第 2 輪需修正：前輪的同路徑衝突已加入預檢，但整體失敗復原仍有兩項第一層阻塞。既有紀錄的 11 個測試通過，未涵蓋下述完整副作用。

**1. 審查範圍與依據**

目標工作目錄為：
`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M7-R2-Fix-Builder-self-89460cca`

以下程式路徑皆相對於此目錄。

- 受審 SHA：`77bc58541c48e1cd3cc0879346a07bca23ac71e6`
- M7 基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 前輪受審版本：`9651e36d5e8fe69d0b595222b142a5ba2681bc37`
- 已讀完指定的需求、352 行規劃、檢查清單、M7 切片、R2 審查包與前輪報告。
- 已完整閱讀 `install.sh`、`tests/test_installer_e2e.py`、測試清單，並追查直接相關的 venv、MCP、sources、rebuild 與 runtime 狀態處理。
- Diff 僅涉及允許的三個檔案；R2 相較前輪僅修改入口與 E2E 測試。`git status --porcelain=v1` 無項目輸出。
- 全程未修改檔案、未執行 git 寫入。Git 曾回報沙盒禁止建立 xcrun 快取，但仍取得上述 SHA、diff 與狀態輸出。

**2. 驗收標準逐項核對**

既有 `logs/m7-r2-verify.log:1–2` 記載 `11 passed in 46.18s`，與原始碼的 11 個測試函式一致。以下明確區分靜態核對、既有執行紀錄與本次實測。

| 驗收項目 | 核對結果與證據 |
|---|---|
| AC-2：互動選單、旗標、無效輸入 | 入口串接位於 `install.sh:731–790`；編號、ID、偵測狀態測試位於 `tests/test_installer_e2e.py:195–285`；五種錯誤輸入及不寫入斷言位於 `:412–464`。既有紀錄通過，本次未能重跑 E2E。 |
| AC-3：來源選擇、預設、嚴格載入 | `install.sh:788–790`、`:880–903` 傳遞來源選擇；測試於 `tests/test_installer_e2e.py:245–252`、`:279–285`、`:362–369` 呼叫真實 `load_config`，檢查 required 與 auto_hint。 |
| AC-4：安全 MCP、冪等、衝突、備份、status | `tests/test_installer_e2e.py:168–192` 精確檢查 MCP command、參數與禁止字串；`:377–409` 檢查重跑及 status；`:547–657` 檢查衝突、備份與其他設定保留。整體失敗不留變更的契約仍未達，見 B1、B2。 |
| AC-5：Python、venv、pip、hooks、rebuild | Python 預檢位於 `install.sh:808–843`；後續步驟位於 `:987–1042`。測試核對 `[mcp]`、rebuild 呼叫及真實 hooks 合併（`tests/test_installer_e2e.py:371–375`、`:487–544`）。真實 venv／pip／rebuild 未重跑。 |
| M7：完整預檢與寫入順序 | 預檢集中於 `install.sh:808–943`；寫入順序為 sources → venv／套件 → MCP → hooks → rebuild（`:965–1042`）。復原範圍不完整，見 B1、B2。 |
| M7：dry-run 不寫入 | `tests/test_installer_e2e.py:300–322` 檢查 home 雜湊、目錄項目、venv 與 stub log；既有紀錄通過。 |
| M7：各 Agent、全選、自訂 adapter | 分別見 `tests/test_installer_e2e.py:467–544`、`:324–369`、`:724–783`。自訂 adapter 確實經入口執行設定寫入及 status。 |
| M7：前輪路徑重疊問題 | `install.sh:222–274` 以 `realpath` 比對輸出目標，且於寫入前呼叫（`:860–870`）。直接重疊、symlink、重複 adapter、hooks／DB 重疊已有測試（`tests/test_installer_e2e.py:1126–1297`）。前輪具體 B2 已有對應修正。 |
| Bash 3.2 與修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。Diff 未觸及禁止目錄。 |

**3. 問題清單**

**[阻塞] B1：既有 venv 的變更不會復原**

證據：`install.sh:420–425`、`:576–593`；`lib/installer-steps.sh:138–141`。

既有 venv 的快照只記錄「原先存在」，沒有保存內容；復原分支也只處理原先不存在的 venv。正式流程仍會在既有 venv 執行 pip，因此 pip 部分失敗，或 pip 成功後其他步驟失敗，都可能留下套件變更。

對抗查證結果：

- 外層確實在失敗後呼叫 `_ac_install_rollback_all`，不能再沿用前輪「完全沒有整體復原」的描述。
- 但該呼叫不能補足上述既有 venv 分支的缺口。
- 新增測試的既有 venv 情境僅檢查 home 及一個 sentinel（`tests/test_installer_e2e.py:938–969`），沒有比對 venv 完整內容。測試的 venv stub 本身會重寫 `bin/python`（`:86–96`），這項變更也未被該斷言捕捉。

此項違反 `slice-m7.md:29`、`milestones.md:52`「任何非 0 結束都代表沒有寫入任何檔案」的契約，屬第一層規格未達。應補足既有 venv 的失敗保護，並以會實際改動 venv 的故障注入及完整檔案樹比較驗證。

**[阻塞] B2：rebuild 復原未涵蓋真實 runtime 狀態**

證據：`install.sh:438–442`、`:514–532`、`:596–618`；`src/agent_context/runtime/statefiles.py:106–108`；`src/agent_context/runtime/coordinator.py:370–376`。

目前復原僅在 state 目錄原先不存在時，移除 `writer.lock`、`status.json` 並嘗試 `rmdir`。但真實 rebuild 會先建立 `dirty/`、`requests/pending/`、`processing/`、`logs/`，並寫入手動 rebuild request（`src/agent_context/runtime/pending.py:249–261`）。這些內容未被快照或清理。

此外，既有 state 目錄不做內容復原；既有 DB 也直接跳過快照（`install.sh:521`）。

一條可由程式追查的具體失敗路徑是：指定既有、無法辨識的 DB，使用新的 state 目錄執行安裝。runtime 先建立目錄與 request，之後拒絕該 DB；手動 rebuild 回傳失敗（`src/agent_context/runtime/coordinator.py:476–481`；`src/agent_context/cli.py:320–326`）。入口復原後，上述子目錄與 request 仍會留下。

對抗查證結果：新增 rebuild 失敗 stub 只建立 DB、sidecar 及少量狀態檔（`tests/test_installer_e2e.py:1042–1123`），未重現真實 runtime 的目錄與 request，也未預置既有 DB，因此其通過不能排除此問題。

此項同樣屬第一層規格未達。應以真實 runtime 的副作用範圍設計復原，補測既有 DB／state 與新 state 目錄的失敗情境。

**[建議] S1：修正本機記憶引用**

唯讀 `workflow auditor --report …/review-pack-m7-r2.md` 回傳 exit 1，兩筆引用均為 `DOC_NOT_FOUND`，對應審查包第 48、49 行。這延續前輪的引用問題；不能據此推定程式違反原始裁示。

RAG auditor 補齊 `--report` 後 exit 0，但只驗證一筆其他專案的 draft；另查 approved 約束得到 `NO_HITS`。因此本次無法宣稱已驗證相關 approved 來源及雜湊。

雙層判定：B1、B2 均為明確契約未達，依第一層直接阻塞；S1 為追溯性問題，列建議。未以第二層品質疑慮擴大阻塞範圍。

**4. 反偷懶檢查與未驗證項目**

- R2 測試 diff 為追加案例，未發現刪改既有斷言或加入 skip。核心測試有檢查實際設定內容、`load_config`、備份及檔案樹。
- venv／pip／rebuild stub 符合規劃的隔離方式；本次指出的是其副作用覆蓋不足，未將所有 stub 一概判為假測試。
- 審查包標出的 `SystemExit` 均位於路徑拒絕或快照比較邏輯，未發現因此形成的未實作佔位符。
- 未執行修改檔案的變異測試，因本次嚴格唯讀。
- 本次嘗試重跑：

  ```text
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error -p no:cacheprovider tests/test_installer_e2e.py
  ```

  exit 1，pytest 在建立 capture 暫存檔時出現 `No usable temporary directory found`，尚未進入測試。這是沙盒限制，不列為產品測試失敗，也不宣稱本次重跑通過。

- B1、B2 的完整寫入重現未執行；判定依實際讀取的程式路徑與測試缺口。
- 全套 pytest、`verify_mvp.py`、BDD 驗收鏈及真實 Agent MCP 載入未執行；本次未將 M7 審計擴充為 M10 或使用者驗收。

審計結論：需修正