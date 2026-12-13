M8 第 4 輪未發現產品功能阻塞；前輪兩項阻塞均已解除。完整 pytest 採保存紀錄佐證，本次獨立驗證限於唯讀檢查與記憶體測試。

**1. 審查範圍與依據**

目標工作目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M8-R4-Fix-Builder-self-99c20d47`

以下程式路徑皆相對於此目錄。

- 基準 SHA：`097fa8ea5fd56c1653431e2f535fd063c930edc4`
- 受審 SHA：`5df741a3754c0af61b66e6a70ed43d793e4061d6`
- 已完整閱讀指定的需求規格、352 行里程碑規劃、反偷懶檢查清單、M8 切片、本輪審查包與前輪報告。
- 已分段讀完四個變更檔案，並查閱 hooks 安裝端、MCP 移除 helper、測試共用工具及保存的驗收 log。
- 相對基準僅變更允許的四個檔案，禁止修改檔案未變更。審查前後 `git status --porcelain` 均無變更項目。
- 本次未修改檔案、未執行 git 寫入。

**2. 驗收標準逐項核對**

| 驗收項目 | 核對結果與證據 |
|---|---|
| hooks 安裝工具無 remove 模式時新增獨立 helper | 符合。`scripts/apply_claude_hooks.py:24–43` 無 remove 選項；本輪提供 `lib/ac_hooks_remove.py`。 |
| 預設僅預覽，不寫入或刪除 | 符合。`uninstall.sh:1068–1133` 在建立快照前結束；測試 `tests/test_installer_uninstall.py:279–314` 比對檔案雜湊與目錄。本次缺檔預覽 exit 0，目標 home 未建立。 |
| `--yes` 僅移除本安裝項目 | 符合本次查證。MCP 判定核對執行檔、完整參數及環境：`uninstall.sh:294–350`；hooks 核對命令及項目欄位：`lib/ac_hooks_remove.py:280–352`。 |
| 保留其他 MCP 與自訂 hooks | 測試具有移除與保留的終點斷言：`tests/test_installer_uninstall.py:362–405、1128–1537、1540–1778`。本次記憶體實測亦確認替換執行檔的項目會保留。 |
| 修正符號連結搭配 `..` 的誤判 | 已解除前輪 B1。`uninstall.sh:243–292`、`lib/ac_hooks_remove.py:211–261` 直接解析原始路徑；執行檔保留檔名區別。新增測試 `tests/test_installer_uninstall.py:2033–2390` 涵蓋 JSON、TOML、hooks，以及設定參數與 `PYTHONPATH` 的反例。 |
| `--purge-config` 必須搭配 `--yes` | 符合。`uninstall.sh:810–813`；本次 `/bin/bash uninstall.sh --purge-config` 實測 exit 2，明確回報缺少 `--yes`。 |
| 只有 purge 才移除本機設定 | 符合。刪除限定於 `uninstall.sh:1242–1256`；測試 `tests/test_installer_uninstall.py:436–480` 核對相鄰設定、記憶及 DB 保留。 |
| 缺檔與重複卸載維持冪等 | 測試 `tests/test_installer_uninstall.py:411–433、472–480、1528–1537` 核對雜湊與 mtime；本次缺檔預覽亦成功。磁碟套用流程未獨立重跑。 |
| 全量預檢、原子寫入及失敗回復 | `uninstall.sh:957–1066` 完成預檢後才套用；`lib/ac_hooks_remove.py:567–607` 使用同目錄暫存檔與原子替換。測試 `tests/test_installer_uninstall.py:608–661、723–842` 涵蓋預檢失敗、途中失敗與回復結果。 |
| Bash 3.2、stdlib 與修改邊界 | 本次語法、禁用語法及 diff 檢查均 exit 0；實際 Bash 為 3.2.57。新 helper imports 均為 stdlib；`pyproject.toml:9–20` 維持既有依賴。 |

本次獨立執行的機械檢查：

```text
/bin/bash -n uninstall.sh
! rg -n 'declare -A|mapfile|readarray' uninstall.sh
git diff --check 097fa8ea5fd56c1653431e2f535fd063c930edc4 HEAD
```

合併執行結果 exit 0，前輪 B2 的檔尾空白問題已解除。

測試收集指令：

```text
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/Users/eason/.cache/agent-context-py314-venv/bin/python -B \
-m pytest --collect-only -q -s -p no:cacheprovider -W error \
tests/test_installer_uninstall.py
```

結果 exit 0，收集 **19 項測試**。保存的 `logs/m8-r4-verify.log:1–2` 記錄 **19 passed in 75.06s**；這是既有執行證據，不是本次完整重跑結果。

對抗查證另從實際腳本擷取判定函式，搭配實際 hooks helper，在記憶體測試四種執行檔，結果 exit 0：

```text
正常預期路徑：MCP owned=True，hook removed=True
/var/../...：MCP owned=False，hook removed=False
自訂執行檔：MCP owned=False，hook removed=False
執行檔尾隨 /：MCP owned=False，hook removed=False
```

反偷懶核對：未發現 skip、未實作佔位或將卸載核心邏輯 mock 掉。安裝環境使用 stub，卸載仍呼叫實際程式並核對檔案結果。本輪測試相對 R3 僅新增 358 行，未刪除既有測試；新增反例也未取代正常移除測試。

**3. 問題清單**

**[阻塞]：無。**

依雙層判定，未發現第一層產品驗收失敗、越界修改、假測試或資料損毀缺陷；亦未建立同時滿足第二層重大三條件的新問題。

**[建議] S1：修正本機記憶引用並重新查證。**

對本輪審查包執行指定的 `agent_context.cli workflow auditor --report … --local-config …`，結果 exit 1，兩筆引用均為 `DOC_NOT_FOUND`。`context-map.md:42–45` 亦未記錄審查包引用的 design 文件。

此問題仍屬來源可追溯性缺口，未建立產品行為違反規格的證據，因此維持建議，不新增為產品驗收阻塞。

**4. 未驗證項目與原因**

- **完整 pytest、磁碟卸載、備份及回復未獨立重跑**：需建立 fixture、隔離 home、快照及修改設定，與本次嚴格唯讀限制衝突；採保存 log、完整讀碼及記憶體查證。
- **原始 TDD 失敗與變異測試未驗證**：未取得原始失敗 log，也未修改實作植入錯誤，不能宣稱已實證所有測試的錯誤偵測能力。
- **RAG 裁示涵蓋度未確認**：approved 查詢無命中，索引僅列出 `gas`；來源驗證回報無違規，不能據此證明涵蓋本專案。
- **本機記憶引用未驗證成功**：兩筆 `DOC_NOT_FOUND` 如上。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入未執行**：屬後續整合或使用者驗收，本報告不宣告整體專案完成。
- Git 唯讀命令出現系統快取建立遭拒的警告，但仍成功取得 SHA、diff 與狀態結果；未提升權限。

審計結論：通過