# agent-context-mcp-server

為多種 AI 開發助手（Antigravity (AGY)、Claude Code、Codex 及可擴充自訂 Agent）建立本機可重建索引的 Agent-Neutral MCP 記憶與文件檢索伺服器。

狀態：維護中

## API 文件

- Agent-Neutral 安裝與多 Agent 整合：[Agent-Neutral Host 整合指南](docs/hosts/README.md)
- Claude Code 與 Codex 手動設定參考：[Claude Code 與 Codex Host 設定指南](docs/hosts/claude-code-and-codex.md)
- 唯讀 CLI／MCP 整合契約：[三方互補雙層整合契約](docs/integration/three-party-contract.md)
- 完整系統與檢索規格：[agent-context-mcp-server 設計規格](docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md)

## 功能

- [x] **Agent-Neutral `agents.d/` 擴充註冊表**：內建 `agy`、`claude`、`codex` Adapter，並可透過 `AC_AGENTS_DIR` 外掛自訂 Agent（無須修改安裝器核心），同時對接 `workflow`、`ai-harness`、`rag-harness` 等調度環境
- [x] 建立可隨時丟棄並重建的本機 SQLite FTS5 索引，整合多來源 agent memory、plans、specs 與工作日誌
- [x] 提供唯讀 stdio MCP 伺服器，開放 `search_context` 與 `get_context` 兩項工具並回傳完整出處與分數明細
- [x] 支援專案歸屬解析（git remote 與 slug）、權限與生命週期過濾，隔離不同專案的檢索範圍
- [x] 提供 `rebuild`、`reconcile`、`index`、`doctor`、`inventory` 等 CLI 子命令管理索引與健康檢查
- [x] 支援依 Agent 能力閘門安裝 Claude Code 四種 hook 事件（`post-tool-use`、`session-start`、`session-end`、`user-prompt-submit`），其中自動提示預設關閉（`auto_hint.mode: "off"`、`log_prompt_text: false`）
- [x] 內建離線評估、延遲基準與端對端 MVP 驗證工具（`scripts/verify_mvp.py`）

### 內建支援 Agent

| Agent ID | 顯示名稱 | MCP 設定檔（相對 `--home`） | 格式 | Hooks 支援 | 專屬 Source Kinds |
| --- | --- | --- | --- | --- | --- |
| `agy` | Antigravity (AGY) | `.gemini/config/mcp_config.json` | `json` | `no` | 無 |
| `claude` | Claude Code | `.claude.json` | `json` | `yes` | `claude_auto_memory` |
| `codex` | Codex | `.codex/config.toml` | `toml` | `no` | `codex_rollout_summaries codex_raw_memories` |

需要支援其他 Agent 時，只需在 `agents.d/<id>.sh`（或 `AC_AGENTS_DIR` 指定的目錄）新增相容 Bash 3.2 的 Adapter 腳本即可，詳見 [docs/hosts/README.md](docs/hosts/README.md)。

### 介面一覽

| 介面 | 名稱 | 用途 | 需要登入 |
| --- | --- | --- | --- |
| MCP Tool | `search_context` | 搜尋本機索引（manual 模式，`limit` 1–20） | 否（本機 stdio） |
| MCP Tool | `get_context` | 依 `source_root_id` 與 `relative_path` 讀取索引段落 | 否（本機 stdio） |
| CLI | `agent-context rebuild` | 全量重建 SQLite 索引 | 否（本機執行） |
| CLI | `agent-context reconcile` | 比對來源差異並補齊索引 | 否（本機執行） |
| CLI | `agent-context index --paths` | 針對指定路徑增量更新索引 | 否（本機執行） |
| CLI | `agent-context doctor` | 唯讀檢查設定檔、索引狀態與新鮮度 | 否（本機執行） |
| CLI | `agent-context workflow <role>` | 提供 `explorer`／`planner`／`builder`／`auditor` 唯讀查詢介面 | 否（本機執行） |

## 使用技術

- Python 3.13+
- SQLite 3（FTS5 全文檢索）
- PyYAML 6
- MCP Python SDK 2（選用依賴 `mcp`）
- Bash 3.2+ 與 Python 標準函式庫（安裝／卸載與設定輔助工具）
- pytest 8 與 Hypothesis 6（測試）

## 安裝與執行

### 環境需求

- Python 3.13 以上（對應 `pyproject.toml` 的 `requires-python = ">=3.13"`）
- pip 與 `venv` 模組（Python 3.13 內建）
- SQLite 3（需支援 FTS5，Python 3.13 標準函式庫內建）
- macOS `/bin/bash` 3.2+ 或 Linux Bash

### 快速安裝：`install.sh`

取得專案後，建議優先使用 Agent-Neutral 安裝器 `install.sh`（會先執行全量預檢再原子寫入設定；預設為中立記憶路徑 `/Users/example/.config/agent-context/memories/approved` 與 `/Users/example/.config/agent-context/memories/review`，請將 `/Users/example` 換成實際家目錄）：

```bash
git clone git@github.com:slam0504/agent-context-mcp-server.git
cd agent-context-mcp-server

# 互動式安裝（列出可用 Agent 並引導選擇）
/bin/bash install.sh
```

非互動式安裝與預覽範例：

```bash
# 先以 --dry-run 預覽預計建立的設定與註冊項目
/bin/bash install.sh --non-interactive --agents agy,claude,codex --dry-run

# 正式安裝（僅為支援 hooks 的 claude 安裝 hooks；遇既有設定衝突時先備份）
/bin/bash install.sh --non-interactive --agents agy,claude,codex --with-hooks --backup

# 既有 ai-agent-config 使用者可覆寫記憶目錄
/bin/bash install.sh --non-interactive --agents agy,claude \
  --approved-memory-dir /Users/example/ai-agent-config/memories/approved \
  --review-memory-dir /Users/example/ai-agent-config/memories/review

# 唯讀檢視各 Agent 目前的 MCP 註冊狀態
/bin/bash install.sh --status
```

#### `install.sh` 支援旗標一覽

| 旗標 | 說明 |
| --- | --- |
| `--agents <csv>` | 逗號分隔的 Agent ID 清單（例如 `agy,claude,codex`） |
| `--home <dir>` | 目標家目錄路徑（預設為目前 `$HOME`） |
| `--config-dir <dir>` | 共用設定目錄路徑（預設為 `<repo>/config`） |
| `--local-config <file>` | 本機 `sources.local.yaml` 路徑（預設為 `<home>/.config/agent-context/sources.local.yaml`） |
| `--venv <dir>` | 指定虛擬環境目錄（預設為 `<repo>/.venv`） |
| `--python <path>` | 指定 Python 3.13+ 執行檔路徑 |
| `--approved-memory-dir <dir>` | 覆寫 `approved_memory` 目錄（預設 `<home>/.config/agent-context/memories/approved`） |
| `--review-memory-dir <dir>` | 覆寫 `review_memory` 目錄（預設 `<home>/.config/agent-context/memories/review`） |
| `--scan-root <dir>` | 覆寫工作區掃描根目錄 `scan_roots` |
| `--state-dir <dir>` | 覆寫執行期狀態目錄 `state_dir` |
| `--db-path <file>` | 覆寫 SQLite 索引資料庫路徑 `db_path` |
| `--with-hooks` | 為支援 hooks 的已選 Agent（例如 `claude`）安裝 hooks |
| `--no-hooks` | 略過安裝 hooks |
| `--skip-venv` | 略過建立虛擬環境與 `pip install` |
| `--skip-rebuild` | 略過安裝後的初始索引重建 |
| `--non-interactive` | 非互動模式（除 `--status` 或 `--help` 外須搭配 `--agents`） |
| `--dry-run` | 僅預覽變更計畫，不寫入任何檔案 |
| `--backup` | 覆寫既有衝突設定檔前先建立備份 |
| `--status` | 唯讀檢查各 Agent 的 MCP 註冊狀態 |
| `-h`, `--help` | 顯示說明並結束 |

### 安全預設與 MCP 邊界

- 安裝器寫入各 Agent 的 MCP 設定一律只註冊唯讀 `mcp` 子命令，並顯式傳入 `--config-dir` 與 `--local-config`；**絕不**加入 `--trust-process-cwd-for`，也不暴露可寫子命令（`rebuild`、`reconcile`、`index`、`worker`）。
- 產出的 `sources.local.yaml` 維持 `auto_hint.mode: "off"` 與 `log_prompt_text: false`，未選取 Agent 的專屬來源一律設為 `required: false`。
- 若想先參考手動設定範本，可檢視 `config/sources.local.example.yaml`（範本中所有路徑皆以 `/Users/example/...` 表示，且各 Agent 專屬來源預設為 `required: false`）。

### 安全卸載：`uninstall.sh`

`uninstall.sh` 預設為**僅預覽（preview-only）**，未帶 `--yes` 時不會改動任何檔案。執行移除時只會移除 `agent-context` MCP 項目與本安裝器寫入的 Claude hooks，不會影響使用者其他 MCP server 或自訂 hooks：

```bash
# 預設預覽將移除的項目（零寫入）
/bin/bash uninstall.sh

# 確認移除（覆寫前先備份受影響設定檔）
/bin/bash uninstall.sh --yes --backup

# 一併刪除本機 sources.local.yaml（--purge-config 須搭配 --yes）
/bin/bash uninstall.sh --yes --purge-config
```

#### `uninstall.sh` 支援旗標一覽

| 旗標 | 說明 |
| --- | --- |
| `--yes` | 正式執行移除（未帶 `--yes` 時預設僅預覽） |
| `--purge-config` | 一併刪除本機 `sources.local.yaml`（必須搭配 `--yes`） |
| `--agents <csv>` | 逗號分隔的 Agent ID 清單（預設為所有已註冊 Agent） |
| `--home <dir>` | 目標家目錄路徑（預設為目前 `$HOME`） |
| `--config-dir <dir>` | 預期安裝的共用設定目錄路徑（預設為 `<repo>/config`） |
| `--local-config <path>` | 覆寫本機 `sources.local.yaml` 路徑 |
| `--venv-dir <dir>` | 預期安裝的虛擬環境目錄（別名：`--venv`；預設為 `<repo>/.venv`） |
| `--venv <dir>` | `--venv-dir` 的別名（與 `--python` 互斥） |
| `--python <path>` | 預期已安裝的 Python 執行檔路徑（與 `--venv-dir` 互斥） |
| `--backup` | 修改 MCP／hooks 設定檔前先建立備份 |
| `--dry-run` | 明確強制預覽模式（即使帶有 `--yes` 也不寫入檔案） |
| `-h`, `--help` | 顯示說明並結束 |

### 手動安裝（進階）

```bash
python3.13 -m venv .venv
.venv/bin/pip install -e ".[mcp,dev]"
mkdir -p ~/.config/agent-context
cp config/sources.local.example.yaml ~/.config/agent-context/sources.local.yaml
```

手動複製後，請將 `~/.config/agent-context/sources.local.yaml` 內的 `/Users/example/...` 換成實際本機路徑。採用可編輯安裝（`-e`）時，預設 `--config-dir` 會自動指向專案內的 `config/`；若採非可編輯安裝，呼叫 CLI 時需明確加上 `--config-dir`。

### 執行測試

執行單元與性質測試：

```bash
.venv/bin/pytest
```

執行完整端對端 MVP 驗證（於 `.scratch/verify-mvp` 隔離執行，不改動使用者設定）：

```bash
.venv/bin/python scripts/verify_mvp.py
```

## 建立資料庫

初始化並全量建立本機 SQLite 索引，接著以 `doctor` 檢查狀態：

```bash
.venv/bin/agent-context rebuild
.venv/bin/agent-context doctor
```

## 使用方式

啟動 stdio MCP 伺服器（供各 Agent 透過設定檔連線，詳見 [Agent-Neutral Host 整合指南](docs/hosts/README.md) 與 [Claude Code 與 Codex Host 設定指南](docs/hosts/claude-code-and-codex.md)）：

```bash
.venv/bin/agent-context mcp --config-dir /Users/example/agent-context-mcp-server/config --local-config /Users/example/.config/agent-context/sources.local.yaml
```

使用 CLI 直接搜尋索引：

```bash
.venv/bin/agent-context search "memory policy" --limit 5
```

透過 MCP 呼叫 `search_context` 成功時，會收到包含搜尋結果、索引新鮮度與專案範圍的 JSON 回應：

```json
{
  "results": [
    {
      "source_root_id": "approved-memory",
      "relative_path": "architecture.md",
      "source_kind": "approved_memory",
      "score": 1.0,
      "snippet": "..."
    }
  ],
  "freshness": {
    "observed_state": "clean",
    "stale": false
  },
  "project_context": {
    "source": "explicit",
    "project_ids": ["agent-context-mcp-server"],
    "trusted": true
  },
  "scope": "default"
}
```

## 環境變數

本專案主要透過 `~/.config/agent-context/sources.local.yaml` 與 `config/` 內的 YAML 檔案設定路徑與策略，不需 `.env` 檔；可選環境變數如下：

| 名稱 | 必填 | 用途 | 去哪裡拿 |
| ---- | ---- | ---- | ---- |
| `AGENT_CONTEXT_AUTO_HINT` | 否 | 設為 `off` 時臨時強制關閉 `UserPromptSubmit` 自動提示，覆寫設定檔中的 `auto_hint.mode` | 自行於執行環境設定（選填，預設由設定檔控制為 `off`） |
| `AC_AGENTS_DIR` | 否 | 覆寫 `agents.d/` Adapter 掃描目錄，供載入自訂 Agent 或隔離測試 | 自行指定包含 `<id>.sh` Adapter 的目錄（預設為 `<repo>/agents.d`） |

## 資料夾結構

```text
agents.d/         內建 Agent Adapter 定義（agy.sh、claude.sh、codex.sh）
config/           內建來源策略、metadata 覆寫、排序與 auto-hint 預設設定，以及本機設定範例
docs/             Host 整合指南、三方整合契約、系統設計規格與階段規劃文件
eval/             評估資料結構（schema）與合成評估案例（synthetic）
install.sh        Agent-Neutral 安裝器入口（Bash 3.2 相容）
lib/              安裝／卸載共用 shell 函式庫與 Python stdlib 設定工具
scripts/          MVP 端對端驗證、離線評估、延遲基準、shadow 報告與 Claude hooks 套用腳本
src/              核心套件 agent_context（adapters、config、evalkit、hooks、metadata、ownership、query、runtime、store、workflow_adapter、cli、mcp_server）
tests/            單元測試、性質測試、整合測試與契約回歸測試
uninstall.sh      安全預覽與卸載入口（預設 preview-only，須加 --yes）
pyproject.toml    套件依賴、Python 版本需求與 CLI 入口定義
```

## 作者與聯絡

Eason｜[GitHub (@slam0504)](https://github.com/slam0504)

## 授權

MIT License
