M3 第 1 輪發現 1 項阻塞：多 Agent 寫入遇到後續目標失敗時，可能留下前面已完成的設定，違反「非零結束時零寫入」契約。

**1. 審查範圍與依據**

目標為指定工作目錄，受審 HEAD：`f96a45fa57fcc9be89e194fa72a9ecc05839c73c`，以 `2066af4` 為 M3 變更基準。

已讀完 `request.md`（41 行）、`milestones.md`（352 行）、`audit-checklist.md`（46 行）、`slice-m3.md`（101 行）、`review-pack-m3.md`（48 行），並核對三個變更檔案全文、adapter、共用函式庫、Python helper 相關呼叫路徑及原始驗證 log。

以下程式路徑均相對於目標工作目錄。全程未修改檔案或執行 git 寫入。

**2. 驗收標準逐項核對**

| 項目 | 核對結果與證據 |
|---|---|
| 依 adapter 解析路徑、格式並呼叫 helper | 已實作。`lib/ac-mcp-config.sh:23–76`、`:187–206`。 |
| check／status 與輸出格式 | 已實作。`lib/ac-mcp-config.sh:53–114`、`:208–211`；狀態與唯讀斷言見 `tests/test_installer_mcp_wrapper.py:351–401`。本次未完成動態測試。 |
| dry-run 零寫入 | helper 呼叫帶入 `--dry-run`，見 `lib/ac-mcp-config.sh:199–200`；測試比對前後檔案雜湊，見 `tests/test_installer_mcp_wrapper.py:294–311`。本次未完成動態測試。 |
| 多 Agent 衝突先檢查、無 backup 時零寫入 | 對設定內容衝突已有處理，見 `lib/ac-mcp-config.sh:139–174`；測試涵蓋後順位衝突及損毀檔案，見 `tests/test_installer_mcp_wrapper.py:82–167`。但完整預檢仍有阻塞，詳下一節。 |
| 三種 Agent 寫入、保留其他設定、重跑冪等 | 測試直接讀取 JSON／TOML、核對其他設定及重跑雜湊，見 `tests/test_installer_mcp_wrapper.py:217–291`。 |
| backup 路徑 | 測試核對備份數量、原始內容及更新後設定，見 `tests/test_installer_mcp_wrapper.py:314–348`。 |
| MCP 安全參數 | wrapper 明確傳入 config-dir、local-config；helper 建立唯讀 MCP 命令，見 `lib/ac_mcp_config.py:258–277`。測試核對完整 entry 與禁用字串，見 `tests/test_installer_mcp_wrapper.py:44–60`。 |
| Bash 3.2、修改範圍 | 本機 `/bin/bash` 為 `3.2.57`；語法檢查通過。diff 僅包含允許的三個檔案，禁止修改檔案未變動。 |

原始 `logs/m3-r1-verify.log:1–2` 記載 **9 passed in 7.02s**。本次獨立收集到 **9 tests collected**；不將原始 log 視為本次重跑通過。

**3. 問題清單**

**[阻塞] B1：完整預檢未涵蓋不可成立的目標父路徑，逐個寫入可能留下部分變更**

證據定位：`lib/ac-mcp-config.sh:143`、`:174`、`:186–207`。

目前預檢只呼叫 helper 的 `--check`。helper 在目標不存在時直接回報 `config-absent`，不檢查祖先路徑是否為一般檔案，見 `lib/ac_mcp_config.py:294–296`、`:607–619`。

本次以既有一般檔案作為父路徑，唯讀實測：

```bash
PYTHONDONTWRITEBYTECODE=1 /Users/eason/.cache/agent-context-py314-venv/bin/python -B lib/ac_mcp_config.py \
  --format json --config-path "$PWD/lib/ac-mcp-config.sh/blocked.json" \
  --ac-python /Users/example/venv/bin/python --ac-root /Users/example/ac \
  --ac-config-dir /Users/example/ac/config --ac-local-config /Users/example/local.yaml --check
```

結果：`config-absent`，exit `0`。該父路徑實際上是一般檔案，無法容納設定檔。

具體反例：隔離 home 內 `.codex` 為一般檔案，依序安裝 `agy,codex`。預檢會將兩個目標視為不存在；AGY 先寫入，Codex 隨後因父路徑錯誤失敗。wrapper 在 `:207` 直接回傳，沒有復原前一個 Agent 的變更。這個完整寫入反例因唯讀限制未動態執行，但呼叫路徑與遺漏檢查已有讀檔及唯讀實測支持。

這違反 `slice-m3.md:29–31` 的明確契約，屬第一層「規格未達」硬阻塞，不套用第二層重大三條件。應補齊目標路徑預檢及隔離回歸測試；若保留「任何非零皆零寫入」保證，也須處理寫入階段失敗後的復原。

**[建議] S1：dry-run 測試應同時核對目錄沒有新增**

`tests/test_installer_mcp_wrapper.py:297–311` 使用 `tree_hashes`；該工具只記錄檔案及符號連結，因此無法發現意外建立的空目錄。目前實作未見此副作用，故列建議。

**[建議] S2：修復審查包的記憶來源引用**

唯讀 `workflow auditor --report …/review-pack-m3.md` 回傳 exit `1`，兩筆引用為 `DOC_NOT_FOUND`。此外，審查包引用的 design spec 未列於 `context-map.md:42–45`。應更新成可解析的來源識別；本項屬證據追溯缺口，未據此推定產品程式有錯。

反偷懶核對：未發現既有測試被刪改、skip、核心邏輯 mock、硬編碼案例回傳或未實作 stub。核心測試確實檢查實際檔案內容與副作用；但未執行變異測試，不能宣稱已驗證變異敏感度。

**4. 未驗證項目與原因**

- **9 項測試未完成獨立重跑**：pytest 啟動擷取輸出時即因唯讀沙盒無可用暫存目錄而 exit `1`，尚未執行測試斷言。這是環境限制，不列為產品測試失敗。
- **多 Agent 部分寫入反例**：未執行實際寫入；已完成上述唯讀查證與程式路徑分析。
- **完整 Bash 執行流程**：Bash 3.2 的 here-string 亦被暫存檔限制擋下；語法檢查已通過。
- **RAG 約束完整性**：查詢 approved 裁示為 `NO_HITS`，索引僅列出 `gas` 專案；不能據此確認本專案沒有其他裁示。
- **全套測試、MVP、BDD 驗收鏈及真實 Agent 載入**：本次未執行，亦不將 M3 wrapper 審查延伸為完整 AC-4 或最終驗收通過。

審計結論：需修正