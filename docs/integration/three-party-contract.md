# 三方互補雙層整合契約：`agent-context` × `workflow` × `ai-harness`

> 本文件定義 `agent-context-mcp-server` 與 `<WORKFLOW_ROOT>`（`workflow`）及 `<AI_HARNESS_ROOT>`（`ai-harness/rag-lib`）的互補雙層整合介面。常數單一事實來源為 `src/agent_context/workflow_adapter/contract.py`，並由 `tests/query/test_workflow_contract_doc.py` 鎖定不漂移。

## 架構分工與邊界

三方採「互補雙層、由 `workflow` 統一調度」架構，職責嚴格不重疊：

| 專案層 | 負責範圍 | 主要唯讀介面 | 不負責範圍 |
|---|---|---|---|
| **`agent-context-mcp-server`**（本 repo） | 本機個人／跨專案記憶（auto-memory、approved-memory、review-memory）、superpowers plans／specs、`.remember/` 工作日誌之檢索與權限／生命週期過濾 | MCP：`search_context`、`get_context`；CLI：`agent-context workflow <role>` | 不負責團隊共享裁示簽核、不提供草稿回寫（`sentinel` 固定拒絕）、不取代 `ai-harness` 出處雜湊驗證 |
| **`ai-harness/rag-lib`** | 專案共享知識庫、正式裁示（`rulings`）與來源整檔 SHA-256 出處核對、草稿回寫護欄（`W001`–`W008`） | MCP：`rag_query`、`rag_verify`；CLI：`tw_adapter.py <role>` | 不負責本機跨專案個人記憶與 `.remember/` 動態探索同步 |
| **`workflow`** | 多 Agent 協作編排（`teamwork-workflow`、`git-branch-workflow`、`bdd-acceptance`）、本機角色設定（`roles.conf`）與唯讀調度護欄（`lib/wf-dispatch.sh`） | `invoke-planner.sh`、`invoke-auditor.sh`、`invoke-reviewer.sh`、`install.sh` | 不實作索引或檢索引擎；只做唯讀上下文注入與安全參數檢核 |

邊界原則：
- 兩層知識來源並存互補：`workflow` 的各角色（Explorer／Planner／Builder／Auditor／Sentinel）可同時存取 `ai-harness` 的專案裁示與 `agent-context` 的本機記憶／規劃脈絡。
- `agent-context` 側於 Stage A 僅提供嚴格唯讀介面；`workflow` 與 `ai-harness` 側的對接修改安排於 Stage B。

## 唯讀 CLI／MCP 契約

### 1. CLI 子命令與輸出格式

`agent-context` 於 `cli.py` 前置分流提供唯讀子命令（不載入 writer／sync／pipeline／adapters／coordinator／inventory／hooks／mcp）：

```text
agent-context workflow explorer --text TEXT [--project P | --cwd D] [--scope default|all] [--limit N]
agent-context workflow planner  --text TEXT [--project P | --cwd D] [--scope default|all] [--limit N]
agent-context workflow builder  --doc SRC_ID/REL_PATH [--doc ...] [--project P | --cwd D] [--scope default|all]
agent-context workflow auditor  --report FILE [--project P | --cwd D] [--scope default|all]
agent-context workflow sentinel ...   # 固定 exit 64（唯讀模式不支援寫回）
共用參數：[--config-dir D] [--local-config F]
```

- **stdout**：恆為單行單一 JSON：`{"ok": bool, "payload": {...}, "role": "<role>"}`（`sort_keys=True`、`ensure_ascii=False`）。
- **stderr**：成功（exit 0）為空；失敗時僅輸出單行 `<CODE>: <訊息>`。
- **路徑隱私**：不提供 `--show-paths`；輸出永遠不含 `canonical_path` 鍵。`mask_paths()` 採 fail-closed 遮罩：保留 RFC 3986 `http://`／`https://` 與合法相對路徑，先替換 `known_paths`，其餘任何 `file:/...` 或分隔符後的絕對路徑一律遮罩至行尾為 `<path>`。
- **MCP 對應**：需要互動工具查詢時，唯讀角色允許呼叫既有 MCP 工具 `search_context` 與 `get_context`（同受 allowlist 與路徑隱私約束）。MCP 回應採用緊湊 JSON（`separators=(",", ":")`），`search_context` 頂層提供 `query_status` 與呼叫端可見範圍之 `ingest_integrity`（零檔名／路徑），並支援選用 `compact=True`（僅省略 `score_breakdown`），預設結果欄位與 `HIT_FIELDS`／`FRESHNESS_FIELDS` 維持鎖定不變。

### 2. 退出碼與錯誤碼對照表（對齊 `tw_adapter.py`）

`agent-context workflow` 子命令嚴格對齊 `ai-harness/setup/rag-lib/teamwork/tw_adapter.py` 的退出碼契約，讓上層 `workflow` 調度器共用單一判定邏輯（主 CLI `search`/`get`/`doctor` 的既有退出碼 `0`/`1`/`2`/`3` 維持不變）：

| Exit Code | 錯誤碼 | 語意說明 |
|---|---|---|
| `0` | — | 執行成功（含 `NO_HITS`、`NO_CITATIONS`；索引 stale 僅附 `INDEX_STALE` warning） |
| `1` | `DOC_NOT_FOUND` | builder／auditor 引用的文件不存在或無權限讀取 |
| `1` | `DOC_SUPERSEDED` | builder／auditor 引用的文件生命週期為 `superseded` |
| `1` | `DOC_NOT_REPRESENTATIVE` | builder／auditor 引用的文件非所屬 content group 代表 |
| `2` | `INDEX_UNAVAILABLE` | 索引 DB 不存在、損毀或 schema 不相容 |
| `2` | `DEADLINE_EXCEEDED` | 查詢逾時 |
| `2` | `SOURCE_UNAVAILABLE` | auditor 指定的報告檔無法讀取 |
| `3` | `CORPUS_PARSE_ERROR` | auditor 指定的報告檔非合法 UTF-8 |
| `4` | `CONFIG_ERROR` | 設定檔缺失或無效（與主 CLI 的 exit 2 刻意區隔） |
| `64` | `USAGE_ERROR` | 參數錯誤、`--project`/`--cwd` 衝突、`--help`、未知角色或 `sentinel` |

### 3. 四角色語意

- **explorer**：呼叫 `query.search(mode="manual")`，回傳 `query`、`result`（`HITS`／`NO_HITS`）、`index`、`hits`（allowlist 同 `HIT_FIELDS`）、`warnings`。
- **planner**：將搜尋結果分為 `constraints`（`authority=="approved"` 且 `lifecycle=="active"` 且 `effective_retrieval_policy!="excluded"`）與 `excluded`（附決定性 `reason`：`superseded`、`policy_excluded`、`not_approved`、`lifecycle_inactive`）。
- **builder**：針對 `--doc SRC_ID/REL_PATH` 去重保序呼叫 `query.get(max_chars=256)`，回傳 `checked` 與 `failures`。
- **auditor**：以確定性 regex 抽取 `[ac:SRC_ID/REL_PATH]` 標記並走與 `builder` 相同驗證；無標記時回傳 exit `0` 與 `warnings: ["NO_CITATIONS"]`。

### 4. 嚴格唯讀與匯入邊界

- 僅透過 `query.search`／`query.get` 開啟唯讀 SQLite snapshot（`mode=ro`、`query_only=ON`），不取 writer lock、不建 request／dirty marker／wake token、不寫入 DB。
- 禁止載入模組：`agent_context.store.sync`、`agent_context.store.writer`、`agent_context.pipeline`、`agent_context.adapters`、`agent_context.runtime.coordinator`、`agent_context.inventory`、`agent_context.hooks`、`mcp`。

## 環境變數與 roles.conf 對接

`agent-context` 需要 Python `>=3.13`（與 `ai-harness` `tw_adapter.py` 的系統 `python3` 分開），因此定義獨立環境變數與 `roles.conf` 鍵：

| 環境變數 | `roles.conf` 鍵 | 必填 | 說明 |
|---|---|---|---|
| `WORKFLOW_AC_ROOT` | `ac_root` | 否（啟用時必填） | `agent-context-mcp-server` repo 絕對路徑（範例：`/Users/example/playground/project/agent-context-mcp-server`） |
| `WORKFLOW_AC_PYTHON` | `ac_python` | 否（啟用時必填） | Python `>=3.13` 虛擬環境直譯器絕對路徑（範例：`/Users/example/.cache/agent-context-py314-venv/bin/python`） |
| `WORKFLOW_AC_CONFIG_DIR` | `ac_config_dir` | 否 | 設定目錄絕對路徑；省略時預設 `<WORKFLOW_AC_ROOT>/config` |
| `WORKFLOW_AC_LOCAL_CONFIG` | `ac_local_config` | 否 | 本機 `sources.local.yaml` 絕對路徑（範例：`/Users/example/.config/agent-context/sources.local.yaml`） |

安全護欄契約（於 Stage B 實作於 `workflow/lib/wf-dispatch.sh`）：
- 沿用 `_wf_validate_rag_value`：必須為絕對路徑、不可 `-` 開頭、禁止 `$`／反引號／引號／反斜線／控制字元，違規回傳 exit `4`。
- 拒絕任何含可寫子命令字樣（`rebuild`、`reconcile`、`index`、`worker`）的值或覆寫參數，違規回傳 exit `4`。

## Stage B 修改清單

Stage B 將跨 `<WORKFLOW_ROOT>` 與 `<AI_HARNESS_ROOT>` 完成實際串接與三方端到端驗證：

1. **`<WORKFLOW_ROOT>/lib/wf-dispatch.sh`**：
   - 新增 `_wf_build_ac_guidance()` 與 `WORKFLOW_AC_*`／`ac_*` 解析與安全護欄（exit 4）。
   - 於 `planner`／`auditor`／`reviewer` 唯讀調度 prompt 同步注入 `agent-context` 唯讀 CLI（`PYTHONPATH=<ac_root>/src <ac_python> -B -m agent_context.cli workflow <role>`）與允許 MCP 工具（`search_context`、`get_context`），並與既有 `WORKFLOW_RAG_*` 並存不衝突。
2. **`<WORKFLOW_ROOT>/install.sh`、`lib/workflow-common.sh` 與 `roles.conf`**：
   - 支援選配設定 `ac_root`、`ac_python`、`ac_config_dir`、`ac_local_config`。
3. **`<WORKFLOW_ROOT>/teamwork-workflow/skill/references/{roles.md,audit-checklist.md,artifacts.md}`**：
   - 補充啟用 `WORKFLOW_AC_ROOT` 時五角色查詢本機記憶／規劃脈絡與 `context-map.md` 記錄規範。
4. **`<AI_HARNESS_ROOT>/setup/rag-lib/teamwork/INTEGRATION.md`**：
   - 補充與 `agent-context` 互補雙層定位說明（不改動 `rag-lib` 核心與受保護路徑）。
5. **三方端到端驗證**：
   - 在隔離暫存目錄同時啟用 `WORKFLOW_RAG_DB` 與 `WORKFLOW_AC_ROOT`，驗證 `wf-dispatch.sh` 測試套件、`ai-harness` `run_rag_all.sh` 與 `agent-context` `verify_mvp.py` 全數通過。

## Stage C 路線圖

Stage C 回到 `agent-context-mcp-server` 推進 spec 第 8、9 章後續項目：

1. **真實語料離線評估與門檻校準**：依 spec 8.5／8.6 建立本機凍結資料集（`eval/local/`，權限 `0700`/`0600`，嚴格 gitignore）與至少 60 筆人工確認 shadow 負例，完成 `config/auto-hint.yaml` 校準前，出貨預設維持 `auto_hint.mode: "off"` 與 `log_prompt_text: false`。
2. **Codex Hook Adapter**：僅在 FTS 自動提示通過真實語料正負例與延遲門檻（p95 `<= 250 ms`、100 次壓測技術性略過 `<= 1%`）並經使用者核定後實作。
3. **向量檢索 Optional Adapter**：依 spec 8.6 採用條件（holdout recall@5 提升 `>= 10` 個百分點、以目前 20 個正例規模至少多命中 3 個正例且原本命中案例無退步）評估導入，僅改善 `manual` 搜尋。
4. **常駐 Daemon 重新評估**：僅當真實語料 hook benchmark 未達標且 profiling 證實冷啟動為主因時啟動。
5. **G4 r7 凍結禁令持續有效**：未獲使用者另行授權前，嚴禁讀取、移動、刪除或清理 G4 r7 凍結目錄與紀錄。

## 已知限制

- 本階段（Stage A）僅完成 `agent-context-mcp-server` 側契約與唯讀介面；`WORKFLOW_AC_*` 尚未接入 `<WORKFLOW_ROOT>/lib/wf-dispatch.sh`，三方端到端串接留待 Stage B。
- `agent-context workflow sentinel` 固定回傳 exit `64`，不提供草稿回寫功能。
- SQLite WAL 模式下，唯讀 reader 附掛時 SQLite 核心可能觸碰 `<db>-shm` 的 `mtime_ns`（不改動 DB 或 sidecar 位元組內容，亦不建立任何 lock／request／marker 檔案）。
- `eval/synthetic/` 驗收僅驗證離線評估與門檻管線機制，不代表真實語料已達開啟 `auto_hint` 之標準。
