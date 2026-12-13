M6 第 2 輪未發現阻塞；前輪兩項問題已修正。原始驗收 log 記錄 22 passed，本次獨立確認收集到 22 個測試，但完整執行受唯讀沙盒限制。

**1. 審查範圍與依據**

工作目錄為本次指定的 `subagent-M6-R2-Fix-Builder-self-bb84c30c`；以下程式碼路徑均相對於該目錄。

- 基準 SHA：`9987df6bca9d9ae62715af214f1cf954654228f0`
- 受審 SHA：`fff9d5d50d1c9c51fec0532cb0e246fe77ba8b5e`
- 已讀完指定的 `request.md`、`milestones.md`、`slice-m6.md`、`review-pack-m6-r2.md`、`audit-m6-r1.md` 與 46 行反偷懶檢查清單。
- 已讀完三個變更檔案，以及共用 shell 函式庫、測試 helper、既有 hooks helper 與其測試，並核對 rebuild CLI 參數。
- `git diff 9987df6 HEAD --name-status` 僅列出允許修改的三個檔案；禁止修改檔案未出現在差異中。審查前後 `git status --porcelain=v1` 均無項目，`git diff --check 9987df6 HEAD` 通過。

本次未修改任何檔案，也未執行 Git 寫入。審計涵蓋 M6 的 AC-5 步驟元件；`install.sh` 串接與整體預檢屬規劃中的 M7，不在本輪提前宣告完成。

**2. 驗收標準逐項核對**

| 項目 | 結果與證據 |
|---|---|
| Bash 3.2 相容及載入 | `/bin/bash -n lib/installer-steps.sh` 通過，禁用語法掃描無命中。本次執行環境為 Bash 3.2.57，唯讀探測可正常載入並呼叫函式。 |
| Python 3.13+ 檢查與可操作錯誤訊息 | `lib/installer-steps.sh:46–78` 檢查指定值、環境變數及 PATH 候選。實測 `/bin/bash -c 'source lib/installer-steps.sh; ac_step_check_python /usr/bin/python3'` 為 exit 3，指出目前為 3.9.6，並提供安裝及指定 Python 的方法。 |
| 沿用既有 venv 前檢查版本 | `lib/installer-steps.sh:110–112` 在執行覆寫命令或 pip 前檢查 venv Python；`:85–88` 取得其路徑時也檢查。新增測試在 `tests/test_installer_steps.py:478–578` 涵蓋舊版拒絕、dry-run、覆寫命令、預設 pip 與合格版本沿用。本次另以既有 Python 3.14 venv 實測 dry-run 與路徑取得成功。 |
| 建立 venv、安裝 `[mcp]`、初始化索引 | `lib/installer-steps.sh:123–141` 建立 venv 並執行 `install -e "${repo_root}[mcp]"`；`:174–176` 執行 rebuild，明確傳入兩個設定路徑。測試在 `tests/test_installer_steps.py:212–270` 核對順序及完整參數；與 `src/agent_context/cli.py:49–51、165–167` 相符。 |
| `AC_INSTALL_*` 覆寫及跳過 | venv、pip、rebuild 分支分別見 `lib/installer-steps.sh:105–141、158–170`。測試核對未呼叫替代命令及未建立目標檔案，見 `tests/test_installer_steps.py:273–312、415–475`。 |
| dry-run 不執行 venv／pip 覆寫命令 | `lib/installer-steps.sh:114–121` 已先處理 dry-run。本次以兩個只印出訊息並回傳 42 的 shell 函式作為覆寫命令，對不存在的 venv 執行 dry-run：exit 0，只輸出預覽，沒有呼叫探測函式。既有合格 venv 的組合亦通過。 |
| hooks 僅對已選且啟用的 Claude 套用 | `lib/installer-steps.sh:191–202` 先處理啟用值，`:221–227` 查 adapter 能力並限定 Claude。測試在 `tests/test_installer_steps.py:343–412` 核對 Claude 合併、agy／codex 略過、停用及 dry-run。本次獨立實測停用路徑為 exit 0，輸出 `[SKIP] hooks disabled`。 |
| 沿用安全 hooks 合併介面 | `lib/installer-steps.sh:238–254` 參數符合 `scripts/apply_claude_hooks.py:30–42`。既有 helper 在 `:151–163` 使用同目錄暫存檔與原子替換；測試核對既有設定保留、0600 權限及備份，見 `tests/test_installer_steps.py:356–379`。 |
| 測試數量、隔離與全域約束 | 獨立收集為 **22 tests collected**，與原始 `logs/m6-r2-verify.log:1–2` 的 **22 passed in 3.92s** 一致。變更未刪除既有測試、加入 skip、修改依賴或 auto-hint 預設，也未新增 MCP 註冊內容；三個變更檔的家目錄路徑掃描無命中。 |

反偷懶檢查結果：

- venv／pip／rebuild 的替代命令是規劃明確允許的隔離方式；測試核對呼叫順序、參數與副作用，未將 shell 控制流程本身替換掉。hooks 測試使用真實合併 helper。
- 新增測試會以 sentinel、exit code、呼叫紀錄及檔案雜湊辨識前輪缺陷；依讀碼，移除相關修正會使對應斷言失敗。本次未實際執行變異測試。
- 審查包對 `lib/installer-steps.sh:38` 的關鍵字紅旗，實際是 Python 版本檢查；未發現未實作占位碼或作弊輸出。

**3. 問題清單與雙層阻塞判定**

**[阻塞] 無。**

前輪 dry-run 問題已由分支順序修正及獨立唯讀探測確認解除；既有 venv 版本檢查已補入兩個相關入口，並新增拒絕與沿用案例。

第一層未發現規格未達、越界修改、假測試或安全缺陷。本次 pytest 的失敗發生於沙盒禁止建立暫存目錄，尚未執行產品斷言，因此不列為產品測試失敗。第二層未發現同時符合重大三條件的問題。

**[建議] 修復審查包的本機記憶引用。**

`review-pack-m6-r2.md:41–42` 的兩筆引用，經唯讀 `workflow auditor --report …/review-pack-m6-r2.md` 查驗仍為 exit 1、`DOC_NOT_FOUND`；其中 design 引用也未列於 `context-map.md:42–45`。

這是來源可追溯性缺口，尚不足以證明本輪程式違反裁示，因此維持建議。RAG 查驗雖回傳 exit 0，但僅核對到一筆 `acceptance`、狀態為 `draft`，不能據此宣稱完整驗證 M6 的 approved 裁示與來源雜湊。

**4. 未驗證項目與原因**

- **完整 pytest 未獨立執行通過。** 關閉快取及輸出擷取後，以下指令仍於建立 `.scratch/m6-r2-auditor-pytest` 時遭 `PermissionError`，exit 1，未到達產品斷言：

  ```bash
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest \
  -q -s -W error -p no:cacheprovider \
  --basetemp=.scratch/m6-r2-auditor-pytest --maxfail=1 \
  tests/test_installer_steps.py tests/scripts/test_apply_claude_hooks.py
  ```

- hooks 啟用路徑的獨立探測，在 `lib/installer-steps.sh:213` 因 Bash here-string 需要暫存檔而遭沙盒拒絕；該次後續呼叫未執行。停用路徑已另行測得成功。
- 未實際建立 venv、安裝套件、重建索引或寫入 hooks；這些操作需要寫檔。22 passed 是已讀取的原始驗收證據，並非本次獨立重跑結果。
- 未取得 TDD 原始失敗輸出，也未執行變異測試。
- 本機記憶引用的內容與來源雜湊未能確認；完整 approved 裁示覆蓋亦未確認。
- `verify_mvp.py`、BDD 完整鏈、M7 端到端安裝與真實 Agent 載入尚未驗證，屬後續整合驗收。
- Git 唯讀命令有 macOS 快取建立遭拒警告，但仍取得 SHA、差異與狀態結果；未為此放寬唯讀權限。

審計結論：通過