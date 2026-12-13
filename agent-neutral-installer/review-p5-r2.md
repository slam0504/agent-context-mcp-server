M5 第 2 輪未發現阻塞問題；前輪的選單數字溢位已修正，七個新增邊界輸入均由原始函式獨立驗證為 exit 2。完整測試重跑受唯讀限制，以下明確區分本輪實測與既有執行紀錄。

## 1. 審查範圍與依據

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M5-R2-Fix-Builder-self-d27a25c3`

- 基準 SHA：`305fd7f2fc565dc0fa19455ccb74a8fedec4e546`
- 受審 SHA：`6d803dbb510ad92ac36295515c004b814796368a`
- 前輪 SHA：`91e9daac5065cc41928a8715568d89ca29c1232d`

已完整閱讀指定的需求規格、352 行里程碑規劃、反偷懶檢查清單、M5 切片、第二輪審查包及前輪報告，並全文檢查：

- `lib/installer-cli.sh`：488 行。
- `tests/test_installer_cli.py`：773 行。

另追查 registry normalization、MCP status wrapper、測試共用工具與 context map。

相對基準的變更僅有上述兩個允許檔案；`install.sh`、`lib/ac-mcp-config.sh` 未變更。第二輪測試差異僅新增七個案例，未刪改原有測試。`git diff --check` 通過，審查前後 `git status --porcelain` 均無項目。Git 曾回報無法建立系統快取，但仍成功取得上述結果。

本次未修改檔案，亦未執行 git 寫入。

## 2. 驗收標準逐項核對

以下程式路徑均相對於目標工作目錄。

| 項目 | 證據與判定 |
|---|---|
| 必要旗標解析 | `lib/installer-cli.sh:103–202` 支援六個必要旗標。本輪組合實測得到 `exit=0 agents=agy,codex flags=1,1,1`。 |
| 未知旗標、缺值、空值與未選 Agent | `lib/installer-cli.sh:73–100、120–134、174–198` 明確拒絕；`tests/test_installer_cli.py:250–284` 驗證 exit 2、錯誤訊息與隔離 home 雜湊。 |
| 選單從 stdin 讀取並顯示偵測狀態 | `lib/installer-cli.sh:268–300`；測試於 `tests/test_installer_cli.py:336–358` 檢查編號、ID、名稱及 CLI found／not found。 |
| 編號、CSV ID、混合與重複選取 | `lib/installer-cli.sh:303–360`；`tests/test_installer_cli.py:361–388、458–492` 驗證選取終點與去除重複結果。 |
| 前輪溢位缺陷 | `lib/installer-cli.sh:332–347` 先移除前導零，拒絕零值與超出位數的數字，再進行範圍及算術計算。本輪直接呼叫原始 `ac_cli_prompt_agents`，七個新增輸入全部 exit 2 且回報 `out of range`。前輪 B1 已解除。 |
| 自訂 adapter | `tests/test_installer_cli.py:495–545` 建立實際 adapter，透過 `AC_AGENTS_DIR` 驗證編號及 ID 選取，未替換核心解析函式。 |
| `--status` 準確且唯讀 | `lib/installer-cli.sh:434–488` 委派既有 wrapper；`lib/ac-mcp-config.sh:317–325` 使用 helper `--check`。`tests/test_installer_cli.py:633–773` 覆蓋四種註冊狀態、損毀設定與無效 Agent，並比較雜湊及目錄項目。完整動態證據來自既有 log，本輪未能獨立重跑。 |
| Bash 3.2 與依賴限制 | 本輪使用 Bash `3.2.57`；語法檢查及禁用語法掃描 exit 0。變更未新增套件依賴或設定寫入路徑。 |
| 測試數量 | 本輪獨立收集到 **74 tests**，與既有 `logs/m5-r2-verify.log:1–3` 的 **74 passed in 5.74s** 相符。另有三項無暫存需求的測試獨立通過。 |

七個獨立重跑的邊界輸入為：

```text
00
000
9223372036854775808
18446744073709551617
18446744073709551618
99999999999999999999999
1,18446744073709551617
```

執行方式為 Python `subprocess.run` 以管線輸入 `/bin/bash -c 'source lib/installer-cli.sh; ac_cli_reset_options; ac_cli_prompt_agents'`；各子程序均 exit 2，彙總斷言程序 exit 0。

本里程碑涵蓋 AC-2 的 CLI 元件與 AC-4 的 status 部分。`install.sh` 正式入口整合依 `milestones.md:230–250` 屬 M7，不列為 M5 缺陷。

## 3. 問題清單與雙層阻塞判定

### [阻塞]

無。

前輪 B1 已以實際程式與原始函式重跑確認解除。未發現第一層的產品測試失敗、AC 缺漏、越界修改、假測試、stub 或安全缺陷；亦未發現同時符合第二層重大三條件的問題。

本輪 pytest 的 fixture 錯誤發生於建立暫存目錄，未到達產品斷言，因此不將它誤判為產品測試失敗。

### [建議] S1：修復審查包的來源引用

`review-pack-m5-r2.md:40–41` 的兩個 `[ac:...]` 引用，經指定唯讀 auditor 查核仍回報兩項 `DOC_NOT_FOUND`，exit 1。

對照 `context-map.md:43–45`，其中 plan 引用有記錄，但審查包所列 design 引用未出現在該段來源清單。建議補上可解析的來源定位並同步 context map。

RAG auditor 雖 exit 0、回報 `ok: true`，實際僅核對 `gas` 專案的 `acceptance`，狀態為 `draft`；不能據此宣稱本專案的 approved 裁示與來源雜湊已完整驗證。

此項屬來源可追溯性缺口，尚無證據指出實作違反約束，維持建議。

### 反偷懶檢查

- 第二輪僅新增七個測試，未刪除、放寬、skip 或 xfail 原有案例。
- 核心選取、解析及 status 流程未被 mock；假 CLI 僅用於隔離執行檔偵測環境。
- 測試檢查選取結果、具體狀態、錯誤訊息及檔案不變，未只停在初始化或 exit 0。
- 未見依測試輸入硬編碼答案、除錯殘留或未實作佔位符。
- 未執行變異測試；歷史 TDD 失敗紀錄未提供，因此不宣稱已驗證其失敗原因。

## 4. 未驗證項目與原因

1. **完整 74 項測試未能獨立完成。**  
   本輪執行：

   ```bash
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
   /Users/eason/.cache/agent-context-py314-venv/bin/python \
   -m pytest -q -W error -p no:cacheprovider -s \
   --basetemp=.scratch/audit-m5-r2 tests/test_installer_cli.py
   ```

   結果 exit 1：`3 passed, 71 errors`。錯誤發生於 fixture 建立暫存目錄；另以現存工作目錄為父目錄抽查，明確得到 `PermissionError: Operation not permitted`。未申請解除唯讀限制。

2. **既有 74 passed 是已讀取的執行紀錄。**  
   `logs/m5-r2-verify.log:1–3` 與審查包一致，但不能表述為本輪獨立重跑全部通過。本輪獨立通過的是語法檢查、help、選項重設，以及七個邊界輸入的直接驗證。

3. **完整有效選取、自訂 adapter 與混合 status 整合未重跑。**  
   測試需建立隔離檔案；既有 normalization 亦使用 Bash here-string。此次依程式、測試及既有 log 核對。

4. **來源完整性、全套整合與使用者驗收未完成。**  
   兩個 AC 引用仍無法解析；RAG 結果未涵蓋本專案。全套 MVP、BDD 驗收鏈及真實 Agent 載入屬後續整合／最終驗收，本輪未執行。

審計結論：通過