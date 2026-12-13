M2 第 4 輪需修正。前輪 TOML 日期問題已修正，但 JSON 處理仍有兩項第一層阻塞：可能改變其他設定的數值，以及在預檢通過、進入備份步驟後才發生序列化失敗。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M2-R4-Fix-Builder-self-69fed454`
- 受審 SHA：`2f4786e336ff96a0a0eb325fc903144ea6c29b63`
- M2 基準：`9987df6`；本輪修正比對：`bae8a82..HEAD`。
- 已讀完指定的需求規格、352 行規劃、反偷懶檢查清單、M2 切片、審查包與前輪報告。
- 已全文讀取三個變更檔案，另核對測試共用工具、CLI／stdio 入口、驗收文件、context map 與執行 log。

以下程式碼路徑均相對上述工作目錄。本次審查 AC-4 的 M2 helper 部分；完整安裝器、多 Agent 預檢及 `--status` 整合屬後續里程碑。

`git diff --name-status 9987df6..HEAD` 僅列出允許的三個檔案。審查前後工作樹均乾淨，`git diff --check` 未回報問題。本次未修改任何檔案或執行 git 寫入。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| stdio 入口與參數 | 相符。`pyproject.toml:23`、`src/agent_context/cli.py:90–96`、`:316`；helper 產出見 `lib/ac_mcp_config.py:254–274`。 |
| helper 僅使用 stdlib | 靜態符合，見 `lib/ac_mcp_config.py:7–22`；未變更套件依賴。 |
| `--check` 四種狀態 | 分支已實作，見 `lib/ac_mcp_config.py:387–415`、`:1371–1465`；JSON 數值邊界仍有 B2。 |
| 原子寫入及冪等 | 同目錄暫存檔、`fsync`、`os.replace` 見 `lib/ac_mcp_config.py:312–342`；重跑位元組斷言見測試檔 `:160–173`、`:252–265`。磁碟效果未獨立重跑。 |
| 衝突無 `--backup` 回傳 4 | 實作見 `lib/ac_mcp_config.py:409–412`、`:1407–1410`、`:1702–1705`；原檔與無備份斷言見測試檔 `:316–320`、`:371–375`。 |
| 備份後更新 | 正常路徑具備備份內容斷言，見測試檔 `:332–340`、`:387–399`；全量預檢仍有 B2。 |
| 保留其他設定 | TOML 有重新解析及內容保留檢查，見 `lib/ac_mcp_config.py:1303–1354`；JSON 未完全達標，見 B1。 |
| `--remove` 僅移除目標 | 實作見 `lib/ac_mcp_config.py:430–454`、`:1474–1535`；JSON 同受 B1、B2 影響，文字格式另列建議。 |
| 必要旗標與禁止內容 | 明確包含 `--config-dir`、`--local-config`，見 `lib/ac_mcp_config.py:259–262`；禁止內容檢查見 `:265–268`；測試斷言見測試檔 `:63–81`。 |
| 損毀 JSON／TOML 拒絕 | JSON 嚴格解析見 `lib/ac_mcp_config.py:345–376`；磁碟不變斷言見測試檔 `:402–452`、`:1015–1042`。 |
| 前輪 fallback 日期缺陷 | 已修正。ASCII 日期規則見 `lib/ac_mcp_config.py:48–61`。本次記憶體實測四種模式均拒絕全形日期，回傳 3。 |
| 測試隔離與數量 | 獨立收集 **15 tests，exit 0**，與 `logs/m2-r4-verify.log:1–2` 的 `15 passed` 吻合。磁碟測試全部受唯讀限制。 |
| 修改邊界與路徑 | Diff 僅含允許的三檔；三檔掃描未發現非 `/Users/example/...` 的家目錄範例。完整路徑掃描未執行。 |

前輪問題的對抗查證結果：

- 全形日期、inline table 尾隨逗號、非法換行與 DEL 註解，均以真實 parser 及 CLI 邏輯重新查證，四種模式皆回傳 3。
- 合法的 inline table 內多行陣列仍被接受，未因修正而一律拒絕換行。
- 從測試 AST 取出本輪 **58 個差異案例**，在記憶體中獨立執行，接受／拒絕結果全部與 `tomllib` 一致。
- Python 測試已改名並增加版本探測，見 `tests/test_installer_mcp_config.py:838–873`。本機獨立探測為 Python **3.9.6**、無 `tomllib`；完整相容性測試仍未獨立通過。

反偷懶檢查未發現刪除關鍵斷言、skip、未實作 stub 或硬編碼案例答案。主要測試以 subprocess 執行真實 helper，並核對檔案、備份、權限及冪等結果；fallback 測試僅停用 `tomllib`。未執行變異測試，因此不宣稱已證明每個關鍵分支遭破壞時測試必然失敗。`sys.exit(main(sys.argv))` 是正常 CLI 入口，並非缺陷。

## 3. 問題清單

### [阻塞] B1：JSON 重新序列化會改變不相關欄位的數值

**證據：`lib/ac_mcp_config.py:360–364`、`:423–425`、`:450–452`。**

既有 JSON 的小數直接解析成 Python `float`，apply 與 remove 再重新序列化整份設定，可能改變其他欄位。

本次以真實 `handle_json` 執行邏輯測試，僅將磁碟讀取及寫入替換為記憶體輸入／輸出收集，得到：

```text
輸入：{"precise":9007199254740993.0,"mcpServers":{}}
結果：updated
準備寫入的其他欄位："precise": 9007199254740992.0
```

另以 `Decimal` 獨立比對真實 parser／serializer 的結果：

```text
原值：0.1234567890123456789
輸出：0.12345678901234568
相等：False
```

這是數值改變，超出文字縮排或表示方式調整，未達 AC-4「保留其他既有設定」。屬第一層規格未達，不以第二層重大三條件降為建議。

**修正要求：**保留非目標 JSON 數值的精確內容；若目前實作無法安全處理，必須在任何寫入前明確拒絕。補上 apply、remove 的數值保留或安全拒絕測試。

### [阻塞] B2：JSON 序列化未納入預檢，可能在備份步驟後才失敗

**證據：`lib/ac_mcp_config.py:414–425`、`:447–452`、`:1702–1711`。**

輸入：

```json
{"limit":1e400,"mcpServers":{}}
```

本次使用真實 `main`，以記憶體提供輸入，並用事件收集替代備份及寫檔，結果為：

| 操作 | 結果 |
|---|---|
| `--check` | rc 0，`missing` |
| `--apply --dry-run --backup` | rc 0，`updated` |
| `--apply --backup` | 先呼叫備份，再拋出未處理的 `ValueError`；未呼叫原子寫入 |

例外內容：

```text
Out of range float values are not JSON compliant: inf
```

`json.loads` 已將數值轉為 `inf`，但直到備份後的 `json.dumps(..., allow_nan=False)` 才拒絕。`main` 也未處理此 `ValueError`。

本次沒有實際建立備份；**備份呼叫先於例外**由記憶體事件確認，而實際建立檔案的實作為 `lib/ac_mcp_config.py:300–309`。因此目前無法滿足「全量預檢後才寫入」與「非 0 結束沒有寫入任何檔案」的契約，屬第一層規格未達。

**修正要求：**在 check、dry-run 與正式操作共用的預檢階段完成輸出序列化及可寫出性驗證；失敗須轉成既定錯誤碼，並確保尚未建立備份或其他檔案。

### [建議] I1：JSON remove 的文字格式仍未保留

`lib/ac_mcp_config.py:450–452` 固定以兩格縮排重新輸出整份 JSON。前輪建議仍成立；建議明確處理或記錄 M2「保留格式」的要求。本項不重複計入上述數值缺陷。

## 4. 未驗證項目與原因

1. **完整磁碟測試未獨立通過。**

   本次執行：

   ```bash
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -q -W error -p no:cacheprovider --capture=no --basetemp=.scratch/m2-r4-audit tests/test_installer_mcp_config.py
   ```

   **exit 1，15 errors**；全部在 fixture 建立暫存目錄時遭 `PermissionError`，尚未進入測試本體。這是唯讀沙盒限制，不當成產品測試失敗，也不宣稱獨立測試通過。

   已讀取既有 log 的 `15 passed in 10.41s`；該結果屬送審紀錄。

2. **備份、原子替換、權限、symlink 與實際磁碟保留效果未獨立重跑。**

   本次記憶體查證能證明解析、序列化及呼叫順序，不能替代磁碟整合驗證。

3. **本機記憶引用與來源雜湊未驗證成功。**

   唯讀 `workflow auditor --report …/review-pack-m2-r4.md` **exit 1**，兩個引用均為 `DOC_NOT_FOUND`。RAG approved 查詢為 `NO_HITS`，索引只列出 `gas` 專案；RAG auditor 雖 exit 0，僅檢查到無關的 draft，不能據此宣稱 M2 裁示已完整驗證。

4. **真實 Agent 載入、全套回歸、`verify_mvp.py`、BDD 完整驗收鏈及歷史 TDD 紅燈有效性未驗證。**

本輪存在第一層阻塞，不能以僅剩非硬阻塞疑慮的確認輪條件判定通過。

審計結論：需修正