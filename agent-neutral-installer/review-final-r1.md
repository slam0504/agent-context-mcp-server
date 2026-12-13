本次審計發現 **2 項阻塞**：自訂設定目錄的安裝無法完整卸載，以及 AC-7 要求的完整 BDD 驗收尚未通過。

**1. 審查範圍與依據**

受審目錄為 `/Users/eason/playground/project/agent-context-mcp-server`，分支 `feat/agent-neutral-installer`，HEAD 確認為 `8133da9834ed1ec781cd3a46d4ed655de4f4c2d5`，與送審版本一致。

已讀取提供的 request、352 行 milestones、反偷懶檢查清單及 final review pack；另核對安裝／卸載入口、adapter 註冊表、設定 helper、核心測試斷言、BDD 規格與核准紀錄、原始驗收報告及保存的 JUnit。對程式碼採關鍵路徑與反例查證，未宣稱逐行讀完全部新增程式碼。

全程未修改檔案，未執行 git 寫入。前後 `git status --porcelain --untracked-files=all` 均未列出變更。

**2. 驗收標準逐項核對**

| 標準 | 審計結果與證據 |
|---|---|
| AC-1：內建與自訂 adapter | 有證據支持。三個內建 adapter 具備六項契約函式；[installer-lib.sh:74](/Users/eason/playground/project/agent-context-mcp-server/lib/installer-lib.sh:74) 驗證契約。[test_installer_e2e.py:749](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_e2e.py:749) 實際建立自訂 adapter，檢查安裝產物、互動選單及狀態查詢。本次逐檔 `/bin/bash -n` 通過，實際 Bash 為 3.2.57。 |
| AC-2：互動、旗標及錯誤輸入 | 有證據支持。[installer-cli.sh:103](/Users/eason/playground/project/agent-context-mcp-server/lib/installer-cli.sh:103) 解析旗標；第 275–359 行列出偵測狀態並解析編號／ID。[test_installer_e2e.py:304](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_e2e.py:304) 核對預覽無寫入、實際設定內容、重跑冪等及唯讀狀態。 |
| AC-3：來源選擇與安全預設 | 有證據支持。[ac_sources_config.py:146](/Users/eason/playground/project/agent-context-mcp-server/lib/ac_sources_config.py:146) 依選取設定 `required`，第 214–216 行固定關閉自動提示與提示文字紀錄。[test_installer_sources.py:105](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_sources.py:105) 使用真正的 `load_config`，並逐項檢查來源及 canonical 設定。本次另實測出貨範例通過嚴格載入。 |
| AC-4：安全 MCP 註冊 | 有證據支持。[ac_mcp_config.py:240](/Users/eason/playground/project/agent-context-mcp-server/lib/ac_mcp_config.py:240) 產生明確的唯讀 `mcp` 命令；[ac-mcp-config.sh:364](/Users/eason/playground/project/agent-context-mcp-server/lib/ac-mcp-config.sh:364) 完成多 Agent 預檢後才套用。測試實際檢查其他設定保留、位元組不變、衝突退出碼及備份內容，見 [test_installer_mcp_config.py:151](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_mcp_config.py:151)、[第 317 行](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_mcp_config.py:317)。 |
| AC-5：環境、索引與 hooks | 有證據支持。[installer-steps.sh:46](/Users/eason/playground/project/agent-context-mcp-server/lib/installer-steps.sh:46) 檢查 Python 3.13+，第 93 行起執行 venv／`[mcp]` 安裝，第 179 行起依能力套用 hooks。除替身呼叫檢查外，[test_installer_e2e.py:2768](/Users/eason/playground/project/agent-context-mcp-server/tests/test_installer_e2e.py:2768) 執行真實 rebuild，檢查 DB 可讀性及索引世代；保存的 JUnit 記錄此測試通過。 |
| AC-6：安全卸載 | **未達完整要求。** 預覽、預設安裝移除、他人設定保留及 purge 均有具體測試；但自訂 `--config-dir` 的合法安裝會被卸載器誤認為非本次安裝，詳見阻塞 B1。 |
| AC-7：文件、相容性及全部驗證通過 | **未達。** 本次文件／範例案例實測 `1 passed`；`src/`、既有腳本、套件依賴及四份鎖定測試相對 `main` 無變更。但完整 `ac_trace.py --run` 原始報告明確不通過，詳見 B2。 |

執行證據另核對如下：

- 保存的 `.scratch/ac-runs/2cd5ad43/junit.xml`：**216 tests、0 failures、0 errors、0 skipped**；資料來源紀錄為 19 筆、19 個不同案例。此為安裝器及鎖定測試批次，不能與全套 3037 個測試混稱。
- 本次重跑 `ac_trace.py --coverage-only`：exit 0，19 案例對應 19 列測試；此檢查本身不是驗收。
- 本次重跑 `--verify-chain`：exit 0；核准紀錄已追蹤、與紀錄分支 HEAD 一致，歷史僅列出一次提交。
- 本次 `git diff --check main..HEAD`：exit 0。
- 全套 3037 個測試與 `verify_mvp.py` 通過，目前依據為審查包及 `trial-log.md:8` 的執行紀錄，未於本次獨立重跑。

**3. 問題清單**

**[阻塞] B1：自訂 `--config-dir` 安裝的 MCP 與 hooks 無法由卸載入口移除。**

安裝器公開支援 `--config-dir`，但 [uninstall.sh:363](/Users/eason/playground/project/agent-context-mcp-server/uninstall.sh:363) 固定將預期設定目錄設為 `<repo>/config`；[第 333 行](/Users/eason/playground/project/agent-context-mcp-server/uninstall.sh:333) 不相符即拒絕認定所有權。hooks 預檢與移除也固定使用該目錄，見 [第 1032 行](/Users/eason/playground/project/agent-context-mcp-server/uninstall.sh:1032)、[第 1217 行](/Users/eason/playground/project/agent-context-mcp-server/uninstall.sh:1217)。卸載參數解析未提供對應覆寫方式。

本次以原始 `build_expected_entry` 及卸載所有權函式，在記憶體中直接比對，結果為：

```text
預設 config-dir：MCP owned=True；hook owned=True
自訂 config-dir：MCP owned=False；hook owned=False
```

因此合法安裝產物會走 [uninstall.sh:1198](/Users/eason/playground/project/agent-context-mcp-server/uninstall.sh:1198) 的保留分支；若再搭配 purge，可能移除來源設定卻留下其 MCP／hooks 引用。

這是 **AC-6 未達的第一層硬阻塞**。應讓卸載器能明確核對安裝時的設定目錄，並補上「自訂目錄安裝 → 卸載 → 他人設定仍保留」的整合測試，維持既有所有權保護。

**[阻塞] B2：完整 BDD 驗收失敗，AC-7 的全數通過條件未成立。**

[acceptance-run-final.md:5](/Users/eason/playground/project/agent-context-mcp-server-records/agent-neutral-installer/acceptance-run-final.md:5) 明列「結論：不通過」，第 27–45 行逐案列出紅燈 commit 追溯失敗；第 49 行確認沒有核准例外。

對抗查證結果支持審查包所述原因：[ac_trace.py:1304](/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py:1304) 確實要求紅燈 commit 的 `Phase` trailer；抽查 `27760be…` 的實際 commit 訊息確實沒有此 trailer。**因此不能把這項失敗誤報成產品案例測試失敗，但也不能以 19/19 測試通過取代完整驗收成功。**

依 [request.md:35](/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/request.md:35)，以及檢查清單第 32–34 行，這是第一層硬阻塞。須先處理工具／流程不一致，再取得正式完整驗收成功結果；目前沒有可由審計者自行套用的豁免。

**[建議] 收斂「真實 HOME 零污染」的證據措辭。**

保存的前後雜湊中，`.claude.json` 確實不同；其餘四檔相同。`trial-log.md:9` 將差異歸因於外部 Claude 程序，並引用 mtime，但本次未取得足以獨立確認寫入來源的程序證據。宜保留「未觀察到安裝器修改相關設定」的有限結論，避免宣稱已完整證明歷史期間沒有污染。

此項未證明產品違規，不升列阻塞。

**4. 未驗證項目與原因**

- **完整 pytest、`verify_mvp.py`、完整 `ac_trace.py --run`：**需要建立測試目錄、DB 或報告，與本次嚴格唯讀限制不相容，未重跑。Shell here-document／here-string 嘗試亦遭沙盒拒絕建立暫存檔；該環境錯誤未當成產品缺陷。
- **B1 完整安裝後卸載重現：**未寫入隔離 home；已完成原始函式的無寫入反例測試與入口分支核對。
- **真實 AGY／Claude Code／Codex MCP 連線：**未執行，依規劃保留為使用者實機驗收。
- **全部紅燈歷史重播、動態變異測試及每階段修改邊界：**未全面重跑；已抽查紅燈內容、核准鏈與目前 diff，不能宣稱全部歷史流程均已獨立驗證。
- **本機記憶引用：**允許的 `workflow auditor --report context-map.md` 實測 exit 1，兩筆 `superpowers_docs` 引用回傳 `DOC_NOT_FOUND`；另一筆 approved-memory 引用查核成功。兩筆失效引用未作為本報告產品判定依據。
- **Linux 執行環境：**未實測；本次 Bash 執行與語法檢查限 macOS 3.2.57。

兩項阻塞均屬第一層「驗收標準未達／自動化驗證失敗」，不適用第二層重大三條件降為建議。

審計結論：需修正