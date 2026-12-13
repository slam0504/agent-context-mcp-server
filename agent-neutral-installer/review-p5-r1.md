M5 第 1 輪需修正：互動選單的數字轉換會溢位，將超出範圍的輸入映射成有效 Agent。既有 67 項測試未涵蓋此案例。

## 1. 審查範圍與依據

目標為指定 M5 worktree，受審版本：

- 基準 SHA：`305fd7f2fc565dc0fa19455ccb74a8fedec4e546`
- 受審 SHA：`91e9daac5065cc41928a8715568d89ca29c1232d`

已讀完 `request.md`、`milestones.md`、`audit-checklist.md`、`slice-m5.md`、`review-pack-m5.md`，並全文檢查：

- `lib/installer-cli.sh`，479 行。
- `tests/test_installer_cli.py`，742 行。

另讀取 registry、MCP wrapper、測試共用工具、context map 與原始驗證 log，追查直接相依。

`git diff HEAD^ HEAD --name-only` 僅列出上述兩個允許檔案；禁止修改的 `install.sh`、`lib/ac-mcp-config.sh` 未變更。工作樹狀態為乾淨，`git diff --check HEAD^ HEAD` 無輸出。本次未修改任何檔案或執行 git 寫入。

## 2. 驗收標準逐項核對

以下程式路徑均相對於目標工作目錄。

| 核對項目 | 證據與結果 |
|---|---|
| 必要旗標解析 | `lib/installer-cli.sh:104–203` 支援六個必要旗標，另含後續安裝所需選項。獨立執行組合解析，得到 `rc=0 agents=agy,codex flags=1,1,1`。 |
| 未知旗標、缺值、空值與未指定 Agent | `lib/installer-cli.sh:74–82、123–133、175–199` 明確回傳 2；獨立執行 `ac_cli_parse_args --unknown` 確實拒絕。測試於 `tests/test_installer_cli.py:250–284` 檢查退出碼、錯誤訊息及 home 雜湊。 |
| 互動選單與偵測狀態 | `lib/installer-cli.sh:269–292` 列出編號、ID、名稱與 CLI 偵測結果，從 stdin 讀取；本次實際看到三個內建 Agent 選單。 |
| 接受編號、CSV ID、去除重複選取 | `lib/installer-cli.sh:304–350`；測試於 `tests/test_installer_cli.py:361–388、427–461` 覆蓋一般案例。但超大編號未正確拒絕，見阻塞項目。 |
| custom adapter | `tests/test_installer_cli.py:464–514` 建立實際 adapter，透過 `AC_AGENTS_DIR` 驗證編號與 ID 選取，未替換核心解析邏輯。此輪未能重跑。 |
| `--status` 唯讀與準確回報 | `lib/installer-cli.sh:425–478` 委派既有 `ac_mcp_status_agents`；後者於 `lib/ac-mcp-config.sh:317–325` 呼叫真實 helper 的 `--check`。測試於 `tests/test_installer_cli.py:602–742` 覆蓋四種註冊狀態、損毀設定及無效 Agent，並比較檔案雜湊與目錄項目。此輪未能完整重跑。 |
| Bash 3.2 與依賴限制 | 本機為 Bash `3.2.57`；`/bin/bash -n lib/installer-cli.sh` 及禁用語法掃描通過。變更未新增套件依賴。 |
| 測試總數與真實執行證據 | 獨立收集到 **67 tests**，與原始 log 的 `67 passed in 5.12s` 相符；此輪可獨立通過的兩項無暫存測試為語法／禁用語法檢查及選項重設。 |

M5 的 AC-2 因編號驗證缺陷未達；AC-4 的狀態查詢部分有實作與既有測試證據，但本輪整合重跑受限。`install.sh` 正式入口整合依規劃屬 M7，本次不將其尚未整合列為 M5 缺陷。

## 3. 問題清單與雙層阻塞判定

### [阻塞] B1：編號轉換溢位，超出範圍輸入被映射成有效 Agent

**定位：`lib/installer-cli.sh:333–338`。**

程式先執行：

```bash
idx_num=$((10#$token))
```

再以轉換後的整數檢查範圍。Bash 3.2 的整數溢位使輸入 `18446744073709551617` 變成 `1`，因此通過 `1..3` 檢查。

本次直接執行相同算式與範圍判斷，輸出：

```text
input=18446744073709551617 accepted_index=1
```

並以原始 `ac_cli_prompt_agents` 進行 trace，確認實際走到：

```text
idx_num=1
resolved_id=agy
mapped_csv=agy
```

後續 normalization 因唯讀沙盒無法建立 here-string 暫存檔而中止；因此本次**沒有宣稱完整函式成功返回**。但錯誤的範圍判斷與 Agent 映射已由原始程式實際證實。

這違反 `request.md:30` 的「無效輸入回傳非 0」要求，屬第一層「規格／AC 未達」，不套用第二層重大三條件降為建議。

修正應在算術轉換前確認數字範圍，並加入超大整數的回歸案例；現有 `tests/test_installer_cli.py:391–406` 僅包含 `0`、`-1`、`99` 等一般無效輸入。

### [建議] S1：修復審查包的來源引用

本機脈絡查核對 `review-pack-m5.md:39–40` 的兩個 `[ac:...]` 引用均回報 `DOC_NOT_FOUND`。這兩個引用確實出現在 `context-map.md:43`，但目前無法透過指定唯讀介面驗證有效性。

RAG auditor 雖回傳 `ok: true`，實際只檢查到 `gas` 專案的 `acceptance`、狀態為 `draft`；此結果不足以證明本專案所有生效裁示及來源雜湊均已核對。建議修復引用或補上可驗證的來源定位。

### 反偷懶檢查結果

- 未見刪改既有測試、skip、xfail、未實作 stub 或依測試輸入硬編碼答案。
- 核心解析與狀態查詢未被 mock；CLI 偵測使用假執行檔，屬外部環境隔離。
- 狀態測試使用真實 wrapper/helper，且驗證終點輸出及檔案不變。
- 未執行變異測試；歷史 TDD 紅燈證據未提供，不能確認其失敗原因。
- 第二層未另發現同時符合重大三條件的阻塞項目。

## 4. 未驗證項目與原因

1. **完整 67 項測試未能獨立重跑。**  
   使用 `PYTHONDONTWRITEBYTECODE=1`、`-W error`、停用 pytest cache 並指定工作目錄內 basetemp 後，pytest 仍在擷取輸出時因無可寫暫存目錄而退出 1。這是沙盒限制，不能認定為產品測試失敗。

2. **help、完整互動選取與 status 整合未能重跑。**  
   Bash 3.2 的 here-document／here-string 需要建立暫存檔，沙盒回報 `Operation not permitted`。無擷取模式抽查三項測試得到兩項通過、一項 help 測試受此限制失敗；隨後單獨重跑可執行的兩項，結果為 `2 passed`。

3. **原始 `67 passed` 僅為已讀取的既有 log。**  
   已核對測試收集數量，但不能將既有 log 表述成本輪獨立重跑通過。

4. **來源有效性仍有缺口。**  
   兩個 AC 引用回報 `DOC_NOT_FOUND`；RAG 結果未涵蓋本專案全部相關 approved 裁示。

5. **全套 MVP、BDD 驗收鏈及真實 Agent 載入未執行。**  
   分屬後續整合／最終驗收範圍，且本輪維持嚴格唯讀，不申請解除限制。

審計結論：需修正