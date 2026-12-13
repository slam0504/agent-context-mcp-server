M2 第 3 輪仍需修正：前輪列出的三個非法 TOML 案例已修正，但無 `tomllib` 時，fallback parser 仍接受非法日期字元，未達嚴格解析要求。本次未修改任何檔案或執行 git 寫入。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M2-R3-Fix-Builder-self-474c7805`
- 受審 SHA：`bae8a82d09b7a385584ee49c8a46a20abc3582e0`
- M2 基準：`9987df6`；本輪修正另比對 `ca046d1..HEAD`。
- 已讀完指定的需求規格、352 行規劃、反偷懶檢查清單、M2 切片、審查包及前輪報告。
- 已全文讀取三個變更檔案，並核對共用測試工具、CLI／stdio 入口、workflow 參考 parser、context map 與驗收 log。

以下程式碼路徑皆相對上述工作目錄。本次涵蓋 AC-4 的 M2 helper 部分；完整安裝器、多 Agent 全量預檢與 `--status` 整合依規劃屬後續里程碑。

`git diff --name-status 9987df6..HEAD` 僅列出允許的三個檔案；審查前後 `git status --porcelain=v1` 均無項目。Git 有系統快取建立遭拒的警告，但仍回傳查詢結果。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| stdio 入口與參數 | 相符。`pyproject.toml:23`、`src/agent_context/cli.py:90–96`、`:316`；helper 產生 `python -B -m agent_context.cli mcp`，見 `lib/ac_mcp_config.py:246–265`。 |
| helper 僅使用標準函式庫 | 靜態符合，見 `lib/ac_mcp_config.py:7–22`；未變更套件依賴。 |
| `--check` 四種狀態 | JSON 分支見 `lib/ac_mcp_config.py:380–407`；TOML 見 `:1360–1453`。測試涵蓋狀態判定，但磁碟測試未能獨立重跑。 |
| 原子寫入與冪等 | 使用同目錄暫存檔、`fsync`、`os.replace`，見 `lib/ac_mcp_config.py:304–334`；相同 entry 提前返回，見 `:397–398`、`:1389–1390`。測試比對重跑後完整位元組，見 `tests/test_installer_mcp_config.py:160–173`、`:252–265`。 |
| 衝突無備份回傳 4 | 實作見 `lib/ac_mcp_config.py:399–404`、`:1392–1398`、`:1690–1693`；原檔及無備份斷言見測試檔 `:316–320`、`:371–375`。 |
| 有 `--backup` 時先備份再更新 | 實作見 `lib/ac_mcp_config.py:292–301`、`:410–417`、`:1455–1458`；備份內容斷言見測試檔 `:332–340`、`:387–399`。 |
| remove 保留其他 entry | JSON 見 `lib/ac_mcp_config.py:422–446`；TOML 見 `:1462–1523`，並重新解析、核對其他資料。JSON 文字格式保留仍有建議事項。 |
| 必要設定旗標與禁止內容 | 產出明確包含 `--config-dir`、`--local-config`，見 `lib/ac_mcp_config.py:251–254`；禁止內容檢查見 `:257–260`，local config 必填見 `:1603–1616`。 |
| 損毀 JSON 拒絕 | 嚴格解析、拒絕非標準常數與重複鍵的實作見 `lib/ac_mcp_config.py:337–368`；四種操作的原檔不變斷言見測試檔 `:981–1008`。 |
| 嚴格 TOML／損毀輸入拒絕 | **未達標，見阻塞 B1。** 前輪具體案例已拒絕，但 fallback 日期解析仍有缺口。 |
| 測試隔離 | 14 個測試均使用 `tmp_path`；主要案例以 subprocess 執行真實 helper，見測試檔 `:31–45`。fallback 測試只停用 `tomllib`，未取代核心解析邏輯。 |
| 修改邊界與路徑限制 | Diff 僅包含允許的三個檔案。三檔路徑掃描未發現非 `/Users/example` 的家目錄範例；完整 `verify_mvp.py` 未執行。 |

### 前輪問題的對抗查證

- **inline table 尾隨逗號、換行、DEL 註解：已修正。**本次以相同輸入獨立實測，check 與 apply 預覽均拋出 `ConfigParseError`。對應實作為 `lib/ac_mcp_config.py:532`、`:820–832`、`:857–870`。
- **root 下 I/O 測試提前返回：已修正。**測試先執行不受 root 權限影響的「父路徑是一般檔案」案例，再依權限執行補充案例，見 `tests/test_installer_mcp_config.py:1216–1236`。
- **Python 3.9 測試名稱與實際版本不一定一致：仍有此限制。**見測試檔 `:838–840`。
- **JSON remove 文字格式：仍會整份重新序列化。**見 `lib/ac_mcp_config.py:442–444`。

反偷懶檢查結果：

- 獨立收集為 **14 tests collected，exit 0**，與 `logs/m2-r3-verify.log:1–2` 的 14 個案例吻合。
- 測試有檔案內容、備份、權限、冪等及錯誤碼斷言，未發現以 mock 取代核心邏輯、硬編碼案例答案或未實作 stub。
- 未執行變異測試，不能宣稱已證明所有關鍵分支遭破壞時測試必然失敗。
- 審查包標出的 `sys.exit(main(sys.argv))` 是正常 CLI 入口，本身不是缺陷。

## 3. 問題清單

### [阻塞] B1：fallback parser 接受非 ASCII 數字構成的非法 TOML 日期

**證據定位：**

- `lib/ac_mcp_config.py:43–53`：日期／時間正規表示式使用 `\d`，會接受 Unicode 數字。
- `lib/ac_mcp_config.py:79–80`：再以 `int()` 轉換，沒有拒絕非 ASCII 數字。
- `lib/ac_mcp_config.py:786–788`：驗證後將此 token 當成合法日期接受。
- `lib/ac_mcp_config.py:1289–1294`：沒有 `tomllib` 時，標準 parser 驗證不會執行。

本次以記憶體輸入獨立實測：

```text
x=２０２４-０１-０１
```

| 檢查方式 | 結果 |
|---|---|
| `tomllib.loads` | `TOMLDecodeError` |
| fallback helper `--check` | rc 0，`missing` |
| fallback helper `--apply --dry-run` | rc 0，`updated` |
| fallback helper `--apply --dry-run --backup` | rc 0，`updated` |
| fallback helper `--remove --dry-run` | rc 0，`absent` |

查證時僅將 `tomllib` 設為 `None`，並替換 `read_target_text` 提供輸入；CLI、解析及產出驗證均使用真實 helper 邏輯，沒有磁碟寫入。另以合法的多行陣列作對照，標準 parser 與 helper 均接受，未將合法巢狀換行誤判為缺陷。

這不是沿用前輪三個案例的結論，而是另外確認的解析缺口。規劃明列 Python 3.9 支援路徑及嚴格 TOML 要求，不能依賴較新 Python 補上驗證。

**修正要求：**日期／時間詞法限制為 ASCII 數字，並在無 `tomllib` 路徑補上 check、apply、backup、remove 的拒絕、原檔不變及無新增備份測試。

本項屬第一層「規格未達」，直接阻塞；不以第二層重大三條件降為建議。目前仍有第一層阻塞，不符合僅剩非硬阻塞問題才適用的 3C 前提。

### [建議] I1：明確記錄實際 Python 版本

`tests/test_installer_mcp_config.py:840` 在系統 Python 不存在時改用目前 interpreter。建議驗證並記錄版本，避免測試名稱被當成 Python 3.9 實測證據。現有 `tomllib=None` 測試只能證明 fallback 分支，不能替代 interpreter 相容性驗證。

### [建議] I2：釐清 JSON remove 的格式保留範圍

`lib/ac_mcp_config.py:442–444` 固定以兩格縮排重新序列化；測試檔 `:679–680` 只核對資料內容。若「保留格式」包含其他 entry 的縮排與換行，應補明確契約及斷言。沿用前輪分類，本項不另升級為阻塞。

## 4. 未驗證項目與原因

1. **完整 M2 pytest 未能獨立完成。**

   執行：

   ```sh
   PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error -p no:cacheprovider -s --basetemp=./.scratch/audit-m2-r3-readonly tests/test_installer_mcp_config.py --tb=line
   ```

   **exit 1**；14 個案例皆在 fixture 建立暫存目錄時遭 `PermissionError`，尚未進入測試本體。這是唯讀沙盒限制，不當成產品測試失敗，也不宣稱獨立測試通過。

   已讀取既有 `logs/m2-r3-verify.log:1–2`：`14 passed in 6.95s`。這是送審執行紀錄。

2. **實際磁碟副作用未獨立重跑。**

   備份、原子替換、權限、symlink 與磁碟資料保留，目前證據為程式碼、測試斷言及既有 log。

3. **本機記憶引用驗證未通過。**

   唯讀 `workflow auditor --report …/review-pack-m2-r3.md` **exit 1**，兩個引用均為 `DOC_NOT_FOUND`；`context-map.md:43–45` 亦未完整記錄審查包的設計規格引用，無法確認其來源雜湊。

   RAG auditor 補齊 `--report` 後 **exit 0**、無 failures，但只檢查到 `gas` 專案的 `acceptance` draft，不能據此宣稱 M2 相關 approved 裁示已完整驗證。

4. **真實 Agent 載入、全套回歸、`verify_mvp.py`、BDD 完整驗收鏈及歷史 TDD 紅燈有效性未驗證。**

   本次沒有以靜態審查、收集數量或既有通過紀錄替代上述驗證。

審計結論：需修正