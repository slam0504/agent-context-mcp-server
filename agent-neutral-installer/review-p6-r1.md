M6 第 1 輪需修正：發現 dry-run 可執行 venv 覆寫命令，以及既有 venv 缺少 Python 版本檢查兩項阻塞。原始紀錄的 20 passed 已讀取，但本次因唯讀沙盒限制，未能獨立重現完整測試結果。

**1. 審查範圍與依據**

目標工作目錄為本次指定的 `subagent-M6-Env-and-Hooks-Builder-self-1e023ee2`；以下程式碼路徑皆相對於該目錄。

- 基準 SHA：`9987df6bca9d9ae62715af214f1cf954654228f0`
- 受審 SHA：`c520e6992443ac8e3814bfb66f51f640be1485fa`
- 已讀完 `request.md`、`milestones.md`、`slice-m6.md`、`review-pack-m6.md` 與指定的 46 行審計檢查清單。
- 已讀取三個變更檔案全文，以及 `lib/installer-lib.sh`、測試共用 helper、既有 hooks helper 與其測試，核對呼叫契約。
- `git diff 9987df6 HEAD --name-status` 僅列出允許修改的三個檔案；禁止修改的兩個檔案未出現在差異中。工作樹狀態輸出為空。

本次未修改檔案，也未執行 Git 寫入。

**2. 驗收標準逐項核對**

| M6 驗收項目 | 結果與證據 |
|---|---|
| 實作步驟函式庫、相容 Bash 3.2 | 已實作版本檢查、venv、pip、rebuild 與 hooks 函式。`/bin/bash -n lib/installer-steps.sh` 通過；禁用語法掃描無命中。實際 `/bin/bash` 為 3.2.57。 |
| Python 低於 3.13 明確拒絕 | **指定解譯器路徑通過實測**：`ac_step_check_python /usr/bin/python3` 回傳 exit 3，訊息指出目前為 3.9.6，並提供安裝／指定 Python 的方式；指定測試用 Python 3.14 環境回傳 exit 0。實作見 `lib/installer-steps.sh:46–79`。既有 venv 尚有下述缺口。 |
| 建立／沿用 venv、安裝 `[mcp]` | 建立與 pip 呼叫見 `lib/installer-steps.sh:109–136`，安裝參數為 `install -e "${repo_root}[mcp]"`。測試核對呼叫順序及參數，見 `tests/test_installer_steps.py:212–265`。既有 venv 版本未驗證。 |
| `AC_INSTALL_*` 覆寫／跳過機制 | venv、pip、rebuild 均有覆寫與跳過分支，見 `lib/installer-steps.sh:104–136`、`:153–165`。dry-run 與 venv 覆寫的組合未達不執行寫入命令的要求。 |
| 初始化索引 `rebuild` | 預設呼叫包含 `-B -m agent_context.cli rebuild --config-dir … --local-config …`，見 `lib/installer-steps.sh:169–171`；與 CLI 解析介面相符。參數測試見 `tests/test_installer_steps.py:261–265`。本次未實際重建索引。 |
| 使用既有 hooks 安全合併介面 | 呼叫參數與 helper 的 parser 相符，見 `lib/installer-steps.sh:233–249`、`scripts/apply_claude_hooks.py:30–42`。既有 helper 採同目錄暫存檔與 `os.replace` 原子替換，見該檔 `:151–169`。 |
| hooks 僅對已選且啟用的 Claude 套用 | 實作先檢查啟用值、adapter 能力，再限定 Claude，見 `lib/installer-steps.sh:186–222`。測試實際呼叫合併 helper，核對自訂 hooks 保留、0600 權限及備份；亦涵蓋 agy／codex、停用及 dry-run，見 `tests/test_installer_steps.py:337–406`。本次未能執行這些寫檔測試。 |
| 測試隔離、數量與既有測試保留 | 新測試使用 `tmp_path` 與隔離 HOME，未發現修改既有測試或 skip。獨立收集結果為 **20 tests collected**，與原始 log 的 20 passed 數量一致；收集成功不代表執行通過。 |
| 全域約束 | 本次差異未新增套件依賴、修改 auto-hint 預設或寫入 MCP 註冊內容；三個變更檔未發現真實家目錄路徑。引用來源的有效性仍有未驗證事項，詳見第 4 節。 |

反偷懶檢查方面，venv／pip／rebuild 的 stub 是規劃明確允許的測試替代品，測試有核對呼叫順序及具體參數，不能僅因使用 stub 判為假測試。hooks 測試則保留真實合併 helper。然而，現有測試漏掉以下兩個邊界，不能以原始 20 passed 排除它們。

**3. 問題清單與雙層阻塞判定**

1. **[阻塞] dry-run 仍執行 venv 覆寫命令。**

   證據：`lib/installer-steps.sh:109–111` 先判斷 `AC_INSTALL_VENV_CMD` 並執行，之後才處理 dry-run。相較之下，pip 與 rebuild 都先處理 dry-run，再執行覆寫命令。

   本次以只印出訊息、不寫檔的 shell 函式對抗查證：

   ```bash
   /bin/bash -c '
   set -euo pipefail
   source lib/installer-steps.sh
   audit_venv_probe() {
       printf "UNEXPECTED_VENV_CALL dry_run=%s\n" "$3"
       return 42
   }
   AC_INSTALL_VENV_CMD=audit_venv_probe
   ac_step_setup_venv /example/repo /example/venv /example/python 1
   '
   ```

   結果為 exit 42，輸出 `UNEXPECTED_VENV_CALL dry_run=1`，確認覆寫命令確實被執行。

   雖然實作有將 dry-run 值傳給覆寫命令，但現有官方測試 stub 在 `tests/test_installer_steps.py:174–184` 直接建立目錄與檔案，沒有處理該值；dry-run 測試的環境設定又未帶入此 stub，見 `:289–301`，因此漏掉此組合。

   判定為第一層規格未達。應先處理 dry-run，再執行 venv 覆寫命令，並補上兩者並用時不呼叫命令、不建立檔案的測試。

2. **[阻塞] 沿用既有 venv 時，未檢查其 Python 是否達 3.13。**

   證據：`lib/installer-steps.sh:118–120` 僅以 `bin/python` 可執行判斷是否沿用；`ac_step_venv_python` 在 `:85–87` 亦直接選用它，沒有呼叫版本檢查。

   已回查 `ac_step_check_python`：它只檢查傳入值、環境變數或 PATH 候選，沒有自動驗證上述 venv。即使基礎 Python 通過 3.13 檢查，也不能證明既有 venv 使用相同版本。

   現有重用環境測試使用只記錄參數的假 Python，見 `tests/test_installer_steps.py:245–265`，沒有驗證舊版 venv 應被拒絕。依目前分支，既有 Python 3.12 venv 仍會進入 pip 安裝；這不符合 AC-5 的 Python 3.13+ 虛擬環境檢查要求。

   判定為第一層規格未達。應在沿用及安裝套件前驗證實際 venv 解譯器，補上舊版拒絕與合格版本沿用的案例。本項依完整分支讀碼判定，未在唯讀環境建立舊版 venv 實測。

3. **[建議] 修復審查包的本機記憶引用。**

   唯讀 `workflow auditor --report …/review-pack-m6.md` 回傳 exit 1，兩筆引用均為 `DOC_NOT_FOUND`。另查 `context-map.md:43–45`，有記錄其中的 plan 引用，但未記錄審查包使用的 design 引用。

   這是來源可追溯性的缺口，目前不足以證明程式碼違反該來源的裁示，因此未將它升級為程式碼阻塞。

上述兩項阻塞均屬第一層規格未達；不依第二層重大三條件或意見票數決定。未另發現符合第二層三條件的阻塞。

**4. 未驗證項目與原因**

- **完整 pytest 未獨立重跑成功。** 關閉 pytest 快取並指定工作目錄內的 basetemp 後，執行仍於第一個 fixture 建立 `.scratch/m6-auditor-pytest` 時遭 `PermissionError`，exit 1；尚未到達產品斷言。此結果列為沙盒限制，不列為產品測試失敗。
- 原始 `logs/m6-r1-verify.log:1–2` 確實記錄 `20 passed in 3.51s`；本次只獨立確認收集到 20 個測試，未確認其全部執行通過。
- 未執行真實 venv 建立、pip 安裝、索引重建與 hooks 寫入，因為皆需要寫檔；未要求放寬本次嚴格唯讀邊界。
- 未執行變異測試，也未取得 TDD 紅燈的原始失敗輸出；不能僅由 commit 名稱認定紅燈原因正確。
- RAG adapter 查驗回傳 exit 0，但只核對到一筆 `acceptance` 引用，不能據此宣稱已完整覆蓋 M6 的生效裁示。本機記憶的兩筆來源查驗失敗，亦不能確認其來源雜湊。
- 全套 `verify_mvp.py`、BDD 執行鏈、安裝器端到端與真實 Agent 載入屬後續整合驗收，本次未驗證。
- Git 唯讀命令有輸出 macOS 快取建立遭拒警告，但仍取得 SHA、差異與狀態結果；未因此執行任何 Git 寫入。

審計結論：需修正