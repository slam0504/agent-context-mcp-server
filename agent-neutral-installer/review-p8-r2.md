M8 第 2 輪仍有 **1 項阻塞**：路徑歸屬檢查已補上，但未核對執行檔歸屬，仍可能移除使用者自訂的 MCP／hook。

**1. 審查範圍與依據**

目標為指定工作目錄 `subagent-M8-R2-Fix-Builder-self-da88a46a`。以下程式路徑皆相對於該目錄。

- 基準 SHA：`097fa8ea5fd56c1653431e2f535fd063c930edc4`
- 受審 SHA：`9297b562d9c59fdbc437dde33c8f9b0d91e3a7e7`
- 已完整閱讀：需求規格、352 行里程碑規劃、反偷懶檢查清單、M8 切片、R2 審查包及 R1 審計報告。
- 已分段讀完四個變更檔案，並查閱安裝端、MCP remove helper、測試共用工具與執行 log。
- 相對基準僅變更允許的四個檔案；禁止修改的三個檔案未變更。審查前後 `git status --porcelain` 均無變更項目。全程未修改檔案或執行 git 寫入。

**2. 驗收標準逐項核對**

| 項目 | 核對結果與證據 |
|---|---|
| hooks 安裝工具無 remove 模式時新增獨立 helper | 符合。`scripts/apply_claude_hooks.py:24–43` 無 remove 選項；新增 `lib/ac_hooks_remove.py`。 |
| 預設預覽，不寫入或刪除 | 程式與既有測試支持。`uninstall.sh:938–1003` 在建立快照前結束；測試於 `tests/test_installer_uninstall.py:276–310` 比對雜湊及目錄。本次缺檔預覽亦正常完成。 |
| `--yes` 僅移除本安裝器寫入的 MCP／hooks | **未完全達成**。路徑已比對，但執行檔仍未綁定安裝資訊，見阻塞 B1。 |
| 保留其他 entry、自訂 hooks | 一般及其他安裝路徑案例有涵蓋：測試 `:350–398、1017–1225、1228–1410`；僅替換執行檔的案例仍有缺口。 |
| `--purge-config` 必須搭配 `--yes` | 符合。`uninstall.sh:720–722`；本次實測單獨使用回傳 exit 2。 |
| 只有 purge 才刪除本機設定 | 程式與既有測試支持。`uninstall.sh:1110–1124`；測試 `:426–470` 核對相鄰設定、記憶與 DB 保留。 |
| 缺檔、重複卸載維持冪等 | 測試 `:404–423、462–470、1404–1410` 核對雜湊及 mtime；完整寫入流程本次未重跑。 |
| 預檢失敗不改檔、執行失敗回復 | 測試 `:597–642、681–789` 涵蓋損毀設定、重疊路徑、權限失敗及回復。本次僅完成靜態核對。 |
| Bash 3.2、stdlib、修改邊界 | `bash -n uninstall.sh` 及禁用語法檢查通過；系統 Bash 為 3.2.57。新 helper imports 均為 stdlib；未新增核心相依。 |

既有 `logs/m8-r2-verify.log:1–2` 記錄 **15 passed in 54.52s**；這是已保存的 Builder 執行證據。本次獨立執行：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/Users/eason/.cache/agent-context-py314-venv/bin/python -B \
-m pytest --collect-only -q -s -p no:cacheprovider -W error \
tests/test_installer_uninstall.py
```

結果為 exit 0，收集 **15 項測試**，與 log 一致。

反偷懶核對未發現 skip、未實作 stub 或將卸載核心邏輯 mock 掉的情況。既有測試調整主要配合新增歸屬參數及完整安裝命令，未見刪除核心終點斷言；但沒有以變異測試實證其敏感度。

**3. 問題清單**

**[阻塞] B1：歸屬判定未核對執行檔，仍會移除使用者修改過的命令。**

定位：

- MCP：`uninstall.sh:255–264` 只驗證 command 的基本格式及禁止條件，未與安裝使用的 Python 比對；通過後於 `:1050–1061` 呼叫依名稱移除。
- hooks：`lib/ac_hooks_remove.py:258–263` 只要求絕對路徑且不屬少數 shell 命令，未與安裝執行檔比對；`:345–364` 據此移除。
- 安裝端實際保存指定執行檔：`lib/ac_mcp_config.py:274–277`、`lib/installer-steps.sh:240–246`。

反例是保留本安裝的 repo、config、local-config 及參數，但將執行檔改為使用者自己的 wrapper。此時命令已有使用者自訂行為，仍被視為本安裝器管理的項目。

本次唯讀反證直接執行從 shell 原文擷取的 `_is_owned_entry()`，以及實際 `remove_installer_hooks()`，未替換判定邏輯，輸出：

```text
MCP custom executable classified owned: True
Custom hook removal: ({}, True)
R1 foreign hook preserved: True
```

MCP 使用 `/opt/user-owned/custom-mcp`；hook 使用 `/opt/user-owned/custom-hook`。後者在記憶體中被完整移除。未執行磁碟刪除。

對抗查證結果：**R1「另一組路徑」的反例已修正**，但執行檔不同而其餘路徑相同的情況仍未保留。新增測試改變了多個欄位，尚未隔離驗證此情況。

應依可驗證的安裝資訊核對執行檔；無法確認時保留並回報，補上「只替換執行檔」的 MCP JSON／TOML 與 hooks 測試。此項直接涉及 **AC-6 未達及誤刪風險，屬第一層硬阻塞**。

**[建議] S1：修正本機記憶引用並重新查證。**

指定 AC auditor 命令回傳 exit 1，兩筆引用均為 `DOC_NOT_FOUND`。`context-map.md:42–45` 記錄 Plan 3，但未記錄審查包引用的 design 文件。這是來源完整性問題，不單獨判定產品缺陷。

雙層判定：B1 適用第一層；S1 未構成產品必然錯誤，不提升為阻塞。

**4. 未驗證項目與原因**

- **完整 pytest 未獨立重跑**：測試須建立 fixture、隔離 home、備份及回復檔案，違反本次嚴格唯讀限制；僅重跑無寫入的收集。
- **磁碟刪除、備份、回復未實測**：本次反證只執行記憶體判定與轉換。
- **TDD 原始失敗原因、變異測試未驗證**：未取得原始失敗 log，且未修改實作植入錯誤。
- **RAG 裁示完整性未確認**：補上 `--report` 後 auditor 為 exit 0，但只查核到 `gas/acceptance` draft，不能視為本專案 approved 裁示已完整核對。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入未執行**：屬後續整合或使用者驗收範圍。
- Git 唯讀命令出現系統快取建立遭拒的警告，但仍取得 SHA、diff 與狀態輸出；未要求提升權限。

審計結論：需修正