# agent-context-mcp-server

為 Claude Code 與 Codex 建立本機可重建索引的 MCP 記憶與文件檢索伺服器。

狀態：維護中

## API 文件

- 本機 Host 整合與工具設定：[Claude Code 與 Codex Host 設定指南](docs/hosts/claude-code-and-codex.md)
- 唯讀 CLI／MCP 整合契約：[三方互補雙層整合契約](docs/integration/three-party-contract.md)
- 完整系統與檢索規格：[agent-context-mcp-server 設計規格](docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md)

## 功能

- [x] 建立可隨時丟棄並重建的本機 SQLite FTS5 索引，整合多來源 agent memory、plans、specs 與工作日誌
- [x] 提供唯讀 stdio MCP 伺服器，開放 `search_context` 與 `get_context` 兩項工具並回傳完整出處與分數明細
- [x] 支援專案歸屬解析（git remote 與 slug）、權限與生命週期過濾，隔離不同專案的檢索範圍
- [x] 提供 `rebuild`、`reconcile`、`index`、`doctor`、`inventory` 等 CLI 子命令管理索引與健康檢查
- [x] 支援 Claude Code 四種 hook 事件（`post-tool-use`、`session-start`、`session-end`、`user-prompt-submit`），其中自動提示預設關閉（`auto_hint.mode: "off"`）
- [x] 內建離線評估、延遲基準與端對端 MVP 驗證工具（`scripts/verify_mvp.py`）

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

- Python 3.13
- SQLite 3（FTS5 全文檢索）
- PyYAML 6
- MCP Python SDK 2（選用依賴 `mcp`）
- pytest 8 與 Hypothesis 6（測試）

## 安裝與執行

### 環境需求

- Python 3.13 以上（對應 `pyproject.toml` 的 `requires-python = ">=3.13"`）
- pip 與 `venv` 模組（Python 3.13 內建）
- SQLite 3（需支援 FTS5，Python 3.13 標準函式庫內建）

### 安裝步驟

```bash
git clone git@github.com:slam0504/agent-context-mcp-server.git
cd agent-context-mcp-server
python3.13 -m venv .venv
.venv/bin/pip install -e ".[mcp,dev]"
mkdir -p ~/.config/agent-context
cp config/sources.local.example.yaml ~/.config/agent-context/sources.local.yaml
```

安裝完成後，請編輯 `~/.config/agent-context/sources.local.yaml`，將範例中的 `/ABSOLUTE/PATH/TO/...` 換成實際本機路徑。採用可編輯安裝（`-e`）時，預設 `--config-dir` 會自動指向專案內的 `config/`；若採非可編輯安裝，呼叫 CLI 時需明確加上 `--config-dir`。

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

啟動 stdio MCP 伺服器（供 Claude Code 或 Codex 透過設定檔連線，詳見 [Claude Code 與 Codex Host 設定指南](docs/hosts/claude-code-and-codex.md)）：

```bash
.venv/bin/agent-context mcp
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

## 資料夾結構

```text
config/           內建來源策略、metadata 覆寫、排序與 auto-hint 預設設定，以及本機設定範例
docs/             Host 整合指南、三方整合契約、系統設計規格與階段規劃文件
eval/             評估資料結構（schema）與合成評估案例（synthetic）
scripts/          MVP 端對端驗證、離線評估、延遲基準、shadow 報告與 Claude hooks 套用腳本
src/              核心套件 agent_context（adapters、config、evalkit、hooks、metadata、ownership、query、runtime、store、workflow_adapter、cli、mcp_server）
tests/            單元測試、性質測試、整合測試與契約回歸測試
pyproject.toml    套件依賴、Python 版本需求與 CLI 入口定義
```

## 作者與聯絡

Eason｜[GitHub (@slam0504)](https://github.com/slam0504)

## 授權

MIT License
