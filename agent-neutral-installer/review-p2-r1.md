M2 第 1 輪發現 4 項阻塞：結束碼違反契約、可省略必要的 `--local-config`，以及 JSON、TOML 損毀輸入未完整拒絕。本次未修改檔案或執行 git 寫入。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M2-MCP-Config-Builder-self-f803d495`
- 受審 SHA：`426c96b130f355bc6fb9d1e7b789f01d8905b9d9`
- 比對基準：`9987df6`，M2 前的整合驗證提交。
- 已全文讀取：`request.md`、`milestones.md`、`audit-checklist.md`、`slice-m2.md`、`review-pack-m2.md`，以及本次三個變更檔案。
- 另外核對 MCP CLI 入口、server 建立方式、共用測試工具與 workflow 原始參考實作。

以下程式碼路徑均相對上述工作目錄。審查限於 M2 的 AC-4 helper 部分；完整安裝器、多 Agent 預檢與 `--status` 整合屬後續里程碑。

`git diff --name-status 9987df6..HEAD` 僅列出允許的三個檔案，審查前後 `git status --porcelain=v1` 均無項目；未發現越界修改。

## 2. 驗收標準逐項核對

| M2 驗收項目 | 核對結果與證據 |
|---|---|
| 確認 stdio 入口與參數 | 入口相符：`pyproject.toml:23`、`src/agent_context/cli.py:90`、`:316`；helper 使用 `python -B -m agent_context.cli mcp`，見 `lib/ac_mcp_config.py:241`。但必要設定參數存在阻塞 B2。 |
| helper 僅用標準函式庫 | 符合靜態檢查：`lib/ac_mcp_config.py:7–22`。 |
| JSON／嚴格 TOML 處理 | 尚未達標，見 B3、B4。 |
| `--check` 四種狀態 | 分支已實作：`lib/ac_mcp_config.py:337–370`、`:1318–1411`；測試涵蓋相應狀態，但本次未完成磁碟測試重跑。 |
| 原子寫入與冪等 | 原子替換見 `lib/ac_mcp_config.py:307–318`；相同 entry 提前回傳見 `:360`、`:1347`。測試有比對重跑後完整位元組，見 `tests/test_installer_mcp_config.py:167–170`、`:259–262`。本次僅靜態核對。 |
| 衝突無備份回傳 4；有備份先備份 | 分支順序符合：`lib/ac_mcp_config.py:364–378`、`:1353–1416`；測試檢查原檔、備份內容與其他 server，見 `tests/test_installer_mcp_config.py:313–337`、`:368–396`。 |
| `--remove` 保留其他 entry | JSON 刪除指定 key；TOML 依位置移除並驗證其他資料，見 `lib/ac_mcp_config.py:410`、`:1446–1480`。測試涵蓋一般表格、inline table、dotted key，見 `tests/test_installer_mcp_config.py:546–681`。 |
| 不註冊信任 cwd 旗標與可寫子命令 | 固定產生唯讀 MCP 啟動參數，並檢查禁止字串，見 `lib/ac_mcp_config.py:241–248`；測試比對完整 entry，見 `tests/test_installer_mcp_config.py:60–78`。 |
| 損毀設定拒絕且不寫入 | 一般語法錯誤已有測試，見 `tests/test_installer_mcp_config.py:399–447`；仍有 B3、B4 的漏接輸入。 |
| 測試隔離、無 skip／核心 mock | 10 個測試均接受 `tmp_path`，透過 subprocess 執行真實 helper；未發現 skip、核心邏輯 mock 或未實作 stub。獨立收集結果為 `10 tests collected`，exit 0。 |
| 結束碼契約 | 未達標，見 B1。 |

審查包的 `m2-r1-verify.log:1–2` 確實記載 `10 passed in 4.07s`，但不等同本次獨立重跑成功。

## 3. 問題清單

### [阻塞] B1：結束碼與共用契約不一致

**證據：** `lib/ac_mcp_config.py:25–26`、`:1576–1578`、`:1646–1651`。

`milestones.md:52` 規定用法錯誤為 2、預檢失敗為 3、其他錯誤為 1；實作卻將用法錯誤設為 1，解析及 I/O 失敗設為 2。本次直接呼叫 `main(["helper", "--unknown"])` 得到 1。

測試也固定了相反的預期：`tests/test_installer_mcp_config.py:543` 要求用法錯誤為 1，`:422`、`:445` 要求損毀設定為 2，因此既有通過紀錄無法證明契約符合。

已對抗查證：workflow 原始參考 helper 確實採用同樣的舊結束碼，但本次明訂的共用契約優先，不能直接沿用。

**修正要求：** 對齊結束碼及測試斷言。屬第一層「規格未達」。

### [阻塞] B2：可成功產生缺少 `--local-config` 的註冊內容

**證據：** `lib/ac_mcp_config.py:242–243`、`:1561–1563`；`tests/test_installer_mcp_config.py:701–712`。

切片的 `C-GLOBAL-MCP-CWD` 明定註冊須顯式帶入 `--config-dir` 與 `--local-config`，但 helper 將後者設為選用；測試甚至要求省略時成功。

本次執行 `build_expected_entry(..., None, None)`，確認產出的 `args` 沒有 `--local-config`。實際 CLI 隨後會使用 process home 的預設路徑，見 `src/agent_context/cli.py:30–31`、`:92`，不能保證對應安裝指定的位置。

**修正要求：** apply／check 所使用的預期 entry 必須含明確 local config；缺少必要輸入時應拒絕。屬第一層「規格未達」。

### [阻塞] B3：JSON 未嚴格驗證，可能保留非法值或遺失其他設定

**證據：** `lib/ac_mcp_config.py:348`、`:378`、`:393`、`:411`。

直接使用預設 `json.loads`，會接受非標準的 `NaN`，並在重複鍵時只保留最後一個值。

本次以記憶體輸入查證：

- `{"temperature":NaN,"mcpServers":{}}`：check 回傳 `missing`；apply 所產生的文字仍含 `NaN`。
- `{"mcpServers":{"keep":{"command":"keep"}},"mcpServers":{}}`：check 回傳 `missing`；apply 所產生的文字已沒有 `keep` server。

查證時僅替換讀檔與最終寫檔函式，以收集預定輸出；沒有執行磁碟寫入。因此確認的是解析與產出行為，不宣稱完成磁碟整合驗證。

**修正要求：** 拒絕非標準數值及重複鍵，讓歧義或損毀設定在寫入前失敗；apply、remove 共用相同驗證。屬第一層「損毀設定未拒絕／資料保留缺陷」。

### [阻塞] B4：無 `tomllib` 時，TOML parser 接受非法 Unicode escape

**證據：** `lib/ac_mcp_config.py:601–610`、`:1247–1252`。

`\u`／`\U` 分支直接使用 `chr()`，未檢查 Unicode scalar value；Python 3.9 路徑又會略過 `tomllib` 驗證。

本次用以下輸入查證：

```toml
unrelated = "\uD800"
```

標準 `tomllib.loads` 明確拒絕，訊息為 `Escaped character is not a Unicode scalar value`。將 helper 的 `tomllib` 設為 `None` 以執行 fallback 分支後，同一輸入的 `handle_toml(..., dry_run=True)` 卻回傳 `updated`。

**修正要求：** fallback parser 須拒絕 surrogate 與超出 Unicode 範圍的 escape，並增加無 `tomllib` 路徑的損毀輸入測試。屬第一層「嚴格 TOML／損毀設定拒絕規格未達」。

### [建議]

- `tests/test_installer_mcp_config.py:728` 在找不到系統 Python 時會改用目前 interpreter，可能未真正涵蓋 Python 3.9 fallback。建議明確確認版本，另以可重現方式覆蓋無 `tomllib` 分支。
- JSON remove 會重新格式化整份檔案，見 `lib/ac_mcp_config.py:411`。若規劃所稱「保留格式」包含縮排與換行，應補上對應驗收。
- `git diff --check` 指出 `tests/test_installer_mcp_config.py:857` 有多餘空白結尾，屬格式建議。

上述建議未列為第二層阻塞；本次結論由四項第一層缺陷決定。

## 4. 未驗證項目與原因

1. **完整 pytest 重跑未完成。** 執行：

   ```sh
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error -p no:cacheprovider --basetemp=./.scratch/audit-m2-readonly tests/test_installer_mcp_config.py --tb=short
   ```

   exit 1，原因為 pytest capture 無法建立暫存檔，尚未執行測試案例。這是沙盒限制，不列為產品測試失敗。改用 `-s --collect-only` 後成功收集 10 個測試，exit 0。

2. **實際備份、原子替換、權限與 symlink 行為**未獨立重跑；目前只有程式碼、測試內容及既有 log 證據。

3. **本機記憶來源驗證未通過。** 唯讀 `workflow auditor --report .../review-pack-m2.md` 回傳 exit 1，兩個引用為 `DOC_NOT_FOUND`；`context-map.md:43–44` 亦未完整涵蓋審查包引用。未取得來源雜湊有效的證據。RAG auditor 重試補上必要的 `--report` 後 exit 0、無 failures，但其結果僅檢查到 `acceptance` draft，不能替代上述缺失來源的驗證。

4. **真實 Agent 載入、全套回歸、`verify_mvp.py` 與完整 BDD 驗收鏈**未執行；屬後續整合／使用者驗收範圍。未進行檔案變異測試，也未將靜態斷言檢查宣稱為已完成變異驗證。

審計結論：需修正