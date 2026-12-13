M7 第 1 輪需修正：發現兩項第一層阻塞，均涉及失敗後仍留下設定變更。既有 log 的 9 個測試通過，未涵蓋這兩條路徑。

## 1. 審查範圍與依據

目標工作目錄為題示 M7 worktree。以下程式路徑皆相對於該目錄。

- 受審 SHA：`9651e36d5e8fe69d0b595222b142a5ba2681bc37`
- 比對基準：`ec6e378013c9a8daa14d130acb1004c70965ce2d`
- 已讀完指定的 `request.md`、`milestones.md`、`audit-checklist.md`、`slice-m7.md`、`review-pack-m7.md`。
- 已完整閱讀 `install.sh`、`tests/test_installer_e2e.py`、測試清單，並追查直接呼叫的設定、MCP、hooks、venv 與 rebuild helper。
- `git diff` 顯示僅修改允許的三個檔案，共新增 1,301 行；`git status --porcelain=v1` 無項目輸出。Git 另有沙盒禁止建立 xcrun 暫存快取的警告。
- 本次沒有修改檔案或執行 git 寫入。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| AC-2：互動、旗標與錯誤輸入 | 已有入口串接及測試：`install.sh:202–255`；`tests/test_installer_e2e.py:195–285` 驗證編號、ID 與偵測狀態，`:412–464` 驗證五種無效輸入及檔案樹不變。既有 log 通過；本次未能重跑。 |
| AC-3：來源選擇、預設與嚴格載入 | `install.sh:258–263` 聚合 adapter source kinds，`:329–352` 傳給產生器。測試於 `tests/test_installer_e2e.py:245–252`、`:362–369` 實際呼叫 `load_config`，檢查 required 與 auto_hint。路徑重疊情境仍不符合完整預檢要求，見 B2。 |
| AC-4：安全 MCP、冪等、衝突、備份、status | `tests/test_installer_e2e.py:168–192` 精確檢查 MCP command、參數及禁止字串；`:377–409` 檢查冪等與 status；`:547–657` 檢查衝突、備份及保留其他設定。整體失敗時的復原仍未達契約，見 B1、B2。 |
| AC-5：Python、venv、pip、hooks、rebuild | `install.sh:278–313` 檢查 Python；`:415–467` 依序執行後續步驟。測試於 `tests/test_installer_e2e.py:371–375` 核對 stub 呼叫，`:487–544` 檢查真實 hooks 合併及不支援 hooks 的 Agent。真實 venv／pip／rebuild 未驗證。 |
| M7：完整預檢與寫入順序 | 程式順序符合 sources → venv／套件 → MCP → hooks → rebuild（`install.sh:394–467`），但完整預檢及失敗不留變更未達，見 B1、B2。 |
| M7：dry-run | 測試檢查 home 雜湊、目錄項目、venv 與 stub log 均不變（`tests/test_installer_e2e.py:300–322`）。既有 log 通過；本次入口執行受沙盒阻擋。 |
| M7：各 Agent、全選及 custom adapter | 各 Agent 見 `tests/test_installer_e2e.py:467–544`；全選見 `:324–369`；custom adapter 安裝、status、互動選單見 `:724–783`。 |
| Bash 3.2 與修改邊界 | 本次 `/bin/bash -n install.sh && ! rg -n 'declare -A\|mapfile\|readarray' install.sh` exit 0；系統 Bash 為 3.2.57。Diff 未觸及禁止修改的目錄。 |

既有執行證據：指定的 `logs/m7-r1-verify.log:1–2` 記載 `9 passed in 22.04s`，與原始碼中的九個測試函式數量一致。

## 3. 問題清單

### [阻塞] B1：後續步驟失敗，未復原先前設定寫入

**證據：`install.sh:405`、`:417–419`、`:424–434`、`:443–454`、`:459–466`。**

sources 已在第 405 行寫入；其後 venv／pip、MCP、hooks 或 rebuild 回傳非 0 時，入口直接 `exit`，沒有整體復原機制。例如 pip 安裝失敗，已建立或更新的 sources 及備份會保留；rebuild 失敗時，MCP／hooks 也已套用。

這違反 `slice-m7.md:29` 與 `milestones.md:52` 的明確契約：「任何非 0 結束都代表沒有寫入任何檔案」。

對抗查證結果：MCP wrapper 確有局部復原機制（`lib/ac-mcp-config.sh:435–473`），但只涵蓋 MCP 設定，無法復原入口先前的 sources，也不處理後續 hooks／rebuild 失敗，因此不能排除此問題。

應補上整體失敗復原及故障注入測試，涵蓋後續各步驟失敗後的檔案、目錄與備份狀態。此項屬**第一層規格未達**，不需套用第二層重大三條件。

### [阻塞] B2：未拒絕 sources 與 Agent 設定共用同一路徑

**證據：`install.sh:222`、`:324–352`、`:363–371`、`:405`、`:424`；`lib/ac-mcp-config.sh:426`；`lib/ac_mcp_config.py:432–457`。**

具體情境：在隔離空 home 安裝 Claude，並指定：

```text
--agents claude --local-config <home>/.claude.json
```

兩次預檢分別看到同一個尚不存在的檔案，均可通過；入口隨後先把 YAML 寫進 `.claude.json`。進入 MCP apply 時，wrapper 重新預檢，JSON parser 才拒絕該 YAML，安裝失敗並留下已寫入的檔案。使用 `--skip-venv --skip-rebuild` 亦無法避免。

本次另外以唯讀、記憶體內的 helper 探針，將實際 `render_sources_local_yaml()` 產出交給實際 `_parse_strict_json()`：exit 1，得到 `ConfigParseError: invalid JSON`。這確認格式衝突；**未將此探針宣稱為完整安裝重現**。

應在任何寫入前，比對所有輸出檔案的正規化及 symlink 解析路徑，拒絕不相容的重疊，並加入檔案樹不變的 E2E 案例。此項違反 `slice-m7.md:31`、`:66–67` 的完整預檢要求，屬**第一層阻塞**。

### [建議] S1：修復審查包的本機記憶引用

唯讀 `workflow auditor --report …/review-pack-m7.md` 回傳 exit 1，兩筆引用均為 `DOC_NOT_FOUND`，對應 `review-pack-m7.md:41–42`。

這是引用可追溯性問題，尚不能據此推定程式違反原始裁示。建議更新有效來源識別；本次相關約束另以需求、切片及實際程式核對。

## 4. 反偷懶檢查與未驗證項目

- 九個測試確實檢查輸出內容、設定載入、備份及檔案樹，未發現以空泛成功斷言取代全部驗證。
- venv／pip／rebuild stub 符合規劃的隔離方式；但成功 stub 無法證明真實安裝成功，也未覆蓋 B1 的失敗復原。
- Diff 未顯示刪改既有測試或加入 skip；未發現出貨程式中的未實作 stub。
- 未執行檔案變異測試：嚴格唯讀禁止修改受測檔案。
- E2E 重跑指令加入 `-p no:cacheprovider` 後仍 exit 1：pytest 在建立 capture 暫存檔時出現 `No usable temporary directory found`，**尚未進入測試，不判為產品測試失敗**。
- dry-run 入口亦受阻：`lib/installer-lib.sh:235` 的 here-document 無法建立暫存檔，exit 2；未取得完整 dry-run 重跑結果。
- B1、B2 的完整寫入重現未執行，原因是唯讀限制；阻塞判定依上述實際讀取的程式路徑。
- RAG auditor exit 0，但僅回報一筆 `acceptance`、狀態為 draft；不足以證明所有命中約束的 approved 來源及雜湊均已查核。
- 全套 pytest、`verify_mvp.py`、BDD 驗收鏈及真實 Agent MCP 載入未執行；本次沒有將 M7 審計擴充為 M10 或使用者驗收。

審計結論：需修正