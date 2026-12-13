M2 第 2 輪仍有一項阻塞：沒有 `tomllib` 時，fallback parser 仍接受非法 TOML，未達「嚴格解析、損毀設定拒絕」要求。前輪四項具體案例已修正；本次未修改任何檔案或執行 git 寫入。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M2-R2-Fix-Builder-self-d0c046df`
- 受審 SHA：`ca046d1a6a49bcc36d1a54376b6f73265a77fe0a`
- M2 基準：`9987df6`；本輪修正另比對 `426c96b..HEAD`。
- 已全文讀取指定的需求、352 行規劃、檢查清單、切片、審查包、前輪報告，以及三個變更檔案。
- 另核對 CLI／stdio 入口、共用測試工具、workflow 參考 parser 與既有驗證 log。

以下程式碼路徑皆相對上述工作目錄。審查涵蓋 AC-4 的 M2 helper 部分；完整安裝器、多 Agent 預檢與 `--status` 整合依規劃屬後續里程碑。

`git diff --name-status 9987df6..HEAD` 僅列出允許的三個檔案；審查前後 `git status --porcelain=v1` 均無項目。Git 有嘗試建立系統快取遭拒的警告，但仍返回上述查詢結果。

## 2. 驗收標準逐項核對

| 項目 | 結果與證據 |
|---|---|
| stdio 入口與參數 | 相符。`pyproject.toml:23`、`src/agent_context/cli.py:90–96`、`:316`；helper 產生 `python -B -m agent_context.cli mcp`，見 `lib/ac_mcp_config.py:246–265`。 |
| 僅用標準函式庫 | 靜態符合，見 `lib/ac_mcp_config.py:7–22`；沒有變更套件依賴。 |
| `--check` 四種狀態 | 分支存在，見 `lib/ac_mcp_config.py:380–407`、`:1362–1455`。磁碟測試未能獨立重跑。 |
| 原子寫入、冪等 | 使用同目錄暫存檔、`fsync`、`os.replace`，見 `lib/ac_mcp_config.py:304–334`；相同 entry 提前返回，見 `:397–398`、`:1391–1392`。測試比對重跑後完整位元組，見 `tests/test_installer_mcp_config.py:160–173`、`:252–265`。 |
| 衝突無備份回傳 4、有備份先備份 | 分支符合，見 `lib/ac_mcp_config.py:399–417`、`:1394–1460`、`:1692–1695`。測試檢查原檔、備份內容及其他 server，見測試檔 `:307–340`、`:362–399`。 |
| remove 只移除指定 entry | JSON 見 `lib/ac_mcp_config.py:422–446`；TOML 見 `:1464–1525`，且重新解析、核對其他資料。JSON 格式保留仍有建議事項。 |
| 必要設定參數與禁止內容 | 已強制要求 local config，見 `lib/ac_mcp_config.py:1605–1618`；產出明確包含兩個設定旗標，見 `:251–254`，禁止內容檢查見 `:257–260`。 |
| 損毀 JSON 拒絕 | 前輪 NaN、Infinity、重複鍵案例已修正，見 `lib/ac_mcp_config.py:337–368`；本次記憶體實測均拋出 `ConfigParseError`。 |
| 嚴格 TOML／損毀輸入拒絕 | **未達標，見阻塞 B1。** 前輪 Unicode escape 案例已修正，但仍有其他非法輸入被接受。 |
| 結束碼 | 常數與例外分流已對齊，見 `lib/ac_mcp_config.py:24–28`、`:1692–1701`；本次實測未知參數、缺少 local config 均回傳 2。 |
| 測試隔離與真實斷言 | 13 個案例均使用 `tmp_path`；主要測試以 subprocess 呼叫真實 helper，見測試檔 `:31–45`。未發現核心邏輯被 mock、硬編碼測試答案或未實作 stub。 |
| 修改邊界與路徑 | Diff 僅含允許的三個檔案；新增程式與測試中的家目錄範例皆為 `/Users/example/...`。未執行完整 path-leak 驗證器。 |

前輪批評的對抗查證結果：

- **B1 結束碼：**具體錯誤已修正；用法錯誤實測為 2。
- **B2 local config 可省略：**已修正；缺少參數實測為 2，直接建構 entry 亦有拒絕檢查。
- **B3 JSON 非標準常數與重複鍵：**具體案例已拒絕。
- **B4 Unicode escape：**surrogate、超出範圍的 escape 均已拒絕；有效 Unicode 的對照測試仍保留，見測試檔 `:1048–1064`。

反偷懶檢查方面，獨立收集結果為 **13 tests collected，exit 0**，與既有 log 的 13 個案例吻合。測試包含實際檔案內容、備份、權限與冪等斷言；但本次未執行變異測試，不能宣稱已證明所有關鍵分支被破壞時測試必然失敗。

## 3. 問題清單

### [阻塞] B1：fallback parser 仍接受非法 TOML

**證據：**

- `lib/ac_mcp_config.py:820`、`:828`、`:861`：inline table 使用允許換行與註解的空白處理。
- `lib/ac_mcp_config.py:831–836`、`:862–866`：逗號後可直接遇到 `}`，接受尾隨逗號。
- `lib/ac_mcp_config.py:532`：註解檢查未拒絕 DEL（U+007F）。
- `lib/ac_mcp_config.py:1291–1296`：沒有 `tomllib` 時不執行標準 parser 驗證。

本次以記憶體輸入實測以下三例：

| 輸入，以跳脫字元表示 | `tomllib.loads` | fallback parser | `handle_toml` 套用預覽 |
|---|---|---|---|
| `x={a=1,}\n` | 拒絕 | 接受 | `updated` |
| `x={\na=1\n}\n` | 拒絕 | 接受 | `updated` |
| `x=1 # bad\x7fcomment\n` | 拒絕 | 接受 | `updated` |

查證時將 `tomllib` 設為 `None`，僅替換 `read_target_text` 提供輸入，並使用 `dry_run=True`；解析及產出驗證均執行真實 helper 邏輯，沒有磁碟寫入。

已反查 workflow 參考實作，其 inline-table parser 也有相同處理；但參考實作不能取代本次明訂的嚴格解析要求。Python 3.9 是規劃明列的支援路徑，不能依賴較新 Python 的額外驗證補救。

**修正要求：**補齊 fallback 的非法輸入檢查，並在無 `tomllib` 路徑加入 check、apply、backup、remove 的拒絕及原檔不變測試。

本項屬第一層「規格未達」，直接阻塞；不以第二層重大三條件降低處理等級。

### [建議]

1. **I/O 測試在 root 下靜默略過。**  
   `tests/test_installer_mcp_config.py:1098–1100` 直接 `return`，會計入通過卻沒有執行斷言。建議補上該環境仍可驗證的錯誤路徑。

2. **Python 3.9 測試名稱不保證實際版本。**  
   測試檔 `:840` 在系統 Python 不存在時改用目前 interpreter。新增的 `tomllib=None` 測試已改善分支覆蓋，但 interpreter 相容性仍應另外明確記錄。

3. **JSON remove 的格式保留仍需釐清。**  
   `lib/ac_mcp_config.py:442–444` 會重新序列化整份 JSON；測試檔 `:679–680` 只核對資料內容。若「保留格式」包含其他 entry 的縮排與換行，應補明確斷言。

以上未判為第二層阻塞；本次結論由 B1 決定。

## 4. 未驗證項目與原因

1. **完整 pytest 未完成獨立重跑。**

   執行：

   ```sh
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error -p no:cacheprovider -s --basetemp=./.scratch/audit-m2-r2-readonly tests/test_installer_mcp_config.py --tb=line
   ```

   **exit 1**。13 個案例皆在 fixture 建立暫存目錄時遭 `PermissionError`，尚未進入測試本體。這是唯讀沙盒限制，不能當成產品測試失敗，也不能宣稱獨立測試通過。

   已讀取 `logs/m2-r2-verify.log:1–2`，內容為 `13 passed in 5.97s`；這是既有執行紀錄。

2. **實際備份、原子替換、權限、symlink 與磁碟上的資料保留**未獨立重跑。目前證據為程式碼、測試斷言及既有 log。

3. **本機記憶引用驗證仍失敗。**  
   唯讀 `workflow auditor --report …/review-pack-m2-r2.md` **exit 1**，兩個引用皆為 `DOC_NOT_FOUND`。`context-map.md:43–45` 亦未完整列出審查包的設計規格引用，無法確認其來源雜湊。

   RAG auditor **exit 0**、無 failures，但只檢查到 `gas` 專案的 `acceptance` draft，不能據此宣稱 M2 相關 approved 裁示已完整驗證。

4. **真實 Agent 載入、全套回歸、`verify_mvp.py`、BDD 完整驗收鏈與歷史 TDD 紅燈有效性**未驗證；不以本次靜態審查或既有通過數量替代。

審計結論：需修正