# 驗收規格：Agent-Neutral 安裝器與多 Agent 支援

- 主題：將 `agent-context-mcp-server` 轉型為 Agent-Neutral 註冊表架構，並提供互動／非互動安裝器 `install.sh`、安全卸載器 `uninstall.sh` 與對應中立文件及範例設定
- ID 前綴：ACINS

## 案例展開檢查清單

| 項目 | 是否適用 | 對應情境或不適用原因 |
|---|---|---|
| 正常流程 | 適用 | ACINS_S01_1, ACINS_S01_2, ACINS_S02_1, ACINS_S02_2, ACINS_S03_1, ACINS_S05_2, ACINS_S06_3, ACINS_S07_1 |
| 輸入邊界值 | 適用 | ACINS_S03_2（已存在設定檔衝突與備份覆寫）, ACINS_S04_1（單選與多選編號／ID） |
| 無效輸入 | 適用 | ACINS_S01_3（缺契約函式 adapter）, ACINS_S04_3（無效 Agent ID、空選取、未知旗標）, ACINS_S05_1（Python 版本低於 3.13） |
| 權限不足 | 適用 | ACINS_S02_3, ACINS_S02_4（未帶 `--backup` 拒絕覆寫衝突設定）, ACINS_S06_1（未帶 `--yes` 禁止刪除或單獨 `--purge-config` 失敗） |
| 外部相依失敗 | 適用 | ACINS_S02_4（損毀 JSON／TOML 檔案 fail-closed）, ACINS_S05_1（缺少 Python 3.13+ 直譯器） |
| 重複或併發操作 | 適用 | ACINS_S02_1, ACINS_S02_2（重複執行 MCP 註冊冪等不重複寫入）, ACINS_S06_2（重複執行卸載冪等不報錯且不誤刪他人設定） |
| 狀態轉換 | 適用 | ACINS_S05_3（依 Agent 能力決定套用或略過 hooks）, ACINS_S06_2（已安裝 → 卸載 → 再次卸載） |
| 真實入口路徑 | 適用 | ACINS_S04_1, ACINS_S04_2（真實執行 `install.sh`）, ACINS_S06_1, ACINS_S06_2（真實執行 `uninstall.sh`） |

## 人工例外申請

無。

## 索取清單

無。

## ACINS_S01 Adapter 註冊表與可擴充性

```gherkin
Scenario: 透過 agents.d/ 註冊表載入內建與自訂 Agent adapter
  Given 專案提供 agents.d/ 目錄與 Bash 3.2 相容載入函式庫
  When 列舉與載入內建 adapter（agy、claude、codex）或透過 AC_AGENTS_DIR 加入自訂 adapter
  Then 合法 adapter 回傳完整契約欄位且不需修改安裝器核心，缺契約函式者載入失敗
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S01_1 | 列舉並載入內建 `agy`、`claude`、`codex` 三個 adapter | 三者皆可列舉，回傳正確 label、cli_bin、mcp_config_relpath、mcp_config_format、hooks_support 與 source_kinds，且全部 `.sh` 通過 `bash -n` 與禁用語法檢查 | 正常 | 新增 | unit | fake（隔離目錄讀取 repo `agents.d/*.sh` 並於子程序執行驗證） |
| ACINS_S01_2 | 設定 `AC_AGENTS_DIR` 指向含自訂 `custom.sh` 的暫存目錄 | 未修改任何核心腳本即可列舉並載入 `custom` adapter 之契約欄位 | 正常 | 新增 | integration | fake（於 `tmp_path` 建立自訂 `custom.sh` 與隔離 home） |
| ACINS_S01_3 | 載入缺少必要契約函式的損毀 adapter 檔 | 回傳非 0 退出碼並於 stderr 指出缺少的函式名稱 | 錯誤 | 新增 | unit | fake（於 `tmp_path` 建立缺函式的 `broken.sh`） |

## ACINS_S02 MCP 設定檔安全讀寫與防衝突

```gherkin
Scenario: 安全冪等將 agent-context MCP 註冊至 JSON 與 TOML 設定檔
  Given 隔離 home 目錄中存在或尚未存在 Agent 設定檔
  When 執行 MCP 設定預檢與套用（含重複執行、衝突、--backup 與損毀檔案情境）
  Then 僅安全寫入不含 --trust-process-cwd-for 與可寫子命令的 agent-context 項目，衝突未備份或損毀檔必 fail-closed 不改動原檔
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S02_1 | 對 JSON 設定檔（`agy`、`claude`）首次與重複套用 MCP 註冊 | 寫入 `mcpServers.agent-context`（含顯式 `--config-dir` 與 `--local-config`，不含 `--trust-process-cwd-for` 與 `rebuild`/`reconcile`/`index`/`worker`），保留其他既有 server，第二次執行回報 `unchanged` 且位元組不變 | 正常 | 新增 | unit | fake（於 `tmp_path` 建立含其他 MCP server 的 JSON 檔） |
| ACINS_S02_2 | 對 TOML 設定檔（`codex`）首次與重複套用 MCP 註冊 | 寫入 `[mcp_servers.agent-context]`（含顯式 `--config-dir` 與 `--local-config`，不含 `--trust-process-cwd-for` 與可寫子命令），保留其他既有設定與表格，第二次執行回報 `unchanged` | 正常 | 新增 | unit | fake（於 `tmp_path` 建立含其他區段的 TOML 檔） |
| ACINS_S02_3 | 既有 `agent-context` 項目與預期不同時，分別不帶與帶有 `--backup` 執行 | 未帶 `--backup` 時回傳退出碼 `4` 且原檔位元組完全不變；帶 `--backup` 時建立備份檔並原子寫入新設定 | 權限 | 新增 | unit | fake（於 `tmp_path` 建立具衝突設定的 JSON 與 TOML 檔） |
| ACINS_S02_4 | 設定檔為損毀 JSON／TOML，或多 Agent 批次預檢其中任一衝突 | 預檢 fail-closed 回傳非 0，所有目標設定檔皆維持原狀（零寫入） | 權限 | 新增 | integration | fake（於 `tmp_path` 建立損毀檔與雙 Agent 單側衝突情境） |

## ACINS_S03 本機來源設定 sources.local.yaml 產生與驗證

```gherkin
Scenario: 依選取的 Agent 動態產生並驗證 sources.local.yaml
  Given 使用者選定一組 Agent（例如僅 agy、僅 codex 或全選）與隔離 home 路徑
  When 執行本機來源設定產生器
  Then 僅將通用與已選 Agent 來源啟用，未選 Agent 不設為 required: true，維持 auto_hint off，並通過 load_config 驗證
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S03_1 | 分別對僅選 `agy`、僅選 `codex` 與全選 `agy,claude,codex` 產生 `sources.local.yaml` | 產出通過 `agent_context.config.loader.load_config` 嚴格驗證，`approved_memory` 恰有一筆 `canonical: true`，未選 Agent 來源非 `required: true`，`auto_hint.mode` 為 `"off"` 且 `log_prompt_text` 為 `false` | 正常 | 新增 | integration | fake（於 `tmp_path` 產生設定檔並以 repo `config/` 呼叫 `load_config`） |
| ACINS_S03_2 | 目標 `sources.local.yaml` 已存在且與預期不同時，不帶與帶有 `--backup` 執行 | 未帶 `--backup` 時 fail-closed 回傳非 0 且原檔不變；帶 `--backup` 時保留備份檔並原子更新 | 邊界 | 新增 | unit | fake（於 `tmp_path` 預先寫入舊版 `sources.local.yaml`） |

## ACINS_S04 安裝器互動提問、非互動旗標與狀態查詢

```gherkin
Scenario: 透過 install.sh 互動提問或非互動旗標完成安裝與狀態查詢
  Given 隔離的 --home 目錄與測試用安裝環境 stub
  When 以互動 stdin、非互動旗標、--dry-run、--status 或無效輸入執行 install.sh
  Then 合法模式依選擇正確安裝、預覽或唯讀回報狀態，無效輸入回傳非 0 且零寫入
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S04_1 | 互動模式執行 `install.sh` 並透過 stdin 輸入編號（如 `1,3`）或 ID（如 `agy,codex`） | 終端列出可用 Agent 與偵測狀態，依選取完成對應 Agent 的設定與 MCP 註冊，未選 Agent 不產生設定檔 | 入口 | 新增 | integration | fake（於 `tmp_path` 以 `subprocess` 管線餵入 stdin 與 `AC_INSTALL_*` stub） |
| ACINS_S04_2 | 以 `--non-interactive --agents ... --home <tmp>` 執行 `--dry-run`、正式安裝與 `--status` | `--dry-run` 輸出預覽且零檔案寫入；正式安裝成功且重跑冪等；`--status` 唯讀輸出各 Agent MCP 狀態且不修改檔案 | 入口 | 新增 | integration | fake（於 `tmp_path` 以 `subprocess` 真實執行 `install.sh` 與 stub） |
| ACINS_S04_3 | 傳入無效 Agent ID、空選取或未知旗標 | 回傳非 0 退出碼、於 stderr 說明原因，且隔離 home 前後檔案樹雜湊完全相同（零寫入） | 錯誤 | 新增 | integration | fake（於 `tmp_path` 以 `subprocess` 真實執行 `install.sh`） |

## ACINS_S05 虛擬環境、套件安裝、重建索引與選配 Hooks

```gherkin
Scenario: 安裝流程驗證 Python 3.13+ 環境、初始化索引並依能力選配套用 Hooks
  Given 隔離 home 與可替換的 Python／venv／pip／rebuild stub
  When 執行環境檢查、套件安裝、索引重建與 hooks 套用步驟
  Then Python 版本不足時 fail-closed，合規環境執行 [mcp] 安裝與 rebuild，且僅在選取 claude 並啟用時安全套用 hooks
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S05_1 | 偵測到 Python 版本低於 3.13（例如 3.11 stub） | 預檢回傳非 0 並輸出明確的 Python 3.13+ 操作指引，隔離 home 零寫入 | 錯誤 | 新增 | integration | fake（於 `tmp_path` 建立回報 3.11 的假 Python script stub） |
| ACINS_S05_2 | 執行 venv 建立、含 `[mcp]` extra 套件安裝與 `rebuild` 步驟，以及跳過／指定既有 Python 旗標 | 預設流程依序呼叫 venv 建立、pip 安裝含 `[mcp]` 與 `rebuild`；指定既有 Python／跳過旗標時按參數略過對應步驟 | 正常 | 新增 | integration | fake（於 `tmp_path` 以 stub 腳本記錄呼叫參數） |
| ACINS_S05_3 | 選取 `claude` 且啟用 hooks 時與僅選取 `agy`/`codex` 時執行 hooks 步驟 | 選 `claude` 並啟用時安全合併 `PostToolUse` 與 `SessionStart` 至 `settings.json`（保留既有自訂 hooks、`0600` 權限）；僅選 `agy`／`codex` 時自動略過不建檔亦不報錯 | 狀態轉換 | 新增 | integration | fake（於 `tmp_path` 建立含既有自訂 hooks 的 `settings.json`） |

## ACINS_S06 安全卸載器 uninstall.sh

```gherkin
Scenario: 透過 uninstall.sh 安全預覽與卸載 agent-context 設定
  Given 隔離 home 中已完成安裝，且設定檔內並存使用者其他 MCP server 與自訂 hooks
  When 以預設預覽、--yes、--yes --purge-config 或單獨 --purge-config 執行 uninstall.sh
  Then 預設僅預覽零變更，--yes 僅移除本專案項目並保留他人設定，--purge-config 須搭配 --yes 才刪除本機設定檔
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S06_1 | 不帶 `--yes` 執行 `uninstall.sh`，以及單獨帶 `--purge-config` 未帶 `--yes` 執行 | 預設模式僅輸出預覽且前後檔案樹雜湊不變；單獨 `--purge-config` 回傳非 0 且零變更 | 權限 | 新增 | integration | fake（於 `tmp_path` 先安裝再以 `subprocess` 執行 `uninstall.sh`） |
| ACINS_S06_2 | 帶 `--yes` 執行卸載並再次重複執行 | 僅移除各 Agent 設定中的 `agent-context` MCP 項目與本安裝器寫入的 Claude hooks，其他 MCP server 與使用者自訂 hooks 完整保留；第二次執行冪等成功 | 狀態轉換 | 新增 | integration | fake（於 `tmp_path` 預先埋入他方 MCP server 與自訂 hooks） |
| ACINS_S06_3 | 帶 `--yes --purge-config` 執行卸載 | 除移除 MCP 與 hooks 項目外，同步移除本機 `sources.local.yaml`，未波及目錄內其他無關檔案 | 正常 | 新增 | integration | fake（於 `tmp_path` 建立本機設定與無關檔案並比對前後狀態） |

## ACINS_S07 中立文件、範例設定與向後相容契約

```gherkin
Scenario: 更新為 Agent-Neutral 文件與範例設定且維持既有契約相容
  Given 已完成安裝器與卸載器實作
  When 檢驗 README.md、docs/hosts/、config/sources.local.example.yaml 與既有契約測試
  Then 文件旗標與實際 --help 一致、範例設定通過 load_config 且 auto_hint off、無敏感路徑外洩且既有鎖定測試全數通過
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACINS_S07_1 | 驗證中立文件、`config/sources.local.example.yaml` 與既有契約測試相容性 | `sources.local.example.yaml` 通過 `load_config` 且 `auto_hint.mode` 為 `"off"`、`README.md` 與 `docs/hosts/` 記載之旗標與 `install.sh --help`／`uninstall.sh --help` 一致、不含真實家目錄或使用者名稱，且 `test_plan5_docs.py`、`test_shipped_config.py`、`test_workflow_contract_doc.py`、`test_apply_claude_hooks.py` 全數通過 | 正常 | 新增 | integration | fake（讀取 repo 文件、呼叫 `--help` 與 `load_config` 驗證） |
