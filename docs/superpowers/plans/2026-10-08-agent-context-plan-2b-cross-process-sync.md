# agent-context Plan 2b：跨程序同步協定 Implementation Plan（骨架，待 codex-reviewer 審查）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **骨架狀態**：本文件是給 codex-reviewer 審查的骨架，只定介面、檔案、測試清單與設計要點；審查通過後由 Sonnet 依 TDD 展開成完整步驟與程式碼（沿用 Plan 2a 流程）。「待決事項」一節的每一題都需要審查結論後才能展開。

**Goal:** 在 Plan 2a 的同步核心之外，加上跨程序的檔案協定：dirty marker、reconcile request、wake token 與 detached worker、`status.json` 的兩條失敗 track 與 heartbeat、退避，以及唯讀的 `doctor`。

**Architecture:** 新增 `agent_context.runtime` 套件，分三層：(1) 純狀態檔協定（`statefiles`、`status`、`pending`、`wake`），只碰 `state_dir`、不 import 同步核心；(2) `coordinator`：在同一個 writer lease 內完成認領 → `status: running`＋heartbeat → 呼叫 Plan 2a 的 `*_locked` 核心 → 依 `RunResult` 處理 processing 檔與兩條 track → 釋放 lock → 重新檢查並依 wake token 喚醒；(3) 入口：輕量 launcher（給 Plan 4 的 hook 與 CLI 使用）、detached worker、CLI 子命令、`doctor`。Plan 2a 的 `rebuild`／`reconcile`／`index_paths` public wrapper 保留給函式庫與量測工具使用，CLI 改走 coordinator。

**Tech Stack:** Python ≥ 3.13、標準函式庫（`fcntl`、`os`、`subprocess`、`threading`、`json`）、PyYAML；開發依賴 pytest、hypothesis。不新增執行期依賴。

**Spec:** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.6；本計畫預計升為 v3.7，見 Task 0）。實作 6.1 的 `--ignore-backoff`／`doctor`、6.2 第 3–6 步、6.3、6.4、6.6 的 track 記帳、6.7、6.8、6.9 的 launcher 與 detached process 要求、6.10 的 `doctor` 顯示、8.1 的 observed state 單元測試、8.2 的並行測試（marker／request／wake／track 相關列）、8.3 fault oracle 的 request／`consecutive_failures`／observed state 欄。
**前置文件：** `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 5 項的 `index --paths` 門檻決定已於本 branch 寫入）。

## 計畫系列與交付切分

| 計畫／交付 | 範圍 | 產出 |
|---|---|---|
| Plan 2a（已合併，PR #4／#5／#6） | pipeline、schema、writer、rebuild／reconcile／index --paths、等價性 | 同步核心與 CLI |
| **Plan 2b Part A（PR 1）** | Task 0–3：spec v3.7 與前置文件、狀態檔原語、status 與退避與 observed state、pending work 協定、wake token | 函式庫層；CLI 行為不變 |
| **Plan 2b Part B（PR 2）** | Task 4–8：sync 層路徑認領 API、coordinator＋heartbeat、detached worker、launcher 與 CLI 改線、fault oracle 與並行整合測試 | CLI 走跨程序協定 |
| **Plan 2b Part C（PR 3）** | Task 9：`doctor` | `agent-context doctor` |
| Plan 3 | query／MCP | 依 spec |
| Plan 4 | hooks：payload decoder、真實 payload fixture、SessionStart `source` 過濾、hook 註冊、8.4 第 2／4／5／10 項環境驗證 | 呼叫本計畫的 launcher |
| Plan 5 | 評估 | 依 spec |

拆分理由：Part A 是只碰狀態檔的協定原語，可用假的 spawner 與多程序測試獨立驗收；Part B 才把原語接上同步核心與 CLI；`doctor` 是唯讀的獨立功能，審查重點不同（混合 scope 拆票規則）。

## Global Constraints

- 沿用 Plan 2a 全部 Global Constraints（依賴、Python 版本、`pytest -q -W error` 於 3.13 venv `~/.cache/agent-context-py313-venv` 與 3.14 `.venv`、只有 writer 路徑寫 DB、`fcntl.flock` 不無限等待、DB `meta` 不存 track 狀態、`deferred` 一律 exit 0 並輸出一行含 `outcome`／`reason_code` 的 JSON、測試只用 `tmp_path`、commit 規則、台灣慣用語）。
- `status.json` 是 `full_sync`／`incremental` 兩條 track 的唯一來源（spec 6.7）；DB 不保存任何 track 欄位。
- 只有持有 writer lease 的程序能寫 `status.json`、認領或刪除 `processing/` 檔案、改名回 pending；launcher 只能「建立」marker／request 與依 guard lock 規則操作 `wake.token`（spec 6.3、6.4）。
- Reader（observed state、`doctor`、Plan 3／4 的查詢與 hook）不得取得 writer lock 或 guard lock，不得改寫任何狀態檔（spec 6.7）。
- 所有狀態檔寫入一律「同目錄暫存檔 → `fsync` → `rename`／`link`」；列舉時忽略暫存檔名（`.tmp-*`）。
- launcher（hook 路徑）不得輸出任何內容到 stdout，任何例外都不得讓呼叫端失敗：記錄到有大小上限的 log 後回傳（spec 6.9）。
- launcher 模組不得在 import 時載入 `agent_context.pipeline`、`agent_context.store.sync` 或 adapter（spec 6.2 第 2 步「不 import 重的模組」）；以子程序檢查 `sys.modules` 的測試固定這條。
- detached worker 的 stdin／stdout／stderr 不繼承父程序，輸出只寫入 `state/logs/` 下有大小上限的 log（spec 6.9）。
- 自動觸發（launcher、release 後重新檢查、worker）一律受退避限制；只有手動 `reconcile --ignore-backoff`／`rebuild --ignore-backoff` 能略過（spec 6.8）。
- 每次執行，每條 track 的 `consecutive_failures` 最多 +1（spec 6.6）。
- 時間一律以可注入的 clock 取得（`Clock` protocol，預設 `time.time`／UTC ISO 8601），讓退避、heartbeat 逾時、token 過期可在測試中模擬睡眠與喚醒。

## Review Focus

1. **worker 在認領後被 `SIGKILL`**：`processing/` 留著本次認領的檔案、`status.json` 停在 `running`。reader 在 heartbeat 逾時後觀察為 `failed`／`stale_worker`（不改檔）；下一個取得 writer lock 的程序把遺留的 `processing/*` 放回 pending（dirty 若已有更新的同 key marker 則丟棄舊的）、覆寫 status，且不遺漏任何一筆。（Task 2、Task 5、Task 8）
2. **喚醒迴圈**：某筆 pending work 每次都無法處理、卻沒有記錄失敗與退避時，「釋放後重新檢查 → 喚醒 → 再次無法處理」會無限產生 worker。預期：任何把已認領工作放回 pending 的執行都必須在該 track 記錄失敗與 `next_retry_after`；重新檢查只喚醒「退避期限已過」的工作；同一次執行最多喚醒一次。（Task 5、Task 8）
3. **筆電睡眠跨過一次執行**：喚醒後 reader 可能先看到 heartbeat 逾時（`stale_worker`），worker 的 heartbeat 執行緒恢復後回到 `running`；`status_generation` 不因 heartbeat 改變，`notice_key` 在兩個觀察結果之間會不同。token 過期判定同樣以注入的 clock 驗證。（Task 1、Task 3、Task 5）
4. **同一份文件在處理中又被修改**：hook 在 worker 處理期間對同一個 key 寫入新的 `dirty/` marker；成功時只刪除 `processing/` 中本次認領的那份，新 marker 保留並觸發下一輪；失敗時因 `dirty/` 已有新的同 key marker，舊的那份直接刪除。（Task 2、Task 8）
5. **`state_dir` 無法寫入或磁碟已滿**：launcher 安靜結束（exit 0、stdout 空、不拋例外）；writer 無法寫 `status.json` 時不得把已 commit 的 DB 變更回報成失敗，但必須讓已認領的工作回到 pending 或保留在 processing 供下一個 writer 復原，並在 log 留下原因。（Task 1、Task 5、Task 7）

---

## 待決事項（請 codex-reviewer 裁決；每題附建議）

**Q1 marker 的 key：spec 原文的 document identity，或 canonical 路徑？**
spec 6.3 規定 `dirty/<hash(document_id)>`、payload 含 `source_root_id`／`relative_path`，所以 hook 必須在取得 lock 前把路徑換成 document identity。static root 很容易換算，但 discovered repo 的 `source_root_id` 是 `{kind}:repo:repo-local:<hash(canonical common_dir)>`，而且只有主要 checkout、未被 ambiguous／git_error 排除的 repo 才是來源；要在 hook 裡算對，就得在輕量路徑重做一份 discovery 判定（至少一次 `git rev-parse --git-common-dir`），與 `plan_run` 有分歧的風險，一旦分歧，identity 層會把該 marker 判成 `partial` 並永遠留著。
- **建議：改用 canonical 路徑當 key**：`dirty/<sha256(canonical_abs_path)>`，payload 為 `path`（canonical 絕對路徑；不存在的路徑依 Plan 2a `_resolve_target_path` 的祖先規則）、`reason`、`tool`、`created_at`。hook 只做輕量前置過濾（路徑位於任一 `roots[].path` 或 `scan_roots[].path` 之下，否則 exit 0、不建 marker），真正的 identity 對應在 writer lock 內由 Plan 2a 已驗證過等價性的 `_claim_raw_paths` 完成。marker 完成條件：該路徑在本次 plan 認領到的 identity 全部列在 `processed`（認領到零個 identity＝白名單外，視為完成並刪除）。代價：spec 6.3 的 key 與 payload 要改（v3.7），Plan 2a 的 identity 層 `index_identities*` 不再被 Plan 2b 使用（保留，不刪）。
- 替代：維持 spec 原文，在 launcher 實作輕量 identity 換算，並加一組「輕量換算 vs `plan_run`」的等價性測試。

**Q2 heartbeat 的做法與門檻**
spec 6.7 只規定 heartbeat 不遞增 `status_generation`、逾時門檻要高於正常更新間隔，沒有給數值。`plan_run` 是一個約 10–20 秒的同步呼叫，中間沒有回呼點。
- **建議**：coordinator 在持有 lease、寫入 `state: running` 之後啟動一個 daemon heartbeat 執行緒，每 `HEARTBEAT_INTERVAL_SECONDS = 5` 秒只改寫 `heartbeat_at`；reader 以 `HEARTBEAT_STALE_SECONDS = 60` 判定逾時。兩者先做成 `runtime/status.py` 的常數、不開放設定（YAGNI），並寫進 spec 6.7（v3.7）。status 寫入以同一把程序內 `threading.Lock` 序列化，避免 heartbeat 覆寫掉狀態轉換。GIL 對 `plan_run` 的影響：主要成本是 git 子程序與檔案 I/O，執行緒仍能按時執行；Task 5 用一個刻意拖長的假 `plan_run` 驗證 heartbeat 在執行期間持續前進。
- 替代：在 `plan_run`／列舉迴圈加 progress callback（侵入 Plan 2a 的核心，不建議）。

**Q3 退避參數**
spec 6.8 的公式有 `base_delay`、`max_delay`，沒有預設值。
- **建議**：`base_delay = 30` 秒、`max_delay = 1800` 秒，先做成常數、不開放設定，寫進 spec 6.8（v3.7）。理由：系統沒有計時器，退避只在下一次 hook 事件時才被檢查，太長的 `max_delay` 會讓修好問題後要等很久才恢復，手動 `--ignore-backoff` 可隨時略過。
- 替代：加進 `sources.local.yaml` 的新區段（需要 loader 驗證與測試）。

**Q4 coordinator 遇到 schema 不相容的 reconcile request**
Plan 2a 的 `reconcile_locked` 對較舊或較新的 schema 都回 `deferred`／`schema_mismatch`，而 SessionStart 只會建立 `reconcile` request，所以 DB 版本較舊時沒有人會建立 `rebuild` request（只有 `index --paths` 會）。
- **建議**：coordinator 取得 lease 後先做唯讀版本判定：DB 不存在 → 合併結果一律走 `rebuild_locked`（首次建置，spec 6.3）；版本較舊 → 合併結果升級為 `rebuild`（reasons 加 `schema_mismatch`）；版本較新 → `full_sync` 記 `failed`／`schema_newer`、request 改名回 pending、不降版（fail closed）。
- 替代：維持 `deferred`，並讓 coordinator 另建一筆 `rebuild` request（多一次往返，結果相同）。

**Q5 核心在 lease 內回 `deferred` 時的記帳**
`*_locked` 核心在取得 lease 後仍可能回 `deferred`（DB 在 preflight 與取鎖之間消失或被替換）。若把已認領的工作放回 pending 卻不記失敗，Review Focus 第 2 項的喚醒迴圈就會發生。
- **建議**：coordinator 把 lease 內的 `deferred` 一律記為該 track 的 `failed`（保留原 `reason_code`），+1 並設定 `next_retry_after`；只有「取不到 writer lock」的 `deferred` 不記失敗（那代表另一個 writer 正在負責）。
- 替代：不記失敗，但同一次執行的重新檢查不得喚醒本次放回的工作（需要額外記住本次放回了哪些檔案，較複雜）。

**Q6 reconcile 之後的 marker 階段是否重用同一份 plan**
spec 5.5 第 5 步與 6.6 要求 reconcile／rebuild commit 後在同一個 lease 內處理 marker。Plan 2a 的核心各自呼叫 `plan_run`，所以一次 SessionStart 執行會跑兩次 `plan_run`（真實資料約 +11 秒）。
- **建議**：Plan 2b 不做重用，直接依序呼叫兩個核心；依前置文件第 5 項，量測確認是瓶頸後才考慮 invocation-local 的 plan 重用。使用者已決定 `index --paths` 不訂門檻，背景 worker 多花的時間不影響 hook。
- 替代：讓核心接受外部傳入的 `PlannedRun`（改動 Plan 2a 的介面與等價性前提）。

**Q7 手動執行遇到退避**
spec 6.1 說 `--ignore-backoff` 只能手動使用，沒有寫手動執行但沒帶旗標、而該 track 仍在退避期限內時怎麼辦。
- **建議**：照樣先建立 request（spec 6.3「所有 reconcile 與 rebuild 開始前一定會建立自己的 request」），然後回 `deferred`／`backoff`（新的 `ReasonCode`），exit 0，JSON 帶 `next_retry_after` 並提示可加 `--ignore-backoff`。`index --paths` 依 spec 6.8 在 incremental 退避期間只留下 marker，同樣回 `deferred`／`backoff`。

**Q8 request 的建立方式**
spec 6.3 寫「以 `O_CREAT|O_EXCL` 建立」。直接在正式檔名上寫入，程序中途結束會留下內容不完整的 request。
- **建議**：先寫同目錄暫存檔並 `fsync`，再以 `os.link(tmp, final)`（不覆蓋，等同 `O_EXCL` 的語意）發布、刪除暫存檔。認領時遇到無法解析的 request，一律視為 `operation: reconcile`、`scope: all`、`reasons: [corrupt_request]`（最保守的超集），處理後刪除並寫 log。

**Q9 Plan 2b 與 Plan 4 的邊界**
- **建議**：Plan 2b 提供 launcher 函式與 CLI（`index --paths`、`reconcile`、`rebuild`、隱藏的 `worker` 子命令、`doctor`），並在本機以「父程序結束後 detached worker 仍完成工作」的測試驗證 spawn 行為。各工具的 payload decoder、真實 payload fixture、SessionStart 的 `source` 過濾（含 `compact` 只清 session 去重紀錄）、hook 註冊，以及 8.4 第 2、4、5、10 項的真實 Claude Code 環境驗證屬於 Plan 4；本計畫的「已驗證」不包含這些項目，在 PR 描述明列為未驗證。

---

## 檔案結構（新增／修改）

```
src/agent_context/
├── runtime/
│   ├── __init__.py
│   ├── statefiles.py   # Part A：StateLayout（各目錄與檔案路徑）、atomic_write_bytes／json／yaml、link_new、list_entries（忽略 .tmp-*）、Clock
│   ├── status.py       # Part A：TrackState、StatusFile、read_status、write_status、backoff_delay、next_retry_after、ObservedState、observe、notice_key、heartbeat 常數
│   ├── pending.py      # Part A：PathMarker、Request、MergedRequest、write_marker、create_request、claim、merge_requests、complete、restore、recover_orphans、pending_summary
│   ├── wake.py         # Part A：WakeToken、GuardLock、try_launch(spawner)、release_own_token、Spawner protocol
│   ├── coordinator.py  # Part B：RunPlan、run_writer、heartbeat 執行緒、release_and_recheck
│   ├── worker.py       # Part B：detached worker 入口、spawn_detached、log 大小上限
│   ├── launch.py       # Part B：prefilter_path、launch_session_start、launch_post_tool_use、wake_if_pending（輕量 import）
│   └── doctor.py       # Part C：DoctorReport、collect、render
├── store/sync.py       # Part B：新增路徑 marker 認領 API（Task 4）、ReasonCode 加 "backoff"／"schema_newer" 用法
└── cli.py              # Part B／C：reconcile／rebuild／index 改走 coordinator、--ignore-backoff、worker、doctor
```

`state_dir` 佈局（Task 1 的 `StateLayout` 是唯一來源）：

```
<state_dir>/
├── writer.lock                 # Plan 2a 既有
├── wake.lock                   # guard lock
├── wake.token
├── status.json
├── dirty/<key>.json            # key = Q1 決定的 hash
├── requests/pending/<request_id>.yaml
├── processing/<run_id>--dirty--<key>.json
├── processing/<run_id>--request--<request_id>.yaml
└── logs/worker.log（＋ worker.log.1）
```

---

## Part A（PR 1）

### Task 0：spec v3.7 與前置文件

**Files:**
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（6.3、6.7、6.8、6.1，以及第 11 章 v3.7 修訂紀錄）
- Modify: `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 5 項，已於本 branch 完成）

**內容：** 依 Q1–Q8 的審查結論改寫 spec 對應段落（marker key 與 payload、heartbeat 常數、退避常數、schema 不相容與 lease 內 `deferred` 的記帳、手動執行遇到退避、request 發布方式）。只寫審查通過的結論；被否決的選項不進 spec。

**驗收：** spec 修訂紀錄 v3.7 逐項列出改了什麼並引用 mailroom 訊息編號；前置文件第 5 項記錄門檻決定（已完成）。

### Task 1：狀態檔原語、status 與退避、observed state

**Files:**
- Create: `src/agent_context/runtime/__init__.py`、`runtime/statefiles.py`、`runtime/status.py`
- Test: `tests/runtime/test_statefiles.py`、`tests/runtime/test_status.py`、`tests/runtime/test_observe.py`

**Interfaces:**
- Produces:
  - `class Clock(Protocol): def now(self) -> datetime`（UTC aware）；`SYSTEM_CLOCK`。
  - `@dataclass(frozen=True) class StateLayout: root: Path`，屬性 `writer_lock`、`wake_lock`、`wake_token`、`status`、`dirty_dir`、`requests_pending_dir`、`processing_dir`、`logs_dir`；`StateLayout.for_config(config) -> StateLayout`；`ensure_dirs() -> None`（只有 launcher 與 writer 呼叫，reader 不建目錄）。
  - `atomic_write_bytes(path: Path, data: bytes) -> None`（同目錄 `.tmp-<rand>`、`fsync`、`os.replace`、成功後 `fsync` 目錄）；`atomic_write_json(path, obj)`；`link_new(path: Path, data: bytes) -> bool`（暫存檔＋`os.link`，目標已存在回傳 `False`，不覆蓋）；`list_entries(dir: Path) -> list[Path]`（排序、忽略 `.tmp-*`、目錄不存在回空）。
  - `TrackName = Literal["full_sync", "incremental"]`；`@dataclass(frozen=True) class TrackState: last_result: str | None; consecutive_failures: int; next_retry_after: datetime | None; last_reason_code: str | None; last_message: str | None; failed_sources: tuple[str, ...]`（`failed_sources` 只有 `full_sync` 使用）。
  - `@dataclass(frozen=True) class StatusFile: run_id: str | None; state: Literal["idle", "running"]; operation: str | None; started_at: datetime | None; heartbeat_at: datetime | None; status_generation: int; full_sync: TrackState; incremental: TrackState`；`StatusFile.initial()`。
  - `read_status(layout) -> StatusFile | None`（不存在 → `None`；無法解析 → raise `StatusCorruptError`，由呼叫端決定處理）；`write_status(layout, status) -> None`（只供持有 lease 者呼叫）。
  - `BASE_DELAY_SECONDS`、`MAX_DELAY_SECONDS`、`HEARTBEAT_INTERVAL_SECONDS`、`HEARTBEAT_STALE_SECONDS`（數值依 Q2／Q3）。
  - `backoff_delay(consecutive_failures: int) -> timedelta`（`min(base * 2^(n-1), max)`；`n <= 0` → 0）；`record_track_result(track: TrackState, result: RunResult, *, full_scope: bool, now: datetime) -> TrackState`（實作 spec 6.6 兩張表與不變式）；`is_due(track, now) -> bool`。
  - `ObservedState = Literal["unavailable", "running", "failed", "requested", "clean"]`；`@dataclass(frozen=True) class Observation: state: ObservedState; reason: str | None; status_generation: int`；`observe(config, layout, *, clock) -> Observation`（spec 6.7 判定順序第 1–8 列；DB 檢查用 `schema.open_reader`，不建立 writer／guard lock，不寫任何檔）；`notice_key(obs) -> tuple[int, str, str | None]`。

**測試要點（展開時寫成完整測試）：**
- `atomic_write_*`：寫入中途以 monkeypatch 讓 `os.replace` 失敗 → 正式檔不變、暫存檔已清掉；`link_new` 目標已存在 → `False` 且內容不變。
- `backoff_delay`：n = 1、2、大數值封頂；hypothesis：單調不減、不超過 `MAX_DELAY_SECONDS`。
- `record_track_result`：spec 6.6 兩張表逐列（`succeeded`／`completed_with_errors`／`partial`／`failed`、完整範圍與部分範圍）；部分範圍成功不歸零 `full_sync`；incremental 成功不動 `full_sync`；連續兩次失敗之間夾一次成功時重新計數。
- `observe`：8 列判定順序各一個案例，加上「heartbeat 更新不改 `status_generation`」與「`running` 被觀察為 `stale_worker` 時 `notice_key` 改變」；以注入 clock 模擬睡眠後 heartbeat 逾時再恢復。
- `observe` 為唯讀：執行前後 `state_dir` 的檔案集合、mtime 與 DB 目錄的檔案集合都不變。
- `state_dir` 唯讀時 `atomic_write_*` raise `OSError`（由呼叫端決定吞掉或回報；Review Focus 第 5 項的呼叫端行為在 Task 5／7 測）。

### Task 2：pending work 協定（marker、request、認領、合併、完成、復原）

**Files:**
- Create: `src/agent_context/runtime/pending.py`
- Test: `tests/runtime/test_pending.py`、`tests/runtime/test_pending_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`link_new`、`list_entries`、`Clock`。
- Produces:
  - `marker_key(...) -> str`（依 Q1：`sha256(canonical_abs_path)` 或 `sha256(document_id)` 的十六進位）。
  - `@dataclass(frozen=True) class PathMarker: key: str; path: Path; reason: str; tool: str | None; created_at: datetime`（Q1 若維持 identity 則改為 `source_root_id`／`relative_path` 欄位，其餘不變）。
  - `write_marker(layout, marker) -> None`（暫存檔＋`rename`，同 key 覆蓋）。
  - `RequestOperation = Literal["reconcile", "rebuild"]`；`@dataclass(frozen=True) class Request: request_id: str; operation: RequestOperation; scope: Literal["all", "sources"]; sources: tuple[str, ...]; reasons: tuple[str, ...]; created_at: datetime`；`new_request_id(clock) -> str`（時間＋`secrets.token_hex(8)`）；`create_request(layout, *, operation, scope, sources, reasons, clock) -> Request`（Q8 的發布方式；`rebuild` 一律 `scope: all`）。
  - `@dataclass(frozen=True) class Claimed: run_id: str; markers: tuple[ClaimedMarker, ...]; requests: tuple[ClaimedRequest, ...]`；`ClaimedMarker`／`ClaimedRequest` 帶 processing 路徑與解析後內容。
  - `recover_orphans(layout, *, current_run_id) -> RecoveryReport`：把不屬於 `current_run_id` 的 `processing/*` 放回 pending（marker：`dirty/` 已有同 key 則刪除舊的；request：改名回 `requests/pending/`）。只在持有 lease 時呼叫。
  - `claim_requests(layout, run_id, *, full_scope: bool, sources: frozenset[str] | None, allow_rebuild: bool) -> tuple[ClaimedRequest, ...]`（spec 6.3 第 3 點的認領資格）；`claim_markers(layout, run_id) -> tuple[ClaimedMarker, ...]`。
  - `@dataclass(frozen=True) class MergedRequest: operation: RequestOperation; scope: Literal["all", "sources"]; sources: tuple[str, ...]; reasons: tuple[str, ...]`；`merge_requests(requests) -> MergedRequest | None`（spec 6.3 第 2 點；空輸入 → `None`）。
  - `complete_requests(claimed) -> None`（刪除）；`restore_requests(claimed) -> None`（改名回 pending）。
  - `complete_markers(claimed_markers, done_keys: frozenset[str]) -> None`（刪除 done、其餘依 spec 6.3 第 5 點放回）；`restore_markers(claimed_markers) -> None`。
  - `@dataclass(frozen=True) class PendingSummary: dirty: int; requests: int; processing: int; oldest_created_at: datetime | None`；`pending_summary(layout) -> PendingSummary`（唯讀，供 observed state 與 `doctor`）。

**測試要點：**
- 合併：`rebuild` 優先、任一 `all` → `all`、`sources` 聯集、`reasons` 聯集且排序去重；hypothesis：合併結果與輸入順序無關。
- 認領資格：部分範圍執行只認領 scope 完全被涵蓋的 `reconcile` request；`scope: all` 只由完整範圍認領；`rebuild` 只由 rebuild（`allow_rebuild=True`）認領。
- 完成只刪本次認領：認領後新建立的 request／marker 不受影響。
- 失敗放回：marker 放回時 `dirty/` 已有同 key 新 marker → 刪舊保新。
- `recover_orphans`：模擬上一個 run 遺留的 processing 檔（含同 key 新 marker 已存在）全數放回且不遺漏。
- 不完整 request（Q8）：認領時被視為 `reconcile`／`all`／`corrupt_request`。
- 多程序：兩個程序同時 `create_request` 各 50 筆，全部存在且 `request_id` 不重複；一個程序認領期間另一個程序持續 `write_marker`，結束後「被認領的」與「仍在 dirty 的」聯集等於寫入的集合。

### Task 3：wake token 與 guard lock

**Files:**
- Create: `src/agent_context/runtime/wake.py`
- Test: `tests/runtime/test_wake.py`、`tests/runtime/test_wake_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`Clock`；`config.local.wake`（`WakeSettings`，已存在於 `config/models.py`，loader 已驗證 `stale_seconds` 下限）。
- Produces:
  - `@dataclass(frozen=True) class WakeToken: token_id: str; owner_pid: int; created_at: datetime`。
  - `class Spawner(Protocol): def __call__(self, token_id: str) -> None`（失敗時 raise）。
  - `LaunchOutcome = Literal["spawned", "already_pending", "guard_busy", "spawn_failed"]`；`try_launch(layout, wake: WakeSettings, spawner: Spawner, *, clock) -> LaunchOutcome`：guard lock 最多等 `guard_wait_ms`；token 不存在、無法解析、欄位不完整或已過期 → 寫入新 token、釋放 guard 後呼叫 spawner；spawner 失敗 → `release_own_token`。
  - `release_own_token(layout, token_id: str, *, retry_interval_seconds: float = 0.01) -> None`：持續重試 guard lock，直到刪除自己的 token 或確認已被取代／不存在（spec 6.4 必要清理，不得放棄）。
  - `read_token(layout) -> WakeToken | None`（唯讀，供 `doctor`；不取 guard lock）。

**測試要點：**
- 單程序：不存在 → spawned；未過期 → `already_pending`；過期 → 取代並 spawned；不完整或無法解析 → 取代並 spawned；spawner raise → token 被刪除、回 `spawn_failed`。
- 所有權：token A 被取代為 B 後，持有 A 的 `release_own_token` 不刪 B。
- guard 競爭：另一個程序持有 `wake.lock` 超過 `guard_wait_ms` → launcher 回 `guard_busy`、pending work 不動；同樣競爭下 `release_own_token` 會等到釋放後完成清理，結束時不留下自己的 token。
- 多程序：8 個程序同時 `try_launch`（spawner 只寫一個計數檔）→ 恰好一次 spawned。
- 以注入 clock 驗證過期判定（睡眠後 token 過期 → 取代）。

---

## Part B（PR 2）

### Task 4：sync 層的路徑 marker 認領 API

**Files:**
- Modify: `src/agent_context/store/sync.py`
- Test: `tests/store/test_sync_marker_claims.py`

**Interfaces:**
- Consumes: Plan 2a 的 `_claim_raw_paths`、`_index_claim_locked`、`RunResult.processed`。
- Produces（Q1 採路徑 key 時）：
  - `@dataclass(frozen=True) class PathClaimResult: result: RunResult; claims: Mapping[Path, frozenset[tuple[str, str]]]`。
  - `index_marker_paths_locked(config, lease, paths: Sequence[Path]) -> PathClaimResult`：`paths` 是 marker 內的 canonical 絕對路徑；與 `index_paths_locked` 共用同一個核心與同一次 `plan_run`，額外回傳每個路徑認領到的 identity 集合。marker 完成條件由呼叫端判定：`claims[p] ⊆ set(result.processed)`（空集合視為完成）。
  - Q1 若維持 identity key：本 Task 改為只補測 `index_identities_locked` 在 marker 情境下的契約，不新增 API。
- `ReasonCode` 新增 `"backoff"`（Q7）；`"schema_newer"` 沿用既有值。

**測試要點：** 與 `index_paths_locked` 對同一組輸入的 `RunResult` 相同（除了多出的 `claims`）；同一路徑命中兩個 source、一個列舉失敗時，該路徑的 claims 含兩個 identity、只有一個在 `processed`（marker 不得完成）；白名單外路徑 claims 為空集合；`failed` 時 `processed` 為空。

### Task 5：coordinator 與 heartbeat

**Files:**
- Create: `src/agent_context/runtime/coordinator.py`
- Test: `tests/runtime/test_coordinator.py`、`tests/runtime/test_heartbeat.py`

**Interfaces:**
- Consumes: Task 1–4；Plan 2a 的 `WriterLock`／`WriterLease`／`WriterLockBusy`、`rebuild_locked`、`reconcile_locked`、Task 4 的 marker API。
- Produces:
  - `RunKind = Literal["worker", "manual_reconcile", "manual_rebuild", "manual_index"]`。
  - `@dataclass(frozen=True) class RunRequest: kind: RunKind; sources: tuple[str, ...] | None; ignore_backoff: bool; wait_seconds: float; token_id: str | None`。
  - `@dataclass(frozen=True) class CoordinatorResult: full_sync: RunResult | None; incremental: RunResult | None; outcome: RunOutcome; reason_code: ReasonCode | None; launch: LaunchOutcome | None`（CLI 依此決定 exit code 與 JSON）。
  - `run_writer(config, request: RunRequest, *, spawner: Spawner, clock: Clock = SYSTEM_CLOCK) -> CoordinatorResult`。

**流程（spec 5.5、6.3、6.4、6.6–6.8 的唯一實作位置）：**
1. 手動 `reconcile`／`rebuild` 先 `create_request`（spec 6.3）；手動 `index` 的 marker 由 launcher 在呼叫前寫好。
2. 取得 writer lock（worker 用 `wake.lock_wait_seconds`；手動用 `--wait`）。取不到 → `try_launch`（受退避）後回 `deferred`／`lock_busy`，不記失敗。worker 不論取得與否，都先 `release_own_token`（取得後、處理前；逾時則清完後結束）。
3. 在 lease 內：`recover_orphans` → 讀 status（無法解析時以 `StatusFile.initial()` 重建並寫 log）→ 依退避判定可處理的 track（`ignore_backoff` 只適用手動 reconcile／rebuild）→ 認領 → 寫 `state: running`、`status_generation += 1` → 啟動 heartbeat 執行緒。
4. full_sync 階段（有認領的 request 時）：依 Q4 決定 `rebuild_locked` 或 `reconcile_locked(sources=...)`；依 `RunResult` 完成或放回 request；`record_track_result("full_sync", ..., full_scope=合併後 scope 為 all)`；lease 內的 `deferred` 依 Q5 記帳。
5. incremental 階段（有認領的 marker 時，且 DB 可用）：`index_marker_paths_locked`；依 claims 與 `processed` 判定完成的 marker key；`complete_markers`；`record_track_result("incremental", ...)`。
6. 停止 heartbeat、寫 `state: idle`、`status_generation += 1`、兩條 track 結果。status 寫入失敗：寫 log；已 commit 的 DB 變更不回報成失敗；尚未完成或放回的 processing 檔保留，由下一個 writer 的 `recover_orphans` 處理。
7. 釋放 lock → `pending_summary` → 只對「退避期限已過」的種類呼叫 `try_launch` 一次（spec 6.4 釋放後重新檢查）。

**測試要點：**
- heartbeat：以拖長的假核心（monkeypatch `reconcile_locked` sleep 0.5 秒、`HEARTBEAT_INTERVAL_SECONDS` 縮為 0.05）驗證 `heartbeat_at` 在執行期間前進、`status_generation` 只在開始與結束各 +1。
- spec 6.6 的不變式在 coordinator 層再驗一次：每次執行每條 track 最多 +1；partial 範圍成功不歸零 `full_sync`。
- 退避：track 在期限內時不認領該種工作、保留檔案；手動 `--ignore-backoff` 只對 full_sync 生效。
- 喚醒迴圈（Review Focus 第 2 項）：讓核心在 lease 內回 `deferred`，連續呼叫 `run_writer` 時第二次之後不再 spawn（因為已記失敗與 `next_retry_after`）。
- 釋放後重新檢查：在核心執行期間（monkeypatch 回呼）新寫入一個 marker → 結束後 spawner 被呼叫一次。
- DB 不存在 + 只有 reconcile request → 走首次建置；版本較舊 → 升級為 rebuild；版本較新 → `failed`／`schema_newer`（Q4）。
- 釋放 lock 前後的 `processing/` 為空（成功路徑）；status 寫入失敗時 processing 檔保留且下一次 `run_writer` 能復原。

### Task 6：detached worker

**Files:**
- Create: `src/agent_context/runtime/worker.py`
- Modify: `src/agent_context/cli.py`（隱藏的 `worker --token-id <id>` 子命令，帶 `--config-dir`／`--local-config` 與父程序相同）
- Test: `tests/runtime/test_worker.py`、`tests/runtime/test_worker_detached.py`

**Interfaces:**
- Produces:
  - `spawn_detached(config_args: Sequence[str], layout: StateLayout) -> Spawner`：回傳的 spawner 以 `subprocess.Popen([sys.executable, "-m", "agent_context.cli", "worker", "--token-id", token_id, *config_args], start_new_session=True, stdin=DEVNULL, stdout=log_fd, stderr=log_fd, close_fds=True)` 啟動，不等待子程序。
  - `LOG_MAX_BYTES = 1_048_576`；`open_capped_log(layout) -> int`（超過上限時把 `worker.log` 改名成 `worker.log.1` 後重開，只保留一份備份）。
  - `worker_main(config, token_id: str, *, clock) -> int`：記錄從 token `created_at` 到開始等待 writer lock 的耗時，超過 `spawn_timeout_seconds` 時寫 log（spec 6.4，只診斷不中止）；呼叫 `run_writer(RunRequest(kind="worker", ...))`；永遠 exit 0。
- 需要時新增 `src/agent_context/cli.py` 的 `if __name__ == "__main__"` 入口（目前沒有 `__main__.py`，`-m agent_context.cli` 需要它）。

**測試要點：**
- 真實 detached：測試程序啟動一個中介程序，中介程序呼叫 spawner 後立即 `os._exit(0)`；之後輪詢（有上限）確認 worker 完成工作（DB 建立、pending 清空、token 被清除）。這驗證的是 POSIX session 行為，**不是**真實 Claude Code hook 環境（Plan 4 的 8.4 第 2 項）。
- stdout／stderr 不繼承：以 pipe 啟動中介程序，pipe 在中介程序結束後立即 EOF（worker 沒有持有它）。
- log 上限：預先寫入超過上限的 `worker.log` → 新 worker 啟動後只剩 `worker.log`（新內容）與 `worker.log.1`。
- spawn 逾時診斷：token `created_at` 早於現在超過 `spawn_timeout_seconds` → log 有對應紀錄，worker 照常完成。

### Task 7：launcher 與 CLI 改線

**Files:**
- Create: `src/agent_context/runtime/launch.py`
- Modify: `src/agent_context/cli.py`
- Test: `tests/runtime/test_launch.py`、`tests/runtime/test_launch_import_weight.py`、`tests/test_cli_runtime.py`

**Interfaces:**
- Produces（Plan 4 的 hook 只呼叫這些函式）：
  - `prefilter_path(config, raw_path: Path, cwd: Path) -> Path | None`：相對路徑以 `cwd` 解析，canonical（不存在時沿用 Plan 2a 的祖先規則，但只 import `ownership.slug.canonical_path`），位於任一 `roots[].path` 或 `scan_roots[].path` 之下才回傳。
  - `launch_post_tool_use(config, paths: Sequence[Path], *, cwd: Path, tool: str | None, spawner: Spawner | None = None, clock=SYSTEM_CLOCK) -> None`：spec 6.2 第 2–5 步：前置過濾 → 寫 marker → DB 不存在／schema 不相容時建立 request（`no_index` → reconcile、`schema_mismatch` → rebuild）並依 `full_sync` 退避 `try_launch` → 否則非阻塞嘗試 writer lock，取得就在同一個程序內呼叫 `run_writer(kind="manual_index", wait_seconds=0)`，取不到就依 `incremental` 退避 `try_launch`。不輸出 stdout、不拋例外。
  - `launch_session_start(config, *, reasons: Sequence[str] = ("session_start",), spawner=None, clock=SYSTEM_CLOCK) -> None`：spec 6.9 第 1–2 步。
  - `wake_if_pending(config, *, spawner=None, clock=SYSTEM_CLOCK) -> None`：給 `UserPromptSubmit`（Plan 4）。
- CLI：
  - `reconcile [--source ...] [--wait N] [--ignore-backoff]`、`rebuild [--wait N] [--ignore-backoff]` → `run_writer(kind="manual_*")`。
  - `index --paths ... [--wait N]` → 寫 marker 後 `run_writer(kind="manual_index")`。
  - exit code 沿用 Plan 2a（`deferred` exit 0 加一行 JSON；JSON 增加 `next_retry_after` 與 `launch` 欄位）。

**測試要點：**
- import 重量：子程序 `import agent_context.runtime.launch` 後，`sys.modules` 不含 `agent_context.pipeline`、`agent_context.store.sync`、`agent_context.adapters`；取得 lock 才 import 的路徑另外驗證 lazy import 正確。
- launcher 安靜：`capsys` 的 stdout 為空；`state_dir` 唯讀、`config` 無效、spawner raise 時都不拋例外（Review Focus 第 5 項）。
- spec 6.2 第 4 步：DB 不存在時只留下 marker 與 `reconcile`／`no_index` request、回 `deferred`、`incremental` 不記失敗；首次建置完成後該 marker 被處理。schema 較舊時建立 `rebuild` request。
- `incremental` 退避期間 `index --paths` 只留 marker、回 `deferred`／`backoff`。
- 手動 `reconcile` 在退避期間沒帶 `--ignore-backoff` → request 留在 pending、回 `deferred`／`backoff`（Q7）；帶旗標 → 執行。
- 既有 `tests/test_cli_sync.py` 中 Plan 2a CLI 契約（exit code、JSON 欄位）不得退化；需要調整的斷言逐一在 commit message 說明原因。

### Task 8：fault oracle 補欄與並行整合測試

**Files:**
- Modify: Plan 2a 的 fault oracle 測試模組（展開時以 `grep -rn "fault oracle" tests/` 找出實際位置）
- Create: `tests/runtime/test_concurrency.py`

**內容：**
- fault oracle：spec 8.3 每一列補上 request（改名回 pending／刪除／不受影響）、`consecutive_failures`（track 與 +1 上限）、observed state（`observe` 的結果）三欄的斷言，透過 `run_writer` 執行；「writer 在 processing 階段被終止」以真實子程序 `SIGKILL` 模擬。
- 並行（spec 8.2 的 marker／request／wake／track 列，全部使用真實多程序）：
  - 兩個 `launch_post_tool_use` 同時執行；marker 認領競爭；writer 在 marker 改名為 processing 後立即被 kill，下一個 writer 重新認領且不遺漏。
  - 兩個 launcher 同時建立 request 都不遺失；writer 執行期間新建的 request 不被刪除；部分 source 的執行不清除 `scope: all` 的 request。
  - writer 完成最後一次 marker 掃描後才出現的 marker：釋放後重新檢查或 wake token 必定讓它被處理（以 spawner 計數與最終 pending 為空驗證）。
  - 多個觸發點同時需要喚醒時只啟動一個 worker。
  - request 合併：`rebuild` 優先；DB 不存在時任何 request 都走首次建置；`rebuild` 失敗後自動重試仍執行 `rebuild`。
  - 失敗 track：incremental 暫時失敗後下一次成功，observed state 回到非 failed；incremental 成功不清除 `full_sync` 的失敗。
- 不在本計畫：shadow 模式、session 注入去重、`notice_key` 只通知一次（spec 8.2 對應列屬 Plan 4）。

---

## Part C（PR 3）

### Task 9：`doctor`

**Files:**
- Create: `src/agent_context/runtime/doctor.py`
- Modify: `src/agent_context/cli.py`（`doctor [--json]`）
- Test: `tests/runtime/test_doctor.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class DoctorReport`（observed state 與 reason、`status.json` 兩條 track 的 `last_result`／`consecutive_failures`／`next_retry_after`／原因／`failed_sources`、pending 摘要、wake token 狀態與年齡、log 中最近的 spawn 逾時紀錄、各 source root 距離上次列舉的時間（`source_roots.last_enum_at`）、discovery 變化、建議指令）；`collect(config, *, clock) -> DoctorReport`；`render_text(report) -> str`；`render_json(report) -> str`。
- discovery 變化：對目前設定執行 `discover_repos`（spec 3.3：discovery 只在 reconcile 與 `doctor` 執行），與 DB `repos` 表（上次完整 reconcile 的 manifest）比對，回報新增、消失、歸屬改變與 `ambiguous`；DB 沒有 manifest 時回報「尚無 baseline」，不把所有 repo 報成異常（spec 3.3）。
- 建議指令：依 observed state 對應（`unavailable`／`no_index` → `agent-context rebuild`；`full_sync_failed` → 檢視原因後 `agent-context reconcile --ignore-backoff`；`stale_worker` → 說明下一個 writer 會復原，必要時手動 `reconcile`）。
- exit code：`clean`／`running`／`requested` → 0；`failed`／`unavailable` → 1（供腳本判斷）。待 codex 確認。

**測試要點：**
- 唯讀：執行前後 `state_dir` 與 DB 目錄的檔案集合、內容 hash 與 mtime 完全相同；不取得 writer lock（另一個程序持有 writer lock 時 `doctor` 照常完成）、不取得 guard lock。
- 每種 observed state 各一個報告快照（JSON 結構）；discovery 新增／消失／ambiguous／無 baseline 各一例。

---

## 驗證策略

- 每個 Task：`pytest -q -W error` 於 Python 3.13 與 3.14 全過；新測試先紅後綠。
- 每個 Part 結束：全套測試＋`git diff --stat` 檢查只改了該 Part 列出的檔案；Part B 結束時以隔離的 `state_dir`／`db_path`（複製設定）對真實來源跑一次 `launch_session_start` → worker 完成 → `doctor`，觀察 heartbeat 在約 15–20 秒的執行期間持續更新（需使用者當次授權讀取真實來源）。
- 本機無法驗證、明列為剩餘風險：真實 Claude Code hook 環境中的 detached 行為與 stdout 汙染（Plan 4、8.4 第 2 項）、實際睡眠與喚醒（8.4 第 10 項，只以注入 clock 模擬）。

## Self-review 紀錄（骨架）

- spec 覆蓋：6.1（`--ignore-backoff`、`doctor`）、6.2 第 3–6 步、6.3、6.4、6.6 記帳、6.7、6.8、6.9（launcher 與 detached 要求）、6.10、8.1 observed state、8.2 對應列、8.3 補欄都有對應 Task；6.2 第 1 步（payload decoder）、6.9 的 `source` 過濾與 8.4 屬 Plan 4（Q9）。
- 型別一致性：`RunResult`／`ReasonCode` 沿用 `store/sync.py`；`WakeSettings` 沿用 `config/models.py`；新型別只在本文件定義一次。
- 待決事項 Q1 會改變 Task 2 與 Task 4 的介面，展開前必須先有結論。
