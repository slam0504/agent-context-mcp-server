M8 第 3 輪仍有 **1 項功能阻塞**：前輪執行檔反例已修正，但含符號連結與 `..` 的路徑仍可能被誤認為本安裝項目。

**1. 審查範圍與依據**

工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-R3-Fix-Builder-self-bc228466`。以下程式路徑皆相對於此目錄。

- 基準 SHA：`097fa8ea5fd56c1653431e2f535fd063c930edc4`
- 受審 SHA：`027343a199fbb96c911c7793751099850ef3d067`
- 已完整閱讀指定需求、里程碑規劃、檢查清單、M8 切片、R3 審查包與 R2 報告。
- 已分段讀完四個變更檔案，並查閱安裝端、共用測試工具及保存的驗收 log。
- 相對基準僅變更允許的四個檔案，禁止修改檔案未變更。審查前後 `git status --porcelain` 均無變更項目；未修改檔案或執行 git 寫入。

**2. 驗收標準逐項核對**

| 驗收項目 | 結果與證據 |
|---|---|
| hooks 安裝工具無 remove 模式時新增獨立 helper | 符合。`scripts/apply_claude_hooks.py:24–43` 無 remove 選項；新增 `lib/ac_hooks_remove.py`。 |
| 預設預覽，零寫入、零刪除 | 程式及既有測試支持。`uninstall.sh:1068–1133` 在建立快照前結束；`tests/test_installer_uninstall.py:279–314` 比對雜湊與目錄。本次缺檔預覽 exit 0，確認未建立目標 home。 |
| `--yes` 僅移除本安裝器項目 | **未完全達成**，見 B1。移除入口為 `uninstall.sh:1181–1192`、`lib/ac_hooks_remove.py:392–412`。 |
| 保留其他 MCP、自訂 hooks | 一般案例、其他安裝路徑及只替換執行檔均有終點斷言：測試 `:362–405、1128–1537、1540–1778`；符號連結搭配 `..` 尚有缺口。 |
| `--purge-config` 必須搭配 `--yes` | 符合。`uninstall.sh:816–818`；本次 `/bin/bash uninstall.sh --purge-config` 實測 exit 2。 |
| 只有 purge 才刪除本機設定 | 程式及既有測試支持。`uninstall.sh:1242–1256`；測試 `:436–480` 核對相鄰設定、記憶及 DB 保留。 |
| 缺檔、重複卸載維持冪等 | 測試 `:411–433、472–480、1528–1537` 核對雜湊及 mtime；本次未重跑寫入流程。 |
| 全量預檢、原子寫入、失敗回復 | `uninstall.sh:957–1066` 完成預檢後才進入套用；hooks 原子替換在 `lib/ac_hooks_remove.py:564–599`。測試 `:608–661、723–842` 涵蓋預檢失敗及中途回復。 |
| Bash 3.2、stdlib、依賴與修改邊界 | 本次語法及禁用語法檢查 exit 0；系統 Bash 為 3.2.57。新 helper imports 均為 stdlib，`pyproject.toml:9–20` 維持既有依賴。 |

保存的 `logs/m8-r3-verify.log:1–2` 記錄 **18 passed in 71.98s**，屬 Builder 執行證據。

本次獨立執行：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/Users/eason/.cache/agent-context-py314-venv/bin/python -B \
-m pytest --collect-only -q -s -p no:cacheprovider -W error \
tests/test_installer_uninstall.py
```

結果 exit 0，收集 **18 項測試**，與保存 log 一致。

反偷懶核對：未發現 skip、未實作 stub 或將卸載核心邏輯 mock 掉。Python stub 用於安裝環境準備；卸載仍呼叫實際腳本並檢查檔案結果。R3 對既有測試的調整主要是傳入安裝執行檔，未見刪除核心終點斷言。未執行變異測試，不能宣稱已實證所有測試的錯誤偵測能力。

**3. 問題清單**

**[阻塞] B1：消去 `..` 後才解析符號連結，可能誤刪不同執行檔的 MCP／hook。**

定位：

- `uninstall.sh:280–285`：先 `_norm_abs()`，字串相同就直接判定相符。
- `lib/ac_hooks_remove.py:223–228`：相同處理方式。
- 判定後的移除路徑：`uninstall.sh:1181–1192`、`lib/ac_hooks_remove.py:392–412`。

`normpath()` 只做字串整理，不能在存在符號連結時代表作業系統的路徑解析。例如本機 `/var` 是指向 `/private/var` 的符號連結：

```text
預期執行檔：/opt/ac/.venv/bin/python
實際命令：  /var/../opt/ac/.venv/bin/python

實際命令 realpath：/private/opt/ac/.venv/bin/python
預期命令 realpath：/opt/ac/.venv/bin/python
```

本次從 `uninstall.sh` 原文擷取實際判定函式，並載入實際 hooks helper，在記憶體中只替換執行檔、保留其餘安裝參數，實測 exit 0：

```text
symlink/.. MCP classified owned: True
symlink/.. hook result: ({}, True)
```

因此，指向不同位置的 MCP 被判為可移除，hook 則在記憶體轉換中被完整移除。未執行磁碟刪除；上述測試也未聲稱反例執行檔存在或可啟動。

對抗查證同時確認：R2 原本的 `/opt/user-owned/custom-mcp`、`custom-hook` 反例現在均會保留，**前輪問題已修正**；本項是不同的路徑語意缺陷。

建議在消去 `..` 前保守拒絕不確定的路徑，或依原始父目錄解析符號連結，同時保留 venv 執行檔名稱的區別。補上隔離目錄中「符號連結＋`..` 指向另一個執行檔」的 MCP／hooks 測試。

此項直接違反 AC-6 的自訂設定保留要求，屬第一層硬阻塞；不因案例較少見而降為建議。

**[阻塞] B2：補充自動化檢查失敗。**

證據：`git diff --check 097fa8e HEAD` exit 2。

輸出定位：`tests/test_installer_uninstall.py:2031: new blank line at EOF.`

這是格式問題，未發現因此造成執行錯誤；但依本次檢查清單「自動化驗證失敗」的第一層規則列為阻塞。

**[建議] S1：修正本機記憶引用後重新查證。**

對 R3 審查包執行指定 AC auditor 命令回傳 exit 1，兩筆引用均為 `DOC_NOT_FOUND`。`context-map.md:42–45` 亦未記錄審查包引用的 design 文件。

這項失敗屬來源查證問題，未建立產品行為錯誤的證據，依第二層判定保留為建議。

**4. 未驗證項目與原因**

- **完整 pytest、磁碟卸載、備份及回復未獨立重跑**：需要建立 fixture、隔離 home 和快照，違反嚴格唯讀限制；本次僅完成收集、靜態核對與記憶體測試。
- **TDD 原始失敗與變異測試未驗證**：未取得原始失敗 log，且未修改實作植入錯誤。
- **RAG 裁示完整性未確認**：approved 查詢無命中；索引僅列出 `gas`。來源驗證回報無違規，不能據此認定已涵蓋本專案裁示。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入未執行**：屬後續整合或使用者驗收。
- 初次記憶體測試因 shell heredoc 需要暫存檔而遭沙盒拒絕；已改用不需暫存檔的 `python -B -c` 完成相同查證。
- Git 唯讀命令出現系統快取建立遭拒的警告，但仍取得 SHA、diff 與狀態結果；未提升權限。

審計結論：需修正