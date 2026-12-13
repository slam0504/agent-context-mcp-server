M9 文件與範例設定部分符合驗收要求，未發現阻塞問題；完整整合驗收仍屬 M10，尚未完成。

**1. 審查範圍與依據**

- 工作目錄：指定的 `subagent-M9-Builder-self-8ad80084`。
- 基準 SHA：`b0ec139dd72e2cbcf516fdfc08b00a97217fa3ee`
- 受審 SHA：`dce755f8e5276e0c5ed7a1b461e04f4ca7abb4ba`
- 已讀完 `request.md`、`milestones.md`、`audit-checklist.md`、`slice-m9.md`、`review-pack-m9-r1.md`，並核對六個變更檔案、相關實作與驗證紀錄。
- 實際差異與審查包一致：六個檔案，538 行新增、20 行刪除，均在允許範圍。工作樹乾淨，未修改核心程式、鎖定測試或驗收規格。
- 全程未修改檔案，未執行 git 寫入。以下檔案定位均相對於目標工作目錄。

**2. 驗收標準逐項核對**

| M9 驗收項目 | 判定與證據 |
|---|---|
| 範例設定改為中立預設 | 符合。三個 Agent 專屬來源均為 `required: false`，保留既有 source kind；`auto_hint.mode: "off"`、`log_prompt_text: false`。見 `config/sources.local.example.yaml:19–35、65–70`。新增測試實際呼叫 `load_config` 並檢查設定值，見 `tests/test_installer_docs.py:167–186`；本次重跑通過。 |
| README 提供安裝用法、Agent 列表與擴充指引 | 符合。內建 Agent 表與自訂 Adapter 指引見 `README.md:24–32`；安裝、預覽、記憶目錄覆寫及狀態查詢見 `README.md:64–117`。完整六函式契約與範例見 `docs/hosts/README.md:24–47`。本次將該範例送入 `/bin/bash` 執行，六個函式皆可呼叫，exit 0。 |
| Host 文件補充 AGY 並保留既有內容 | 符合。AGY 設定路徑、格式與能力見 `docs/hosts/README.md:18–22`。舊指南僅新增導覽，原有限制與驗證界線保留。`tests/test_plan5_docs.py` 本次重跑通過。 |
| 文件路徑使用範例占位 | 符合。新增測試檢查 README、Host 文件與範例設定，見 `tests/test_installer_docs.py:277–282`。另直接執行 `scripts/verify_mvp.py` 的 `step_path_leak_scan`：295 個追蹤檔案、0 命中、`PASS`，exit 0。 |
| 文件旗標與實際介面一致 | 符合。測試實際執行兩支腳本的 `--help`，核對文件旗標與範例命令，見 `tests/test_installer_docs.py:47–58、188–260`；並對照 `lib/installer-cli.sh:84–94、113–174` 與卸載解析內容，未發現文件使用不存在的旗標。 |
| 向後相容與測試追蹤 | M9 範圍符合。既有 Plan 5 與 workflow 契約文件測試通過；新增案例已登錄於 `docs/acceptance/agent-neutral-installer.tests.md:55`。完整 AC-7 的全套驗收保留至 M10。 |

本次獨立重跑：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/Users/eason/.cache/agent-context-py314-venv/bin/python \
-m pytest -q -s -W error -p no:cacheprovider \
tests/test_installer_docs.py tests/test_plan5_docs.py \
tests/query/test_workflow_contract_doc.py
```

結果：**10 passed，exit 0**。`git diff --check` 亦為 exit 0。

反偷懶檢查另確認：

- 新測試讀取實際文件、載入實際 YAML、執行實際 `--help`，沒有 mock 掉主要受測內容。
- 僅在記憶體中將文件旗標改成不存在的旗標、將範例路徑改成非占位路徑，兩者均觸發預期斷言失敗；磁碟檔案未變更。
- 審查包聲稱的 40 項測試，與本次 `--collect-only` 的 **40 tests collected** 相符；已讀取原始 log，內容為 `40 passed in 1.44s`，但不將其當成本次完整重跑結果。

**3. 問題清單**

- **[阻塞] 無。** 未發現第一層硬阻塞；以下建議亦未同時符合第二層重大三條件。
- **[建議] 加強文件語意測試。** `tests/test_installer_docs.py:203–224、234–260` 主要檢查必要詞彙、函式名稱與旗標集合，尚不能攔截表格中的設定路徑或旗標說明寫錯。本次已人工核對，未發現現有內容錯誤。
- **[建議] 修復審查包的本機記憶來源引用。** 唯讀 `workflow auditor --report …/review-pack-m9-r1.md` 回傳 exit 1、兩筆 `DOC_NOT_FOUND`，涉及 Plan 3 與設計規格的來源 ID。已對照工作樹內對應原文，依賴限制與安全預設相符；此為來源追溯缺口，未發現因此導致 M9 實作違約。

**4. 未驗證項目與原因**

- 完整 M9 驗收組未能在本次沙盒全部重跑。原指令先因 pytest 檔案擷取需要暫存檔而停止；改用 `-s -p no:cacheprovider` 後，得到 **13 passed、10 errors**。10 項皆在建立 `tmp_path` 時因無可寫暫存目錄而失敗，尚未進入受測邏輯，不能據此判定產品測試失敗。
- 審查包額外包含的 hooks 測試僅完成案例收集與原始結果查閱，未在本次完整執行。
- 全套 pytest、完整 `verify_mvp.py`、`ac_trace.py --run`／`--verify-chain`、真實 home 前後雜湊比對屬 M10，本次未執行。
- 未啟動真實 AGY、Claude Code 或 Codex 驗證 MCP 載入；依規劃仍屬使用者驗收。
- RAG 以 `approved` 篩選查詢回傳 `NO_HITS`，索引僅列出 `gas` 專案，無法據此確認本專案的外部裁示完整性；本機記憶引用亦未完成有效性驗證，如上述建議所述。

審計結論：通過