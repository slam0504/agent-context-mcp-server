# agent-context Plan 2b：跨程序同步協定 Implementation Plan（骨架 r6，待 codex-reviewer 審查）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **骨架狀態**：本文件是給 codex-reviewer 審查的骨架，只定契約、介面、檔案、測試清單與設計要點；審查通過後由 Sonnet 依 TDD 展開成完整步驟與程式碼（沿用 Plan 2a 流程）。r1、r2 的審查結論（mailroom msg 1001、1004）已寫入「已裁決契約」一節與各 Task；修訂內容見文末「修訂紀錄」。

**Goal:** 在 Plan 2a 的同步核心之外，加上跨程序的檔案協定：dirty marker、reconcile request、wake token 與 detached worker、`status.json` 的兩條失敗 track 與 heartbeat、退避，以及唯讀的 `doctor`。

**Architecture:** 新增 `agent_context.runtime` 套件，分三層：(1) 純狀態檔協定（`statefiles`、`status`、`pending`、`observe`、`wake`），只碰 `state_dir` 與唯讀 DB 探測，不 import `store.sync`、`pipeline`、adapter；(2) `coordinator`：自行取得 writer lease，在同一個 lease 內完成復原 → 認領 → `status: running`＋heartbeat → 呼叫 Plan 2a 的 `*_locked` 核心 → 依結果處理 processing 檔與兩條 track → 停止 heartbeat、寫 idle → 釋放 lock → 重新檢查並依 wake token 喚醒；(3) 入口：輕量 launcher（給 Plan 4 的 hook 使用，只寫狀態檔並喚醒 worker，不同步執行同步核心）、detached worker、CLI 子命令、`doctor`。Plan 2a 的 `rebuild`／`reconcile`／`index_paths` public wrapper 保留給函式庫與量測工具使用，CLI 改走 coordinator。

**Tech Stack:** Python ≥ 3.13、標準函式庫（`fcntl`、`os`、`subprocess`、`threading`、`json`、`secrets`）、PyYAML；開發依賴 pytest、hypothesis。不新增執行期依賴。

**Spec:** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.6；本計畫升為 v3.7，見 Task 0）。實作 6.1 的 `--ignore-backoff`／`doctor`、6.2 第 3–6 步（v3.7 改寫）、6.3、6.4、6.6 的 track 記帳、6.7、6.8、6.9 的 launcher 與 detached process 要求、6.10 的 `doctor` 顯示、8.1 的 observed state 單元測試、8.2 的並行測試（marker／request／wake／track 相關列）、8.3 fault oracle 的 request／`consecutive_failures`／observed state 欄。
**前置文件：** `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 5 項的 `index --paths` 門檻決定已於本 branch 寫入）。

## 計畫系列與交付切分

| 計畫／交付 | 範圍 | 產出 |
|---|---|---|
| Plan 2a（已合併，PR #4／#5／#6） | pipeline、schema、writer、rebuild／reconcile／index --paths、等價性 | 同步核心與 CLI |
| **Plan 2b Part A（PR 1）** | Task 0–4：spec v3.7、狀態檔原語＋status＋退避、pending work 協定、observed state、wake token | 函式庫層；CLI 行為不變 |
| **Plan 2b Part B（PR 2）** | Task 5–9：sync 層路徑 marker 分類 API、coordinator＋heartbeat、detached worker、launcher 與 CLI 改線、fault oracle 與並行／crash 整合測試 | CLI 走跨程序協定 |
| **Plan 2b Part C（PR 3）** | Task 10：`doctor` | `agent-context doctor` |
| Plan 3 | query／MCP | 依 spec |
| Plan 4 | hooks：payload decoder、真實 payload fixture、SessionStart `source` 過濾、hook 註冊、8.4 第 2／4／5／10 項環境驗證 | 呼叫本計畫的 launcher |
| Plan 5 | 評估 | 依 spec |

拆分理由：Part A 是只碰狀態檔的協定原語，可用假的 spawner 與多程序測試獨立驗收；Part B 才把原語接上同步核心與 CLI；`doctor` 是唯讀的獨立功能，審查重點不同（混合 scope 拆票規則）。

## Global Constraints

- 沿用 Plan 2a 全部 Global Constraints（依賴、Python 版本、`pytest -q -W error` 於 3.13 venv `~/.cache/agent-context-py313-venv` 與 3.14 `.venv`、只有 writer 路徑寫 DB、`fcntl.flock` 不無限等待、DB `meta` 不存 track 狀態、`deferred` 一律 exit 0 並輸出一行含 `outcome`／`reason_code` 的 JSON、測試只用 `tmp_path`、commit 規則、台灣慣用語）。
- `status.json` 是 `full_sync`／`incremental` 兩條 track 的唯一來源（spec 6.7）；DB 不保存任何 track 欄位。
- 只有持有 writer lease 的程序能寫 `status.json`、認領或刪除 `processing/` 檔案、改名回 pending；launcher 只能「建立」marker／request 與依 guard lock 規則操作 `wake.token`（spec 6.3、6.4）。
- Reader（observed state、`doctor`、Plan 3／4 的查詢與 hook）不得取得 writer lock 或 guard lock，不得改寫任何狀態檔（spec 6.7）。
- 所有狀態檔寫入一律「同目錄暫存檔 → `fsync` → `rename`（覆蓋）或 `link`（不覆蓋）→ 清理暫存檔 → `fsync` 目錄」；列舉時忽略暫存檔名（`.tmp-*`）。
- `runtime/statefiles.py`、`status.py`、`pending.py`、`observe.py`、`wake.py` 不得 import `agent_context.store.sync`、`agent_context.pipeline`、`agent_context.adapters`；以子程序檢查 `sys.modules` 的測試固定。`observe.py` 只可 import `store.schema` 做唯讀探測。
- launcher（hook 路徑）不得輸出任何內容到 stdout，任何例外都不得讓呼叫端失敗：記錄到有大小上限的 log 後回傳（spec 6.9）。launcher 模組在 import 與執行時都不得載入上一條列出的重模組（spec 6.2 第 2 步）。
- launcher 不同步執行同步核心：PostToolUse、SessionStart、`UserPromptSubmit` 的 launcher 只寫 marker／request 並做 wake election 後立刻返回；同步執行只發生在手動 CLI 與 detached worker（使用者 2026-10-08 決定，見前置文件第 5 項；spec 6.2 v3.7 改寫）。
- detached worker 的 stdin／stdout／stderr 不繼承父程序，輸出只寫入 `state/logs/` 下有大小上限的 log（spec 6.9）。
- 自動觸發（launcher、release 後重新檢查、worker 逾時後重新檢查）一律受退避限制；只有手動 `reconcile --ignore-backoff`／`rebuild --ignore-backoff` 能略過，且同時略過 `full_sync` 與同一個 lease 內後續 marker 階段的 `incremental` 退避（spec 6.8）。`index --paths` 不提供這個旗標。
- 每次執行，每條 track 的 `consecutive_failures` 最多 +1（spec 6.6）。
- 時間一律以可注入的 clock 取得（`Clock` protocol，預設系統時間、UTC aware），讓退避、heartbeat 逾時、token 過期可在測試中模擬睡眠、喚醒與時鐘回撥。

## Review Focus

1. **worker 在認領後被 `SIGKILL`**：`processing/` 留著本次認領的檔案、`status.json` 停在 `running`。reader 在 heartbeat 逾時後觀察為 `failed`／`stale_worker`（不改檔）；下一個取得 writer lock 的程序把遺留的 `processing/*` 放回 pending（dirty 若已有更新的同 key marker 則丟棄舊的）、覆寫 status，且不遺漏任何一筆。kill point 至少涵蓋：認領後、DB commit 後到 final status 前、final status 後到處置套用前（C15 的順序：先寫 final status 再套用處置）。（Task 2、Task 6、Task 9）
2. **launcher 在兩個 durable step 之間被 `SIGKILL`**：marker 寫入後、request 寫入前；request 寫入後、token 寫入前；token 寫入後、spawn 前。每一種都不得讓 pending work 永久無人負責，也不得進入「marker 持續放回、worker 持續喚醒」的迴圈（DB 不存在或較舊時，只剩 marker 也要由 coordinator 合成 full-sync 工作）。（Task 6、Task 8、Task 9）
3. **喚醒迴圈與交接空窗**：(a) 某筆 pending work 每次都無法處理、卻沒有記錄失敗與退避，會無限產生 worker；(b) writer 釋放後重新檢查時看到舊 token 而不 spawn，緊接著等待中的 worker 逾時、刪 token 退出，pending 便無人負責。預期：把已認領工作放回 pending 的執行必在該 track 記失敗與 `next_retry_after`；逾時的 worker 清完 token 後必須重新檢查並再做一次 wake election；兩個時序都以 barrier 固定。（Task 6、Task 7、Task 9）
4. **heartbeat 晚到覆寫**：heartbeat 執行緒在 final transition 之後才寫入，把 `idle` 覆寫回 `running`。預期：停止時 set stop event 並 join，再寫 idle；以 barrier 卡住 heartbeat 寫入與 final transition 競爭驗證。（Task 6）
5. **損壞的狀態檔與時間異常**：`status.json`／marker／request／processing 檔無法解析，以及未來時間戳、時鐘回撥、`consecutive_failures` 極大值。預期：reader 回 `failed`／`status_corrupt` 而不改檔；coordinator 不 crash、不靜默丟棄，依「已裁決契約」C8 轉成保守的 full-sync 工作；退避、heartbeat、token 的時間判定對未來時間戳有界。（Task 1、Task 2、Task 3、Task 4、Task 6）
6. **同一份文件在處理中又被修改**：hook 在 worker 處理期間對同一個 key 寫入新的 `dirty/` marker；成功時只刪除 `processing/` 中本次認領的那份，新 marker 保留並觸發下一輪；失敗時因 `dirty/` 已有新的同 key marker，舊的那份直接刪除。（Task 2、Task 9）
7. **`state_dir` 無法寫入或磁碟已滿；worker 啟動後設定檔消失或失效**：launcher 安靜結束（exit 0、stdout 空、不拋例外）；writer 無法寫 `status.json` 時不得把已 commit 的 DB 變更回報成失敗，但已認領的工作必須回到 pending 或留在 processing 供下一個 writer 復原；worker 載入設定失敗時仍能以命令列帶入的 `--state-dir` 寫 log 並釋放自己的 token。（Task 1、Task 6、Task 7、Task 8）

---

## 已裁決契約（審查結論：mailroom msg 1001、1004；C1–C17 由 Task 0 寫入 spec v3.7，C18 只約束本計畫的測試）

**C1 dirty marker 以 canonical 路徑為 key。** `dirty/<sha256(canonical_abs_path)>.json`，payload：`path`（canonical 絕對路徑；不存在的路徑依 Plan 2a `_resolve_target_path` 的祖先規則）、`reason`、`tool`、`created_at`。launcher 只做輕量前置過濾（位於任一 `roots[].path` 或 `scan_roots[].path` 之下，否則不建 marker）；identity 對應在 writer lease 內進行。

**C2 marker 完成條件由 sync 核心的同一份分類產生**（Task 5）。核心對每個 marker 路徑回報 `completed` 或 `unresolved`，不由呼叫端以 `claims ⊆ processed` 推算：
- completed：該路徑對應到的每個 identity 都是 `processed` 或已確認 `not_a_document`；或路徑可證明不屬於任何來源（零 identity，且不位於任何 discovery 失敗的 scan root 之下、也不位於 `PlannedRun.blocked_repo_paths` 的任何路徑之下）。
- unresolved：任一對應 identity 被 blocked（`planned_error`、`root_path is None`、不在 plan）或所屬 source 無法列舉；或零 identity 但路徑位於 discovery 失敗的 scan root、或 `blocked_repo_paths` 中某個路徑之下。unresolved 讓 incremental 結果為 `partial`。
- `blocked_repo_paths`（r2 審查第 1 項）：`RepoRecord` 在 `ambiguous`／`git_error` 時 `main_checkout` 為 `None`，`plan_run` 也沒有保留 `RepoEvidence`，核心無法判斷路徑是否位於壞 repo 之下。`plan_run` 新增 `PlannedRun.blocked_repo_paths: tuple[Path, ...]`：ambiguous repo 的每個 observed checkout toplevel、git_error repo 的 observed repo path，皆為 canonical 路徑、排序去重。同一個 scan root 內與壞 repo 無關的路徑不受影響，不得把整個 scan root 判成 unresolved。
- `claims` 只作診斷。Plan 2a 的 `index_identities*` 保留不刪，Plan 2b 不使用。

**C3 heartbeat。** `HEARTBEAT_INTERVAL_SECONDS = 5`、`HEARTBEAT_STALE_SECONDS = 60`，常數不開放設定。coordinator 在寫入 `running` 後啟動 heartbeat 執行緒（daemon 只作程序退出的保險），涵蓋 full-sync 與 marker 兩段 `plan_run`；status 寫入以程序內 `threading.Lock` 序列化；正常結束必須 set stop event → join → 再寫 idle。

**C4 退避。** `BASE_DELAY_SECONDS = 30`、`MAX_DELAY_SECONDS = 1800`，常數。`backoff_delay(n)` 以飽和方式計算（n 超過讓延遲達到上限的門檻時直接回上限，不計算任意大的 `2**(n-1)`）；損壞 status 中的極大或負數整數也有界。

**C5 DB 狀態分類。** launcher、coordinator、observe 共用同一個唯讀判定 `classify_db(db_path) -> DbState`（Task 3），`DbState = Literal["missing", "ok", "older", "newer", "unrecognized"]`：
- `missing`：DB 不存在 → 合併結果一律走 `rebuild_locked`（首次建置，spec 6.3）。
- `older`：`SchemaMismatchError.found` 為整數且小於目前版本 → 合併結果升級為 `rebuild`（reasons 加 `schema_mismatch`）。
- `newer`：`found` 大於目前版本 → 不降版。
- `unrecognized`：`found is None`（外來 SQLite、損壞、無法辨識）或 `JournalModeError` → 保留檔案，不 rebuild、不覆寫（沿用 Plan 2a 的 fail-closed 契約與人工移除指示）。
- `newer`／`unrecognized` 合稱 fatal（r2 審查第 2 項）：PostToolUse launcher 與 `manual_index` 只寫 marker，不建立任何 request；`launch_session_start` 依 spec 6.9 照常建立 request（留待修復後處理）。所有 launcher、`release_and_recheck`、`wake_if_pending`、逾時 worker 的重新檢查在 fatal 時都不做 wake election，避免 worker 反覆執行必然失敗的工作。observe 回 `unavailable`（`schema_newer`／`schema_mismatch`），`doctor` 給人工處理指示。coordinator 在 fatal 時的記帳依 C22。
- DB `missing` 或 `older`、而 pending 只有 marker 沒有 request（launcher 在兩步之間被終止）：`worker`、`manual_reconcile`、`manual_rebuild` 的 coordinator 合成一筆 full-sync 工作（`manual_index` 不得合成或執行 full sync，見 C20）（`missing` → `reconcile`／`all`／`no_index`，走首次建置；`older` → `rebuild`／`all`／`schema_mismatch`），在同一個 lease 內先完成 full sync 再處理 marker。合成工作不落檔；失敗時照常記 `full_sync` 失敗與退避，marker 放回。

**C6 lease 內的 `deferred`。** 核心在 lease 內回 `deferred` 時，只有實際認領並放回工作的 track 記一次 `failed`（保留原 `reason_code`）、設定退避；`lock_busy` 不記失敗。對外的 `CoordinatorResult.outcome` 保留 `deferred`（CLI exit 0），status track 記 `failed`；spec 6.6 明定這個對應。

**C7 track 狀態轉換**（取代 r1 骨架中只看 `RunResult` 的寫法）：
- 部分範圍 reconcile 成功：`full_sync` TrackState 完全不變（`last_result`、`consecutive_failures`、`next_retry_after` 都保留），避免隱藏既有失敗。
- `incremental.last_result` 為 `failed` 或 `partial` 都觀察為 `failed`／`incremental_failed`（spec 6.7 第 5 列 v3.7 改寫）。
- `status.json` 無法解析：reader 回 `failed`／`status_corrupt`（唯讀，判定順序在 `unavailable` 之後、`running` 之前）；只有取得 lease 的 writer 能以 `StatusFile.initial()` 重建並寫 log；`doctor` exit 1。

**C8 損壞的狀態檔。**
- request（`requests/pending/` 或可辨識為 request 的 processing 檔）無法解析 → 視為 `rebuild`／`all`／`corrupt_request`；只有該次 rebuild 成功才刪除，失敗則放回 pending 並進退避。
- marker（`dirty/` 或可辨識為 marker 的 processing 檔）無法解析 → 視為 `reconcile`／`all`／`corrupt_marker`；只有完整範圍 full sync 成功才刪除，失敗則依檔名放回 `dirty/` 並進退避。
- 檔名無法辨識的 processing 檔（連類型、key、`request_id` 都未知；r2 審查第 4 項）→ 合成 `rebuild`／`all`／`corrupt_processing`；原檔留在 `processing/` 不移動，只有該次 rebuild 成功才刪除。
- 任何一種都不得讓 coordinator crash，也不得靜默丟棄。

**C15 處置延後到 final status 之後（r2 審查第 3 項）。** coordinator 先在記憶體算出每個認領檔案的處置（刪除、放回、留在 processing），停止 heartbeat 並成功寫入 final idle status 後，才實際套用。
- initial `running` status 寫入失敗 → 不呼叫任何同步核心，認領的檔案全部留在 `processing/`，結束（下一個 writer 的 `recover_orphans` 放回）。
- final status 寫入失敗 → 不套用任何處置，本次所有認領留在 `processing/`；已 commit 的 DB 變更不回報成失敗，寫 log。下一個 writer 放回後會重跑，同步核心對已 commit 的結果是冪等的。
- final status 成功後、處置套用前被終止 → 下一個 writer 放回並重跑同一批工作；status 已是 idle，不會留下沒有 pending work 的 `running`／`stale_worker`。

**C16 coordinator 的合併 outcome（r2 審查第 6 項；r3 審查第 1、2 項補前置規則）。** 每個階段的狀態為 `ran(RunResult)`、`skipped_backoff`、`skipped_unavailable(reason)`、`not_needed` 之一；`skipped_unavailable` 表示該階段因 DB 狀態（C5）不能執行，`reason` 為 `no_index`／`schema_mismatch`／`schema_newer`。lease 內 `deferred` 依 C6 對外仍是 `deferred`。「主要階段」：`manual_reconcile`／`manual_rebuild` → full sync；`manual_index` → marker；`worker` 沒有主要階段。

前置規則（runtime 執行狀態，先於下表判定）：
- **R1** initial `running` status 寫入失敗 → `failed`／`state_write_failed`，兩個階段都沒執行；本次 release 後不做 wake election。
- **R2** final status 寫入失敗，或 `apply_dispositions` 中途失敗 → outcome 依下表由核心結果決定（不把已 commit 的 DB 變更改報成失敗），但本次 release 後不做 wake election，`CoordinatorResult.launch = None`，等下一次外部觸發復原；已套用的處置不回滾，其餘留在 `processing/`，寫 log。

下表依序套用第一條成立的規則：

| 順序 | 條件 | outcome | reason_code |
|---|---|---|---|
| 1 | 任一階段 `failed` | `failed` | 該階段的 reason；兩段都 failed 取 full sync |
| 2 | 任一階段 `partial` | `partial` | 同上 |
| 3 | 任一階段為 lease 內 `deferred` | `deferred` | 該階段的 reason |
| 4 | 主要階段 `skipped_unavailable` | `deferred` | 該階段的 reason |
| 5 | 主要階段 `skipped_backoff` | `deferred` | `backoff` |
| 6 | 任一階段 `completed_with_errors` | `completed_with_errors` | `None` |
| 7 | 任一階段 `succeeded` | `succeeded` | `None` |
| 8 | 任一階段 `skipped_unavailable` | `deferred` | 該階段的 reason；兩段都是取 full sync |
| 9 | 所有需要執行的階段都 `skipped_backoff` | `deferred` | `backoff` |
| 10 | 兩段都 `not_needed` | `succeeded` | `None` |

`CoordinatorReason = ReasonCode | Literal["backoff", "state_write_failed"]`，定義在 `runtime/coordinator.py`，不擴充 `store.sync.ReasonCode`。`next_retry_after`：執行後仍在退避期限內的 track 中最早的 `next_retry_after`；沒有則為 `None`。CLI exit code 依 outcome 沿用 Plan 2a 的對應（`state_write_failed` 比照 `transaction_failed`）。

**C9 request 發布。** 暫存檔 → `fsync` → `os.link(tmp, final)`（不覆蓋）→ 刪暫存檔 → `fsync` 目錄。

**C10 手動執行與退避。** 手動 `reconcile`／`rebuild` 一律先建立 request（spec 6.3），沒帶 `--ignore-backoff` 且 `full_sync` 在退避期限內 → `deferred`／`backoff`（runtime 的 `CoordinatorReason`，不擴充 `store.sync.ReasonCode`；見 C16），exit 0，JSON 帶 `next_retry_after` 與提示；帶旗標 → 同一個 lease 內兩條 track 都略過退避。手動 `index --paths` 在 `incremental` 退避期限內 → 只留 marker，回 `deferred`／`backoff`。

**C11 launcher 不同步執行同步核心**（取代 r1 Task 7 的「取得 lock 就在同一程序執行」，該寫法也會因 nested lock 回 busy 而無法運作）。spec 6.2 v3.7：PostToolUse launcher 寫 marker → 依 C5 的 `classify_db`：`missing` 建立 `reconcile`／`all`／`no_index` request、`older` 建立 `rebuild`／`all`／`schema_mismatch` request、`ok` 不建 request、fatal 不建 request 也不喚醒 → 非 fatal 時依對應 track 的退避做 wake election → 立刻返回；不嘗試取得 writer lock。手動 `agent-context index --paths` 寫 marker 後同步呼叫 coordinator。

**C12 worker 逾時交接。** worker 等待 writer lock 逾時時：刪除自己的 token → 重新列出 pending → 對退避期限已過的工作再做一次 wake election（受 `guard_wait_ms` 限制；DB fatal 時不喚醒）→ 結束。取得 lock 時照 spec 6.4 先刪自己的 token 再處理。

**C17 時間判定的邊界（r2 審查 (a)）。** 所有時間戳必須是 UTC-aware；status、marker、request、token 中出現 naive datetime 視為該檔損壞（C7／C8）。未來時間戳只影響到期判定，本身不增加 failure count。等號邊界：
- `next_retry_after - now == MAX_DELAY_SECONDS` 仍未到期；大於才視為已到期（時鐘回撥）。
- token：`created_at - now == stale_seconds` 仍有效；大於才視為失效。過期判定照 spec 6.4：`now - created_at > stale_seconds` 才過期。
- heartbeat：`heartbeat_at - now == HEARTBEAT_STALE_SECONDS` 仍視為 `running`；`now - heartbeat_at > HEARTBEAT_STALE_SECONDS` 才是 `stale_worker`，未來方向同理。

**C19 唯讀 DB 探測的 sidecar 契約（r3 審查第 3 項）。** `classify_db` 直接沿用 `schema.open_reader` 的兩階段判定，不改 `store/schema.py`。依現行行為（`schema.py` 227–231 行的註解，r3 審查已以隔離探針實測）訂定驗收：
- `missing`：不建立任何檔案（包括 DB 所在目錄）。
- `unrecognized`（`found is None`：外來 SQLite、截斷或損壞）：immutable 探測即拒絕，DB 目錄的檔案集合、主 DB bytes 與 mtime 完全不變，不得出現 `-wal`／`-shm`。
- `unrecognized`（`JournalModeError`：可辨識但不是 WAL）：主 DB bytes 與 mtime 不變，不得出現 `-wal`／`-shm` 或其他檔案。
- `ok`／`older`／`newer`（可辨識為本工具的 WAL DB）：允許 SQLite 管理 `-wal`／`-shm`；主 DB bytes 與 mtime 不變；除了這兩個 sidecar 不得出現其他檔案。
- 這個契約同樣適用 `observe`、Task 8 fatal DB 的目錄斷言、Task 10 `doctor` 的唯讀斷言；`state_dir` 一律檔案集合、內容與 mtime 完全不變。

**C20 `manual_index` 依 DB 狀態的行為（r3 審查第 1 項）。** `manual_index` 永遠不合成、不認領、不執行 full sync；只有 `ok` 會同步處理 marker。CLI 先寫 marker，再呼叫 `run_writer(kind="manual_index")`；coordinator 在 lease 內以 `classify_db` 判定（取得 lease 前後 DB 可能改變，以 lease 內的結果為準）：

| DbState | marker | request | 喚醒 | 結果 |
|---|---|---|---|---|
| `ok` | 認領並同步處理（`incremental` 到期時；否則依 C10 `deferred`／`backoff`） | 不建 | 依 C16 規則 | 依 C16 |
| `missing` | 留在 `dirty/` | 建立（或保留既有的）`reconcile`／`all`／`no_index` | 依 `full_sync` 退避做 wake election | `deferred`／`no_index` |
| `older` | 留在 `dirty/` | 建立（或保留既有的）`rebuild`／`all`／`schema_mismatch` | 依 `full_sync` 退避做 wake election | `deferred`／`schema_mismatch` |
| `newer` | 留在 `dirty/` | 不建 | 不喚醒 | `deferred`／`schema_newer` |
| `unrecognized` | 留在 `dirty/` | 不建 | 不喚醒 | `deferred`／`schema_mismatch` |

非 `ok` 的四列都不寫 `running` status、不呼叫任何同步核心，CLI 程序內不得呼叫 `rebuild_locked`／`reconcile_locked`。

**C21 pending work 的 track 歸屬與認領資格（r3 審查第 4 項）。**
- track 歸屬：可解析的 request（含 processing 中的）、損壞的 request、損壞的 marker、檔名無法辨識的 processing 檔 → `full_sync`；可解析的 marker（含 processing 中的）→ `incremental`；DB 為 `missing`／`older` 時，可解析的 marker 也需要先完成 `full_sync`（C5）。
- `due_tracks(summary, status, db_state, *, now) -> frozenset[TrackName]`（Task 3）是 launcher、release 後重新檢查、`wake_if_pending`、逾時 worker 交接共用的到期判定：fatal DB → 空集合；`full_sync` ∈ 結果 ⟺ 有 full_sync 工作（或 `missing`／`older` 下有 marker）且 `full_sync` 已到期；`incremental` ∈ 結果 ⟺ DB 為 `ok`、有可解析 marker 且 `incremental` 已到期。
- 認領與階段資格分開：`claim` 可一次原子認領全部 marker，但哪些階段會執行由 `Eligibility(full_sync: bool, incremental: bool)` 決定；`merge_claimed` 只在 `full_sync` 有資格時納入損壞 marker、損壞 request、unknown processing；`decide` 對沒有執行的階段一律放回（unknown 為 `keep`）。

認領矩陣（`ignore_backoff` 只對 `manual_reconcile`／`manual_rebuild` 有效，視同兩條 track 都到期）：

| RunKind | DbState | `Eligibility.full_sync` | `Eligibility.incremental` | `allow_rebuild` | `full_scope` | 認領 marker |
|---|---|---|---|---|---|---|
| `worker` | `ok` | `full_sync` 到期且有 full_sync 工作 | `incremental` 到期 | 是 | 是 | 任一資格為真時 |
| `worker` | `missing`／`older` | `full_sync` 到期（有 request 或 marker） | 與 full sync 同一次 lease，full sync 成功且 `incremental` 到期 | 是 | 是 | `full_sync` 資格為真時 |
| `worker` | fatal | 否（C22：有 full-sync request 且到期 → 記一次 `failed`；否則不記帳） | 否 | — | — | 否 |
| `manual_reconcile`（無 `--source`） | `ok` | 到期或 `ignore_backoff` | 到期或 `ignore_backoff` | 否 | 是 | 任一資格為真時 |
| `manual_reconcile`（無 `--source`） | `missing`／`older` | 到期或 `ignore_backoff` | 同 `worker` 的 missing／older 列 | 是（合併結果為首次建置或升級的 rebuild） | 是 | `full_sync` 資格為真時 |
| `manual_reconcile --source` | `ok` | 到期或 `ignore_backoff` | 到期或 `ignore_backoff` | 否 | 否 | 任一資格為真時 |
| `manual_reconcile --source` | `missing`／`older` | 否（`skipped_unavailable`；部分範圍不能首次建置或升級，自己的 request 留在 pending，release 後依 `full_sync` 退避喚醒 worker） | 否 | 否 | 否 | 否 |
| `manual_rebuild` | `ok`／`missing`／`older` | 到期或 `ignore_backoff` | 同 `worker` | 是 | 是 | `full_sync` 資格為真時 |
| `manual_reconcile`／`manual_rebuild` | fatal | 否（C22：到期或 `ignore_backoff` → 記一次 `failed`；仍在退避 → `skipped_backoff`） | 否 | — | — | 否 |
| `manual_index` | 任一 | 否 | 見 C20 | 否 | — | 只有 `ok` 且 `incremental` 到期 |

`full_scope` 欄是「這次執行能否認領 `scope: all` request」的能力，不是記帳依據；`TrackOutcome.full_scope` 一律取自本次合併後的工作（`merged.scope == "all"`，rebuild 固定為 all），見 Task 6 的 `to_track_outcome`（r4 審查第 2 項）。

**C22 fatal DB 的 unavailable transition（r4 審查第 1 項）。** coordinator 在 lease 內 `classify_db` 為 fatal 時，不經過 `merge_claimed`，直接套用以下規則：
- 一律不認領 marker、不認領 request（request 保持在 `requests/pending/`，不先 claim 再 restore）、不呼叫任何同步核心。
- 同一階段內 backoff 優先於 unavailable：有 full-sync request（`manual_reconcile`／`manual_rebuild` 自己剛建立的 request，或在途 worker 看到的 pending request），且 `full_sync` 仍在退避期限內、又沒有手動 `ignore_backoff` → 該階段為 `skipped_backoff`，不再 +1。
- 有 full-sync request、且 `full_sync` 已到期或手動 `ignore_backoff` → 在記憶體 status 對 `full_sync` 記一次 `failed`（`schema_newer` 或 `schema_mismatch`）、+1、設定 `next_retry_after`，該階段標為 `skipped_unavailable(reason)`。
- 只有一般 marker、沒有 full-sync request（在途 worker）→ 不記帳；full-sync 階段為 `not_needed`、marker 階段為 `skipped_unavailable(reason)`，依 C16 第 8 列回 `deferred`／對應 reason。
- 有記帳時照 C15 寫 `running` → final status；沒有記帳時不寫 status。release 後一律不喚醒。
- 對外 `CoordinatorResult` 依 C16：主要階段 `skipped_unavailable` → `deferred`／對應 reason；`skipped_backoff` → `deferred`／`backoff`。

**C18 crash matrix 的注入方式（r2 審查第 5 項）。** `src/` 下的正式程式碼不得讀取環境變數來終止自己，也不得含任何測試用 kill hook。kill point 由 `tests/runtime/` 的子程序 helper 在子程序內 monkeypatch durable boundary（`write_marker`、`create_request`、`try_launch`／spawner、`reconcile_locked`／`rebuild_locked` 回傳點、處置套用函式、`write_status`）：被包住的函式完成後，由 helper 對自己送 `SIGKILL`。環境變數只用來告訴測試 helper 要 patch 哪個 boundary。

**C13 Plan 4 邊界。** Plan 2b 只證明一般 POSIX detached 行為；真實 Claude Code payload、`source` 過濾、stdout 汙染與 host detach 留在 Plan 4，PR 描述明列未驗證。

**C14 `doctor` exit code。** `clean`／`running`／`requested` → 0；`failed`／`unavailable` → 1；`ConfigError` → 2；identity invariant → 3。JSON 與文字都明列 observed state；需要「只接受 clean」的腳本應讀 state 欄位，不只看 exit code。

---

## 檔案結構（新增／修改）

```
src/agent_context/
├── runtime/
│   ├── __init__.py
│   ├── statefiles.py   # Part A：Clock、StateLayout、atomic_write_*、link_new、list_entries
│   ├── status.py       # Part A：TrackOutcome、TrackState、StatusFile、read_status、write_status、backoff、record_track_outcome、常數
│   ├── pending.py      # Part A：PathMarker、Request、claim／merge／complete／restore／recover_orphans、pending_summary、損壞檔處理
│   ├── observe.py      # Part A：Observation、observe、notice_key
│   ├── wake.py         # Part A：WakeToken、try_launch、release_own_token、read_token、Spawner
│   ├── coordinator.py  # Part B：RunRequest、CoordinatorResult、run_writer、heartbeat
│   ├── worker.py       # Part B：spawn_detached、worker_main、log 上限
│   ├── launch.py       # Part B：prefilter_path、launch_post_tool_use、launch_session_start、wake_if_pending
│   └── doctor.py       # Part C：DoctorReport、collect、render_text、render_json
├── store/sync.py       # Part B：路徑 marker 分類 API（Task 5）
├── pipeline.py         # Part B：PlannedRun.blocked_repo_paths（Task 5）
├── adapters/discovery.py # Part B：壞 repo 的 observed 路徑（Task 5）
└── cli.py              # Part B／C：reconcile／rebuild／index 改走 coordinator、--ignore-backoff、worker、doctor
```

`state_dir` 佈局（Task 1 的 `StateLayout` 是唯一來源）：

```
<state_dir>/
├── writer.lock                 # Plan 2a 既有
├── wake.lock                   # guard lock
├── wake.token
├── status.json
├── dirty/<sha256(path)>.json
├── requests/pending/<request_id>.yaml
├── processing/<run_id>--dirty--<key>.json
├── processing/<run_id>--request--<request_id>.yaml
└── logs/worker.log（＋ worker.log.1）
```

---

## Part A（PR 1）

### Task 0：spec v3.7 與前置文件

**Files:**
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`
- Modify: `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 5 項，已於本 branch 完成）

**spec 修改範圍：**
- 6.2：第 3–6 步改寫為 C11（launcher 不取 writer lock、只寫狀態檔並喚醒；手動 CLI 同步執行）；第 4 步的 request 建立規則改為依 C5 的 `DbState`（只有 `missing`／`older` 建立 request，fatal 不建、不喚醒）；手動 `index --paths` 依 C20。
- 6.3：marker key 與 payload 改為 C1；request 發布改為 C9；新增損壞檔處理 C8；新增 C5 的「只剩 marker 時合成 full-sync 工作」。
- 6.4：新增 C12 的 worker 逾時交接。
- 6.6：新增 C6（lease 內 `deferred` 的對外 outcome 與 track 記帳）、C7 第 1 點（部分範圍成功不動 `full_sync`）；新增 C2 的 marker 完成條件。
- 6.7：heartbeat 常數與停止順序（C3）；判定順序加入 `status_corrupt`、第 5 列改為 `failed` 或 `partial`（C7）。
- 6.8：退避常數與飽和計算（C4）；手動 `--ignore-backoff` 同時略過兩條 track（C10）；未來時間戳的處理（Task 1 定義）。
- 6.1：`doctor` exit code（C14）；`reconcile`／`rebuild` 退避期間的 `deferred`／`backoff`（C10）。
- 新增 C5 的 DB 狀態分類與 fatal 不喚醒規則（放在 6.3 認領與合併之後）。
- 6.3／6.6：C15 的處置延後與寫入失敗規則；C16 的前置規則與合併 outcome 表；C21 的 track 歸屬、到期判定與認領矩陣。
- 6.3／6.6：C22 的 fatal DB unavailable transition（backoff 優先、request 不認領、只有 marker 不記帳）。
- 4.3 或 6.7：C19 的唯讀探測 sidecar 契約。
- 6.7／6.8：C17 的 UTC-aware 要求與等號邊界。
- 8.3：補 C15 的三個 kill point；C18 的注入方式只寫在本計畫，不進 spec。
- 第 11 章 v3.7 修訂紀錄逐項列出，引用 mailroom msg 1001、1004 與本骨架通過審查的訊息編號。

**驗收：** spec 每一條改動都能對回 C1–C17、C19–C22 之一；被否決的選項（marker 完成條件 `claims ⊆ processed`、損壞 request 視為 reconcile、launcher inline 執行、對任何 schema 不相容都建立 rebuild request、正式程式碼讀環境變數 kill 自己）不出現在 spec。

### Task 1：狀態檔原語、status 與退避

**Files:**
- Create: `src/agent_context/runtime/__init__.py`、`runtime/statefiles.py`、`runtime/status.py`
- Test: `tests/runtime/test_statefiles.py`、`tests/runtime/test_status.py`、`tests/runtime/test_runtime_import_layering.py`

**Interfaces:**
- Produces:
  - `class Clock(Protocol): def now(self) -> datetime`（UTC aware）；`SYSTEM_CLOCK`。
  - `@dataclass(frozen=True) class StateLayout: root: Path`，屬性 `writer_lock`、`wake_lock`、`wake_token`、`status`、`dirty_dir`、`requests_pending_dir`、`processing_dir`、`logs_dir`；`StateLayout.for_config(config) -> StateLayout`（`writer_lock` 必須與 Plan 2a `sync._writer_lock_path` 相同，測試固定）；`ensure_dirs() -> None`（只有 launcher 與 writer 呼叫，reader 不建目錄）。
  - `atomic_write_bytes(path, data) -> None`、`atomic_write_json(path, obj) -> None`（覆蓋）；`link_new(path, data) -> bool`（不覆蓋，目標已存在回 `False`）；兩者都在完成後 `fsync` 目錄；`list_entries(dir) -> list[Path]`（排序、忽略 `.tmp-*`、目錄不存在回空）。
  - `TrackName = Literal["full_sync", "incremental"]`。
  - `@dataclass(frozen=True) class TrackOutcome: result: Literal["succeeded", "completed_with_errors", "partial", "failed"]; reason_code: str | None; message: str | None; failed_sources: tuple[str, ...]; full_scope: bool`（runtime 自己定義的快照，`status.py` 不 import `store.sync`；由 coordinator 從 `RunResult` 轉換）。
  - `@dataclass(frozen=True) class TrackState: last_result: str | None; consecutive_failures: int; next_retry_after: datetime | None; last_reason_code: str | None; last_message: str | None; failed_sources: tuple[str, ...]`。
  - `@dataclass(frozen=True) class StatusFile: run_id: str | None; state: Literal["idle", "running"]; operation: str | None; started_at: datetime | None; heartbeat_at: datetime | None; status_generation: int; full_sync: TrackState; incremental: TrackState`；`StatusFile.initial()`。
  - `class StatusCorruptError(ValueError)`；`read_status(layout) -> StatusFile | None`（不存在 → `None`；無法解析或欄位型別錯誤 → raise `StatusCorruptError`）；`write_status(layout, status) -> None`。
  - 常數 `BASE_DELAY_SECONDS = 30`、`MAX_DELAY_SECONDS = 1800`、`HEARTBEAT_INTERVAL_SECONDS = 5`、`HEARTBEAT_STALE_SECONDS = 60`。
  - `backoff_delay(consecutive_failures: int) -> timedelta`（飽和；`n <= 0` → 0）。
  - `record_track_outcome(track: TrackState, name: TrackName, outcome: TrackOutcome, *, now: datetime) -> TrackState`：spec 6.6 兩張表與不變式，加上 C7 第 1 點（`name == "full_sync"` 且成功但 `full_scope=False` → 原樣回傳）。
  - `is_due(track, now) -> bool`：`next_retry_after is None` 或 `now >= next_retry_after` → `True`；`next_retry_after - now > MAX_DELAY_SECONDS`（時鐘回撥或損壞的未來時間戳）→ 視為已到期；剛好等於 `MAX_DELAY_SECONDS` 仍未到期（C17）。

**測試要點：**
- `atomic_write_*`：`os.replace` 失敗時正式檔不變、暫存檔已清；`link_new` 目標已存在 → `False` 且內容不變。
- `backoff_delay`：n = 1、2、剛好封頂、`10**18`、負數；hypothesis：單調不減、恆 ≤ 上限、不拋 `OverflowError`。
- `record_track_outcome`：spec 6.6 兩張表逐列；部分範圍成功不動 `full_sync` 任何欄位；incremental 成功不動 `full_sync`；連續兩次失敗之間夾一次成功時重新計數；每次呼叫 `consecutive_failures` 至多 +1。
- `is_due`：期限已過、剛好到期、未到、未來差距剛好等於與大於 `MAX_DELAY_SECONDS`；未來時間戳不改變 `consecutive_failures`。
- `read_status`：截斷的 JSON、欄位缺漏、型別錯誤、`consecutive_failures` 為字串、naive datetime → `StatusCorruptError`。
- import 分層：子程序 import `runtime.statefiles`／`status`（之後 Task 加入 `pending`、`observe`、`wake`）後 `sys.modules` 不含 `agent_context.store.sync`、`agent_context.pipeline`、`agent_context.adapters`；本測試在後續 Task 擴充清單。

### Task 2：pending work 協定

**Files:**
- Create: `src/agent_context/runtime/pending.py`
- Test: `tests/runtime/test_pending.py`、`tests/runtime/test_pending_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`link_new`、`list_entries`、`Clock`。
- Produces:
  - `marker_key(canonical_path: Path) -> str`（`sha256(str(path).encode("utf-8")).hexdigest()`）。
  - `@dataclass(frozen=True) class PathMarker: key: str; path: Path; reason: str; tool: str | None; created_at: datetime`；`write_marker(layout, marker) -> None`（同 key 覆蓋）。
  - `RequestOperation = Literal["reconcile", "rebuild"]`；`@dataclass(frozen=True) class Request: request_id: str; operation: RequestOperation; scope: Literal["all", "sources"]; sources: tuple[str, ...]; reasons: tuple[str, ...]; created_at: datetime`；`new_request_id(clock) -> str`（UTC 時間＋`secrets.token_hex(8)`）；`create_request(layout, *, operation, scope, sources, reasons, clock) -> Request`（C9；`rebuild` 一律 `scope: all`）。
  - `@dataclass(frozen=True) class ClaimedMarker: processing_path: Path; key: str; marker: PathMarker | None`（`None` ＝ 內容無法解析，C8）；`@dataclass(frozen=True) class ClaimedRequest: processing_path: Path; request: Request; corrupt: bool`（無法解析的 request 已依 C8 轉成 `rebuild`／`all`／`corrupt_request`，`request_id` 取檔名）；`@dataclass(frozen=True) class UnknownProcessing: processing_path: Path`（檔名無法辨識，C8）。
  - `@dataclass(frozen=True) class Claimed: run_id: str; requests: tuple[ClaimedRequest, ...]; markers: tuple[ClaimedMarker, ...]; unknown: tuple[UnknownProcessing, ...]`。
  - `@dataclass(frozen=True) class RecoveryReport: restored_requests: tuple[Path, ...]; restored_markers: tuple[Path, ...]; dropped_superseded_markers: tuple[Path, ...]; unknown: tuple[UnknownProcessing, ...]`；`recover_orphans(layout, *, current_run_id) -> RecoveryReport`：不屬於 `current_run_id`、且檔名可辨識的 `processing/*` 放回 pending（marker：`dirty/` 已有同 key 則刪除舊的；request：改名回 `requests/pending/`）；檔名無法辨識的檔案原地不動，回報在 `unknown`。只在持有 lease 時呼叫。
  - `claim(layout, run_id, *, claim_requests: bool, full_scope: bool, sources: frozenset[str] | None, allow_rebuild: bool, claim_markers: bool, unknown: tuple[UnknownProcessing, ...]) -> Claimed`：參數值由 Task 6 依 C21 認領矩陣決定。`claim_requests` 為真時依 spec 6.3 第 3 點認領 request（損壞 request 只在 `allow_rebuild` 時認領）；`claim_markers` 為真時原子認領全部 `dirty/` marker（含損壞的）；`unknown` 由 `recover_orphans` 傳入，只有 `allow_rebuild` 時納入本次（否則原地不動、留給下一次 rebuild）。
  - `@dataclass(frozen=True) class MergedRequest: operation: RequestOperation; scope: Literal["all", "sources"]; sources: tuple[str, ...]; reasons: tuple[str, ...]`；`merge_claimed(claimed: Claimed, *, full_sync_eligible: bool, synthesized: MergedRequest | None = None) -> MergedRequest | None`：`full_sync_eligible` 為假時一律回 `None`（C21：認領與階段資格分開）；為真時做 spec 6.3 第 2 點的合併，並納入 C8 的轉換（損壞 marker → `reconcile`／`all`／`corrupt_marker`；`unknown` → `rebuild`／`all`／`corrupt_processing`）與 C5 的合成工作；沒有任何 full-sync 工作 → `None`。`synthesize_full_sync(kind: Literal["no_index", "schema_older"]) -> MergedRequest`（C5，不落檔）。
  - 處置（C15）：`Disposition = Literal["delete", "restore", "keep"]`；`@dataclass(frozen=True) class FullSyncVerdict: operation: RequestOperation; full_scope: bool; succeeded: bool`（`succeeded` ＝ `succeeded` 或 `completed_with_errors`）；`decide(claimed: Claimed, *, full_sync: FullSyncVerdict | None, completed_marker_keys: frozenset[str]) -> Mapping[Path, Disposition]`：純函式，規則如下，不碰檔案系統。
    - 可解析的 request：本次 full sync 有執行且 `succeeded` → `delete`；否則 `restore`。
    - 損壞 request：`full_sync.operation == "rebuild"` 且 `succeeded` → `delete`；否則 `restore`。
    - 可解析的 marker：key 在 `completed_marker_keys` → `delete`；否則 `restore`。
    - 損壞 marker：`full_sync.full_scope` 且 `succeeded` → `delete`；否則 `restore`。
    - `unknown`：`full_sync.operation == "rebuild"` 且 `succeeded` → `delete`；否則 `keep`。
  - `apply_dispositions(layout, dispositions: Mapping[Path, Disposition]) -> None`：`delete` 刪檔；`restore` 改名回原 pending 目錄（marker 放回時 `dirty/` 已有同 key 則刪除舊的）；`keep` 不動。取代 r2 的 `complete_*`／`restore_*` 四個函式。
  - `@dataclass(frozen=True) class PendingSummary: full_sync_work: int; incremental_work: int; corrupt: int; processing: int; oldest_created_at: datetime | None`：依 C21 的 track 歸屬分類計數（`dirty/`、`requests/pending/`、`processing/` 都計入；`corrupt` 是 `full_sync_work` 中損壞檔與 unknown 的子集，供 `doctor` 顯示）；`pending_summary(layout) -> PendingSummary`（唯讀；需要讀 marker／request 內容判定是否損壞；不存在的目錄算 0）。

**測試要點：**
- 合併：`rebuild` 優先、任一 `all` → `all`、`sources` 聯集、`reasons` 排序去重；hypothesis：結果與輸入順序無關。
- 認領資格：部分範圍只認領 scope 完全被涵蓋的 `reconcile`；`scope: all` 只由完整範圍認領；`rebuild`（含損壞 request 轉成的 rebuild）只由 `allow_rebuild=True` 認領。
- 完成只刪本次認領：認領後新建立的 request／marker 不受影響。
- 失敗放回：`dirty/` 已有同 key 新 marker → 刪舊保新。
- `recover_orphans`：上一個 run 遺留的 marker、request、同 key 新 marker 已存在、無法辨識的檔名，全數依規則處理且不遺漏。
- 損壞檔三類（C8）：(1) 損壞的 `dirty/` marker；(2) 檔名可辨識但內容損壞的 processing marker；(3) 檔名無法辨識的 processing 檔。各自驗證 `merge_claimed` 的轉換結果，以及 `decide` 在 full sync 成功、失敗、只有部分範圍、operation 不是 rebuild 時的處置。損壞 request 另驗證只在 `allow_rebuild` 時被認領。
- `decide` 是純函式：hypothesis 產生任意 `Claimed` 與 verdict，每個認領的路徑恰好得到一個處置，`Claimed` 以外的路徑不出現。
- `pending_summary` 的 track 歸屬（C21）：只有損壞 marker → `full_sync_work=1, incremental_work=0`；正常＋損壞 marker → 各 1；processing 中的 request、unknown 檔 → 計入 `full_sync_work`。
- `merge_claimed(..., full_sync_eligible=False)` 對含損壞 marker、損壞 request、unknown 的 `Claimed` 回 `None`。
- 多程序：兩個程序同時 `create_request` 各 50 筆，全部存在、`request_id` 不重複；一個程序認領期間另一個程序持續 `write_marker`，結束後「被認領」與「仍在 dirty」的 key 聯集等於寫入集合。

### Task 3：observed state

**Files:**
- Create: `src/agent_context/runtime/observe.py`
- Test: `tests/runtime/test_observe.py`

**Interfaces:**
- Consumes: Task 1 的 `read_status`、`StatusCorruptError`、常數、`Clock`；Task 2 的 `pending_summary`；`store.schema.open_reader`、`SCHEMA_VERSION`、`SchemaMismatchError`、`JournalModeError`。
- Produces:
  - `DbState = Literal["missing", "ok", "older", "newer", "unrecognized"]`；`classify_db(db_path: Path) -> DbState`（C5；唯讀，直接沿用 `open_reader` 的兩階段判定，sidecar 行為依 C19）；`is_fatal(state: DbState) -> bool`（`newer`／`unrecognized`）。launcher、coordinator、observe、`doctor` 都只用這個函式判定 DB 狀態。
  - `due_tracks(summary: PendingSummary, status: StatusFile | None, db_state: DbState, *, now: datetime) -> frozenset[TrackName]`（C21；`status` 為 `None` 或損壞時兩條 track 都視為到期）。
  - `ObservedState = Literal["unavailable", "running", "failed", "requested", "clean"]`；`@dataclass(frozen=True) class Observation: state: ObservedState; reason: str | None; status_generation: int | None`。
  - `observe(config, layout, *, clock) -> Observation`，判定順序（spec 6.7 v3.7）：
    1. `classify_db` 不是 `ok` → `unavailable`（`missing` → `no_index`；`older`／`unrecognized` → `schema_mismatch`；`newer` → `schema_newer`）
    2. `status.json` 無法解析 → `failed`（`status_corrupt`）
    3. `running` 且 heartbeat 未逾時 → `running`
    4. `running` 且 heartbeat 逾時（含 `heartbeat_at` 比現在晚超過 `HEARTBEAT_STALE_SECONDS` 的未來時間戳）→ `failed`（`stale_worker`）
    5. `full_sync.last_result` ∈ {`failed`, `partial`} → `failed`（`full_sync_failed`）
    6. `incremental.last_result` ∈ {`failed`, `partial`} → `failed`（`incremental_failed`）
    7. 有 pending work（含 `corrupt`）→ `requested`（`reconcile_request`／`dirty_markers`）
    8. `last_clean_generation` 未設定 → `requested`（`never_reconciled`）
    9. 其餘 → `clean`
  - `notice_key(obs) -> tuple[int | None, str, str | None]`。

**測試要點：** `classify_db` 各狀態依 C19 斷言（`missing` 不建任何檔案；外來 SQLite 與截斷檔目錄完全不變；非 WAL 不多出 sidecar；`ok`／`older`／`newer` 只允許多出 `-wal`／`-shm`，主 DB bytes 與 mtime 不變）；`due_tracks`：fatal → 空集合、`missing` 下只有 marker → `{full_sync}`、只有損壞 marker → `{full_sync}`、正常＋損壞 marker 且只有一條 track 到期時各回一條；9 列各一個案例；heartbeat 等號邊界（C17：過去與未來方向差距剛好 60 秒仍為 `running`）；heartbeat 更新不改 `status_generation`；`running` 被觀察為 `stale_worker` 時 `notice_key` 改變；以注入 clock 模擬睡眠後逾時再恢復；唯讀（執行前後 `state_dir` 的檔案集合、內容與 mtime 完全不變，`state_dir` 不存在時也不建立；DB 目錄依 C19 斷言）。

### Task 4：wake token 與 guard lock

**Files:**
- Create: `src/agent_context/runtime/wake.py`
- Test: `tests/runtime/test_wake.py`、`tests/runtime/test_wake_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`Clock`；`config.local.wake`（`WakeSettings`，`config/models.py` 已存在，loader 已驗證 `stale_seconds` 下限）。
- Produces:
  - `@dataclass(frozen=True) class WakeToken: token_id: str; owner_pid: int; created_at: datetime`。
  - `class Spawner(Protocol): def __call__(self, token_id: str) -> None`（失敗時 raise）。
  - `LaunchOutcome = Literal["spawned", "already_pending", "guard_busy", "spawn_failed"]`；`try_launch(layout, wake: WakeSettings, spawner: Spawner, *, clock) -> LaunchOutcome`：guard lock 最多等 `guard_wait_ms`；token 不存在、無法解析、欄位不完整、已過期，或 `created_at` 比現在晚超過 `stale_seconds`（時鐘回撥）→ 寫入新 token、釋放 guard 後呼叫 spawner；spawner 失敗 → `release_own_token`、回 `spawn_failed`。
  - `release_own_token(layout, token_id, *, retry_interval_seconds: float = 0.01) -> None`：重試 guard lock 直到刪除自己的 token 或確認已被取代／不存在（spec 6.4 必要清理，不得放棄）。
  - `read_token(layout) -> WakeToken | None`（唯讀，不取 guard lock；無法解析 → `None`）。

**測試要點：**
- 單程序：不存在 → `spawned`；未過期 → `already_pending`；過期 → 取代並 `spawned`；不完整、無法解析或 naive datetime → 取代並 `spawned`；未來時間戳差距剛好等於 `stale_seconds` → `already_pending`、大於 → 取代（C17）；`now - created_at` 剛好等於 `stale_seconds` → `already_pending`；spawner raise → token 被刪、`spawn_failed`。
- 所有權：token A 被取代為 B 後，持有 A 的 `release_own_token` 不刪 B。
- guard 競爭：另一程序持有 `wake.lock` 超過 `guard_wait_ms` → `guard_busy`、pending 不動；同樣競爭下 `release_own_token` 等到釋放後完成清理，結束時不留自己的 token。
- 多程序：8 個程序同時 `try_launch`（spawner 只寫計數檔）→ 恰好一次 `spawned`。

---

## Part B（PR 2）

### Task 5：sync 層的路徑 marker 分類 API

**Files:**
- Modify: `src/agent_context/adapters/discovery.py`（`classify_repo_evidence` 一併回傳 ambiguous／git_error repo 的 observed 路徑，或新增 helper 由 evidence 推出）
- Modify: `src/agent_context/pipeline.py`（`PlannedRun.blocked_repo_paths`）
- Modify: `src/agent_context/store/sync.py`
- Test: `tests/store/test_sync_marker_paths.py`、`tests/test_pipeline.py`（`blocked_repo_paths` 內容）

**Interfaces:**
- Consumes: Plan 2a 的 `_resolve_target_path`、`_claim_raw_paths`、`_index_claim_locked` 內部分類（`processed`、`not_a_document`、blocked／unlistable）、`PlannedRun.scan_root_errors`、`PlannedRun.scan_root_paths`。
- Produces:
  - `PlannedRun.blocked_repo_paths: tuple[Path, ...]`（C2：ambiguous repo 的每個 observed checkout toplevel、git_error repo 的 observed repo path；canonical、排序去重）。`inventory` 與既有 `canonical_dump()` 輸出不變。
  - `@dataclass(frozen=True) class MarkerPathsResult: result: RunResult; completed_paths: frozenset[Path]; unresolved_paths: frozenset[Path]; claims: Mapping[Path, frozenset[tuple[str, str]]]`（`claims` 只作診斷）。
  - `index_marker_paths_locked(config, lease, paths: Sequence[Path]) -> MarkerPathsResult`：`paths` 是 marker 內的 canonical 絕對路徑；與 `index_paths_locked` 共用同一個核心與同一次 `plan_run`，`completed_paths`／`unresolved_paths` 依 C2 由核心的同一份分類產生（不是呼叫端推算）；`completed_paths ∪ unresolved_paths` 恰為輸入集合且互斥；`result.outcome == "failed"` 時 `completed_paths` 為空。有任何 unresolved 時 `result.outcome == "partial"`。
- 不修改 `ReasonCode`；`backoff`／`state_write_failed` 屬於 runtime 的 `CoordinatorReason`（C16）。

**測試要點：**
- 與 `index_paths_locked` 對同一組輸入的寫入、刪除、`processed`、generation 相同。
- 存在但被 exclude 的檔案（r1 審查實測：`approved` root 下的 `excluded.py`）→ completed。
- 路徑位於 discovery 失敗的 scan root 之下、零 identity → unresolved、`partial`。
- 路徑位於 ambiguous 或 git_error repo 之下 → unresolved；同一個 scan root 內、與壞 repo 無關的白名單外路徑 → completed（不得把整個 scan root 判成 unresolved）。
- `blocked_repo_paths`：ambiguous（只觀察到兩個 worktree）與 git_error repo 各一例，內容為 canonical 路徑；正常 repo 不出現。
- 兩個重疊 root 一成一敗 → unresolved（即使其中一個 identity 已 processed）。
- 位於任何 root／scan root 之外 → completed。
- 交易失敗 → `failed`、`completed_paths` 為空。

### Task 6：coordinator 與 heartbeat

**Files:**
- Create: `src/agent_context/runtime/coordinator.py`
- Test: `tests/runtime/test_coordinator.py`、`tests/runtime/test_heartbeat.py`

**Interfaces:**
- Consumes: Task 1–5；Plan 2a 的 `WriterLock`／`WriterLease`／`WriterLockBusy`、`rebuild_locked`、`reconcile_locked`、`RunResult`。
- Produces:
  - `RunKind = Literal["worker", "manual_reconcile", "manual_rebuild", "manual_index"]`。
  - `@dataclass(frozen=True) class RunRequest: kind: RunKind; sources: tuple[str, ...] | None; ignore_backoff: bool; wait_seconds: float; token_id: str | None`（`ignore_backoff` 只在 `manual_reconcile`／`manual_rebuild` 可為真，建構時驗證）。
  - `@dataclass(frozen=True) class CoordinatorResult: outcome: RunOutcome; reason_code: CoordinatorReason | None; full_sync: RunResult | None; incremental: RunResult | None; next_retry_after: datetime | None; launch: LaunchOutcome | None; status_write_failed: Literal["initial", "final"] | None; disposition_failed: bool`。
  - `@dataclass(frozen=True) class Eligibility: full_sync: bool; incremental: bool`；`eligibility(kind, db_state, status, summary, *, sources, ignore_backoff, now) -> tuple[Eligibility, ClaimArgs]`：C21 認領矩陣的唯一實作，`ClaimArgs` 是傳給 `claim(...)` 的參數組。
  - `to_track_outcome(result: RunResult, *, merged: MergedRequest | None) -> TrackOutcome`（`RunResult` 到 runtime 快照的唯一轉換點；lease 內 `deferred` 依 C6 轉成 `failed`；`full_scope = merged is not None and merged.scope == "all"`，incremental 階段傳 `None`。不得使用 `ClaimArgs.full_scope`）。
  - `run_writer(config, request: RunRequest, *, spawner: Spawner, clock: Clock = SYSTEM_CLOCK) -> CoordinatorResult`。

**流程（spec 5.5、6.3、6.4、6.6–6.8 的唯一實作位置）：**
1. 手動 `reconcile`／`rebuild` 先 `create_request`；手動 `index` 的 marker 由 CLI 在呼叫前寫好。
2. 取得 writer lock（worker：`wake.lock_wait_seconds`；手動：`--wait`）。
   - 取不到：worker 依 C12 刪自己的 token → 重新檢查 → wake election → 結束；手動依退避 `try_launch` 後回 `deferred`／`lock_busy`。兩者都不記失敗。
   - 取得：worker 先 `release_own_token`。
3. lease 內共同前置：`recover_orphans`（只把上一個 run 遺留的 processing 檔放回 pending，不是認領）→ 讀 status（`StatusCorruptError` → `StatusFile.initial()` 並寫 log）→ `classify_db`（C5）→ `pending_summary`。接著進入下列**互斥**分支，依序判定、只走第一個成立的：
   - **分支 A：`manual_index` 且 DB 不是 `ok`**（C20）：依 C20 建立或保留 request；不寫 status、不呼叫 `claim`／`merge_claimed`／`decide`／`apply_dispositions`／任何同步核心；釋放 lock 後依 C20 決定是否喚醒；回 `skipped_unavailable` 對應的結果。不進入第 4–7 步。
   - **分支 B：DB 為 fatal**（C22 專用路徑，適用 `worker`／`manual_reconcile`／`manual_rebuild`）：不呼叫 `claim`／`merge_claimed`／`decide`／`apply_dispositions`／任何同步核心，也不啟動 heartbeat。
     - 沒有 full-sync request、或 `full_sync` 仍在退避且沒有 `ignore_backoff` → 不寫 status。
     - 有 full-sync request 且已到期或 `ignore_backoff` → 寫 `running`（`status_generation += 1`；失敗 → C16 R1）→ 在記憶體對 `full_sync` 記一次 `failed`（`schema_newer`／`schema_mismatch`）→ 寫 final idle（`status_generation += 1`；失敗 → C16 R2）。
     - 釋放 lock，不做 wake election；依 C22 與 C16 組出 `CoordinatorResult`。不進入第 4–7 步。
   - **分支 C：其餘（DB 為 `ok`／`missing`／`older`，且不屬於分支 A）**：`eligibility(...)`（C21；C10 的 `ignore_backoff` 同時作用於兩條 track）→ `claim(...)`（`missing`／`older` 且只有 marker 時依 C5 合成 full-sync 工作）→ 寫 `state: running`、`status_generation += 1`（失敗 → C16 R1：不呼叫核心、認領留在 processing、release 後不喚醒、回 `failed`／`state_write_failed`）→ 啟動 heartbeat → 第 4–8 步。
4. full-sync 階段（`merge_claimed(..., full_sync_eligible=Eligibility.full_sync)` 不為 `None` 時）：依 C5 選 `rebuild_locked` 或 `reconcile_locked(sources=...)`；`record_track_outcome("full_sync", to_track_outcome(result, merged=merged), ...)`（只改記憶體中的 status）。
5. marker 階段（`Eligibility.incremental` 為真、DB 為 `ok` 或已由本次 full sync 建好、有認領的可解析 marker）：`index_marker_paths_locked` → `record_track_outcome("incremental", ...)`。
6. `decide(claimed, full_sync=..., completed_marker_keys=...)` 算出處置（只在記憶體）→ set stop event → join heartbeat → 寫 final status（`state: idle`、`status_generation += 1`、兩條 track）→ 成功才 `apply_dispositions`（中途失敗：寫 log、已套用的不回滾、其餘留在 processing）；final status 失敗依 C15 寫 log、不套用處置。這兩種失敗都依 C16 R2 禁止本次喚醒。
7. 釋放 lock →（R1／R2 未觸發時）`pending_summary`、`classify_db`、`due_tracks` → 結果不為空時呼叫 `try_launch` 一次。
8. 依 C16 組出 `CoordinatorResult`。

**測試要點：**
- heartbeat：拖長的假核心（monkeypatch `reconcile_locked` 與 `index_marker_paths_locked` 各 sleep，`HEARTBEAT_INTERVAL_SECONDS` 縮短）→ `heartbeat_at` 在兩段期間都前進；`status_generation` 只在開始與結束各 +1。
- heartbeat final-write race：以 `threading.Barrier` 讓 heartbeat 卡在寫入前，同時執行 final transition，放行後最終檔案為 `idle`（不得用 sleep 決定時序）。
- C7：部分範圍成功後 `full_sync` 先前的 `failed` 仍在；incremental `partial` 後 `observe` 為 `incremental_failed`。
- 退避：track 在期限內時不認領該種工作；手動 `--ignore-backoff` 對兩條 track 都生效。
- 喚醒迴圈：核心在 lease 內回 `deferred` → 第一次記 `failed` 與退避，第二次呼叫不再 spawn；對外 outcome 仍是 `deferred`。
- 釋放後重新檢查：核心執行期間新寫入的 marker → 結束後 spawner 被呼叫一次。
- C5：DB 不存在＋只有 reconcile request → 首次建置；較舊 → 升級為 rebuild；較新 → `schema_newer`；外來 SQLite → `schema_mismatch`、檔案未被覆寫；DB 不存在且只有 marker → 合成 full sync 後 marker 被處理；fatal 時 marker 不被認領、釋放後不 spawn。
- 損壞 status／request／marker／未知 processing 檔不讓 coordinator 拋例外，處置符合 Task 2 的 `decide` 規則。
- C15：(1) initial `running` 寫入失敗 → 核心未被呼叫、認領全部留在 processing；(2) DB commit 後 final status 寫入失敗 → 認領全部留在 processing、DB 變更保留，恢復可寫後下一次 `run_writer` 放回並重跑，最終 `canonical_dump()` 與 rebuild 相同；(3) final status 成功後、處置套用前終止的情境在 Task 9 以真實 `SIGKILL` 驗證。
- C16 前置規則：initial status 寫入失敗 → `failed`／`state_write_failed`、核心未被呼叫、spawner 未被呼叫、`launch is None`；DB commit 後 final status 寫入失敗 → outcome 為核心結果、spawner 未被呼叫；`apply_dispositions` 在第二個檔案失敗 → 第一個已套用、其餘留在 processing、spawner 未被呼叫。三者恢復可寫後的下一次外部 `run_writer` 都能復原。
- C22 fatal DB 至少四例，每例斷言 `full_sync.consecutive_failures` 的變化次數、`next_retry_after`、request 仍在 `requests/pending/`、marker 未被認領，並以 spy 斷言 `claim`、`merge_claimed`、`decide`、`apply_dispositions`、同步核心、heartbeat 啟動與 spawner 都沒被呼叫：(1) `manual_rebuild`、fatal、`full_sync` 已到期 → +1、`deferred`／`schema_*`；(2) `manual_reconcile`、fatal、`full_sync` 仍在退避 → 不變、`deferred`／`backoff`；(3) `manual_rebuild`、fatal、`ignore_backoff` → +1；(4) worker 在取得 lock 前 DB 變成 fatal、pending 有 request 且已到期 → +1。另測在途 worker、fatal、只有一般 marker → 不記帳、不寫 status。
- `TrackOutcome.full_scope`：既有 `full_sync` 為 `failed`，worker 只認領到一筆 `scope: sources` 的 reconcile request 且執行成功 → `full_sync` TrackState 完全不變。
- C21 認領矩陣每一列至少一例；必測 (1) 只有損壞 marker：`worker` 執行 full-scope reconcile、成功後刪除；(2) 正常＋損壞 marker、只有 `full_sync` 到期：full sync 成功刪除損壞 marker，正常 marker 放回 `dirty/`、`index_marker_paths_locked` 未被呼叫；(3) 正常＋損壞 marker、只有 `incremental` 到期：只處理正常 marker，損壞 marker 放回、full-sync 核心未被呼叫。另測 `manual_index` 不認領損壞 request 與 unknown 檔，`worker` 會認領。
- C16：表中每一列至少一例，必測 full `succeeded`＋incremental `partial` → `partial`；full `partial`＋incremental `succeeded` → `partial`；full `completed_with_errors`＋incremental `succeeded` → `completed_with_errors`；兩條都 `skipped_backoff` → `deferred`／`backoff` 且 `next_retry_after` 為兩者較早者；`manual_reconcile` 的 full sync 被退避、marker 階段成功 → `deferred`／`backoff`。

### Task 7：detached worker

**Files:**
- Create: `src/agent_context/runtime/worker.py`
- Modify: `src/agent_context/cli.py`（隱藏的 `worker --token-id <id> --state-dir <path>` 子命令，另帶與父程序相同的 `--config-dir`／`--local-config`；`cli.py` 已有 `if __name__ == "__main__"`，`python -m agent_context.cli` 可直接執行）
- Test: `tests/runtime/test_worker.py`、`tests/runtime/test_worker_detached.py`

**Interfaces:**
- Produces:
  - `spawn_detached(config_args: Sequence[str], layout: StateLayout) -> Spawner`：`subprocess.Popen([sys.executable, "-m", "agent_context.cli", "worker", "--token-id", token_id, "--state-dir", str(layout.root), *config_args], start_new_session=True, stdin=DEVNULL, stdout=log_fd, stderr=log_fd, close_fds=True)`，不等待子程序。
  - `LOG_MAX_BYTES = 1_048_576`；`open_capped_log(layout) -> int`（超過上限時把 `worker.log` 改名為 `worker.log.1` 後重開，只保留一份備份）。
  - `worker_main(argv_config, token_id, state_dir, *, clock) -> int`：設定載入失敗 → 以 `state_dir` 寫 log、`release_own_token`、exit 0；成功 → 記錄 token `created_at` 到開始等待 writer lock 的耗時，超過 `spawn_timeout_seconds` 寫 log（spec 6.4，只診斷）→ `run_writer(RunRequest(kind="worker", ...))`；永遠 exit 0。設定中的 `state_dir` 與命令列 `--state-dir` 不同時寫 log 並以命令列值釋放 token 後結束。

**測試要點：**
- 真實 detached：中介程序呼叫 spawner 後立即 `os._exit(0)`；輪詢（有上限）確認 worker 完成（DB 建立、pending 清空、token 清除）。這驗證 POSIX session 行為，不是 Claude Code hook 環境（C13）。
- stdout／stderr 不繼承：以 pipe 啟動中介程序，pipe 在中介程序結束後立即 EOF。
- log 上限：預先寫入超過上限的 `worker.log` → 只剩新的 `worker.log` 與 `worker.log.1`。
- spawn 逾時診斷：token `created_at` 早於現在超過 `spawn_timeout_seconds` → log 有紀錄，worker 照常完成。
- 設定檔在 spawn 後被刪除 → log 有原因、token 已釋放、exit 0。
- 逾時交接遇到 fatal DB：worker 等待 writer lock 逾時、清掉 token 後，pending 仍有 marker 但 DB 為 `newer` → spawner 未被呼叫。

### Task 8：launcher 與 CLI 改線

**Files:**
- Create: `src/agent_context/runtime/launch.py`
- Modify: `src/agent_context/cli.py`
- Test: `tests/runtime/test_launch.py`、`tests/runtime/test_launch_import_weight.py`、`tests/test_cli_runtime.py`

**Interfaces:**
- Produces（Plan 4 的 hook 只呼叫這些函式）：
  - `prefilter_path(config, raw_path: Path, cwd: Path) -> Path | None`：相對路徑以 `cwd` 解析並 canonical（不存在時沿用祖先規則，只 import `ownership.slug.canonical_path`），位於任一 `roots[].path` 或 `scan_roots[].path` 之下才回傳。
  - `launch_post_tool_use(config, paths: Sequence[Path], *, cwd: Path, tool: str | None, spawner: Spawner | None = None, clock=SYSTEM_CLOCK) -> LaunchOutcome | None`：前置過濾 → 寫 marker → `classify_db`（C5／C11：`missing` → `reconcile`／`all`／`no_index` request；`older` → `rebuild`／`all`／`schema_mismatch` request；`pending` 已有同 operation 的 `all` request 可略過；`ok` 不建 request；fatal 不建 request、不喚醒，直接返回）→ 非 fatal 時依對應 track 的退避 `try_launch` → 返回。不取 writer lock、不輸出 stdout、不拋例外。
  - `launch_session_start(config, *, reasons=("session_start",), spawner=None, clock=SYSTEM_CLOCK) -> LaunchOutcome | None`：spec 6.9 第 1–2 步。
  - `wake_if_pending(config, *, spawner=None, clock=SYSTEM_CLOCK) -> LaunchOutcome | None`：給 `UserPromptSubmit`（Plan 4）。
- CLI：
  - `reconcile [--source ...] [--wait N] [--ignore-backoff]`、`rebuild [--wait N] [--ignore-backoff]` → `run_writer(kind="manual_*")`。
  - `index --paths ... [--wait N]` → 寫 marker 後 `run_writer(kind="manual_index")`。
  - exit code 沿用 Plan 2a；`reconcile`／`rebuild`／`index` 的 JSON 一律增加 `next_retry_after`、`launch`、`status_write_failed`、`disposition_failed` 四個欄位（不只 `deferred` 時），讓 outcome 為 `succeeded` 但 runtime 寫入失敗時，使用者仍看得到。

**測試要點：**
- import 重量：子程序 import `runtime.launch` 並執行一次 `launch_post_tool_use` 後，`sys.modules` 不含 `agent_context.pipeline`、`agent_context.store.sync`、`agent_context.adapters`。
- launcher 安靜：stdout 為空；`state_dir` 唯讀、spawner raise 時不拋例外。
- launcher 不取 writer lock：另一程序持有 writer lock 時 launcher 照常立即返回。
- DB 不存在：只留 marker 與 `reconcile`／`no_index` request、`incremental` 不記失敗；之後 worker 首次建置並處理該 marker。schema 較舊：建立 `rebuild` request。
- fatal DB（較新、外來 SQLite、截斷或損壞、非 WAL）各一例：只留 marker、沒有任何 request、spawner 未被呼叫，DB 目錄依 C19 斷言。
- CLI JSON：final status 寫入失敗時 outcome 為 `succeeded`，但 JSON 的 `status_write_failed == "final"`；`apply_dispositions` 失敗時 `disposition_failed` 為真；一般成功時兩者為 `null`／`false`。
- `launch_session_start` 與 `wake_if_pending` 在 fatal DB 時各一例：spawner 未被呼叫（`launch_session_start` 仍依 spec 6.9 建立 request，留待修復後處理）。
- CLI `index --paths` 依 C20 四種 DB 狀態各一例（`ok`、`missing`、`older`、fatal）：outcome、reason、request 與喚醒都符合表格；以 monkeypatch 斷言 `missing`／`older` 時 CLI 程序內沒有呼叫 `rebuild_locked`／`reconcile_locked`。
- `incremental` 退避期間 `index --paths` 只留 marker、回 `deferred`／`backoff`。
- 手動 `reconcile` 在退避期間沒帶旗標 → request 留在 pending、`deferred`／`backoff`；帶旗標 → 執行，且同一 lease 的 marker 階段也略過退避。
- 既有 `tests/test_cli_sync.py` 的 Plan 2a CLI 契約（exit code、JSON 欄位）不得退化；需要調整的斷言逐一在 commit message 說明原因。

### Task 9：fault oracle 補欄與並行／crash 整合測試

**Files:**
- Modify: Plan 2a 的 fault oracle 測試模組（展開時以 `grep -rn "fault oracle" tests/` 找出實際位置）
- Create: `tests/runtime/test_concurrency.py`、`tests/runtime/test_crash_matrix.py`

**內容：**
- fault oracle：spec 8.3 每一列補上 request、`consecutive_failures`、observed state 三欄的斷言，透過 `run_writer` 執行；「writer 在 processing 階段被終止」以真實子程序 `SIGKILL` 模擬。
- crash matrix（真實子程序；依 C18 由 `tests/runtime/` 的 helper 在子程序內 monkeypatch durable boundary，被包住的函式完成後 helper 對自己送 `SIGKILL`；`src/` 不含任何 kill hook）：
  - launcher：`write_marker` 後（request 前）、`create_request` 後（token 前）、token 寫入後（spawn 前）。
  - writer：`claim` 後、`reconcile_locked`／`rebuild_locked` 回傳後（DB 已 commit、final status 前）、final `write_status` 成功後（`apply_dispositions` 前）、`apply_dispositions` 後。
  - 每個 kill point 之後執行一次 `wake_if_pending` 與 `run_writer`，斷言最終 pending 為空、DB 與 rebuild 的 `canonical_dump()` 相同、spawner 呼叫次數有上限。
- 並行（spec 8.2 的 marker／request／wake／track 列）：
  - 兩個 `launch_post_tool_use` 同時執行；marker 認領競爭。
  - 兩個 launcher 同時建立 request 都不遺失；writer 執行期間新建的 request 不被刪除；部分 source 的執行不清除 `scope: all` 的 request。
  - writer 完成最後一次 marker 掃描後才出現的 marker：釋放後重新檢查或 wake token 必定讓它被處理。
  - C12 交接時序：以 barrier 讓 writer 在「釋放後重新檢查看到舊 token」之後暫停，等待中的 worker 逾時並完成交接，最終 pending 被處理。
  - 多個觸發點同時需要喚醒時只啟動一個 worker。
  - request 合併：`rebuild` 優先；DB 不存在時任何 request 都走首次建置；`rebuild` 失敗後自動重試仍執行 `rebuild`。
  - 失敗 track：incremental 暫時失敗後下一次成功，observed state 回到非 failed；incremental 成功不清除 `full_sync` 的失敗。
- 不在本計畫：shadow 模式、session 注入去重、`notice_key` 只通知一次（spec 8.2 對應列屬 Plan 4）。

---

## Part C（PR 3）

### Task 10：`doctor`

**Files:**
- Create: `src/agent_context/runtime/doctor.py`
- Modify: `src/agent_context/cli.py`（`doctor [--json]`）
- Test: `tests/runtime/test_doctor.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class DoctorReport`（observed state 與 reason、兩條 track 的 `last_result`／`consecutive_failures`／`next_retry_after`／原因／`failed_sources`、pending 摘要（含損壞檔數）、wake token 狀態與年齡、log 中最近的 spawn 逾時紀錄、各 source root 距離上次列舉的時間（`source_roots.last_enum_at`）、discovery 變化、建議指令）；`collect(config, *, clock) -> DoctorReport`；`render_text(report) -> str`；`render_json(report) -> str`。
- discovery 變化：對目前設定執行 `discover_repos`（spec 3.3：discovery 只在 reconcile 與 `doctor` 執行），與 DB `repos` 表比對，回報新增、消失、歸屬改變與 `ambiguous`；DB 沒有 manifest 時回報「尚無 baseline」，不把所有 repo 報成異常。
- 建議指令：`unavailable`／`no_index` → `agent-context rebuild`；`unavailable`／`schema_mismatch`（外來或損壞 DB）→ 人工確認後移除的指示；`unavailable`／`schema_mismatch`（可辨識的較舊版本）→ `agent-context rebuild`；`unavailable`／`schema_newer` → 說明不可降版，請改用較新版本的 agent-context，或人工確認後移除 DB 再 rebuild；`full_sync_failed` → 檢視原因後 `agent-context reconcile --ignore-backoff`；`stale_worker` → 說明下一個 writer 會復原；`status_corrupt` → 說明下一次 writer 會重建。
- exit code 依 C14。

**測試要點：**
- 唯讀：執行前後 `state_dir` 的檔案集合、內容 hash、mtime 完全相同；DB 目錄依 C19 斷言；另一程序持有 writer lock 或 guard lock 時 `doctor` 照常完成。
- 每種 observed state（含 `status_corrupt`）各一個 JSON 快照與 exit code；discovery 新增／消失／ambiguous／無 baseline 各一例。

---

## 驗證策略

- 每個 Task：`pytest -q -W error` 於 Python 3.13 與 3.14 全過；新測試先紅後綠。
- 每個 Part 結束：全套測試＋`git diff --stat` 檢查只改了該 Part 列出的檔案。Part B 結束時以隔離的 `state_dir`／`db_path`（複製設定）對真實來源跑一次 `launch_session_start` → worker 完成 → `doctor`，觀察 heartbeat 在兩段 `plan_run`（約 25–35 秒）期間持續更新（需使用者當次授權讀取真實來源）。
- 本機無法驗證、明列為剩餘風險（C13）：真實 Claude Code hook 環境中的 detached 行為與 stdout 汙染（8.4 第 2 項）、實際睡眠與喚醒（8.4 第 10 項，只以注入 clock 模擬）。

## Self-review 紀錄（骨架 r2；r3 補充見修訂紀錄）

- r3：msg 1004 的六項與 (a)(b) 各對應到 C2、C5／C11、C15、C8、C18、C16、C17；Task 2 的舊函式名（`complete_*`／`restore_*`／`claim_requests`／`claim_markers`／`merge_requests`）已全數改為 `claim`／`merge_claimed`／`decide`／`apply_dispositions`，Task 6 流程同步改寫。

- spec 覆蓋：6.1、6.2 第 3–6 步（v3.7）、6.3、6.4、6.6、6.7、6.8、6.9（launcher 與 detached 要求）、6.10、8.1 observed state、8.2 對應列、8.3 補欄都有對應 Task；6.2 第 1 步（payload decoder）、6.9 的 `source` 過濾與 8.4 屬 Plan 4（C13）。
- r1 審查的每一項都對應到 C1–C14 或 Task：Q1 → C1／C2／Task 5；Q2 → C3／Task 6；Q3 → C4／Task 1；Q4 → C5／Task 6；Q5 → C6；Q6 → C3（heartbeat 涵蓋兩段）；Q7 → C10；Q8 → C8／C9；Q9 → C13；必修 1 → C11／Task 8；必修 2 → C12／Task 7／Task 9；必修 3 → C7／Task 1／Task 3；必修 4 → Task 1 的 `TrackOutcome`、Task 3 移到 pending 之後、Task 7 的 `__main__` 敘述；Review Focus 建議 → 第 2、3、4、5、7 項；doctor exit code → C14。
- 型別一致性：`RunResult`／`ReasonCode`／`RunOutcome` 沿用 `store/sync.py`，只在 coordinator 轉成 `TrackOutcome`；`WakeSettings` 沿用 `config/models.py`；`LaunchOutcome` 定義於 Task 4，Task 6／8 引用同一個型別。

## 修訂紀錄

- r6（2026-10-08）：依 codex-reviewer msg 1010（r5 NEEDS REVISION）修正。
  - Task 6 第 3 步改為共同前置加上三個互斥分支（A：`manual_index` 且 DB 不是 `ok`；B：DB fatal 的 C22 專用路徑；C：其餘），分支 A／B 明列不呼叫 `claim`／`merge_claimed`／`decide`／`apply_dispositions`／核心、不進入第 4–7 步；分支 B 寫明 status 的寫入時機與 R1／R2 的套用。
  - C22 四個測試案例改以 spy 斷言上述函式、heartbeat 啟動與 spawner 都沒被呼叫。
  - C21 的 `manual_index` 列移回認領矩陣表格內。
- r5（2026-10-08）：依 codex-reviewer msg 1008（r4 NEEDS REVISION）修正。
  - C22（新增）：fatal DB 的 unavailable transition 不經過 `merge_claimed`；request 保持 pending、不認領 marker、不呼叫核心；同階段 backoff 優先於 unavailable；只有一般 marker 時不記帳；Task 6 補四個 fatal 案例與只有 marker 的案例。
  - `to_track_outcome` 的 `full_scope` 改取自合併後工作（`merged.scope == "all"`），C21 矩陣註明 `full_scope` 欄只是認領能力；補「只有 source-scoped request 成功不清除既有失敗」測試。
  - C5：fatal 不建 request 限縮為 PostToolUse launcher 與 `manual_index`，`launch_session_start` 照常建立 request；所有路徑在 fatal 時都不喚醒。
  - Task 3 唯讀斷言改為 `state_dir` 完全不變、DB 目錄依 C19；C10 的 `backoff` 改稱 runtime `CoordinatorReason`；CLI JSON 一律列出 `status_write_failed`／`disposition_failed` 並補測試。
- r4（2026-10-08）：依 codex-reviewer msg 1006（r3 NEEDS REVISION）修正。
  - C20（新增）：`manual_index` 依 DB 狀態的行為表；C5 的「只有 marker 時合成 full sync」限於 `worker`／`manual_reconcile`／`manual_rebuild`；CLI index 四種 DB 狀態測試，並斷言 CLI 程序內不呼叫 full-sync 核心。
  - C16：新增 `skipped_unavailable` 階段狀態與兩列判定；新增前置規則 R1（initial status 寫入失敗 → `failed`／`state_write_failed`、不喚醒）與 R2（final status 或處置套用失敗 → 保留核心 outcome、不喚醒）；`CoordinatorReason` 改在 runtime 定義，不擴充 `store.sync.ReasonCode`。
  - C19（新增）：唯讀 DB 探測的 sidecar 契約對齊 `open_reader` 現行行為（外來或無法辨識 DB 完全不留檔；本工具的 WAL DB 允許 `-wal`／`-shm`、主檔不變）；Task 3、8、10 的斷言同步改寫，取消 r3「沿用 open_reader 不留 sidecar」的錯誤敘述。
  - C21（新增）：pending work 的 track 歸屬、共用的 `due_tracks`、認領與階段資格分開的 `Eligibility`、RunKind × DbState 認領矩陣；`PendingSummary` 改為依 track 計數；`claim` 加 `claim_requests`、`merge_claimed` 加 `full_sync_eligible`；補三個混合 marker 案例。
  - 文字一致性：Task 0 第 6.2 項直接引用 C5／C20；Task 10 補 `schema_newer` 與可辨識較舊版本的建議指令；`launch_session_start`、`wake_if_pending`、worker 逾時交接在 fatal DB 不喚醒各補一個測試。
- r3（2026-10-08）：依 codex-reviewer msg 1004（r2 NEEDS REVISION）修正。
  - C2：新增 `PlannedRun.blocked_repo_paths`，Task 5 納入 `pipeline.py`／`discovery.py` 修改與「同 scan root 內無關路徑仍 completed」測試。
  - C5／C11／Task 8：新增共用的 `classify_db` 與 `DbState`；只有 `missing` 與已知較舊版本建立 request；`newer`／`unrecognized` 為 fatal，launcher 只留 marker、不建 request、不喚醒，釋放後重新檢查與逾時交接也不喚醒；補四種 fatal DB 測試。
  - C15（新增）：處置延後到 final status 成功之後；initial／final status 寫入失敗與 final status 後終止的處理與測試。
  - C8／Task 2：檔名無法辨識的 processing 檔合成 `rebuild`／`all`／`corrupt_processing`、原地保留；以 `Claimed`／`RecoveryReport`／`decide`／`apply_dispositions` 取代 `complete_*`／`restore_*`，修正 `full_sync_succeeded` 參數不一致；補三類損壞檔測試。
  - C18（新增）／Task 9：kill point 改由測試 helper monkeypatch durable boundary 實作，`src/` 不讀環境變數 kill 自己。
  - C16（新增）／Task 6：coordinator 合併 outcome 的判定表與必測組合。
  - C17（新增）：UTC-aware 要求、未來時間戳不增加 failure count、三種時間判定的等號邊界；Task 1／3／4 補對應測試。
- r2（2026-10-08）：依 codex-reviewer msg 1001（NEEDS REVISION）修正。
  - 新增「已裁決契約」C1–C14，取代 r1 的「待決事項」。
  - Task 順序：observed state 拆成獨立的 Task 3（排在 pending 之後），wake 改為 Task 4，Part B／C 編號順延。
  - `status.py` 改收 runtime 自己定義的 `TrackOutcome`，不 import `store.sync`；新增 import 分層測試。
  - marker 完成條件改由 sync 核心回傳 `completed_paths`／`unresolved_paths`（C2）。
  - launcher 不再同步執行核心（C11）；worker 逾時交接（C12）；heartbeat 停止順序與 race 測試（C3）；飽和退避（C4）；DB 狀態第三類與只剩 marker 時的合成工作（C5）；lease 內 `deferred` 的對外與 track 對應（C6）；track 轉換補強與 `status_corrupt`（C7）；損壞檔處理改為 rebuild／reconcile 保守轉換（C8）；手動 `--ignore-backoff` 作用於兩條 track（C10）。
  - worker 命令列加 `--state-dir`，設定失效時仍能寫 log 與釋放 token。
  - 修正 r1 對 `python -m agent_context.cli` 需要 `__main__.py` 的錯誤敘述。
  - Review Focus 擴充為 7 項（加入 launcher crash matrix、writer kill point、heartbeat 晚到覆寫、損壞檔與時間異常、worker 設定失效）。
- r1（2026-10-08）：初版骨架，commit db4f392。
