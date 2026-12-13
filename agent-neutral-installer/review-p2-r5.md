M2 第 5 輪需修正。前輪兩項 JSON 阻塞已修復；本輪另確認，備份後發生寫檔錯誤時，仍不符合「非 0 結束沒有寫入任何檔案」的明文契約。

## 1. 審查範圍與依據

- 目標工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M2-R5-Fix-Builder-self-44b04fea`
- 受審 SHA：`e4d6000703068db863993bf34360d48dad23f988`
- M2 基準：`9987df6`；本輪修正比對：`2f4786e..HEAD`。
- 已讀完指定需求、352 行規劃、反偷懶檢查清單、M2 切片、審查包及前輪報告。
- 已全文讀取三個變更檔案，另核對測試共用工具、CLI／stdio 入口、context map 與送審測試 log。

以下程式碼路徑均相對上述工作目錄。本次核對 AC-4 的 M2 helper 部分；完整安裝器、多 Agent 預檢及 `--status` 整合屬後續里程碑。

`git diff --name-status 9987df6..HEAD` 僅列出允許的三檔；`git diff --check 9987df6..HEAD` 未回報格式問題。審查前後工作樹均無變更。本次未修改檔案或執行 git 寫入。

## 2. 驗收標準逐項核對

| 驗收項目 | 核對結果與證據 |
|---|---|
| stdio 入口與參數 | 相符。`pyproject.toml:23`、`src/agent_context/cli.py:90–96`、`:316`；helper 產出見 `lib/ac_mcp_config.py:258–277`。 |
| 僅使用 Python stdlib | 靜態符合，見 `lib/ac_mcp_config.py:7–22`；未變更套件依賴。 |
| `--check` 四種狀態 | JSON 分支見 `lib/ac_mcp_config.py:547–592`；TOML 見 `:1558–1655`。本次記憶體執行確認 JSON `missing` 與重跑 `unchanged`。 |
| 原子寫入與冪等 | 同目錄暫存檔、`fsync`、`os.replace` 見 `lib/ac_mcp_config.py:316–346`。磁碟冪等斷言見測試檔 `:160–173`、`:252–265`；本次未能獨立重跑磁碟效果。 |
| 衝突無備份回傳 4 | 分支見 `lib/ac_mcp_config.py:583–589`、`:1646–1652`、`:1892–1895`；原檔不變及無備份斷言見測試檔 `:316–320`、`:371–375`。 |
| 備份後更新 | 正常路徑有備份內容斷言，見測試檔 `:332–340`、`:387–399`；寫入失敗路徑仍有 B1。 |
| 保留其他 JSON 數值 | 前輪問題已修正。原始數值字串解析見 `lib/ac_mcp_config.py:349–397`，輸出及重新驗證見 `:408–536`；新增測試見 `tests/test_installer_mcp_config.py:1475–1591`。 |
| 序列化先於備份 | 前輪問題已修正，見 `lib/ac_mcp_config.py:575–597`、`:621–632`。本次以孤立 surrogate 輸入查證四種模式均回傳 3，未呼叫備份或寫入。 |
| `--remove` 僅移除目標 | JSON 見 `lib/ac_mcp_config.py:601–633`；TOML 見 `:1664–1725`。相關保留與冪等斷言見測試檔 `:642–777`；JSON 文字格式另列建議。 |
| 必要旗標與禁止內容 | 明確包含 `--config-dir`、`--local-config`，見 `lib/ac_mcp_config.py:263–266`；禁止內容檢查見 `:269–272`，測試斷言見測試檔 `:63–81`。 |
| 損毀 JSON／TOML 拒絕 | JSON 嚴格解析見 `lib/ac_mcp_config.py:372–405`；TOML 驗證見 `:1474–1479`。測試含原檔不變斷言，見測試檔 `:402–452`、`:1015–1042`。 |
| TOML fallback 相容性 | 本次從測試 AST 取出 **58 個差異案例**，在記憶體獨立執行，接受／拒絕結果全部與 `tomllib` 一致。案例位置為測試檔 `:1323–1394`。 |
| 測試隔離與數量 | 獨立收集 **17 tests，exit 0**，與送審 log 的 `17 passed` 數量吻合。測試資料路徑使用 `tmp_path`；完整執行受唯讀限制。 |
| 修改邊界與路徑 | Diff 僅含允許三檔；三檔掃描未發現非 `/Users/example/...` 的家目錄範例、skip 或未實作佔位符。 |

前輪問題的對抗查證結果：

- `9007199254740993.0`、`0.1234567890123456789`、`1e400`、`1e-400`、`-0` 及巢狀數值，在真實 `main`／parser／serializer 的記憶體執行中，apply 與 remove 後均精確保留。
- check、dry-run 不呼叫備份或寫入；apply 後再次執行回報 `unchanged`。
- `\uD800` 在 check、dry-run、apply 與 remove 路徑均於備份前拒絕。
- 上述查證僅以記憶體替代磁碟邊界，不能代替實際備份及原子替換驗證。

反偷懶檢查未發現刪除既有測試、skip、硬編碼案例答案或未實作 stub。本輪新增兩個測試，既有測試未變更。主要測試執行真實 helper subprocess，並核對檔案內容、備份、權限及冪等結果；序列化失敗測試的 monkeypatch 用於注入錯誤，另有真實 surrogate subprocess 案例。未執行變異測試，不宣稱已證明所有關鍵分支遭破壞時測試必然失敗。

審查包標出的 `sys.exit(main(sys.argv))` 是正常 CLI 入口，並非缺陷。

## 3. 問題清單

### [阻塞] B1：備份成功後寫檔失敗，會回傳非 0 並留下備份

**證據：`lib/ac_mcp_config.py:594–597`、`:629–632`、`:1657–1660`、`:1721–1724`、`:1899–1901`。**

M2 切片 `slice-m2.md:29` 明定：

> 任何非 0 結束都代表沒有寫入任何檔案。

目前 JSON／TOML 的 apply／remove 都先建立備份，再呼叫 `atomic_write_text`。後者失敗時，`main` 只回報 I/O 錯誤並回傳 1，沒有撤回本次備份。

本次執行真實 `main`，以記憶體記錄備份呼叫，並在寫入邊界注入磁碟空間不足錯誤，得到：

```text
操作：--apply --backup
呼叫順序：backup → write:ENOSPC
回傳：1
錯誤：Error: I/O failure ... [Errno 28] No space left on device
```

這項實測確認呼叫順序與錯誤處理；沒有實際建立磁碟備份。實際備份建立由 `lib/ac_mcp_config.py:304–313` 的 `shutil.copy2` 執行，後續沒有清理分支。

**判定：**原設定不一定受損，但「沒有任何檔案寫入」的契約未達，屬第一層規格阻塞。錯誤已有回報，因此不以第二層「靜默失敗」作為理由。

**修正要求：**補齊失敗時的產物處理及回歸測試，至少涵蓋備份成功、原子寫入失敗的情境。若產品決定允許失敗時保留復原備份，須先正式修訂此契約，不能由實作自行放寬。

### [建議] I1：JSON remove 仍重新排版整份設定

`lib/ac_mcp_config.py:518` 固定以兩格縮排輸出，`handle_json_remove` 於 `:621–627` 使用該序列化流程。其他設定的值已有保留檢查，但原縮排、換行及字串跳脫表示不保留。

此項沿用前輪建議，不重複計入阻塞；建議明確界定 M2「保留格式」的適用範圍。

## 4. 未驗證項目與原因

1. **完整磁碟測試未獨立通過。**

   執行：

   ```bash
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -q -W error -p no:cacheprovider --capture=no --basetemp=.scratch/m2-r5-audit tests/test_installer_mcp_config.py
   ```

   **exit 1，17 errors**；全部在建立 fixture 暫存目錄時遭 `PermissionError`，尚未進入測試本體。這是唯讀沙盒限制，不當成產品測試失敗。

   已讀取 `logs/m2-r5-verify.log:1–2` 的 `17 passed in 11.41s`；此為送審紀錄，並非本次獨立重跑結果。

2. **備份、權限、symlink、原子替換及 I/O 失敗後的實際磁碟狀態未獨立重跑。**

   記憶體查證只證明程式邏輯與呼叫順序；B1 的實際磁碟回歸仍需在可寫隔離環境執行。

3. **本機記憶引用與 RAG 約束未完整驗證。**

   唯讀 `agent_context.cli workflow auditor --report …/review-pack-m2-r5.md --local-config …` **exit 1**，兩個引用均回報 `DOC_NOT_FOUND`。context map 有相關引用紀錄，但不能據此宣稱來源驗證成功。

   RAG auditor 補齊 `--report` 後 **exit 0**，僅驗證到 `gas` 專案的 `acceptance` draft，無法證明本次 M2 的生效 approved 裁示及來源雜湊均已查驗。

4. **全套回歸、`verify_mvp.py`、BDD 完整驗收鏈、歷史 TDD 紅燈及真實 Agent 載入未驗證。**

   本輪範圍為 M2 helper；上述結果不得以 17 項送審測試取代。

本輪仍有第一層規格阻塞，不能套用僅剩非硬阻塞疑慮的確認輪放行條件。

審計結論：需修正