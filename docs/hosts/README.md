# Agent-Neutral Host 整合指南

本文件說明 `agent-context-mcp-server` 的 **Agent-Neutral `agents.d/` Adapter 註冊架構**、內建支援的 Agent、自訂 Adapter 寫法，以及透過 `install.sh`／`uninstall.sh` 安全註冊與移除本機 MCP／hooks 設定的操作方式。

- 範例路徑一律使用 `/Users/example/...`，實作與設定時請換成自己的絕對路徑。
- 若需查閱 Claude Code 與 Codex 在 Plan 4／Plan 5 的手動設定細節與真實 host 驗證界線，請參考 [claude-code-and-codex.md](claude-code-and-codex.md)。

## `agents.d/` 中立註冊架構

`agent-context-mcp-server` 將「核心索引／唯讀檢索」與「個別 AI Agent Host 的設定路徑／格式」解耦，採用可插拔的 `agents.d/` Adapter 註冊架構。這讓同一套安裝與檢索流程能直接對接 `workflow`、`ai-harness`、`rag-harness` 及未來的各種 AI 開發助手，而不必把特定 Agent 的路徑硬寫在安裝器核心中：

- 每個內建或自訂 Agent 對應一支 `agents.d/<id>.sh`（相容 macOS `/bin/bash` 3.2 與 Linux Bash，禁止使用 Bash 4+ associative array 或 `mapfile`）。
- 支援透過環境變數 `AC_AGENTS_DIR` 覆寫 Adapter 掃描目錄，無須修改核心程式即可載入外部或測試用的自訂 Adapter。
- 所有設定寫入皆先完成全量預檢（path check、語法解析、衝突偵測）再進行原子寫入；若既有設定與預期不一致且未指定 `--backup`，安裝器會 fail-closed 中止且不改動任何檔案。

### 內建支援 Agent 一覽

| Agent ID | 顯示名稱 | 相對 `--home` 設定檔路徑 | 格式 | Hooks 支援 | Source Kinds |
|---|---|---|---|---|---|
| `agy` | Antigravity (AGY) | `.gemini/config/mcp_config.json` | `json` | `no` | 無 |
| `claude` | Claude Code | `.claude.json` | `json` | `yes` | `claude_auto_memory` |
| `codex` | Codex | `.codex/config.toml` | `toml` | `no` | `codex_rollout_summaries codex_raw_memories` |

## 新增自訂 Adapter（無須修改核心）

只要在 `agents.d/<id>.sh`（或 `AC_AGENTS_DIR` 指定的目錄）新增一支 shell 腳本，並實作以下 6 個契約函式，即可自動出現在 `install.sh` 的互動選單、`--agents` 參數、`--status` 檢查與 `uninstall.sh` 卸載清單中（零核心程式修改）：

| 契約函式 | 預期輸出內容 |
|---|---|
| `agent_<id>_label` | 顯示名稱（例如 `My Custom Agent`） |
| `agent_<id>_cli_bin` | CLI 執行檔名稱（僅供環境偵測提示，找不到不會阻塞安裝） |
| `agent_<id>_mcp_config_relpath` | 相對 `--home` 的 MCP 設定檔路徑（例如 `.myagent/mcp.json`） |
| `agent_<id>_mcp_config_format` | 設定檔格式：`json` 或 `toml` |
| `agent_<id>_hooks_support` | 是否支援本專案 hooks：`yes` 或 `no` |
| `agent_<id>_source_kinds` | 空白分隔的索引 source kinds（無專屬來源時不輸出內容即可） |

自訂 Adapter 範例（`/Users/example/custom-agents/myagent.sh`，搭配 `AC_AGENTS_DIR=/Users/example/custom-agents`）：

```bash
# Bash 3.2 compatible; no side effects when sourced.
agent_myagent_label() { printf '%s\n' "My Agent"; }
agent_myagent_cli_bin() { printf '%s\n' "myagent"; }
agent_myagent_mcp_config_relpath() { printf '%s\n' ".myagent/mcp.json"; }
agent_myagent_mcp_config_format() { printf '%s\n' "json"; }
agent_myagent_hooks_support() { printf '%s\n' "no"; }
agent_myagent_source_kinds() { :; }
```

## 安全 MCP 註冊原則與預設值

由 `install.sh` 寫入各 Agent 設定檔的 `agent-context` MCP entry 嚴格遵守以下最小權限邊界：

- **唯讀子命令**：僅註冊 `mcp` 子命令（stdio 傳輸），**絕不**暴露可寫子命令（`rebuild`、`reconcile`、`index`、`worker`）。
- **顯式設定路徑**：`args` 一律明確帶入 `--config-dir` 與 `--local-config`，不依賴隱式工作目錄解析。
- **嚴禁信任進程工作目錄**：使用者層級 MCP 設定**絕不**包含 `--trust-process-cwd-for`（該旗標僅限於已完成專案目錄驗證的隔離執行命令，詳見 [claude-code-and-codex.md](claude-code-and-codex.md)）。
- **保守自動提示預設**：產生的 `sources.local.yaml` 固定維持 `auto_hint.mode: "off"` 與 `log_prompt_text: false`；未選取 Agent 的專屬記憶 roots 一律設為 `required: false`。
- **中立預設記憶目錄**：`approved_memory` 預設為 `<home>/.config/agent-context/memories/approved`，`review_memory` 預設為 `<home>/.config/agent-context/memories/review`。既有 `ai-agent-config` 使用者可透過 `--approved-memory-dir` 與 `--review-memory-dir` 覆寫指向原有目錄。

## 使用 `install.sh` 安裝與檢視狀態

互動式安裝（會列出目前偵測到的可用 Agent 並詢問選項與是否安裝 hooks）：

```bash
/bin/bash install.sh
```

非互動式安裝範例（指定 AGY 與 Claude Code，先以 `--dry-run` 預覽）：

```bash
/bin/bash install.sh \
  --non-interactive \
  --agents agy,claude \
  --home /Users/example \
  --with-hooks \
  --dry-run
```

既有 `ai-agent-config` 使用者覆寫記憶目錄並實際寫入（若既有設定檔衝突則備份後覆寫）：

```bash
/bin/bash install.sh \
  --non-interactive \
  --agents agy,claude,codex \
  --home /Users/example \
  --approved-memory-dir /Users/example/ai-agent-config/memories/approved \
  --review-memory-dir /Users/example/ai-agent-config/memories/review \
  --backup
```

唯讀檢查目前各 Agent 的 MCP 註冊狀態：

```bash
/bin/bash install.sh --status --home /Users/example
```

## 使用 `uninstall.sh` 安全預覽與卸載

`uninstall.sh` **預設為預覽模式（preview-only）**，不帶 `--yes` 時不會修改任何檔案；移除時僅移除 `agent-context` MCP entry 與本安裝器寫入的 Claude hooks，完整保留其他 MCP server 與使用者自訂 hooks：

```bash
# 1. 預設預覽（零變更）
/bin/bash uninstall.sh --home /Users/example

# 2. 實際移除（搭配 --backup 先備份變更檔案）
/bin/bash uninstall.sh --yes --backup --home /Users/example

# 3. 連同本機 sources.local.yaml 一併移除（--purge-config 必須搭配 --yes）
/bin/bash uninstall.sh --yes --purge-config --home /Users/example
```

若安裝時曾自訂共用設定目錄、虛擬環境或 Python 路徑，卸載時可傳入 `--config-dir`、`--venv-dir`（或別名 `--venv`）或 `--python`（`--venv-dir` 與 `--python` 互斥）以核對所有權，確保只移除對應安裝來源所註冊的項目（例如 `/bin/bash uninstall.sh --yes --home /Users/example --config-dir /Users/example/custom-config`）。
