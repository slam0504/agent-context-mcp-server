# Claude Code 與 Codex 的 host 設定

> 若需使用 Agent-Neutral 多 Agent 自動安裝與卸載流程（含 AGY、Claude Code、Codex 與 `agents.d/` 擴充架構），請見 [Agent-Neutral Host 整合指南](README.md) 與根目錄 `install.sh`／`uninstall.sh`。

本文件說明如何把 agent-context 的 hooks 與 MCP server 接到 Claude Code、Codex，以及如何移除。內容以 Plan 4 Part C 的真實 host 驗證結果為界線：每一段都標明哪些設定在真實 host 上驗證過、哪些沒有。驗證結果的逐列紀錄在 `docs/superpowers/plans/2026-11-19-agent-context-plan-4-hooks-and-injection.md` 的「Part C 驗證結果」一節。

範例路徑一律使用 `/Users/example/...`，請換成自己的絕對路徑。

## 使用前必讀

- **`auto_hint.mode` 必須維持 `off`。** 自動注入的門檻（spec 8.6）還沒有校準，要等 Plan 5 的 8.6 門檻通過並經使用者核定後，才能改成 `shadow` 或 `on`。`config/auto-hint.yaml` 與階段時間常數都是未校準的起始值。
- **是否把 hooks 或 MCP 安裝到真實環境，需要使用者另行核定。** 本文件只說明設定方式，不代表已核定安裝。
- **版本更新後要重新驗證。** 下列結果只適用於驗證當時的版本：Claude Code 2.1.329（Part 0 的 payload 擷取是 2.1.326）、codex-cli 0.170.0、`mcp` SDK 2.3.0、Python 3.14。host 或 SDK 升級後，原本的驗證結果不再適用，`--trust-process-cwd-for` 的允許清單尤其要重新驗證後才能更新。

## 驗證狀態總覽

| 設定 | host、介面、版本 | 真實 host 驗證狀態 |
|---|---|---|
| MCP 工具呼叫（`search_context`、`get_context`） | Claude Code 2.1.329，`claude -p`，`--mcp-config` | 已驗證（repo 根目錄一個情境） |
| MCP 工具呼叫 | codex-cli 0.170.0，`codex exec`，`-c` 定義 server | 已驗證；範例沿用驗證時 runner 的工具層級 `approval_mode="approve"` 設定，不帶這項設定的情況沒有可靠的對照紀錄 |
| process cwd 等於 session 啟動目錄 | codex-cli 0.170.0，`codex exec`，`-c` 定義 server，未設定 `cwd` 欄位 | 已驗證四個子情境（根目錄、子目錄、worktree、兩個專案同時） |
| process cwd 等於 session 啟動目錄 | Claude Code（任何註冊方式、任何介面） | 未執行 |
| 產品 hooks（四個事件） | Claude Code | 未以產品 hook 在真實 host 上執行；只有 Part 0 以擷取用的 hook 確認過 payload 格式 |
| `additionalContext` 注入、`systemMessage` 不進入 context | Claude Code | 未執行 |
| hook 逾時時的 host 行為 | Claude Code | 未執行 |
| 互動介面 | Claude Code、Codex | Part C 未執行 |
| 使用者 scope 的註冊 | Claude Code、Codex | 未執行（核定不驗證使用者 scope、不寫入使用者設定檔） |

## Claude Code

### Hooks

把下列內容放進 Claude Code 的 settings JSON。`agent-context` 必須使用 venv 內的絕對路徑，不能依賴 `PATH`，否則 host 可能用到不同版本的 Python。

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Write|Edit|NotebookEdit",
        "hooks": [
          {
            "type": "command",
            "command": "/Users/example/agent-context/.venv/bin/agent-context hook post-tool-use --config-dir /Users/example/agent-context/config --local-config /Users/example/.config/agent-context/sources.local.yaml"
          }
        ]
      }
    ],
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/Users/example/agent-context/.venv/bin/agent-context hook session-start --config-dir /Users/example/agent-context/config --local-config /Users/example/.config/agent-context/sources.local.yaml"
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/Users/example/agent-context/.venv/bin/agent-context hook session-end --config-dir /Users/example/agent-context/config --local-config /Users/example/.config/agent-context/sources.local.yaml"
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/Users/example/agent-context/.venv/bin/agent-context hook user-prompt-submit --config-dir /Users/example/agent-context/config --local-config /Users/example/.config/agent-context/sources.local.yaml"
          }
        ]
      }
    ]
  }
}
```

說明：

- **四個事件**對應 `agent-context hook` 的四個子命令：`post-tool-use`、`session-start`、`session-end`、`user-prompt-submit`。hook 只接受 `--config-dir` 與 `--local-config` 兩個參數。
- **PostToolUse matcher** 只列 `Write`、`Edit`、`NotebookEdit`。這三種工具的路徑欄位在 Part 0 以真實 payload 確認過，也是目前唯一有 decoder 的三種。`MultiEdit` 在 Claude Code 2.1.326 沒有觀察到，沒有 decoder，所以不列入。
- **`timeout` 沒有建議值。** 原本要用「hook 執行超過 `timeout` 時 host 怎麼處理」的觀察（Task 8 Step 8）來決定各事件的 `timeout`，這項觀察沒有執行，所以範例不寫 `timeout`，沿用 Claude Code 的預設值。UserPromptSubmit 的程序內 deadline 是 300 ms，但這是盡力而為的量測目標，不是保證；撤銷或診斷 I/O 卡住時，程序結束時間由 host 的 `timeout` 承擔。
- **狀態：** 這份 hooks 設定沒有以產品 hook 在真實 Claude Code 上執行過。四個事件的處理邏輯由程式測試涵蓋，測試輸入是 Part 0 擷取後去識別化的真實 payload。

### MCP server

已驗證的註冊方式只有一種：以 `--mcp-config` 指定設定檔，搭配 `claude -p`。

```json
{
  "mcpServers": {
    "agent-context": {
      "command": "/Users/example/agent-context/.venv/bin/agent-context",
      "args": [
        "mcp",
        "--config-dir", "/Users/example/agent-context/config",
        "--local-config", "/Users/example/.config/agent-context/sources.local.yaml"
      ]
    }
  }
}
```

```
claude -p --mcp-config /Users/example/agent-context-mcp.json --strict-mcp-config "<prompt>"
```

- **已驗證的範圍：** Claude Code 2.1.329、`claude -p`、從 repo 根目錄啟動，`search_context` 與 `get_context` 各呼叫一次並回傳正確內容。驗證時 server 是透過一支只做紀錄的 wrapper script 啟動的；wrapper 最後以 `exec` 執行上面這個命令。驗證時加了 `--strict-mcp-config`（只載入 `--mcp-config` 指定的 server，不載入其他註冊設定）；不加這個旗標的情況沒有驗證。
- **不要加 `--trust-process-cwd-for`。** Claude Code 的 process cwd 驗證（8.4 第 8 項）沒有執行，沒有任何 Claude Code 組合通過，所以 Claude Code 的註冊一律不加這個旗標。呼叫工具時沒有帶 `cwd` 或 `project` 的請求只會搜尋 global。
- **未驗證：** 專案 `.mcp.json`、互動介面、從子目錄或 worktree 啟動、使用者 scope 的註冊（`claude mcp add`）。

## Codex

### MCP server

已驗證的註冊方式只有一種：在 `codex exec` 的命令列以 `-c` 定義 server，不寫入 `~/.codex/config.toml`。

```
codex exec --ignore-user-config \
  -c 'mcp_servers.agent-context.command="/Users/example/agent-context/.venv/bin/agent-context"' \
  -c 'mcp_servers.agent-context.args=["mcp","--config-dir","/Users/example/agent-context/config","--local-config","/Users/example/.config/agent-context/sources.local.yaml","--trust-process-cwd-for","codex-mcp-client@0.170.0"]' \
  -c 'mcp_servers.agent-context.tools.search_context.approval_mode="approve"' \
  -c 'mcp_servers.agent-context.tools.get_context.approval_mode="approve"' \
  "<prompt>"
```

- **不得設定 `cwd` 欄位。** 設定中不可以出現 `mcp_servers.<名稱>.cwd`，命令列也不要用 `-C`／`--cd` 改變工作目錄；要在哪個專案執行，就先 `cd` 到那個目錄再啟動 `codex exec`。process cwd 的驗證前提就是沒有任何固定 cwd 的設定；一旦設定了 `cwd`，server 的 process cwd 就不再代表 session 的專案目錄，這時必須拿掉 `--trust-process-cwd-for`。
- **`--trust-process-cwd-for codex-mcp-client@0.170.0`** 只能用在這個組合：codex-cli 0.170.0、`codex exec`、以 `-c` 定義 server、沒有 `cwd` 設定。名稱與版本取自驗證時 Codex 送出的 `clientInfo`，比對時必須完全相符。名稱或版本不相符時回退 global；升級後須先移除信任旗標，重新驗證後才能恢復。server 只比對 client 自己回報的值，不能保證升級後這個值一定改變。
- **旗標只比對 `clientInfo` 的名稱與版本，分不出介面。** Codex 互動介面的 process cwd 沒有驗證過，所以不要把帶有這個旗標的設定寫進會被互動 session 讀到的地方（例如 `~/.codex/config.toml`）；只放在 `codex exec` 的命令列。
- **工具層級的 `approval_mode="approve"`：** 驗證時的設定是 `approval_policy=never`、sandbox `read-only`。保存了 argv 的執行中，有一次（2026-11-23）帶有這兩項工具層級的設定，`search_context` 與 `get_context` 都沒有被擋下。較早有一次執行的呼叫失敗，錯誤訊息是「MCP tool call requires approval, but approval policy is never」，但那次的 argv 沒有保存，不能確定當時有沒有這項設定，所以這裡不寫成「不加就會被擋下」。這是 codex-cli 0.170.0 的觀察，其他核准設定沒有試過。
- **已驗證的範圍：** `search_context`、`get_context` 的呼叫與回傳內容；從 repo 根目錄、repo 子目錄、git worktree 啟動，以及兩個不同專案同時執行時，server 的 process cwd 都等於各自的啟動目錄，兩個同時存活的 server 是不同的程序。驗證時都加了 `--ignore-user-config`（不載入使用者的 `config.toml`），所以範例也帶這個旗標；不加的情況沒有驗證。
- **`--trust-process-cwd-for` 本身沒有在真實 host 上執行過。** process cwd 的驗證是在這個旗標實作之前完成的，驗證的是「process cwd 等於啟動目錄」這個前提；旗標的行為（比對 `clientInfo`、不相符時退回 global）由程式測試涵蓋。
- **未驗證：** Codex 互動介面、`~/.codex/config.toml` 中的 `[mcp_servers.<名稱>]`（使用者 scope）、Codex hooks。

## 模式限制

`sources.local.yaml` 的 `auto_hint` 區段維持出貨設定：

```yaml
auto_hint:
  mode: "off"
```

- `off` 時 UserPromptSubmit hook 不輸出任何提示，但仍會喚醒到期的背景工作。
- 沒有任何環境變數能把模式調高；環境變數 `AGENT_CONTEXT_AUTO_HINT=off` 只能用來臨時強制關閉。
- 在 Plan 5 的 8.6 門檻通過並經使用者核定之前，不要改成 `shadow` 或 `on`。Plan 3 的手動校準結果不是自動注入的品質證據。
- shadow log 是最佳努力的紀錄，不保證不遺失。部分遺失可以從 overflow 標記、壞行計數與未配對計數看出來；連 `begin` 都沒寫成的呼叫，以及超過保留天數被刪除的檔案，無法偵測。分析時不得把紀錄數當成 hook 呼叫數。細節見計畫檔[「本計畫採用的決定」的 D14](../superpowers/plans/2026-11-19-agent-context-plan-4-hooks-and-injection.md#本計畫採用的決定)。

## Plan 5 離線評估與自動化驗收工具

在把真實環境切換為 `shadow` 或 `on` 之前，可使用 Plan 5 交付的五支離線評估與驗收腳本進行本機驗證（詳見 [2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md](../superpowers/plans/2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md)）：

- `scripts/eval.py`：凍結評估案例與索引（`freeze`），執行 `manual`／`auto` 離線評分與 spec 8.6 門檻判定（`run --modes ... --gates`）。
- `scripts/shadow_report.py`：解析 `state/shadow/shadow-YYYYMMDD.jsonl`，輸出決策／候選／延遲統計、D14 可偵測遺失與無法偵測邊界，並匯出 `0600` 負例審查清單。
- `scripts/bench_latency.py`：於隔離合成語料量測 hook 無 deadline、300 ms deadline 壓測（`--runs 100`）、`search` 冷啟動與 writer 併發期間 reader 延遲。
- `scripts/bench_sync.py`：量測索引 `rebuild`／`reconcile`／`index --paths` 吞吐，與 `scripts/bench_latency.py` 互補。
- `scripts/verify_mvp.py`：一鍵依序執行全套 pytest（`-W error`）、合成評估、shadow 分析、延遲與同步 benchmark、路徑洩漏掃描與預設 `off` 檢查。

> 提醒：合成語料通過上述工具的機制檢查並不代表真實語料已達標。仍須以真實語料累積並人工確認至少 60 個 shadow 負例、建立真實 holdout baseline 且通過全部 spec 8.6 門檻後，經使用者明確核定才可開啟 `shadow` 或 `on`。

## 移除與回退

1. **Claude Code hooks：** 從 settings JSON 移除上述四個事件中指向 `agent-context hook` 的項目。
2. **Claude Code MCP：** 不再傳入 `--mcp-config`，或刪除該設定檔。這種註冊方式不寫入使用者設定，沒有其他要還原的地方。
3. **Codex MCP：** 拿掉命令列上的 `-c mcp_servers.agent-context.*`。這種註冊方式不寫入 `~/.codex/config.toml`。
4. **只收回 process cwd 信任：** 從 `args` 移除 `--trust-process-cwd-for` 與後面的值。沒有帶 `cwd` 或 `project` 的請求會退回只搜尋 global，其他行為不變。
5. **停止背景工作：** hooks 移除後不會再有新的喚醒。`state_dir` 下的 index、session marker 與 shadow log 不會自動刪除；確定不再使用時，再手動刪除 `sources.local.yaml` 中 `state_dir` 與 `db_path` 指向的位置。
6. **確認：** 啟動一個新 session，host 的工具清單中沒有 `search_context`、`get_context`。
