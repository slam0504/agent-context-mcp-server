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
- `dirty/`、`requests/pending/`、`processing/` 中以 `.` 開頭的項目（`.DS_Store`、`.tmp-*`）不是協定檔案：合法檔名都不以點開頭，一律忽略，不算 pending work，也不移動或刪除（codex-reviewer 對 Part A 的裁決）。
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
- `unrecognized`（`found is None`：外來 SQLite、截斷或損壞，沒有可讀的整數 `meta.schema_version`）：immutable 探測即拒絕，DB 目錄的檔案集合、主 DB bytes 與 mtime 完全不變，不得出現 `-wal`／`-shm`。
- `unrecognized`（通過 immutable 身分檢查，但 `meta` 的欄位版面不完整，例如外來的 WAL SQLite 剛好帶有可讀的整數 `meta.schema_version`）：`mode=ro` 探測可能讓 SQLite 建立 `-wal`／`-shm`，之後讀取 `meta` 失敗才歸為 `unrecognized`；主 DB bytes 與 mtime 仍完全不變。這是接受現行行為的裁決（不改 `store/schema.py`）。
- `unrecognized`（`JournalModeError`：可辨識但不是 WAL）：主 DB bytes 與 mtime 不變，不得出現 `-wal`／`-shm` 或其他檔案。
- `ok`／`older`／`newer`（可辨識為本工具的 WAL DB）：允許 SQLite 管理 `-wal`／`-shm`；主 DB bytes 與 mtime 不變；除了這兩個 sidecar 不得出現其他檔案。
- 這個契約同樣適用 `observe`、Task 8 fatal DB 的目錄斷言、Task 10 `doctor` 的唯讀斷言。`state_dir` 與 DB 的關係：DB 位於 `state_dir` 之外時，整個 `state_dir` 的檔案集合、內容與 mtime 完全不變；DB 位於 `state_dir` 之內時，具名的協定狀態檔（`writer.lock`、`wake.lock`、`wake.token`、`status.json`，以及 `dirty/`、`requests/`、`processing/`、`logs/` 內的檔案）與 DB 主檔的內容和 mtime 不變，唯一允許新增的是該 DB 自己的 `-wal`／`-shm`。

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
- `due_tracks(summary, status, db_state, *, now) -> frozenset[TrackName]`（Task 3）是 launcher、release 後重新檢查、`wake_if_pending`、逾時 worker 交接共用的到期判定：fatal DB → 空集合；`full_sync` ∈ 結果 ⟺ 有 full_sync 工作（或 `missing`／`older` 下有 marker）且 `full_sync` 已到期；`incremental` ∈ 結果 ⟺ DB 為 `ok`、有可解析 marker 且 `incremental` 已到期。例外：status 為 `running` 且 heartbeat 未逾時（判定與 C17 的等號邊界同 observe 第 3、4 列：相差剛好 60 秒仍視為未逾時）→ 空集合，因為執行中的 writer 自己的 `processing/` 檔案也是 pending work，據此喚醒的 worker 只會在 writer lock 上逾時；heartbeat 已逾時才照上述規則判定（復原路徑）。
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

### 展開說明（相對骨架補上的實作細節與偏離）

本節以下的 Task 0–4 已展開成逐步的 TDD 計畫；Task 1–4 的程式碼與測試已在隔離的 git worktree（detached 於骨架 r6 的 `01f6d97`）依步驟順序實際執行過：每個 Task 的測試先紅（收集階段失敗，輸出見各 Task 的 Step 2），實作後轉綠，並在 Python 3.14（repo 的 `.venv`）與 3.13（`~/.cache/agent-context-py313-venv`）各跑過全套 `pytest -q -W error`。計畫中的程式碼區塊與實際執行的檔案逐字相同（以 `diff -r` 比對）。

**執行環境**
- 3.13 的 venv 沒有安裝 `agent_context`，執行時加 `PYTHONPATH=src`；3.14 的 `.venv` 是指向本 repo 的 editable install，直接執行即可。需要子程序的測試自行以 `PYTHONPATH=<repo>/src` 啟動子程序，與 Python 版本無關。
- 專案使用 `--import-mode=importlib`，且 `tests/` 沒有 `__init__.py`，所以多程序測試一律用 `python -c` 子程序腳本，不使用 `multiprocessing`；共用 fixture 放在 `tests/runtime/conftest.py`（`clock`、`layout`、`runtime_config`、`repo_src`、`child_env`、`dir_snapshot`，Task 3 加 `make_db`）。測試只使用 `tmp_path`，沒有讀寫 `~/.config`、`~/.claude`、`~/.codex` 或任何真實狀態目錄。

**各 Task 的測試數（pytest 項目數，含參數化）與累計**

| Task | 新增測試 | runtime 目錄累計 | 全套（含 Plan 2a 的 828 個） |
|---|---|---|---|
| 1 | 99（`test_statefiles` 27、`test_status` 70、分層 2） | 99 | 927 |
| 2 | 84（`test_pending` 81、`test_pending_multiprocess` 2、分層 +1） | 183 | 1011 |
| 3 | 53（`test_observe` 52、分層 +1） | 236 | 1064 |
| 4 | 31（`test_wake` 27、`test_wake_multiprocess` 3、分層 +1） | 267 | 1095 |

另以變異檢查確認關鍵斷言有效：對 22 處核心邏輯各植入一個錯誤（部分範圍成功不動 `full_sync`、`is_due` 的未來時間戳、放回 marker 的不覆蓋、`decide` 的損壞檔規則、請求認領資格、heartbeat 絕對距離、`missing`／`older` 下的 marker 歸屬、`status_corrupt` 判定、token 過期的雙向判定、只刪自己的 token、spawn 失敗清理、`link_new` 不覆蓋與衝突時的目錄 `fsync`、失敗路徑的目錄 `fsync`、ID 正規表示式只收 ASCII、`require_utc` 拒絕 naive datetime 等），19 處被測試抓到；未被抓到的 3 處是等價變更或只影響效能（`backoff_delay` 的指數上限守衛只影響運算量、`claim` 登記目錄的先後在單一 rename 之內不影響結果、`$` 錨點搭配 `fullmatch` 沒有差別）。

**相對骨架補上的細節（不改變任何契約）**
- `statefiles.py` 另提供 `require_utc`／`format_utc`（寫入端拒絕 naive datetime）、`parse_utc`（讀取端嚴格解析）、`fsync_dir`、`synced_dirs`（批次操作的目錄 `fsync`）、`TMP_PREFIX`；`TrackState.initial()`；`pending.py` 另提供 `new_marker`、`new_run_id`；`request_id`／`run_id` 的格式固定為 `YYYYMMDDTHHMMSSffffffZ-<16 位小寫十六進位>`（即 `[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}`，只接受 ASCII 數字，比對一律 `fullmatch`）。
- `pending_summary`、`claim`、`recover_orphans` 讀檔時容忍檔案在列舉後被認領或刪除（視為已消失）；無法讀取的檔案與無法解析的檔案同樣視為損壞。
- `observe.py` 的私有 `_probe_db` 讓 `classify_db` 與 `observe` 共用同一條唯讀連線（同時取得 `last_clean_generation`）。
- `due_tracks` 的 `status` 參數在「不存在」與「損壞」時都傳 `None`（由呼叫端把 `StatusCorruptError` 轉成 `None`），兩條 track 皆視為到期。

**偏離骨架之處（逐條，含理由）**
1. **協定檔名嚴格化**：`dirty/` 與 `requests/pending/` 中檔名不符 `<64 hex>.json`／`<request_id>.yaml` 的檔案不屬於 pending work，`claim` 與 `pending_summary` 一律忽略（因此也不會讓 observed state 變成 `requested`）。理由：這類檔案無法推導出 key 或 `request_id`，認領後放回時也沒有可用的名稱；若計入 pending，`due_tracks` 與 observed state 會永遠顯示有工作卻沒有任何程序能處理。因此 Task 0 的 E7a 與 E10b 把 v3.6 6.7 第 6 列的「任何檔案」改寫為「符合 6.3 檔名協定的檔案」。
2. **marker 的 key 與 `path` 不一致視為損壞**（C1 的延伸）：檔名就是身分，內容指向別的路徑時不能當作該路徑的 marker 完成。寫入 Task 0 的 E5。
3. **`create_request` 對不一致的 `scope`／`sources`／`rebuild` 組合拋 `ValueError`**，而不是靜默正規化，避免呼叫端的 bug 被吞掉。
4. **`read_status` 的驗證範圍**：`running` 卻沒有 `heartbeat_at`、未知的 `last_result` 字串視為損壞；負數與極大的 `consecutive_failures` 則照常讀入（骨架 C4 要求「有界」，不是「拒絕」）。`consecutive_failures` 運算有界：被更新且失敗的 track 上限為 1,000,000；未更新的 track 原樣保留（與 C7 一致，部分範圍的 `full_sync` 成功不動該 track 任何欄位）。
5. **`Observation.status_generation`** 在 `unavailable`、`failed` 等 status 可讀的結果中也會填入（骨架未規定）；`status_corrupt` 時為 `None`。
6. **Task 0 的 spec 文字以行為而非實作名稱描述**（例如 C21 的認領矩陣用「detached worker」「手動 `reconcile --source`」等欄位，不出現 `RunKind`、`Eligibility`、`allow_rebuild`）；6.2 第 5 步明寫 hook 路徑不輸出 stdout（v3.6 原文為「回報 `deferred`」，與 6.9 的 launcher 不得輸出相衝突，這裡只是對齊 Global Constraints）。
7. 測試 guard 競爭時，`test_wake.py` 用同程序的第二個 file descriptor 持有 `wake.lock`，`test_wake_multiprocess.py` 才用真實子程序；骨架把「另一程序持有」都放在多程序檔，兩者對 `flock` 的語意相同，單程序版本較快且可決定性地控制釋放時間點。
8. **寫入端拒絕 naive datetime**：`format_utc` 與 `new_request_id`／`new_run_id` 對沒有時區的 datetime 一律 `ValueError`，而不是用 `astimezone()` 當成本機時間轉換（在 `TZ=Asia/Taipei` 下 `datetime(2026,1,1)` 會被寫成 `2025-12-31T16:00:00+00:00`）。這是 C17「所有時間戳必須是 UTC-aware」在寫入端的落實；status、marker、request、token 四種寫入者都有 `taipei_tz` 下的測試。
9. **失敗路徑也 `fsync` 目錄**：骨架只寫「完成後 `fsync` 目錄」。實作改用 `synced_dirs()`：呼叫端動手前登記目錄，成功或失敗都 `fsync`，原本的錯誤優先。涵蓋 `link_new` 的檔名衝突與其他失敗、`atomic_write_bytes` 失敗、`claim`／`apply_dispositions`／`recover_orphans` 的中途失敗；各有以 `fsync_log` 計數目錄的失敗注入測試。
10. **ID 是 wire protocol**：`request_id`／`run_id` 的正規表示式固定為 `[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}`（只收 ASCII 數字，比對一律 `fullmatch`），已寫入 Task 0 的 6.3 文字，並有精確格式、大寫／非 ASCII 數字／結尾換行／長度錯誤等被忽略的測試。
11. **C19 的 `state_dir` 敘述釐清**（審查項目 3）：骨架的 C19 段落與 Task 10 的唯讀斷言改為：DB 位於 `state_dir` 之外時整個 `state_dir` 完全不變；DB 位於 `state_dir` 之內時，具名協定狀態檔與 DB 主檔的內容和 mtime 不變，唯一允許新增的是該 DB 自己的 `-wal`／`-shm`。Task 3 兩個方向都有測試（DB 在內：`test_with_the_database_inside_state_dir_only_that_databases_sidecars_may_appear`、`test_with_an_unrecognized_database_inside_state_dir_nothing_at_all_appears`；DB 在外：`test_observe_changes_nothing_in_the_state_dir`）。

### Task 0：spec v3.7 與前置文件

**Files:**
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`
- Modify: `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 5 項，已於本 branch 完成，本 Task 不再改動）

**Interfaces:** 無（純文件 Task）。下列文字是 spec v3.7 每一段要新增或改寫的完整內容；Task 1–4 的程式碼與這些文字互相對應，Part B／C 的 Task 依同一份文字實作。

**驗收：** spec 每一條改動都能對回 C1–C17、C19–C22 之一（見 Step 24 的對照表）；被否決的選項（marker 完成條件由呼叫端推算、損壞 request 視為 reconcile、launcher inline 執行、對任何 schema 不相容都建立 rebuild request、正式程式碼讀環境變數 kill 自己）不出現在 spec。

- [ ] **Step 1：確認基準版本**

```bash
head -4 docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
git status --short
```

預期：第 3 行是 `- 版本：v3.6（2026-10-08）`；`git status --short` 沒有輸出。下列 E1–E14 各自以第 6 章或第 8、11 章的原文定位，每一段原文在 v3.6 中都只出現一次（編輯者可用 `grep -n` 檢查）。編輯順序不影響結果，但請依 E 編號進行，方便對照。

- [ ] **Step 2：編輯 E1——標頭版本（對應 版本標頭）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- 版本：v3.6（2026-10-08）
````

新文字：

````markdown
- 版本：v3.7（2026-10-08）
````

- [ ] **Step 3：編輯 E2——6.1 指令表：reconcile／rebuild／doctor 三列（對應 C10、C14）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
| `reconcile [--source <id>...] [--ignore-backoff] [--wait N]` | 是 | 列舉來源並補齊差異；`--ignore-backoff` 只能手動使用 |
| `rebuild [--ignore-backoff] [--wait N]` | 是 | 全量重建（5.5） |
| `inventory` | 否 | metadata 盤點（2.8） |
| `doctor` | 否 | 唯讀健康檢查：同步狀態、失敗原因、下次重試時間、建議指令、discovery 變化 |
````

新文字：

````markdown
| `reconcile [--source <id>...] [--ignore-backoff] [--wait N]` | 是 | 列舉來源並補齊差異；`--ignore-backoff` 只能手動使用 |
| `rebuild [--ignore-backoff] [--wait N]` | 是 | 全量重建（5.5） |
| `inventory` | 否 | metadata 盤點（2.8） |
| `doctor` | 否 | 唯讀健康檢查：observed state 與原因、兩條 track 的狀態、下次重試時間、pending work 摘要（含損壞的 pending 檔案）、建議指令、discovery 變化；輸出明列 observed state，exit code 見下方 |
````

- [ ] **Step 4：編輯 E2b——6.1 指令表後新增兩段（對應 C10、C14）**

保留下列原文不動，在它後面空一行，新增其後的文字。

定位用的原文：

````markdown
| `get` | 否 | 與 MCP 相同的取得正文 |
````

新增的文字：

````markdown
手動 `reconcile`／`rebuild` 一律先依 6.3 建立自己的 request，再取得 writer lock 執行。`full_sync` 仍在退避期限內（6.8）且未帶 `--ignore-backoff` 時不執行：request 留在 `requests/pending/`，以 `outcome: deferred`、`reason_code: backoff` 回報，exit 0，輸出的 JSON 帶有 `next_retry_after` 與提示。帶 `--ignore-backoff` 時，同一次持有 writer lock 的期間內，`full_sync` 與後續 marker 階段的 `incremental` 兩條 track 都略過退避。`index --paths` 沒有這個旗標。

`doctor` 的 exit code：observed state（6.7）為 `clean`、`running`、`requested` 時為 0；`failed`、`unavailable` 時為 1；設定檔錯誤為 2；identity invariant 違反為 3。JSON 與文字輸出都明列 observed state；需要「只接受 clean」的腳本應讀輸出中的 state 欄位，不能只看 exit code。
````

- [ ] **Step 5：編輯 E3——6.2 第 3–6 步改寫（對應 C11、C5、C1）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
3. 先依 6.3 建立或更新 dirty marker。
4. **DB 不存在或 schema version 不相容時**：`index --paths` 不能執行 full sync，因此不嘗試取得 writer lock、不執行 incremental transaction，也不記錄 incremental failure。它只做以下動作後回報 `deferred`，以 exit 0 結束：
   - 依 6.3 建立 request：DB 不存在時為 `operation: reconcile`、`reasons: [no_index]`；schema 不相容時為 `operation: rebuild`、`reasons: [schema_mismatch]`；scope 皆為 `all`。若 `requests/pending/` 已有涵蓋相同 operation 與 `scope: all` 的 request，可略過建立（重複建立也無害，認領時會合併）。
   - 依 `full_sync` 的退避期限與 6.4 的 wake token 規則啟動 worker。
   - 首次建置或重建完成後，writer 在同一次持有 lock 的期間處理保留下來的 marker（5.5 第 5 步）。
5. 其餘情況以非阻塞方式嘗試取得 writer lock。取不到就依 6.4 留下喚醒機制，回報 `deferred`，以 exit 0 結束，不擋工具執行。
6. 取得 lock 後處理**所有** marker，不只自己這一個；完成後依 6.4 的釋放流程結束。
````

新文字：

````markdown
3. 先依 6.3 建立或更新 dirty marker。marker 以 canonical 路徑為 key；hook 路徑只做第 2 步的輕量前置過濾，不在這裡換算 `document_id`，路徑對應到哪些 document identity 由 writer 持有 lock 後決定。
4. **hook 路徑（PostToolUse launcher）不取得 writer lock，也不同步執行同步核心**（reconcile、rebuild 與 marker 處理共用、必須在 writer lock 內執行的那一段）。寫完 marker 後，只依 6.3 的「DB 狀態分類」決定是否建立 request：
   - `missing`（DB 不存在）：建立 `operation: reconcile`、`scope: all`、`reasons: [no_index]` 的 request。
   - `older`（schema version 可辨識，且小於目前版本）：建立 `operation: rebuild`、`scope: all`、`reasons: [schema_mismatch]` 的 request。
   - `ok`：不建立 request。
   - `newer`、`unrecognized`（合稱 fatal）：不建立任何 request，也不喚醒 worker，只留下 marker，由人工依 `doctor` 的指示處理。

   若 `requests/pending/` 已有涵蓋相同 operation 與 `scope: all` 的 request，可略過建立（重複建立也無害，認領時會合併）。
5. 非 fatal 時，依對應 track 的退避期限（`missing`／`older` 看 `full_sync`，`ok` 看 `incremental`）與 6.4 的 wake token 規則啟動 detached worker，然後立刻以 exit 0 結束，不擋工具執行，也不輸出任何內容到 stdout（6.9）。launcher 不記錄任何失敗。`SessionStart`（6.9）與 `UserPromptSubmit`（7.6）的 launcher 同樣只寫 marker 或 request 並做喚醒，不同步執行同步核心。
6. 處理 marker 只發生在持有 writer lock 的程序：detached worker，或手動 CLI（見下方）。取得 lock 後處理**所有**可處理的 marker，不只自己這一個；DB 為 `missing` 或 `older` 時，先在同一次持有 lock 的期間完成首次建置或升級（5.5 第 5 步），再處理保留下來的 marker。完成後依 6.4 的釋放流程結束。
````

- [ ] **Step 6：編輯 E4——6.2 新增：手動 index --paths（對應 C20）**

保留下列原文不動，在它後面空一行，新增其後的文字。

定位用的原文：

````markdown
`--paths` 指向的檔案已不存在時，只有在所屬 root 本身能正常列舉的情況下，才刪除對應文件。
````

新增的文字：

````markdown
**手動 `agent-context index --paths`**（含 `--wait N`）：CLI 先依 6.3 寫入 marker，再取得 writer lock，並在 lock 內重新判定 DB 狀態（取得 lock 前後 DB 可能改變，以 lock 內的結果為準）。手動 `index --paths` 永遠不執行 full sync，也不認領 request 與損壞的 pending 檔案；只有 DB 為 `ok` 時才同步處理 marker：

| DB 狀態 | marker | request | 喚醒 | 結果 |
|---|---|---|---|---|
| `ok` | `incremental` 已到期時認領並同步處理；仍在退避期限內則留在 `dirty/` | 不建立 | 釋放 lock 後依 6.4 重新檢查（寫入 status 失敗時依 6.6 不喚醒） | 依 6.6 的合併 outcome；仍在退避期限內為 `deferred`／`backoff` |
| `missing` | 留在 `dirty/` | 建立（或保留既有的）`reconcile`／`all`／`no_index` | 依 `full_sync` 退避做喚醒 | `deferred`／`no_index` |
| `older` | 留在 `dirty/` | 建立（或保留既有的）`rebuild`／`all`／`schema_mismatch` | 依 `full_sync` 退避做喚醒 | `deferred`／`schema_mismatch` |
| `newer` | 留在 `dirty/` | 不建立 | 不喚醒 | `deferred`／`schema_newer` |
| `unrecognized` | 留在 `dirty/` | 不建立 | 不喚醒 | `deferred`／`schema_mismatch` |

DB 不是 `ok` 的四列都不寫 `running` status，也不執行任何同步核心。
````

- [ ] **Step 7：編輯 E5——6.3 Dirty marker 路徑與 payload（對應 C1、C17）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- 路徑：`state/dirty/<hash(document_id)>`；同一份文件只會有一個 marker。
- Payload（JSON）：`source_root_id`、`relative_path`、`reason`（例如 `post_tool_use`）、`tool`、`created_at`。
- Hook 以「寫入暫存檔再 rename」的方式建立或更新 marker。
````

新文字：

````markdown
- 路徑：`state/dirty/<sha256(canonical_abs_path)>.json`。key 是 canonical 絕對路徑字串（UTF-8）的 SHA-256，以 64 位小寫十六進位表示；路徑本身不存在時，依 3.3 的 canonical 規則以最近的既有祖先正規化。同一個路徑只會有一個 marker。
- Payload（JSON）：`path`（canonical 絕對路徑）、`reason`（例如 `post_tool_use`）、`tool`、`created_at`。檔名中的 key 必須等於 `path` 的 SHA-256；兩者不一致視為損壞（見下方「損壞的 pending 檔案」）。
- Hook 只做輕量的前置過濾：路徑位於任一 `roots[].path` 或 `scan_roots[].path` 之下才建立 marker，否則不建立。路徑對應哪些 document identity、是否被 exclude，在 writer 持有 lock 後由同步核心判斷。
- 所有狀態檔（marker、request、status、wake token）都以「同目錄暫存檔 → `fsync` → `rename`（覆蓋）或 `link`（不覆蓋）→ 清理暫存檔 → `fsync` 目錄」寫入，讀者只會看到完整的檔案；列舉時一律忽略 `.tmp-` 開頭的暫存檔。批次操作（認領、放回、套用處置）以及 request 發布遇到檔名衝突時，凡是已經建立、改名或刪除過項目的目錄都會 `fsync`，中途失敗也一樣，並保留原本的錯誤。
````

- [ ] **Step 8：編輯 E6a——6.3 request 發布方式（對應 C9）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- 每個請求是一筆獨立紀錄：`state/requests/pending/<request_id>.yaml`，以 `O_CREAT|O_EXCL` 建立；`request_id` 由時間與隨機值組成，不會碰撞。多個 launcher 同時建立請求時，各自產生不同檔案，不會互相覆蓋。
````

新文字：

````markdown
- 每個請求是一筆獨立紀錄：`state/requests/pending/<request_id>.yaml`。發布方式為先把完整內容寫入同目錄暫存檔並 `fsync`，再以 `link`（不覆蓋）發布成正式檔名，刪除暫存檔後 `fsync` 目錄；`request_id` 的格式固定為 `YYYYMMDDTHHMMSSffffffZ-<16 位小寫十六進位>`（UTC 時間，`ffffff` 為微秒，後面接隨機值，不會碰撞），也就是正規表示式 `[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}`：只接受 ASCII 數字與小寫十六進位，整個檔名必須完全符合。多個 launcher 同時建立請求時，各自產生不同檔案，不會互相覆蓋。
````

- [ ] **Step 9：編輯 E6b——6.3 DB 不存在或不相容時的觸發（對應 C5、C11）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- DB 不存在或 schema 不相容時，`index --paths` 依 6.2 第 4 步留下 dirty marker 與 request，確保首次建置或重建一定有人觸發。
````

新文字：

````markdown
- DB 不存在或 schema 版本較舊時，PostToolUse launcher 依 6.2 第 4 步與下方「DB 狀態分類」留下 marker 與 request，確保首次建置或升級一定有人觸發。
````

- [ ] **Step 10：編輯 E7a——6.3 認領與完成：第 1 點（對應 C8、C15）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
1. Writer 取得 lock 後，把要處理的檔案從 `dirty/`、`requests/pending/` 原子改名到 `processing/` 下（檔名加上 `run_id`），才開始讀取與處理。
````

新文字：

````markdown
1. Writer 取得 lock 後，先把上一個 run 遺留在 `processing/` 的檔案放回 pending（見第 6 點），再把本次要處理的檔案從 `dirty/`、`requests/pending/` 原子改名到 `processing/` 下才開始讀取與處理：marker 命名為 `<run_id>--dirty--<key>.json`，request 命名為 `<run_id>--request--<request_id>.yaml`；`run_id` 與 `request_id` 使用同一個格式（見下方 request 的說明），`key` 為 64 位小寫十六進位。`dirty/` 與 `requests/pending/` 中檔名不完全符合協定格式的檔案（包含大寫、非 ASCII 數字或結尾多出換行的名稱）不屬於這個協定，所有程序一律忽略，也不計入 pending work；`processing/` 中檔名無法辨識的檔案（包含 `run_id` 格式不符的）例外，依下方「損壞的 pending 檔案」處理。
````

- [ ] **Step 11：編輯 E7b——6.3 認領與完成：第 4–6 點，以及新增三個小節（對應 C2、C5、C8、C15、C21）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
4. 執行成功時，只刪除本次認領、且已涵蓋的 processing 檔案；執行期間新出現在 `dirty/` 或 `requests/pending/` 的檔案不受影響。
5. 執行失敗時，把本次認領的 request 改名回 `requests/pending/`；dirty marker 也改名回 `dirty/`，但若 `dirty/` 已有同一份文件的新 marker，則刪除舊的那份。
6. Writer 中途結束時，下一個取得 lock 的 writer 把遺留的 `processing/*` 視為 pending 重新處理。
````

新文字：

````markdown
4. 一次執行包含兩個階段：full-sync 階段（reconcile 或 rebuild）與 marker 階段（6.6 的 `incremental`）。哪些階段會執行，取決於各 track 的退避期限與 DB 狀態（見下方「Pending work 的 track 歸屬與認領資格」）；沒有執行的階段，其認領的檔案一律放回或留在原處。
5. Writer 先在記憶體中算出每個認領檔案的處置（刪除、放回、留在 `processing/`），停止 heartbeat 並成功寫入最後的 idle status（6.7）之後，才實際套用處置：
   - 執行成功：只刪除本次認領、且已涵蓋的 processing 檔案；marker 只有在同步核心明確回報該路徑為 `completed`（6.6）時才刪除。執行期間新出現在 `dirty/` 或 `requests/pending/` 的檔案不受影響。
   - 執行失敗：把本次認領的 request 改名回 `requests/pending/`；dirty marker 也放回 `dirty/`，但若 `dirty/` 已有同一個 key 的新 marker，則刪除舊的那份。放回 marker 時使用不覆蓋的 `link`，確保不會蓋掉較新的 marker。
   - 最後的 status 寫入失敗：不套用任何處置，本次認領的檔案全部留在 `processing/`，由下一個 writer 放回後重跑。已 commit 的 DB 變更不回報成失敗（同步核心重複處理已 commit 的結果不會出錯），並寫入 log。
   - 寫入最後的 status 之後、套用處置之前被終止：status 已是 idle；下一個 writer 放回並重跑同一批工作，不會留下沒有 pending work 的 `running` 或 `stale_worker`。
   - 開始時寫入 `running` status 失敗：不執行任何同步核心，認領的檔案全部留在 `processing/`。
6. Writer 中途結束時，下一個取得 lock 的 writer 把遺留的 `processing/*`（檔名可辨識者）視為 pending 重新放回：request 改名回 `requests/pending/`，marker 放回 `dirty/`（`dirty/` 已有同一個 key 的 marker 時刪除舊的那份），放回後才開始本次的認領。

**損壞的 pending 檔案**

任何一種損壞都不得讓 writer 崩潰，也不得被靜默丟棄。writer 一律把它轉成保守的 full-sync 工作，工作成功之前不刪除原檔：

| 損壞的檔案 | 轉換成的工作 | 刪除條件 | 失敗時 |
|---|---|---|---|
| `requests/pending/` 中無法解析的 request（欄位缺漏、型別錯誤、沒有時區的時間戳等） | `rebuild`／`all`／`corrupt_request` | 該次 `rebuild` 成功 | 放回 `requests/pending/`，記 `full_sync` 失敗與退避 |
| `dirty/` 中無法解析的 marker（包含 key 與 `path` 不一致） | `reconcile`／`all`／`corrupt_marker` | 完整範圍的 full sync 成功 | 依檔名放回 `dirty/`，記 `full_sync` 失敗與退避 |
| `processing/` 中檔名可辨識、內容損壞的檔案 | 先依檔名放回 pending，再依上面兩列處理 | 同上 | 同上 |
| `processing/` 中檔名無法辨識的檔案 | `rebuild`／`all`／`corrupt_processing` | 該次 `rebuild` 成功 | 原檔留在 `processing/`，不移動 |

**DB 狀態分類**

launcher、writer 與 reader（observed state、`doctor`）共用同一個唯讀判定，不取得任何 lock，也不改動 DB：

| 狀態 | 條件 | 處理 |
|---|---|---|
| `missing` | DB 檔案不存在 | 任何 full sync 都走 5.5 的首次建置 |
| `ok` | schema version 與目前版本相同，且為 WAL | 正常處理 |
| `older` | schema version 可辨識，且小於目前版本 | 合併結果升級為 `rebuild`，`reasons` 加入 `schema_mismatch` |
| `newer` | schema version 大於目前版本 | 不降版 |
| `unrecognized` | 外來 SQLite、損壞或無法辨識；或可辨識為本工具的 DB，但不是 WAL | 保留檔案，不 rebuild、不覆寫（沿用 5.4 的 fail-closed 契約），由人工確認後移除 |

`newer` 與 `unrecognized` 合稱 fatal。fatal 時：PostToolUse launcher 與手動 `index --paths` 只寫 marker，不建立任何 request；SessionStart launcher 依 6.9 照常建立 request（留待修復後處理）；所有 launcher、writer 釋放後的重新檢查、worker 逾時後的重新檢查（6.4）一律不啟動 worker，避免 worker 反覆執行必然失敗的工作；observed state 為 `unavailable`（6.7）；`doctor` 給出人工處理指示；writer 的記帳見 6.6。

DB 為 `missing` 或 `older`，而 pending 只有 marker、沒有 request（例如 launcher 在寫完 marker 與建立 request 之間被終止）時，detached worker 與手動 `reconcile`／`rebuild` 的 writer 會在記憶體中合成一筆 full-sync 工作（`missing` → `reconcile`／`all`／`no_index`，走首次建置；`older` → `rebuild`／`all`／`schema_mismatch`），在同一次持有 lock 的期間先完成 full sync，再處理 marker。合成的工作不落檔；失敗時照常記錄 `full_sync` 失敗與退避，marker 放回 `dirty/`。手動 `index --paths` 不合成、不執行 full sync（6.2）。

**Pending work 的 track 歸屬與認領資格**

track 歸屬：可解析的 request、損壞的 request、損壞的 marker、檔名無法辨識的 processing 檔屬於 `full_sync`；可解析的 marker（包含 `processing/` 中的）屬於 `incremental`。DB 為 `missing` 或 `older` 時，可解析的 marker 也必須先完成 `full_sync`。

到期判定（launcher、writer 釋放後的重新檢查、`UserPromptSubmit`、worker 逾時後的重新檢查共用）：DB 為 fatal 時沒有任何 track 到期；`full_sync` 到期的條件是：有 `full_sync` 工作（或 DB 為 `missing`／`older` 且有 marker），而且已過 `full_sync` 的退避期限；`incremental` 到期的條件是：DB 為 `ok`、有可解析的 marker，而且已過 `incremental` 的退避期限。兩個條件缺一不可。`status.json` 不存在或無法解析時，兩條 track 都視為已到期。

認領與階段資格分開：writer 可以一次原子認領全部 marker，但哪些階段會執行由下表決定；沒有執行的階段，其認領的檔案（包括損壞的 marker、損壞的 request、檔名無法辨識的檔案）一律放回或留在原處，不記失敗。手動 `--ignore-backoff` 視同兩條 track 都已到期，只對手動 `reconcile`／`rebuild` 有效。

| 執行種類 | DB 狀態 | full-sync 階段 | marker 階段 | 可認領 `rebuild` 與損壞檔 | 可認領 `scope: all` | 認領 marker |
|---|---|---|---|---|---|---|
| detached worker | `ok` | `full_sync` 到期且有 full-sync 工作 | `incremental` 到期 | 是 | 是 | 任一階段有資格時 |
| detached worker | `missing`／`older` | `full_sync` 到期（有 request 或 marker） | 同一次持有 lock 的期間 full sync 成功，且 `incremental` 到期 | 是 | 是 | full-sync 階段有資格時 |
| detached worker | fatal | 否（記帳見 6.6） | 否 | — | — | 否 |
| 手動 `reconcile`（無 `--source`） | `ok` | 到期或帶 `--ignore-backoff` | 到期或帶 `--ignore-backoff` | 否 | 是 | 任一階段有資格時 |
| 手動 `reconcile`（無 `--source`） | `missing`／`older` | 到期或帶 `--ignore-backoff` | 同 detached worker 的 `missing`／`older` 列；帶 `--ignore-backoff` 時視同已到期 | 是（合併結果為首次建置或升級的 `rebuild`） | 是 | full-sync 階段有資格時 |
| 手動 `reconcile --source` | `ok` | 到期或帶 `--ignore-backoff` | 到期或帶 `--ignore-backoff` | 否 | 否 | 任一階段有資格時 |
| 手動 `reconcile --source` | `missing`／`older` | 否：部分範圍不能首次建置或升級，自己的 request 留在 pending，釋放後依 `full_sync` 退避喚醒 worker | 否 | 否 | 否 | 否 |
| 手動 `rebuild` | `ok`／`missing`／`older` | 到期或帶 `--ignore-backoff` | 同 detached worker；帶 `--ignore-backoff` 時視同已到期 | 是 | 是 | full-sync 階段有資格時 |
| 手動 `reconcile`／`rebuild` | fatal | 否（記帳見 6.6） | 否 | — | — | 否 |
| 手動 `index --paths` | 任一 | 否 | 只有 `ok` 且 `incremental` 到期（6.2） | 否 | 否 | 只有 `ok` 且 `incremental` 到期 |
````

- [ ] **Step 12：編輯 E8a——6.4 釋放後重新檢查第 3 步（對應 C5、C16、C21）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
3. 若仍有 pending work，且退避期限已過（6.8），依下方的 wake token 規則啟動 detached worker。
````

新文字：

````markdown
3. 依 6.3 的到期判定：DB 不是 fatal，且有對應 track 已過退避期限（6.8）的 pending work 時，依下方的 wake token 規則啟動 detached worker。最後的 status 寫入失敗或套用處置失敗（6.6）時，本次不做這項喚醒，等下一次外部觸發。
````

- [ ] **Step 13：編輯 E8b——6.4 Worker 逾時後的交接（對應 C12）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- **Worker**：以設有上限的方式等待 writer lock（`lock_wait_seconds`）。取得 lock 後依上述規則刪除自己的 token，再處理 pending work，最後依上方流程釋放並重新檢查。等待逾時時同樣只刪除自己的 token 後結束，pending work 保留。
````

新文字：

````markdown
- **Worker**：以設有上限的方式等待 writer lock（`lock_wait_seconds`）。取得 lock 後依上述規則刪除自己的 token，再處理 pending work，最後依上方流程釋放並重新檢查。等待逾時時：先依上述規則刪除自己的 token，再重新列出 pending work；DB 不是 fatal 且有對應 track 已過退避期限的工作時，再做一次完整的 wake token 規則（同樣受 `guard_wait_ms` 限制），然後結束，pending work 保留。這一步避免「釋放 lock 的 writer 看到舊 token 而不啟動，緊接著等待中的 worker 逾時並刪除 token」造成 pending work 無人負責。
````

- [ ] **Step 14：編輯 E9a——6.6 不變式：部分範圍成功不動 full_sync（對應 C7）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- `full_sync` 只有完整範圍的 reconcile 或 rebuild 成功才會歸零；部分 source 的成功執行不歸零。
````

新文字：

````markdown
- `full_sync` 只有完整範圍的 reconcile 或 rebuild 成功才會歸零；部分 source 的成功執行不歸零，而且 `full_sync` 的 track 狀態（`last_result`、`consecutive_failures`、`next_retry_after`、原因與 `failed_sources`）完全不變，避免隱藏既有的失敗。
````

- [ ] **Step 15：編輯 E9b——6.6 marker 完成條件（對應 C2）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
incremental 的結果只依本次認領的目標文件判定；與目標無關的全域 discovery／ownership 不完整屬於 `full_sync` 的責任，不影響 incremental 的分類。「已處理」以正向證明表示：執行結果列出確定處理完成的 document identity（內容未變而不寫入、刪除、寫入、寫入 `ingest_errors` 都算已處理），Plan 2b 只刪除明列的 marker，沒有列出的一律保留。
````

新文字：

````markdown
incremental 的結果只依本次認領的目標路徑判定；與目標無關的全域 discovery／ownership 不完整屬於 `full_sync` 的責任，不影響 incremental 的分類。marker 的完成條件由同步核心以同一份分類逐一回報，而不是由呼叫端自行推算。每個 marker 路徑只會是下列兩種之一，且只有 `completed` 的 marker 會被刪除：

- `completed`：該路徑對應到的每個 document identity 都已處理（內容未變而不寫入、刪除、寫入、寫入 `ingest_errors` 都算已處理）或已確認不是文件（例如存在但被 exclude）；或路徑可證明不屬於任何來源（對應到零個 identity，且不位於任何列舉失敗的 scan root 之下，也不位於任何 `ambiguous`／`git_error` repo 之下）。
- `unresolved`：任一對應的 identity 被 blocked（帶有 `planned_error`、`root_path` 為 `None`、不在本次規劃中）或所屬 source 無法列舉；或對應到零個 identity，但路徑位於列舉失敗的 scan root 之下，或位於 `ambiguous`／`git_error` repo 之下。同一個 scan root 內與壞 repo 無關的路徑不受影響。

只要有 `unresolved` 的路徑，incremental 的結果就是 `partial`。「已處理」以正向證明表示：沒有被明確回報為 `completed` 的 marker 一律保留。
````

- [ ] **Step 16：編輯 E9c——6.6 新增：lease 內 deferred、寫入失敗、合併 outcome、DB 無法使用的記帳（對應 C6、C15、C16、C22）**

保留下列原文不動，在它後面空一行，新增其後的文字。

定位用的原文：

````markdown
- 退避依目前要重試的工作所屬 track 計算（6.8）。
````

新增的文字：

````markdown
**取得 lock 後的 `deferred`**：writer 已持有 lock，卻從同步核心得到 `deferred` 時，只有實際認領並放回工作的那條 track 記一次 `failed`（保留原 `reason_code`）並設定退避；`lock_busy`（沒有取得 lock）不記失敗。對外的 outcome 仍是 `deferred`（exit 0），track 的 `last_result` 記為 `failed`。這個對應避免「某筆 pending work 每次都無法處理、卻沒有失敗記帳與退避」造成 worker 被無限喚醒。

**status 寫入失敗**：

- 開始時寫入 `running` status 失敗：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_write_failed`，本次結束後不做 6.4 的喚醒。
- 最後的 status 寫入失敗，或套用處置中途失敗：outcome 仍依下方的合併規則由同步核心的結果決定（不把已 commit 的 DB 變更改報成失敗），但本次結束後不做喚醒，等下一次外部觸發復原；已套用的處置不回退，其餘檔案留在 `processing/`，並寫入 log。

**合併 outcome**：一次執行可能包含 full-sync 與 marker 兩個階段，每個階段的狀態為「已執行」（帶有上方的結果分類）、`skipped_backoff`（仍在退避期限內）、`skipped_unavailable`（因 DB 狀態而不能執行，原因為 `no_index`、`schema_mismatch` 或 `schema_newer`），或 `not_needed`（沒有工作）。「主要階段」：手動 `reconcile`／`rebuild` 為 full-sync 階段，手動 `index --paths` 為 marker 階段，detached worker 沒有主要階段。對外 outcome 依序套用第一條成立的規則：

| 順序 | 條件 | outcome | reason_code |
|---|---|---|---|
| 1 | 任一階段 `failed` | `failed` | 該階段的 reason；兩段都 failed 取 full-sync 階段 |
| 2 | 任一階段 `partial` | `partial` | 同上 |
| 3 | 任一階段為取得 lock 後的 `deferred` | `deferred` | 該階段的 reason |
| 4 | 主要階段 `skipped_unavailable` | `deferred` | 該階段的 reason |
| 5 | 主要階段 `skipped_backoff` | `deferred` | `backoff` |
| 6 | 任一階段 `completed_with_errors` | `completed_with_errors` | 無 |
| 7 | 任一階段 `succeeded` | `succeeded` | 無 |
| 8 | 任一階段 `skipped_unavailable` | `deferred` | 該階段的 reason；兩段都是時取 full-sync 階段 |
| 9 | 所有需要執行的階段都 `skipped_backoff` | `deferred` | `backoff` |
| 10 | 兩段都 `not_needed` | `succeeded` | 無 |

`backoff` 與 `state_write_failed` 是這張表新增的 `reason_code`，只用於對外回報，不寫入 DB。回報的 `next_retry_after` 是執行後仍在退避期限內的 track 中最早的期限，沒有則為空。`deferred` 一律以 exit 0 結束。

**DB 無法使用時的記帳**：writer 取得 lock 後判定 DB 為 fatal（6.3）時，不認領任何 marker 與 request（request 留在 `requests/pending/`），也不執行任何同步核心：

- 同一階段內，backoff 優先於 unavailable：有 full-sync request（手動 `reconcile`／`rebuild` 自己剛建立的，或 pending 中的），且 `full_sync` 仍在退避期限內、又沒有手動 `--ignore-backoff` 時，該階段為 `skipped_backoff`，不再增加失敗次數。
- 有 full-sync request，且 `full_sync` 已到期或帶有 `--ignore-backoff` 時，`full_sync` 記一次 `failed`（`reason_code` 為 `schema_newer` 或 `schema_mismatch`）、`consecutive_failures` 加 1、設定 `next_retry_after`，該階段為 `skipped_unavailable`；status 照常先寫 `running`，再寫最後的 idle。
- 只有一般 marker、沒有 full-sync request（在途的 detached worker）時，不記帳也不寫 status；full-sync 階段為 `not_needed`，marker 階段為 `skipped_unavailable`，outcome 依上表第 8 列回報 `deferred`。
- 一律不做 6.4 的喚醒。
````

- [ ] **Step 17：編輯 E10a——6.7 新增：heartbeat 與時間戳（對應 C3、C17）**

保留下列原文不動，在它後面空一行，新增其後的文字。

定位用的原文：

````markdown
兩條 track 的 `last_result` 只由各自的工作更新，規則見 6.6。
````

新增的文字：

````markdown
**Heartbeat**：writer 在寫入 `running` 後啟動 heartbeat 執行緒，每 5 秒更新一次 `heartbeat_at`，涵蓋 full-sync 與 marker 兩個階段；逾時門檻為 60 秒。這兩個值是常數，不開放設定。程序內對 status 的寫入以 mutex 序列化。正常結束時必須先通知 heartbeat 執行緒停止並等它結束，才寫入最後的 idle status，避免晚到的 heartbeat 把 `idle` 覆寫回 `running`。

**時間戳**：status、marker、request、wake token 中所有時間戳都必須帶有 UTC offset；出現沒有時區的時間戳視為該檔損壞（status 見下表第 2 列，其餘見 6.3 與 6.4）。寫入這些時間戳的程式遇到沒有時區的 datetime 時直接拒絕，不會把它當成本機時間轉換。未來的時間戳只影響到期判定，本身不增加失敗次數。等號邊界一律是「仍有效」：`heartbeat_at` 與現在相差剛好 60 秒（不論過去或未來）仍視為 `running`，超過才是 `stale_worker`。
````

- [ ] **Step 18：編輯 E10b——6.7 observed state 判定順序（對應 C7、C5）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
| 順序 | 條件 | observed state | reason |
|---|---|---|---|
| 1 | DB 不存在、無法開啟或 schema version 不相容 | `unavailable` | `no_index`／`schema_mismatch` |
| 2 | `state: running` 且 heartbeat 未逾時 | `running` | — |
| 3 | `state: running` 但 heartbeat 已逾時 | `failed` | `stale_worker` |
| 4 | `full_sync.last_result` 為 `failed` 或 `partial` | `failed` | `full_sync_failed` |
| 5 | `incremental.last_result` 為 `failed` | `failed` | `incremental_failed` |
| 6 | 有 pending work：`requests/pending/`、`dirty/` 或 `processing/` 中有任何檔案 | `requested` | `reconcile_request`／`dirty_markers` |
| 7 | `last_clean_generation` 尚未設定 | `requested` | `never_reconciled` |
| 8 | 以上皆不成立 | `clean` | — |
````

新文字：

````markdown
| 順序 | 條件 | observed state | reason |
|---|---|---|---|
| 1 | DB 狀態（6.3）不是 `ok` | `unavailable` | `missing` → `no_index`；`older`、`unrecognized` → `schema_mismatch`；`newer` → `schema_newer` |
| 2 | `status.json` 存在但無法解析 | `failed` | `status_corrupt` |
| 3 | `state: running` 且 heartbeat 未逾時 | `running` | — |
| 4 | `state: running` 但 heartbeat 已逾時（包含 `heartbeat_at` 比現在晚超過 60 秒） | `failed` | `stale_worker` |
| 5 | `full_sync.last_result` 為 `failed` 或 `partial` | `failed` | `full_sync_failed` |
| 6 | `incremental.last_result` 為 `failed` 或 `partial` | `failed` | `incremental_failed` |
| 7 | 有 pending work：`requests/pending/`、`dirty/` 或 `processing/` 中有符合 6.3 檔名協定的檔案（包含損壞的 pending 檔案） | `requested` | `reconcile_request`（有 full-sync 工作）／`dirty_markers` |
| 8 | `last_clean_generation` 尚未設定 | `requested` | `never_reconciled` |
| 9 | 以上皆不成立 | `clean` | — |
````

- [ ] **Step 19：編輯 E10c——6.7 新增：status_corrupt 與唯讀探測契約（對應 C7、C19）**

保留下列原文不動，在它後面空一行，新增其後的文字。

定位用的原文：

````markdown
Reader（hook、MCP、search CLI）只能讀 status、request 與 marker，**不能**嘗試取得 flock，也不能改寫任何狀態檔；若用 flock 檢查是否有 writer，reader 短暫持有 lock 的瞬間會讓真正的 writer 因取不到 lock 而延後。`stale_worker` 只是唯讀判斷，下一個真正取得 writer lock 的程序負責復原 `processing/*`、更新正式狀態並執行重試。Heartbeat 逾時門檻必須高於正常更新間隔，並在實際的睡眠與喚醒情境中測試。
````

新增的文字：

````markdown
`status.json` 無法解析時，reader 回報 `failed`／`status_corrupt`，不改動任何檔案；只有取得 writer lock 的程序能以初始狀態重建它並寫入 log。`doctor` 在這個狀態下 exit 1。

**唯讀探測的檔案副作用**：reader 與 launcher 判定 DB 狀態時，採用兩階段判定：先以 immutable 連線只確認主檔是否帶有本工具的 `meta`，再以 `mode=ro` 連線讀取 schema version 與 journal mode。保證如下：

- `missing`：不建立任何檔案，包括 DB 所在的目錄。
- `unrecognized`（外來 SQLite、截斷或損壞）：第一階段即拒絕；DB 目錄的檔案集合、主檔內容與 mtime 完全不變，不出現 `-wal`、`-shm`。
- `unrecognized`（可辨識為本工具，但不是 WAL）：主檔內容與 mtime 不變，不出現 `-wal`、`-shm` 或其他檔案。
- `ok`、`older`、`newer`（可辨識為本工具的 WAL DB）：允許 SQLite 管理 `-wal`、`-shm`；主檔內容與 mtime 不變，除這兩個檔案外不出現其他檔案。

DB 位於 `state_dir` 之外時，整個 `state_dir` 的檔案集合、內容與 mtime 在 reader 執行前後完全不變。DB 位於 `state_dir` 之內時，具名的協定狀態檔（`writer.lock`、`wake.lock`、`wake.token`、`status.json`，以及 `dirty/`、`requests/`、`processing/`、`logs/` 內的檔案）與 DB 主檔的內容和 mtime 不變，唯一允許新增的是該 DB 自己的 `-wal`、`-shm`。
````

- [ ] **Step 20：編輯 E11——6.8 退避（對應 C4、C10、C17、C5）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
- 失敗的 worker 寫入該 track 的 `next_retry_after` 後直接結束，不自行重啟。
- 依 pending work 的種類套用退避：request 套用 `full_sync` 的期限，dirty marker 套用 `incremental` 的期限。
- 所有自動啟動的 worker（6.4 的喚醒、SessionStart、`UserPromptSubmit`）都受退避限制；只要有任一種 pending work 的期限已過就可以啟動，worker 只處理期限已過的那幾種工作，其餘保留。
- `index --paths` 取得 lock 時，若 `incremental` 仍在退避期限內，只留下 marker，不處理。
- 系統沒有計時器：退避期限到了之後，要等下一次 PostToolUse、`UserPromptSubmit` 或 SessionStart 觸發才會啟動 worker。
- 自動事件不能帶 `--ignore-backoff`。
- 手動執行 `agent-context reconcile --ignore-backoff` 或 `agent-context rebuild --ignore-backoff` 可以略過等待（兩條 track 都適用）。
````

新文字：

````markdown
- `base_delay` 為 30 秒、`max_delay` 為 1800 秒，兩者是常數，不開放設定。計算以飽和方式進行：連續失敗次數大到讓延遲必然達到上限時直接回傳上限，不計算任意大的次方；次數小於或等於 0 時延遲為 0。`status.json` 中損壞的極大或負數整數因此不會造成溢位。連續失敗次數的運算有界；被更新且失敗的 track，記錄的次數上限為 1,000,000；沒有被更新的 track 原樣保留（6.6）。
- 失敗的 worker 寫入該 track 的 `next_retry_after` 後直接結束，不自行重啟。
- 依 pending work 的種類套用退避：request 套用 `full_sync` 的期限，dirty marker 套用 `incremental` 的期限；DB 為 `missing` 或 `older` 時，marker 也套用 `full_sync` 的期限（6.3）。
- 所有自動啟動的 worker（6.4 的喚醒、SessionStart、`UserPromptSubmit`、writer 釋放後與 worker 逾時後的重新檢查）都受退避限制；只要有任一種 pending work 的期限已過就可以啟動，worker 只處理期限已過的那幾種工作，其餘保留。DB 為 fatal（6.3）時一律不啟動。
- 手動 `index --paths` 取得 lock 時，若 `incremental` 仍在退避期限內，只留下 marker，不處理，回報 `deferred`／`backoff`。
- 系統沒有計時器：退避期限到了之後，要等下一次 PostToolUse、`UserPromptSubmit` 或 SessionStart 觸發才會啟動 worker。
- 自動事件不能帶 `--ignore-backoff`。
- 手動執行 `agent-context reconcile --ignore-backoff` 或 `agent-context rebuild --ignore-backoff` 可以略過等待；在同一次持有 lock 的期間，`full_sync` 與後續 marker 階段的 `incremental` 兩條 track 都略過退避。`index --paths` 沒有這個旗標。
- 時鐘不一致：`next_retry_after` 比現在晚超過 `max_delay`（時鐘回撥或損壞的未來時間戳）時視為已到期；剛好等於 `max_delay` 仍未到期。未來的時間戳本身不增加失敗次數。
````

- [ ] **Step 21：編輯 E12——6.9 第 2 步補 fatal DB（對應 C5）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
2. 若退避期限已過，依 6.4 的 wake token 規則啟動 detached worker，hook 立即返回。
````

新文字：

````markdown
2. 若退避期限已過，依 6.4 的 wake token 規則啟動 detached worker，hook 立即返回。DB 為 fatal（6.3）時仍照常建立第 1 步的 request（留待修復後處理），但不啟動 worker。
````

- [ ] **Step 22：編輯 E13——8.3 fault oracle：writer 被終止的三個時間點（對應 C15）**

在 spec 中找到下列原文（v3.6），整段取代為其後的新文字。

原文：

````markdown
| writer 在 processing 階段被終止 | 未 commit 的 transaction 不生效；marker 留在 `processing/`，由下一個 writer 重新認領 | 不受影響（維持終止前的狀態） | 由下一個 writer 依其執行結果判定 | heartbeat 逾時後，reader 觀察為 `failed`（`stale_worker`） |
````

新文字：

````markdown
| writer 認領後、DB commit 前被終止 | 未 commit 的 transaction 不生效；marker 與 request 留在 `processing/`，由下一個 writer 重新認領 | 不受影響（維持終止前的狀態） | 由下一個 writer 依其執行結果判定 | heartbeat 逾時後，reader 觀察為 `failed`（`stale_worker`） |
| writer 在 DB commit 後、最後的 status 寫入前被終止 | 已 commit 的變更保留；認領的檔案留在 `processing/`，下一個 writer 放回並重跑，同步核心重複處理已 commit 的結果不會出錯 | 由下一個 writer 放回 pending 後重跑 | 由下一個 writer 依其執行結果判定 | heartbeat 逾時後，reader 觀察為 `failed`（`stale_worker`） |
| writer 在最後的 status 寫入後、套用處置前被終止 | 已 commit 的變更保留；認領的檔案留在 `processing/`，下一個 writer 放回並重跑同一批工作 | 由下一個 writer 放回 pending 後重跑 | 本次結果已記入最後的 status（成功時歸零，失敗時已加 1）；下一個 writer 重跑後再依結果判定 | 依最後寫入的 status 判定，不會出現 `running` 或 `stale_worker` |
````

- [ ] **Step 23：編輯 E14——第 11 章：v3.7 修訂紀錄（對應 全部）**

保留下列原文不動，在它前面新增其後的文字，新增的文字與原文之間空一行。

定位用的原文：

````markdown
- v3.6（2026-10-08）：依真實資料量測結果修正（使用者決定）。
````

新增的文字：

````markdown
- v3.7（2026-10-08）：依 Plan 2b 跨程序同步協定的審查裁決修正（codex-reviewer，mailroom msg 1001、1004、1006、1008、1010；骨架於 msg 1012 通過審查）與使用者 2026-10-08 的決定。
  - 6.2：PostToolUse、SessionStart、`UserPromptSubmit` 的 launcher 只寫 marker 或 request，並依 DB 狀態與退避喚醒 worker，不取得 writer lock、不同步執行同步核心（使用者決定）；只有 DB 為 `missing`、`older` 時建立 request，`newer`、`unrecognized` 不建 request 也不喚醒；新增手動 `index --paths` 依 DB 狀態的行為表。
  - 6.3：marker 改以 canonical 路徑為 key；request 以 `link` 不覆蓋發布；新增損壞的 pending 檔案處理、DB 狀態分類與「只剩 marker 時合成 full-sync 工作」、track 歸屬與到期判定、認領矩陣；處置延後到最後的 status 寫入成功之後；固定 `request_id`／`run_id` 的檔名格式；批次操作中途失敗時仍 `fsync` 已動過的目錄。
  - 6.4：釋放 lock 後的重新檢查改用到期判定，fatal DB 不喚醒；新增 worker 等待逾時後的交接與重新檢查。
  - 6.6：marker 的完成條件由同步核心逐路徑回報；部分範圍的成功執行不改動 `full_sync`；新增取得 lock 後 `deferred` 的記帳、status 寫入失敗的處理、合併 outcome 表（新增 `backoff`、`state_write_failed` 兩個回報用 `reason_code`）、DB 無法使用時的記帳。
  - 6.7：新增 heartbeat 的間隔、逾時門檻與停止順序；observed state 判定順序新增 `status_corrupt`，第 5、6 列涵蓋 `partial`；新增 UTC offset 要求（寫入端拒絕沒有時區的時間戳）與等號邊界；新增唯讀探測的檔案副作用契約。
  - 6.8：退避參數固定為常數並以飽和方式計算；手動 `--ignore-backoff` 同時略過兩條 track；新增時鐘不一致的處理。
  - 6.1：`reconcile`、`rebuild` 在退避期間回報 `deferred`／`backoff`；新增 `doctor` 的 exit code。
  - 6.9：DB 為 fatal 時仍建立 request，但不啟動 worker。
  - 8.3：補 writer 被終止的三個時間點（認領後、DB commit 後、最後的 status 寫入後）。
````

- [ ] **Step 24：驗收——用字檢查與對照**

```bash
spec=docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
grep -n '^- 版本：v3.7' $spec
grep -nE 'claims|SIGKILL|coordinator|lease|inline' $spec
grep -n '環境變數' $spec
zhtw-mcp lint $spec | tail -4
```

預期：
- 第一個 `grep` 輸出第 3 行的 v3.7。
- 第二個 `grep` 沒有任何輸出（本次新增的文字不含實作用語，也不含被否決的做法）。
- 第三個 `grep` 只剩既有的 7.6 `auto_hint` 說明那一行（「環境變數只能強制改為 `off`…」）。
- `zhtw-mcp lint` 的 `cross_strait` 類警告只剩既有用詞慣例：「程序」（本 spec 一貫以此指 process，不是 program）與「通過」（表示 pass 或審查通過）；其餘 `translationese` 類為提示，不要求改動。

逐條對照（spec 的每一項改動都能對回下列契約之一；C13 只是 Plan 4 的邊界聲明、C18 只約束本計畫的測試，兩者不進 spec）：

| 契約 | 對應的編輯 |
|---|---|
| C1 | E5 |
| C2 | E9b |
| C3 | E10a |
| C4 | E11 |
| C5 | E3、E6b、E7b（DB 狀態分類與合成工作）、E8a、E11、E12 |
| C6 | E9c |
| C7 | E9a、E10b、E10c |
| C8 | E7b（損壞的 pending 檔案） |
| C9 | E6a |
| C10 | E2b、E11 |
| C11 | E3 |
| C12 | E8b |
| C14 | E2、E2b |
| C15 | E7b、E8a、E9c、E13 |
| C16 | E9c |
| C17 | E5、E10a、E11 |
| C19 | E10c |
| C20 | E4 |
| C21 | E7b（track 歸屬與認領資格） |
| C22 | E9c（DB 無法使用時的記帳） |

- [ ] **Step 25：commit**

```bash
git add docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
git commit -m "Specify the cross-process sync protocol in spec v3.7" -m "Launchers no longer run the sync core; pending-work file protocol, DB state classification, claim matrix, outcome rules, heartbeat, backoff constants and the read-only probe contract are now specified (Plan 2b contracts C1-C22, mailroom msg 1001-1012)."
```

### Task 1：狀態檔原語、status 與退避

**Files:**
- Create: `src/agent_context/runtime/__init__.py`、`src/agent_context/runtime/statefiles.py`、`src/agent_context/runtime/status.py`
- Create: `tests/runtime/conftest.py`
- Test: `tests/runtime/test_statefiles.py`、`tests/runtime/test_status.py`、`tests/runtime/test_runtime_import_layering.py`

**Interfaces:**
- Produces:
  - `Clock`（`now() -> datetime`，UTC aware）、`SYSTEM_CLOCK`；`require_utc`／`format_utc`（寫入端：遇到 naive datetime 一律 `ValueError`，不會當成本機時間轉換，C17）與 `parse_utc`（讀取端：naive 或超出範圍一律 `ValueError`）。
  - `StateLayout(root)`：`writer_lock`、`wake_lock`、`wake_token`、`status`、`dirty_dir`、`requests_pending_dir`、`processing_dir`、`logs_dir`；`StateLayout.for_config(config)`（`writer_lock` 與 Plan 2a `sync._writer_lock_path` 相同，由測試固定）；`ensure_dirs()`（只有 launcher 與 writer 呼叫）。
  - `atomic_write_bytes`、`atomic_write_json`（覆蓋）、`link_new`（不覆蓋，已存在回 `False`）、`fsync_dir`、`synced_dirs`（批次操作的目錄 `fsync`，見下）、`list_entries`（排序、忽略 `.tmp-*`、目錄不存在回空）。
  - `TrackName`、`TrackOutcome`、`TrackState`（含 `TrackState.initial()`）、`StatusFile`（含 `StatusFile.initial()`）、`StatusCorruptError`、`read_status`、`write_status`。
  - 常數 `BASE_DELAY_SECONDS = 30`、`MAX_DELAY_SECONDS = 1800`、`HEARTBEAT_INTERVAL_SECONDS = 5`、`HEARTBEAT_STALE_SECONDS = 60`；`backoff_delay(n)`（飽和）、`is_due(track, now)`、`record_track_outcome(track, name, outcome, *, now)`。
- 設計要點：
  - `status.py` 不 import `store.sync`；`TrackOutcome` 是 runtime 自己的快照，由 Part B 的 coordinator 轉換。
  - 部分範圍的 `full_sync` 成功原樣回傳同一個 `TrackState` 物件（測試以 `is` 斷言）；`consecutive_failures` 運算有界：被更新且失敗的 track 上限為 1,000,000，未更新的 track 原樣保留（C7）；讀入時接受任何整數（含負數與極大值），因此損壞檔不會造成溢位或 crash。
  - 時間戳：寫入端 `format_utc`／`require_utc` 拒絕 naive datetime（`astimezone()` 會把它當成本機時間，在 `TZ=Asia/Taipei` 下 `datetime(2026,1,1)` 會變成 `2025-12-31T16:00:00+00:00`）。測試用 `taipei_tz` fixture 把本機時區設成 Asia/Taipei，涵蓋 status、marker、request、token 四種寫入者。
  - 目錄 `fsync`：`synced_dirs()` 讓呼叫端在動手之前先登記會被改動的目錄，離開時（成功或失敗都一樣）逐一 `fsync`；失敗時原本的錯誤優先，`fsync` 自己的錯誤不會蓋掉它。`atomic_write_bytes`、`link_new`（包含檔名衝突回 `False` 的路徑）都走這個機制。測試的 `fsync_log` fixture 記錄每次 `statefiles.fsync_dir` 的目錄，供失敗路徑的計數斷言。
  - `read_status` 對 `running` 卻沒有 `heartbeat_at`、未知的 `last_result`、naive 時間戳一律視為損壞。

- [ ] **Step 1：寫測試與 fixtures**

建立 `tests/runtime/conftest.py`（本 Task 只放通用 fixture，包含 `taipei_tz` 與 `fsync_log`；Task 3 再加 `make_db`）：

```python
"""Shared fixtures for the runtime package tests. Everything lives under tmp_path; nothing
here reads the user's real config, home directory or agent-context state."""
from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_context.config.models import AppConfig, LocalConfig, Overrides, WakeSettings
from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import StateLayout

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)

    def set(self, value: datetime) -> None:
        self._now = value


@pytest.fixture
def taipei_tz():
    """Run with the machine-local zone set to Asia/Taipei (UTC+8), so a naive datetime that
    is wrongly read as local time shifts by 8 hours instead of silently matching UTC."""
    patch = pytest.MonkeyPatch()
    patch.setenv("TZ", "Asia/Taipei")
    time.tzset()
    try:
        yield
    finally:
        patch.undo()
        time.tzset()


@pytest.fixture
def fsync_log(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every directory passed to statefiles.fsync_dir, in order. The runtime package fsyncs
    directories only through that function."""
    log: list[Path] = []
    real = statefiles.fsync_dir

    def recording(directory: Path) -> None:
        log.append(Path(directory))
        real(directory)

    monkeypatch.setattr(statefiles, "fsync_dir", recording)
    return log


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def layout(tmp_path: Path) -> StateLayout:
    state = StateLayout(tmp_path / "state")
    state.ensure_dirs()
    return state


@pytest.fixture
def runtime_config(tmp_path: Path) -> AppConfig:
    local = LocalConfig(
        roots=(), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


@pytest.fixture
def repo_src() -> Path:
    # tests/runtime/conftest.py -> tests/runtime -> tests -> repo root -> src
    return Path(__file__).resolve().parent.parent.parent / "src"


@pytest.fixture
def child_env(repo_src: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    return env


@pytest.fixture
def dir_snapshot() -> Callable[[Path], dict[str, tuple[str, int] | None]]:
    """Maps every path under a directory to (sha256, mtime_ns); directories map to None.
    A missing directory is an empty snapshot, so 'did not create anything' is comparable."""

    def snapshot(root: Path) -> dict[str, tuple[str, int] | None]:
        result: dict[str, tuple[str, int] | None] = {}
        if not root.exists():
            return result
        for path in sorted(root.rglob("*")):
            key = str(path.relative_to(root))
            if path.is_dir():
                result[key] = None
            else:
                result[key] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        return result

    return snapshot
```

建立 `tests/runtime/test_statefiles.py`：

```python
import os
import stat
from collections import Counter
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import (
    SYSTEM_CLOCK,
    StateLayout,
    atomic_write_bytes,
    atomic_write_json,
    format_utc,
    link_new,
    list_entries,
    parse_utc,
    require_utc,
    synced_dirs,
)
from agent_context.store import sync


def test_layout_paths_follow_the_documented_state_dir_layout(tmp_path):
    layout = StateLayout(tmp_path / "state")
    root = tmp_path / "state"
    assert layout.writer_lock == root / "writer.lock"
    assert layout.wake_lock == root / "wake.lock"
    assert layout.wake_token == root / "wake.token"
    assert layout.status == root / "status.json"
    assert layout.dirty_dir == root / "dirty"
    assert layout.requests_pending_dir == root / "requests" / "pending"
    assert layout.processing_dir == root / "processing"
    assert layout.logs_dir == root / "logs"


def test_layout_writer_lock_is_the_path_plan_2a_locks(runtime_config):
    layout = StateLayout.for_config(runtime_config)
    assert layout.root == runtime_config.local.state_dir
    assert layout.writer_lock == sync._writer_lock_path(runtime_config)


def test_ensure_dirs_creates_every_directory_and_is_idempotent(tmp_path):
    layout = StateLayout(tmp_path / "state")
    layout.ensure_dirs()
    layout.ensure_dirs()
    for directory in (layout.dirty_dir, layout.requests_pending_dir, layout.processing_dir, layout.logs_dir):
        assert directory.is_dir()


def test_reading_helpers_do_not_create_the_state_dir(tmp_path):
    layout = StateLayout(tmp_path / "state")
    assert list_entries(layout.dirty_dir) == []
    assert not layout.root.exists()


def test_atomic_write_bytes_creates_then_replaces_without_leftovers(tmp_path):
    target = tmp_path / "file.bin"
    atomic_write_bytes(target, b"one")
    assert target.read_bytes() == b"one"
    atomic_write_bytes(target, b"two")
    assert target.read_bytes() == b"two"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]


def test_atomic_write_bytes_failure_keeps_the_old_file_and_removes_the_temp_file(tmp_path, monkeypatch, fsync_log):
    target = tmp_path / "file.bin"
    atomic_write_bytes(target, b"old")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(statefiles.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(target, b"new")
    monkeypatch.undo()
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]
    assert fsync_log[-1:] == [tmp_path]


def test_atomic_write_json_round_trips_unicode(tmp_path):
    target = tmp_path / "file.json"
    atomic_write_json(target, {"b": 1, "a": "文件"})
    assert target.read_text(encoding="utf-8") == '{"a": "文件", "b": 1}'


def test_atomic_write_syncs_the_file_before_the_directory(tmp_path, monkeypatch):
    synced_directory_flags = []
    real_fsync = os.fsync

    def recording_fsync(fd):
        synced_directory_flags.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        real_fsync(fd)

    monkeypatch.setattr(statefiles.os, "fsync", recording_fsync)
    atomic_write_bytes(tmp_path / "file.bin", b"data")
    monkeypatch.undo()
    assert synced_directory_flags == [False, True]


def test_link_new_publishes_once_and_never_overwrites(tmp_path):
    target = tmp_path / "request.yaml"
    assert link_new(target, b"first") is True
    assert link_new(target, b"second") is False
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["request.yaml"]


def test_link_new_syncs_the_directory_whether_or_not_it_published(tmp_path, fsync_log):
    target = tmp_path / "request.yaml"
    assert link_new(target, b"first") is True
    assert fsync_log == [tmp_path]
    fsync_log.clear()
    assert link_new(target, b"second") is False
    assert fsync_log == [tmp_path]
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["request.yaml"]


def test_link_new_syncs_the_directory_when_linking_fails_for_another_reason(tmp_path, fsync_log, monkeypatch):
    def broken_link(src, dst):
        raise PermissionError("no links here")

    monkeypatch.setattr(statefiles.os, "link", broken_link)
    with pytest.raises(PermissionError, match="no links here"):
        link_new(tmp_path / "request.yaml", b"data")
    monkeypatch.undo()
    assert fsync_log == [tmp_path]
    assert list(tmp_path.iterdir()) == []


def test_a_failing_directory_sync_never_hides_the_original_error(tmp_path, monkeypatch):
    def broken_link(src, dst):
        raise PermissionError("no links here")

    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles.os, "link", broken_link)
    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(PermissionError, match="no links here"):
        link_new(tmp_path / "request.yaml", b"data")


def test_a_failing_directory_sync_is_reported_when_nothing_else_failed(tmp_path, monkeypatch):
    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(OSError, match="fsync failed"):
        atomic_write_bytes(tmp_path / "file.bin", b"data")


def test_list_entries_sorts_and_ignores_temp_files(tmp_path):
    for name in ("b.json", "a.json", ".tmp-a.json-1234", "c.json"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in list_entries(tmp_path)] == ["a.json", "b.json", "c.json"]


def test_parse_utc_accepts_aware_values_and_normalizes_to_utc():
    parsed = parse_utc("2026-10-08T08:00:00+08:00")
    assert parsed == datetime(2026, 10, 8, 0, 0, tzinfo=timezone.utc)
    assert parsed.utcoffset() == timedelta(0)
    assert parse_utc("2026-10-08T00:00:00Z") == datetime(2026, 10, 8, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", ["2026-10-08T00:00:00", "not a time", "", None, 12, "9999-12-31T23:59:59-05:00"])
def test_parse_utc_rejects_naive_garbage_non_strings_and_out_of_range(bad):
    with pytest.raises(ValueError):
        parse_utc(bad)


def test_format_utc_round_trips_through_parse_utc():
    value = datetime(2026, 10, 8, 1, 2, 3, 456789, tzinfo=timezone.utc)
    assert parse_utc(format_utc(value)) == value


def test_system_clock_is_utc_aware():
    now = SYSTEM_CLOCK.now()
    assert now.utcoffset() == timedelta(0)


def test_synced_dirs_counts_each_directory_exactly_once(tmp_path, fsync_log):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    with synced_dirs() as touched:
        touched.update((first, second, first))
    assert Counter(fsync_log) == Counter({first: 1, second: 1})
    fsync_log.clear()
    with pytest.raises(RuntimeError):
        with synced_dirs() as touched:
            touched.update((first, second))
            raise RuntimeError("mid-batch")
    assert Counter(fsync_log) == Counter({first: 1, second: 1})


def test_format_utc_refuses_a_naive_datetime_instead_of_reading_it_as_local_time():
    with pytest.raises(ValueError):
        format_utc(datetime(2026, 1, 1))


def test_format_utc_refuses_a_tzinfo_that_reports_no_offset():
    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

        def dst(self, dt):
            return None

    with pytest.raises(ValueError):
        format_utc(datetime(2026, 1, 1, tzinfo=NoOffset()))


def test_utc_handling_does_not_depend_on_the_machine_local_zone(taipei_tz):
    naive = datetime(2026, 1, 1)
    assert naive.astimezone(timezone.utc) == datetime(2025, 12, 31, 16, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        format_utc(naive)
    with pytest.raises(ValueError):
        require_utc(naive)
    assert format_utc(datetime(2026, 1, 1, tzinfo=timezone.utc)) == "2026-01-01T00:00:00+00:00"
    assert format_utc(datetime(2026, 1, 1, 8, tzinfo=timezone(timedelta(hours=8)))) == "2026-01-01T00:00:00+00:00"
```

建立 `tests/runtime/test_status.py`：

```python
import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent_context.runtime.status import (
    BASE_DELAY_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_STALE_SECONDS,
    MAX_DELAY_SECONDS,
    StatusCorruptError,
    StatusFile,
    TrackOutcome,
    TrackState,
    backoff_delay,
    is_due,
    read_status,
    record_track_outcome,
    write_status,
)
from agent_context.runtime.statefiles import StateLayout

NOW = datetime(2026, 10, 8, 12, 0, 0, tzinfo=timezone.utc)


def _outcome(result, *, full_scope=True, reason=None, message=None, sources=()):
    return TrackOutcome(result=result, reason_code=reason, message=message, failed_sources=tuple(sources), full_scope=full_scope)


def _failing_track(failures, *, retry_in=100):
    return TrackState("failed", failures, NOW + timedelta(seconds=retry_in), "transaction_failed", "boom", ("src",))


def test_constants_match_the_ruled_contract():
    assert (BASE_DELAY_SECONDS, MAX_DELAY_SECONDS) == (30, 1800)
    assert (HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_STALE_SECONDS) == (5, 60)


@pytest.mark.parametrize(
    ("failures", "seconds"),
    [(0, 0), (-3, 0), (1, 30), (2, 60), (3, 120), (6, 960), (7, 1800), (8, 1800), (10**18, 1800), (-(10**18), 0)],
)
def test_backoff_delay_doubles_then_saturates_without_overflow(failures, seconds):
    assert backoff_delay(failures) == timedelta(seconds=seconds)


@given(st.integers(min_value=-(10**30), max_value=10**30), st.integers(min_value=0, max_value=10**6))
def test_backoff_delay_is_monotonic_and_bounded(n, extra):
    assert timedelta(0) <= backoff_delay(n) <= timedelta(seconds=MAX_DELAY_SECONDS)
    assert backoff_delay(n) <= backoff_delay(n + extra)


@pytest.mark.parametrize("result", ["partial", "failed"])
@pytest.mark.parametrize("name", ["full_sync", "incremental"])
def test_failure_increments_once_and_schedules_the_backoff(name, result):
    updated = record_track_outcome(
        _failing_track(2), name, _outcome(result, reason="incomplete_run", message="m", sources=("a", "b")), now=NOW,
    )
    assert updated.last_result == result
    assert updated.consecutive_failures == 3
    assert updated.next_retry_after == NOW + timedelta(seconds=120)
    assert (updated.last_reason_code, updated.last_message, updated.failed_sources) == ("incomplete_run", "m", ("a", "b"))


def test_first_failure_starts_the_count_at_one():
    updated = record_track_outcome(TrackState.initial(), "incremental", _outcome("failed", reason="transaction_failed"), now=NOW)
    assert (updated.consecutive_failures, updated.next_retry_after) == (1, NOW + timedelta(seconds=30))


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_full_scope_full_sync_success_clears_the_failure_state(result):
    updated = record_track_outcome(_failing_track(4), "full_sync", _outcome(result), now=NOW)
    assert updated == TrackState(result, 0, None, None, None, ())


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_partial_scope_full_sync_success_leaves_every_field_untouched(result):
    before = _failing_track(4)
    assert record_track_outcome(before, "full_sync", _outcome(result, full_scope=False), now=NOW) is before


@pytest.mark.parametrize("result", ["partial", "failed"])
def test_partial_scope_full_sync_failure_still_counts(result):
    updated = record_track_outcome(TrackState.initial(), "full_sync", _outcome(result, full_scope=False), now=NOW)
    assert updated.consecutive_failures == 1


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_incremental_success_clears_its_own_failure_state_regardless_of_scope(result):
    updated = record_track_outcome(_failing_track(3), "incremental", _outcome(result, full_scope=False), now=NOW)
    assert updated == TrackState(result, 0, None, None, None, ())


def test_incremental_success_does_not_touch_the_full_sync_track():
    status = dataclasses.replace(StatusFile.initial(), full_sync=_failing_track(3), incremental=_failing_track(2))
    cleared = record_track_outcome(status.incremental, "incremental", _outcome("succeeded", full_scope=False), now=NOW)
    updated = dataclasses.replace(status, incremental=cleared)
    assert updated.full_sync == status.full_sync
    assert updated.incremental.consecutive_failures == 0


def test_a_success_between_two_failures_restarts_the_count():
    track = record_track_outcome(TrackState.initial(), "incremental", _outcome("failed"), now=NOW)
    track = record_track_outcome(track, "incremental", _outcome("failed"), now=NOW)
    assert track.consecutive_failures == 2
    track = record_track_outcome(track, "incremental", _outcome("succeeded"), now=NOW)
    track = record_track_outcome(track, "incremental", _outcome("failed"), now=NOW)
    assert track.consecutive_failures == 1


@pytest.mark.parametrize("before", [-5, 0, 10**30])
def test_one_call_never_adds_more_than_one_failure_and_stays_bounded(before):
    updated = record_track_outcome(_failing_track(before), "full_sync", _outcome("failed"), now=NOW)
    assert updated.consecutive_failures == min(max(before, 0) + 1, 1_000_000)
    assert updated.next_retry_after is not None
    assert updated.next_retry_after - NOW <= timedelta(seconds=MAX_DELAY_SECONDS)


def test_record_track_outcome_rejects_an_unknown_track():
    with pytest.raises(ValueError):
        record_track_outcome(TrackState.initial(), "other", _outcome("failed"), now=NOW)  # type: ignore[arg-type]


def _track_due_at(offset_seconds):
    return TrackState("failed", 1, NOW + timedelta(seconds=offset_seconds), None, None, ())


def test_is_due_without_a_deadline():
    assert is_due(TrackState.initial(), NOW)


@pytest.mark.parametrize(
    ("offset", "expected"),
    [(-60, True), (0, True), (1, False), (MAX_DELAY_SECONDS - 1, False), (MAX_DELAY_SECONDS, False), (MAX_DELAY_SECONDS + 1, True), (10**8, True)],
)
def test_is_due_boundaries_including_a_deadline_too_far_in_the_future(offset, expected):
    assert is_due(_track_due_at(offset), NOW) is expected


def test_is_due_exactly_at_the_cap_is_not_due_but_one_microsecond_later_is():
    track = TrackState("failed", 1, NOW + timedelta(seconds=MAX_DELAY_SECONDS, microseconds=1), None, None, ())
    assert is_due(track, NOW) is True
    assert is_due(dataclasses.replace(track, next_retry_after=NOW + timedelta(seconds=MAX_DELAY_SECONDS)), NOW) is False


def test_is_due_never_changes_the_failure_count_for_a_future_timestamp():
    track = _track_due_at(10**8)
    is_due(track, NOW)
    assert track.consecutive_failures == 1


def test_status_round_trips_through_the_file(layout):
    status = StatusFile(
        run_id="r1", state="running", operation="reconcile", started_at=NOW, heartbeat_at=NOW + timedelta(seconds=5),
        status_generation=7, full_sync=_failing_track(2), incremental=TrackState("succeeded", 0, None, None, None, ()),
    )
    write_status(layout, status)
    assert read_status(layout) == status
    assert [p.name for p in layout.root.iterdir() if p.is_file()] == ["status.json"]


def test_read_status_returns_none_when_the_file_does_not_exist(tmp_path):
    layout = StateLayout(tmp_path / "state")
    assert read_status(layout) is None
    assert not layout.root.exists()


def test_initial_status_is_idle_with_empty_tracks():
    initial = StatusFile.initial()
    assert (initial.state, initial.status_generation, initial.run_id) == ("idle", 0, None)
    assert initial.full_sync == initial.incremental == TrackState.initial()


def _valid_payload():
    track = {
        "last_result": None, "consecutive_failures": 0, "next_retry_after": None,
        "last_reason_code": None, "last_message": None, "failed_sources": [],
    }
    return {
        "run_id": None, "state": "idle", "operation": None, "started_at": None, "heartbeat_at": None,
        "status_generation": 0, "full_sync": dict(track), "incremental": dict(track),
    }


def _with(**changes):
    payload = _valid_payload()
    payload.update(changes)
    return payload


def _track_with(**changes):
    track = dict(_valid_payload()["full_sync"])
    track.update(changes)
    return track


def test_a_valid_hand_written_payload_is_accepted(layout):
    layout.status.write_text(json.dumps(_valid_payload()), encoding="utf-8")
    assert read_status(layout) == StatusFile.initial()


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b'{"run_id": null, "state": "idle"',
        b"[]",
        b"null",
        b"\xff\xfe not utf-8",
    ],
)
def test_unparseable_files_are_corrupt(layout, raw):
    layout.status.write_bytes(raw)
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def _payloads_that_must_be_corrupt():
    missing_track = _valid_payload()
    del missing_track["full_sync"]
    missing_field = _valid_payload()
    del missing_field["incremental"]["consecutive_failures"]
    return {
        "missing top-level key": missing_track,
        "missing track field": missing_field,
        "unknown state": _with(state="paused"),
        "failures as string": _with(full_sync=_track_with(consecutive_failures="3")),
        "failures as bool": _with(full_sync=_track_with(consecutive_failures=True)),
        "generation as float": _with(status_generation=1.5),
        "naive heartbeat": _with(state="running", heartbeat_at="2026-10-08T00:00:00"),
        "naive retry deadline": _with(full_sync=_track_with(next_retry_after="2026-10-08T00:00:00")),
        "unparseable timestamp": _with(started_at="yesterday"),
        "unknown last_result": _with(full_sync=_track_with(last_result="exploded")),
        "sources not a list": _with(full_sync=_track_with(failed_sources="a")),
        "sources with non-string": _with(full_sync=_track_with(failed_sources=[1])),
        "running without heartbeat": _with(state="running"),
        "run_id as number": _with(run_id=5),
    }


@pytest.mark.parametrize("case", sorted(_payloads_that_must_be_corrupt()))
def test_structurally_invalid_status_is_corrupt(layout, case):
    layout.status.write_text(json.dumps(_payloads_that_must_be_corrupt()[case]), encoding="utf-8")
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def test_a_directory_in_place_of_the_file_is_corrupt_not_a_crash(layout):
    layout.status.mkdir()
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def test_extreme_integers_are_readable_and_stay_bounded(layout):
    layout.status.write_text(
        json.dumps(_with(full_sync=_track_with(consecutive_failures=10**30), incremental=_track_with(consecutive_failures=-7))),
        encoding="utf-8",
    )
    status = read_status(layout)
    assert status.full_sync.consecutive_failures == 10**30
    assert backoff_delay(status.full_sync.consecutive_failures) == timedelta(seconds=MAX_DELAY_SECONDS)
    assert backoff_delay(status.incremental.consecutive_failures) == timedelta(0)


@pytest.mark.parametrize("field", ["started_at", "heartbeat_at"])
def test_write_status_refuses_a_naive_timestamp_even_when_the_local_zone_is_not_utc(layout, taipei_tz, field):
    status = dataclasses.replace(StatusFile.initial(), **{field: datetime(2026, 10, 8)})
    with pytest.raises(ValueError):
        write_status(layout, status)
    assert not layout.status.exists()


def test_write_status_refuses_a_naive_retry_deadline_in_a_track(layout, taipei_tz):
    track = TrackState("failed", 1, datetime(2026, 10, 8), None, None, ())
    with pytest.raises(ValueError):
        write_status(layout, dataclasses.replace(StatusFile.initial(), full_sync=track))
    assert not layout.status.exists()


def test_aware_timestamps_round_trip_unchanged_under_a_non_utc_local_zone(layout, taipei_tz):
    status = dataclasses.replace(StatusFile.initial(), started_at=NOW, heartbeat_at=NOW, state="running")
    write_status(layout, status)
    assert '"started_at": "2026-10-08T12:00:00+00:00"' in layout.status.read_text(encoding="utf-8")
    assert read_status(layout) == status
```

建立 `tests/runtime/test_runtime_import_layering.py`（每個模組在獨立的子程序 import，違規時直接指出是哪個模組；後續 Task 擴充 `LAYERED_MODULES`）：

```python
"""The state-file layer must stay importable from a hook path without pulling in the sync
core (spec 6.2 step 2). Each module is imported in a fresh interpreter so a violation names
the module that caused it."""
import subprocess
import sys

import pytest

FORBIDDEN = ("agent_context.store.sync", "agent_context.pipeline", "agent_context.adapters")

LAYERED_MODULES = [
    "agent_context.runtime.statefiles",
    "agent_context.runtime.status",
]

_PROBE = """
import importlib, json, sys
importlib.import_module(sys.argv[1])
forbidden = sys.argv[2:]
loaded = sorted(
    name for name in sys.modules
    if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
)
print(json.dumps(loaded))
"""


@pytest.mark.parametrize("module", LAYERED_MODULES)
def test_module_does_not_load_the_sync_core(module, child_env):
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, module, *FORBIDDEN],
        env=child_env, capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

實際輸出（節錄）：

```text
ImportError while loading conftest '/private/tmp/plan2b-parta-verify/tests/runtime/conftest.py'.
tests/runtime/conftest.py:15: in <module>
    from agent_context.runtime import statefiles
E   ModuleNotFoundError: No module named 'agent_context.runtime'
```

- [ ] **Step 3：實作 `runtime/__init__.py` 與 `statefiles.py`**

`src/agent_context/runtime/__init__.py`：

```python
"""Cross-process sync protocol (spec 6.3, 6.4, 6.7, 6.8): state files, status, pending work,
observed state and wake tokens. Nothing here imports the sync core, the pipeline or the
adapters, so a hook-path launcher can import it cheaply."""
```

`src/agent_context/runtime/statefiles.py`：

```python
"""Durable state-file primitives shared by the whole runtime package (spec 6.3, 6.7).

Every write goes temp file in the same directory -> fsync -> rename (overwrite) or link
(no overwrite) -> fsync of the directory, so a reader only ever sees a complete file and a
crash leaves at most a `.tmp-*` leftover, which list_entries() never reports.
"""
from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

TMP_PREFIX = ".tmp-"


class Clock(Protocol):
    def now(self) -> datetime: ...


class _SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


SYSTEM_CLOCK: Clock = _SystemClock()


def require_utc(value: datetime) -> datetime:
    """Normalize an aware datetime to UTC. A naive one is refused: astimezone() would read it
    as machine-local time and silently shift every timestamp we persist."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"naive datetime {value!r} cannot be written to a state file")
    return value.astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    return require_utc(value).isoformat()


def parse_utc(value: object) -> datetime:
    """Strict reader for every timestamp in a state file (C17): a string that carries a UTC
    offset. A naive value is rejected rather than guessed at, because the writer always
    emits an aware one, so a naive value means the file is damaged or foreign."""
    if not isinstance(value, str):
        raise ValueError(f"timestamp must be a string, got {type(value).__name__}")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"timestamp {value!r} has no UTC offset")
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError(f"timestamp {value!r} is out of range") from exc


@dataclass(frozen=True)
class StateLayout:
    root: Path

    @classmethod
    def for_config(cls, config: AppConfig) -> StateLayout:
        return cls(config.local.state_dir)

    @property
    def writer_lock(self) -> Path:
        return self.root / "writer.lock"

    @property
    def wake_lock(self) -> Path:
        return self.root / "wake.lock"

    @property
    def wake_token(self) -> Path:
        return self.root / "wake.token"

    @property
    def status(self) -> Path:
        return self.root / "status.json"

    @property
    def dirty_dir(self) -> Path:
        return self.root / "dirty"

    @property
    def requests_pending_dir(self) -> Path:
        return self.root / "requests" / "pending"

    @property
    def processing_dir(self) -> Path:
        return self.root / "processing"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    def ensure_dirs(self) -> None:
        for directory in (self.dirty_dir, self.requests_pending_dir, self.processing_dir, self.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)


def fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def synced_dirs() -> Iterator[set[Path]]:
    """Batch of directory mutations: callers add every directory BEFORE touching it, and all
    of them are fsynced on exit, failure included, so entries already created, renamed or
    removed before a mid-batch error are durable. The original error always wins over an
    fsync error raised while unwinding."""
    touched: set[Path] = set()
    try:
        yield touched
    except BaseException:
        for directory in sorted(touched):
            try:
                fsync_dir(directory)
            except OSError:
                pass
        raise
    first_error: OSError | None = None
    for directory in sorted(touched):
        try:
            fsync_dir(directory)
        except OSError as exc:
            first_error = first_error or exc
    if first_error is not None:
        raise first_error


def _write_temp(path: Path, data: bytes) -> Path:
    temp = path.with_name(f"{TMP_PREFIX}{path.name}-{secrets.token_hex(8)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def atomic_write_bytes(path: Path, data: bytes) -> None:
    with synced_dirs() as touched:
        touched.add(path.parent)
        temp = _write_temp(path, data)
        try:
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise


def atomic_write_json(path: Path, obj: object) -> None:
    atomic_write_bytes(path, json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def link_new(path: Path, data: bytes) -> bool:
    """Publish `data` at `path` only if nothing is there yet. Returns False, leaving the
    existing file untouched, when `path` already exists. The directory is synced either way:
    the temporary entry was created and removed in it."""
    with synced_dirs() as touched:
        touched.add(path.parent)
        temp = _write_temp(path, data)
        try:
            os.link(temp, path)
        except FileExistsError:
            return False
        finally:
            temp.unlink(missing_ok=True)
    return True


def list_entries(directory: Path) -> list[Path]:
    try:
        entries = [entry for entry in directory.iterdir() if not entry.name.startswith(TMP_PREFIX)]
    except FileNotFoundError:
        return []
    return sorted(entries)
```

- [ ] **Step 4：執行 statefiles 與分層測試，確認只剩 status 失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_statefiles.py tests/runtime/test_runtime_import_layering.py -q -W error
```

預期：`test_statefiles.py` 全過、`test_module_does_not_load_the_sync_core[agent_context.runtime.status]` 失敗（status 尚未實作）。實際輸出結尾：

```text
=========================== short test summary info ============================
FAILED tests/runtime/test_runtime_import_layering.py::test_module_does_not_load_the_sync_core[agent_context.runtime.status]
1 failed, 28 passed in 0.89s
```

- [ ] **Step 5：實作 `status.py`**

`src/agent_context/runtime/status.py`：

```python
"""status.json: the only home of the full_sync / incremental track state (spec 6.6-6.8).

TrackOutcome is this package's own snapshot of a run's result, so this module never imports
the sync core; the coordinator converts a RunResult into one.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from agent_context.runtime.statefiles import (
    StateLayout,
    atomic_write_json,
    format_utc,
    parse_utc,
)

TrackName = Literal["full_sync", "incremental"]
TrackResult = Literal["succeeded", "completed_with_errors", "partial", "failed"]

BASE_DELAY_SECONDS = 30
MAX_DELAY_SECONDS = 1800
HEARTBEAT_INTERVAL_SECONDS = 5
HEARTBEAT_STALE_SECONDS = 60

# A damaged status.json can carry any integer; keep the stored counter small enough that
# nothing downstream ever does arithmetic on an absurd value.
_MAX_FAILURE_COUNT = 1_000_000
_RESULTS = ("succeeded", "completed_with_errors", "partial", "failed")


@dataclass(frozen=True)
class TrackOutcome:
    result: TrackResult
    reason_code: str | None
    message: str | None
    failed_sources: tuple[str, ...]
    full_scope: bool


@dataclass(frozen=True)
class TrackState:
    last_result: str | None
    consecutive_failures: int
    next_retry_after: datetime | None
    last_reason_code: str | None
    last_message: str | None
    failed_sources: tuple[str, ...]

    @classmethod
    def initial(cls) -> TrackState:
        return cls(None, 0, None, None, None, ())


@dataclass(frozen=True)
class StatusFile:
    run_id: str | None
    state: Literal["idle", "running"]
    operation: str | None
    started_at: datetime | None
    heartbeat_at: datetime | None
    status_generation: int
    full_sync: TrackState
    incremental: TrackState

    @classmethod
    def initial(cls) -> StatusFile:
        return cls(None, "idle", None, None, None, 0, TrackState.initial(), TrackState.initial())


class StatusCorruptError(ValueError):
    """status.json exists but cannot be trusted (spec 6.7: observed as failed/status_corrupt)."""


def backoff_delay(consecutive_failures: int) -> timedelta:
    if consecutive_failures <= 0:
        return timedelta(0)
    exponent = consecutive_failures - 1
    # 30 * 2**6 already exceeds the cap; refusing larger exponents keeps a corrupt counter
    # from asking Python to build an enormous integer.
    if exponent >= 63:
        return timedelta(seconds=MAX_DELAY_SECONDS)
    return timedelta(seconds=min(BASE_DELAY_SECONDS * (1 << exponent), MAX_DELAY_SECONDS))


def is_due(track: TrackState, now: datetime) -> bool:
    if track.next_retry_after is None:
        return True
    remaining = track.next_retry_after - now
    if remaining <= timedelta(0):
        return True
    # A deadline further away than any backoff we could have scheduled means the clock moved
    # back or the value is damaged; waiting it out would block the track indefinitely.
    return remaining > timedelta(seconds=MAX_DELAY_SECONDS)


def record_track_outcome(track: TrackState, name: TrackName, outcome: TrackOutcome, *, now: datetime) -> TrackState:
    if name not in ("full_sync", "incremental"):
        raise ValueError(f"unknown track {name!r}")
    if outcome.result in ("succeeded", "completed_with_errors"):
        # A partial-scope reconcile says nothing about the whole index, so it must neither
        # clear nor hide an earlier full_sync failure (spec 6.6).
        if name == "full_sync" and not outcome.full_scope:
            return track
        return TrackState(outcome.result, 0, None, None, None, ())
    failures = min(max(track.consecutive_failures, 0) + 1, _MAX_FAILURE_COUNT)
    return TrackState(
        last_result=outcome.result,
        consecutive_failures=failures,
        next_retry_after=now + backoff_delay(failures),
        last_reason_code=outcome.reason_code,
        last_message=outcome.message,
        failed_sources=outcome.failed_sources,
    )


def _track_to_dict(track: TrackState) -> dict[str, object]:
    return {
        "last_result": track.last_result,
        "consecutive_failures": track.consecutive_failures,
        "next_retry_after": None if track.next_retry_after is None else format_utc(track.next_retry_after),
        "last_reason_code": track.last_reason_code,
        "last_message": track.last_message,
        "failed_sources": list(track.failed_sources),
    }


def _status_to_dict(status: StatusFile) -> dict[str, object]:
    return {
        "run_id": status.run_id,
        "state": status.state,
        "operation": status.operation,
        "started_at": None if status.started_at is None else format_utc(status.started_at),
        "heartbeat_at": None if status.heartbeat_at is None else format_utc(status.heartbeat_at),
        "status_generation": status.status_generation,
        "full_sync": _track_to_dict(status.full_sync),
        "incremental": _track_to_dict(status.incremental),
    }


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"expected an integer, got {value!r}")
    return value


def _opt_str(value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"expected a string or null, got {value!r}")
    return value


def _opt_time(value: object) -> datetime | None:
    return None if value is None else parse_utc(value)


def _track_from_dict(data: object) -> TrackState:
    if not isinstance(data, dict):
        raise ValueError("track must be an object")
    last_result = _opt_str(data["last_result"])
    if last_result is not None and last_result not in _RESULTS:
        raise ValueError(f"unknown last_result {last_result!r}")
    sources = data["failed_sources"]
    if not isinstance(sources, list) or not all(isinstance(item, str) for item in sources):
        raise ValueError("failed_sources must be a list of strings")
    return TrackState(
        last_result=last_result,
        consecutive_failures=_int(data["consecutive_failures"]),
        next_retry_after=_opt_time(data["next_retry_after"]),
        last_reason_code=_opt_str(data["last_reason_code"]),
        last_message=_opt_str(data["last_message"]),
        failed_sources=tuple(sources),
    )


def _status_from_dict(data: object) -> StatusFile:
    if not isinstance(data, dict):
        raise ValueError("status must be an object")
    state = data["state"]
    if state not in ("idle", "running"):
        raise ValueError(f"unknown state {state!r}")
    status = StatusFile(
        run_id=_opt_str(data["run_id"]),
        state=state,
        operation=_opt_str(data["operation"]),
        started_at=_opt_time(data["started_at"]),
        heartbeat_at=_opt_time(data["heartbeat_at"]),
        status_generation=_int(data["status_generation"]),
        full_sync=_track_from_dict(data["full_sync"]),
        incremental=_track_from_dict(data["incremental"]),
    )
    if status.state == "running" and status.heartbeat_at is None:
        raise ValueError("a running status must carry heartbeat_at")
    return status


def read_status(layout: StateLayout) -> StatusFile | None:
    try:
        raw = layout.status.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StatusCorruptError(f"cannot read {layout.status}: {exc}") from exc
    try:
        return _status_from_dict(json.loads(raw))
    except (ValueError, KeyError, RecursionError) as exc:
        raise StatusCorruptError(f"cannot parse {layout.status}: {exc!r}") from exc


def write_status(layout: StateLayout, status: StatusFile) -> None:
    atomic_write_json(layout.status, _status_to_dict(status))
```

- [ ] **Step 6：執行 runtime 測試與全套測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

預期：`99 passed`（`test_statefiles.py` 27、`test_status.py` 70、分層測試 2）。接著全套：

```bash
.venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```
預期：兩個環境都是 `927 passed`（Plan 2a 結束時的 828 個加上本 Task 累計的新測試），沒有 failed、error 或 warning。

（3.13 的 venv 沒有安裝 `agent_context`，所以用 `PYTHONPATH=src`；3.14 的 `.venv` 是指向本 repo 的 editable install，不需要。）

- [ ] **Step 7：commit**

```bash
git add src/agent_context/runtime/__init__.py src/agent_context/runtime/statefiles.py src/agent_context/runtime/status.py \
  tests/runtime/conftest.py tests/runtime/test_statefiles.py tests/runtime/test_status.py tests/runtime/test_runtime_import_layering.py
git commit -m "Add runtime state-file primitives, status.json and backoff" -m "Atomic write/link/list primitives, StateLayout, and the status.json model with saturating backoff, due checks and the spec 6.6 track transitions. The runtime package must not import the sync core (checked in a subprocess)."
```

### Task 2：pending work 協定

**Files:**
- Create: `src/agent_context/runtime/pending.py`
- Modify: `tests/runtime/test_runtime_import_layering.py`（`LAYERED_MODULES` 加入 `pending`）
- Test: `tests/runtime/test_pending.py`、`tests/runtime/test_pending_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`link_new`、`list_entries`、`fsync_dir`、`parse_utc`、`format_utc`、`Clock`。
- Produces（與骨架相同，另補下列公開細節）：
  - `marker_key`、`PathMarker`、`new_marker(canonical_path, *, reason, tool, clock)`（算出 key 的建構輔助）、`write_marker`（key 與 path 不符或路徑非絕對 → `ValueError`）。
  - `Request`、`create_request`（`rebuild` 必須 `scope: all`、`scope` 與 `sources` 必須一致，否則 `ValueError`）、`new_request_id(clock)`、`new_run_id(clock)`（兩者格式固定為 `YYYYMMDDTHHMMSSffffffZ-<16 位小寫十六進位>`，即 `[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}`，不含連續的 `-`，所以 `--` 可作為 processing 檔名的分隔）。
  - `Claimed`、`ClaimedMarker`、`ClaimedRequest`、`UnknownProcessing`、`RecoveryReport`、`claim`、`MergedRequest`、`merge_claimed`、`synthesize_full_sync`、`Disposition`、`FullSyncVerdict`、`decide`、`apply_dispositions`、`recover_orphans`、`PendingSummary`、`pending_summary`。
- 檔名協定（`pending.py` 模組 docstring 同樣說明）。因為檔名不符的檔案會被忽略，ID 格式就是 wire protocol：正規表示式只用 `[0-9]`（不用會匹配全形或阿拉伯數字的 `\d`），比對一律 `fullmatch`（`$` 會接受結尾多出的換行）；`new_request_id`／`new_run_id` 以 `require_utc` 取時間，naive clock 直接 `ValueError`：`dirty/<64 hex>.json`、`requests/pending/<request_id>.yaml`、`processing/<run_id>--dirty--<key>.json`、`processing/<run_id>--request--<request_id>.yaml`。`dirty/` 與 `requests/pending/` 中檔名不符的檔案不屬於協定，`claim` 與 `pending_summary` 一律忽略；`processing/` 中檔名無法辨識的檔案回報為 `unknown`。
- 目錄 `fsync`：`claim`、`apply_dispositions`、`recover_orphans` 都在動手之前登記要改動的目錄（`synced_dirs`），所以中途某個 rename／unlink 失敗時，已經完成的搬移與刪除仍會 `fsync` 對應目錄，並重新引發原本的錯誤；認領到一半失敗留在 `processing/` 的檔案，由下一個 writer 的 `recover_orphans` 放回。
- 放回 marker 使用 `os.link`（不覆蓋）後刪除 processing 檔：`dirty/` 已有同 key 的 marker 時，舊的那份直接刪除，絕不蓋掉較新的 marker。
- 損壞的 request／marker 的 `created_at`（`pending_summary.oldest_created_at` 與 `ClaimedRequest.request.created_at`）取檔案 mtime。

- [ ] **Step 1：寫測試**

建立 `tests/runtime/test_pending.py`：

```python
import hashlib
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from agent_context.runtime.pending import (
    Claimed,
    ClaimedMarker,
    ClaimedRequest,
    FullSyncVerdict,
    MergedRequest,
    PathMarker,
    Request,
    UnknownProcessing,
    apply_dispositions,
    claim,
    create_request,
    decide,
    marker_key,
    merge_claimed,
    new_marker,
    new_request_id,
    new_run_id,
    pending_summary,
    recover_orphans,
    synthesize_full_sync,
    write_marker,
)
from agent_context.runtime import pending as pending_module
from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import StateLayout, parse_utc

ID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}")


def _marker(layout, clock, name="a.md", *, reason="post_tool_use"):
    marker = new_marker(Path("/work") / name, reason=reason, tool="Write", clock=clock)
    write_marker(layout, marker)
    return marker


def _request(layout, clock, *, operation="reconcile", scope="all", sources=(), reasons=("session_start",)):
    return create_request(layout, operation=operation, scope=scope, sources=sources, reasons=reasons, clock=clock)


def _raw_marker(layout, key, content=b"{not json"):
    path = layout.dirty_dir / f"{key}.json"
    path.write_bytes(content)
    return path


def _raw_request(layout, clock, content=b": : not yaml ["):
    path = layout.requests_pending_dir / f"{new_request_id(clock)}.yaml"
    path.write_bytes(content)
    return path


def _claim(layout, clock, **overrides):
    arguments = dict(
        claim_requests=True, full_scope=True, sources=None, allow_rebuild=True, claim_markers=True, unknown=(),
    )
    arguments.update(overrides)
    return claim(layout, new_run_id(clock), **arguments)


def _names(directory):
    return sorted(p.name for p in directory.iterdir())


def test_marker_key_is_the_sha256_of_the_canonical_path():
    path = Path("/work/專案/a.md")
    assert marker_key(path) == hashlib.sha256(str(path).encode("utf-8")).hexdigest()


def test_write_marker_uses_the_key_as_file_name_and_overwrites_the_same_key(layout, clock):
    first = _marker(layout, clock, reason="first")
    clock.advance(5)
    second = _marker(layout, clock, reason="second")
    assert first.key == second.key
    assert _names(layout.dirty_dir) == [f"{first.key}.json"]
    claimed = _claim(layout, clock)
    assert [m.marker.reason for m in claimed.markers] == ["second"]
    assert claimed.markers[0].marker == second


def test_write_marker_rejects_a_key_that_does_not_belong_to_the_path_or_a_relative_path(layout, clock):
    marker = new_marker(Path("/work/a.md"), reason="r", tool=None, clock=clock)
    with pytest.raises(ValueError):
        write_marker(layout, marker.__class__(marker_key(Path("/work/b.md")), marker.path, "r", None, marker.created_at))
    relative = Path("rel.md")
    with pytest.raises(ValueError):
        write_marker(layout, marker.__class__(marker_key(relative), relative, "r", None, marker.created_at))
    assert _names(layout.dirty_dir) == []


def test_create_request_publishes_a_yaml_file_named_after_its_id(layout, clock):
    request = _request(layout, clock, scope="sources", sources=("b", "a", "a"), reasons=("z", "a", "a"))
    assert ID_PATTERN.fullmatch(request.request_id)
    assert _names(layout.requests_pending_dir) == [f"{request.request_id}.yaml"]
    payload = yaml.safe_load((layout.requests_pending_dir / f"{request.request_id}.yaml").read_text(encoding="utf-8"))
    assert payload == {
        "operation": "reconcile", "scope": "sources", "sources": ["a", "b"], "reasons": ["a", "z"],
        "created_at": "2026-10-08T00:00:00+00:00",
    }
    assert request.sources == ("a", "b") and request.reasons == ("a", "z")


@pytest.mark.parametrize(
    ("operation", "scope", "sources"),
    [("rebuild", "sources", ("a",)), ("reconcile", "sources", ()), ("reconcile", "all", ("a",))],
)
def test_create_request_rejects_inconsistent_scope(layout, clock, operation, scope, sources):
    with pytest.raises(ValueError):
        _request(layout, clock, operation=operation, scope=scope, sources=sources)
    assert _names(layout.requests_pending_dir) == []


def test_request_ids_stay_unique_even_when_the_clock_does_not_move(layout, clock):
    ids = {_request(layout, clock).request_id for _ in range(30)}
    assert len(ids) == 30
    assert len(_names(layout.requests_pending_dir)) == 30


def test_claim_moves_files_into_processing_under_the_run_id(layout, clock):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    claimed = _claim(layout, clock)
    assert _names(layout.dirty_dir) == [] and _names(layout.requests_pending_dir) == []
    assert [m.processing_path.name for m in claimed.markers] == [f"{claimed.run_id}--dirty--{marker.key}.json"]
    assert [r.processing_path.name for r in claimed.requests] == [f"{claimed.run_id}--request--{request.request_id}.yaml"]
    assert claimed.markers[0].marker == marker
    assert claimed.requests[0].request == request and claimed.requests[0].corrupt is False
    assert sorted(_names(layout.processing_dir)) == sorted(p.processing_path.name for p in (*claimed.markers, *claimed.requests))


def _populate_requests(layout, clock):
    return {
        "reconcile_a": _request(layout, clock, scope="sources", sources=("a",)),
        "reconcile_ab": _request(layout, clock, scope="sources", sources=("a", "b")),
        "reconcile_all": _request(layout, clock),
        "rebuild": _request(layout, clock, operation="rebuild"),
        "corrupt": None,
    }


def _claimed_ids(claimed):
    return {c.request.request_id for c in claimed.requests}


def test_partial_scope_claims_only_reconcile_requests_fully_covered_by_its_sources(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock, full_scope=False, sources=frozenset({"a"}), allow_rebuild=False, claim_markers=False)
    assert _claimed_ids(claimed) == {requests["reconcile_a"].request_id}
    left = set(_names(layout.requests_pending_dir))
    assert left == {f"{requests[k].request_id}.yaml" for k in ("reconcile_ab", "reconcile_all", "rebuild")} | {corrupt.name}


def test_full_scope_without_rebuild_leaves_rebuild_and_corrupt_requests_alone(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock, allow_rebuild=False)
    assert _claimed_ids(claimed) == {requests[k].request_id for k in ("reconcile_a", "reconcile_ab", "reconcile_all")}
    assert set(_names(layout.requests_pending_dir)) == {f"{requests['rebuild'].request_id}.yaml", corrupt.name}


def test_rebuild_claims_everything_and_turns_a_corrupt_request_into_a_rebuild(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock)
    assert len(claimed.requests) == 5
    by_id = {c.request.request_id: c for c in claimed.requests}
    corrupt_item = by_id[corrupt.stem]
    assert corrupt_item.corrupt is True
    assert (corrupt_item.request.operation, corrupt_item.request.scope, corrupt_item.request.reasons) == (
        "rebuild", "all", ("corrupt_request",),
    )
    assert all(not by_id[r.request_id].corrupt for r in requests.values() if r is not None)
    assert _names(layout.requests_pending_dir) == []


def test_claim_flags_gate_each_kind_independently(layout, clock):
    _marker(layout, clock)
    _request(layout, clock)
    only_requests = _claim(layout, clock, claim_markers=False)
    assert (len(only_requests.requests), len(only_requests.markers)) == (1, 0)
    assert len(_names(layout.dirty_dir)) == 1
    _request(layout, clock)
    only_markers = _claim(layout, clock, claim_requests=False)
    assert (len(only_markers.requests), len(only_markers.markers)) == (0, 1)
    assert len(_names(layout.requests_pending_dir)) == 1


def test_claim_ignores_files_that_do_not_follow_the_naming_protocol(layout, clock):
    (layout.dirty_dir / "notes.txt").write_text("x")
    (layout.requests_pending_dir / "stray.yaml").write_text("x")
    (layout.dirty_dir / f"{'g' * 64}.json").write_text("{}")
    claimed = _claim(layout, clock)
    assert (claimed.requests, claimed.markers) == ((), ())
    assert _names(layout.dirty_dir) == [f"{'g' * 64}.json", "notes.txt"]
    assert _names(layout.requests_pending_dir) == ["stray.yaml"]


def test_claimed_unknown_processing_files_are_only_taken_by_a_rebuild_capable_run(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.unknown == (UnknownProcessing(stray),)
    assert _claim(layout, clock, allow_rebuild=False, unknown=report.unknown).unknown == ()
    assert _claim(layout, clock, allow_rebuild=True, unknown=report.unknown).unknown == report.unknown
    assert stray.exists()


_REQUEST_FIELDS = ["operation", "scope", "sources", "reasons", "created_at"]


def _request_payload(**changes):
    payload = {
        "operation": "reconcile", "scope": "all", "sources": [], "reasons": ["r"], "created_at": "2026-10-08T00:00:00+00:00",
    }
    payload.update(changes)
    return payload


@pytest.mark.parametrize(
    "payload",
    [
        _request_payload(operation="sync"),
        _request_payload(scope="some"),
        _request_payload(operation="rebuild", scope="sources", sources=["a"]),
        _request_payload(scope="sources", sources=[]),
        _request_payload(scope="all", sources=["a"]),
        _request_payload(reasons="session_start"),
        _request_payload(sources=[1]),
        _request_payload(created_at="2026-10-08T00:00:00"),
        _request_payload(created_at=5),
    ],
)
def test_structurally_invalid_requests_are_corrupt_requests(layout, clock, payload):
    path = _raw_request(layout, clock, yaml.safe_dump(payload).encode("utf-8"))
    claimed = _claim(layout, clock)
    assert [c.corrupt for c in claimed.requests] == [True]
    assert claimed.requests[0].request.request_id == path.stem


def test_a_request_missing_a_field_or_not_a_mapping_is_a_corrupt_request(layout, clock):
    for content in (b"- a\n- b\n", b"just text", yaml.safe_dump({k: v for k, v in _request_payload().items() if k != "reasons"}).encode()):
        _raw_request(layout, clock, content)
    claimed = _claim(layout, clock)
    assert [c.corrupt for c in claimed.requests] == [True, True, True]


def test_a_marker_whose_payload_names_a_different_path_is_corrupt(layout, clock):
    other = _marker(layout, clock, "other.md")
    key = marker_key(Path("/work/victim.md"))
    (layout.dirty_dir / f"{other.key}.json").replace(layout.dirty_dir / f"{key}.json")
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


@pytest.mark.parametrize(
    "content",
    [b"", b"{truncated", b"[]", b'{"path": "/w/a", "reason": "r"}', b'{"path": 1, "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00+00:00"}',
     b'{"path": "rel", "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00+00:00"}',
     b'{"path": "/w/a", "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00"}'],
)
def test_unparseable_marker_content_is_a_corrupt_marker(layout, clock, content):
    key = marker_key(Path("/w/a"))
    _raw_marker(layout, key, content)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


def synthesize_like(operation, *reasons):
    return MergedRequest(operation, "all", (), tuple(sorted(reasons)))


def _claimed_of(*, requests=(), markers=(), unknown=()):
    return Claimed("run", tuple(requests), tuple(markers), tuple(unknown))


def _req(operation="reconcile", scope="all", sources=(), reasons=("r",), name="x", corrupt=False):
    request = Request(name, operation, scope, sources, reasons, parse_utc("2026-10-08T00:00:00+00:00"))
    return ClaimedRequest(Path(f"/p/run--request--{name}.yaml"), request, corrupt)


def test_merge_prefers_rebuild_all_scope_and_unions_sources_and_reasons():
    merged = merge_claimed(
        _claimed_of(requests=[
            _req(scope="sources", sources=("b",), reasons=("z",), name="1"),
            _req(scope="sources", sources=("a", "b"), reasons=("a", "z"), name="2"),
        ]),
        full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources, merged.reasons) == ("reconcile", "sources", ("a", "b"), ("a", "z"))
    merged = merge_claimed(
        _claimed_of(requests=[_req(scope="sources", sources=("b",), name="1"), _req(scope="all", name="2")]), full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources) == ("reconcile", "all", ())
    merged = merge_claimed(
        _claimed_of(requests=[_req(scope="sources", sources=("b",), name="1"), _req(operation="rebuild", name="2")]), full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources) == ("rebuild", "all", ())


_request_strategy = st.one_of(
    st.builds(lambda reasons, n: _req(reasons=tuple(reasons), name=f"a{n}"), st.sets(st.sampled_from("abc")), st.integers(0, 3)),
    st.builds(
        lambda sources, reasons, n: _req(scope="sources", sources=tuple(sorted(sources)), reasons=tuple(reasons), name=f"b{n}"),
        st.sets(st.sampled_from("xyz"), min_size=1), st.sets(st.sampled_from("abc")), st.integers(0, 3),
    ),
    st.builds(lambda n: _req(operation="rebuild", name=f"c{n}"), st.integers(0, 3)),
)


@given(st.lists(_request_strategy, min_size=1, max_size=6).flatmap(lambda items: st.tuples(st.just(items), st.permutations(items))))
def test_merge_result_does_not_depend_on_input_order(pair):
    items, shuffled = pair
    assert merge_claimed(_claimed_of(requests=items), full_sync_eligible=True) == merge_claimed(
        _claimed_of(requests=shuffled), full_sync_eligible=True,
    )


def test_merge_returns_none_without_full_sync_work():
    assert merge_claimed(_claimed_of(), full_sync_eligible=True) is None
    healthy = ClaimedMarker(
        Path("/p/run--dirty--k.json"), "k", PathMarker("k", Path("/w/a"), "r", None, parse_utc("2026-10-08T00:00:00+00:00")),
    )
    assert merge_claimed(_claimed_of(markers=[healthy]), full_sync_eligible=True) is None


def test_merge_converts_corrupt_files_per_c8():
    corrupt_marker = ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)
    unknown = UnknownProcessing(Path("/p/mystery"))
    merged = merge_claimed(_claimed_of(markers=[corrupt_marker]), full_sync_eligible=True)
    assert merged == synthesize_like("reconcile", "corrupt_marker")
    merged = merge_claimed(_claimed_of(unknown=[unknown]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_processing")
    merged = merge_claimed(_claimed_of(requests=[_req(operation="rebuild", reasons=("corrupt_request",), corrupt=True)]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_request")
    merged = merge_claimed(_claimed_of(markers=[corrupt_marker], unknown=[unknown]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_marker", "corrupt_processing")


def test_merge_is_none_when_the_full_sync_stage_is_not_eligible_even_with_corrupt_files():
    claimed = _claimed_of(
        requests=[_req(operation="rebuild", reasons=("corrupt_request",), corrupt=True)],
        markers=[ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)],
        unknown=[UnknownProcessing(Path("/p/mystery"))],
    )
    assert merge_claimed(claimed, full_sync_eligible=False) is None
    assert merge_claimed(claimed, full_sync_eligible=False, synthesized=synthesize_full_sync("no_index")) is None


def test_synthesized_full_sync_work_per_c5_is_never_written_to_disk(layout, clock):
    assert synthesize_full_sync("no_index") == synthesize_like("reconcile", "no_index")
    assert synthesize_full_sync("schema_older") == synthesize_like("rebuild", "schema_mismatch")
    merged = merge_claimed(_claimed_of(), full_sync_eligible=True, synthesized=synthesize_full_sync("no_index"))
    assert merged == synthesize_full_sync("no_index")
    merged = merge_claimed(
        _claimed_of(requests=[_req(reasons=("session_start",))]), full_sync_eligible=True, synthesized=synthesize_full_sync("schema_older"),
    )
    assert (merged.operation, merged.reasons) == ("rebuild", ("schema_mismatch", "session_start"))
    assert _names(layout.requests_pending_dir) == []


def _verdict(operation="reconcile", *, full_scope=True, succeeded=True):
    return FullSyncVerdict(operation, full_scope, succeeded)


def _decisions(claimed, verdict, completed=frozenset()):
    return {path.name.split("--", 1)[1]: action for path, action in decide(claimed, full_sync=verdict, completed_marker_keys=completed).items()}


def _healthy_marker(key):
    return ClaimedMarker(
        Path(f"/p/run--dirty--{key}.json"), key, PathMarker(key, Path("/w/a"), "r", None, parse_utc("2026-10-08T00:00:00+00:00")),
    )


def test_decide_healthy_request_follows_the_full_sync_outcome():
    claimed = _claimed_of(requests=[_req(name="q")])
    assert _decisions(claimed, _verdict()) == {"request--q.yaml": "delete"}
    assert _decisions(claimed, _verdict(succeeded=False)) == {"request--q.yaml": "restore"}
    assert _decisions(claimed, None) == {"request--q.yaml": "restore"}
    assert _decisions(claimed, _verdict(full_scope=False)) == {"request--q.yaml": "delete"}


def test_decide_healthy_marker_follows_the_completed_set():
    claimed = _claimed_of(markers=[_healthy_marker("a"), _healthy_marker("b")])
    assert _decisions(claimed, None, frozenset({"a"})) == {"dirty--a.json": "delete", "dirty--b.json": "restore"}


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (_verdict("reconcile"), "delete"),
        (_verdict("rebuild"), "delete"),
        (_verdict("reconcile", succeeded=False), "restore"),
        (_verdict("rebuild", succeeded=False), "restore"),
        (_verdict("reconcile", full_scope=False), "restore"),
        (None, "restore"),
    ],
)
def test_decide_corrupt_marker_needs_a_successful_full_scope_run(verdict, expected):
    claimed = _claimed_of(markers=[ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)])
    assert _decisions(claimed, verdict) == {"dirty--k.json": expected}


@pytest.mark.parametrize(
    ("verdict", "request_expected", "unknown_expected"),
    [
        (_verdict("rebuild"), "delete", "delete"),
        (_verdict("reconcile"), "restore", "keep"),
        (_verdict("rebuild", succeeded=False), "restore", "keep"),
        (_verdict("rebuild", full_scope=False), "delete", "delete"),
        (None, "restore", "keep"),
    ],
)
def test_decide_corrupt_request_and_unknown_file_need_a_successful_rebuild(verdict, request_expected, unknown_expected):
    claimed = _claimed_of(
        requests=[_req(operation="rebuild", reasons=("corrupt_request",), name="q", corrupt=True)],
        unknown=[UnknownProcessing(Path("/p/run--mystery"))],
    )
    result = decide(claimed, full_sync=verdict, completed_marker_keys=frozenset())
    assert result[Path("/p/run--request--q.yaml")] == request_expected
    assert result[Path("/p/run--mystery")] == unknown_expected


@given(
    n_requests=st.integers(0, 3), n_markers=st.integers(0, 3), n_unknown=st.integers(0, 3),
    corrupt_flags=st.lists(st.booleans(), min_size=9, max_size=9),
    completed=st.sets(st.integers(0, 2)),
    verdict=st.one_of(
        st.none(),
        st.builds(FullSyncVerdict, st.sampled_from(["reconcile", "rebuild"]), st.booleans(), st.booleans()),
    ),
)
def test_decide_returns_exactly_one_valid_disposition_per_claimed_path(
    n_requests, n_markers, n_unknown, corrupt_flags, completed, verdict,
):
    requests = [_req(name=f"r{i}", corrupt=corrupt_flags[i]) for i in range(n_requests)]
    markers = [
        ClaimedMarker(Path(f"/p/run--dirty--m{i}.json"), f"m{i}", None) if corrupt_flags[3 + i] else _healthy_marker(f"m{i}")
        for i in range(n_markers)
    ]
    unknown = [UnknownProcessing(Path(f"/p/u{i}")) for i in range(n_unknown)]
    claimed = _claimed_of(requests=requests, markers=markers, unknown=unknown)
    result = decide(claimed, full_sync=verdict, completed_marker_keys=frozenset(f"m{i}" for i in completed))
    expected_paths = {r.processing_path for r in requests} | {m.processing_path for m in markers} | {u.processing_path for u in unknown}
    assert set(result) == expected_paths
    assert all(action in ("delete", "restore", "keep") for action in result.values())
    assert all(result[u.processing_path] in ("delete", "keep") for u in unknown)
    assert all(result[r.processing_path] in ("delete", "restore") for r in requests)


def test_completing_a_run_deletes_only_what_it_claimed(layout, clock):
    old_marker = _marker(layout, clock, "a.md", reason="old")
    old_request = _request(layout, clock)
    claimed = _claim(layout, clock)
    clock.advance(1)
    newer_marker = _marker(layout, clock, "a.md", reason="newer")
    newer_request = _request(layout, clock, reasons=("later",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(), completed_marker_keys=frozenset({old_marker.key})))
    assert _names(layout.processing_dir) == []
    assert _names(layout.dirty_dir) == [f"{newer_marker.key}.json"]
    assert _names(layout.requests_pending_dir) == [f"{newer_request.request_id}.yaml"]
    assert old_request.request_id != newer_request.request_id


def test_restoring_a_marker_keeps_a_newer_marker_for_the_same_key_and_drops_the_old_one(layout, clock):
    _marker(layout, clock, "a.md", reason="old")
    claimed = _claim(layout, clock)
    clock.advance(1)
    newer = _marker(layout, clock, "a.md", reason="newer")
    apply_dispositions(layout, decide(claimed, full_sync=None, completed_marker_keys=frozenset()))
    assert _names(layout.processing_dir) == []
    again = _claim(layout, clock)
    assert [m.marker for m in again.markers] == [newer]


def test_restoring_puts_markers_and_requests_back_under_their_original_names(layout, clock):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    before_marker = (layout.dirty_dir / f"{marker.key}.json").read_bytes()
    before_request = (layout.requests_pending_dir / f"{request.request_id}.yaml").read_bytes()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(succeeded=False), completed_marker_keys=frozenset()))
    assert _names(layout.processing_dir) == []
    assert (layout.dirty_dir / f"{marker.key}.json").read_bytes() == before_marker
    assert (layout.requests_pending_dir / f"{request.request_id}.yaml").read_bytes() == before_request


def test_keep_leaves_the_file_in_place_and_an_unrestorable_name_is_rejected(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    apply_dispositions(layout, {stray: "keep"})
    assert stray.read_bytes() == b"?"
    with pytest.raises(ValueError):
        apply_dispositions(layout, {stray: "restore"})
    assert stray.exists()


def test_recover_orphans_puts_every_previous_run_file_back_without_losing_any(layout, clock):
    marker = _marker(layout, clock, "a.md", reason="orphaned")
    superseded = _marker(layout, clock, "b.md", reason="orphaned-superseded")
    request = _request(layout, clock)
    previous = _claim(layout, clock)
    clock.advance(1)
    newer = _marker(layout, clock, "b.md", reason="newer")
    mystery = layout.processing_dir / "mystery.bin"
    mystery.write_bytes(b"?")
    current = new_run_id(clock)
    current_file = layout.processing_dir / f"{current}--dirty--{marker_key(Path('/w/c'))}.json"
    current_file.write_text("{}")

    report = recover_orphans(layout, current_run_id=current)

    assert sorted(report.restored_markers) == [layout.dirty_dir / f"{marker.key}.json"]
    assert report.restored_requests == (layout.requests_pending_dir / f"{request.request_id}.yaml",)
    assert [p.name for p in report.dropped_superseded_markers] == [f"{previous.run_id}--dirty--{superseded.key}.json"]
    assert report.unknown == (UnknownProcessing(mystery),)
    assert sorted(_names(layout.processing_dir)) == sorted([mystery.name, current_file.name])
    claimed = _claim(layout, clock)
    assert {m.key: m.marker for m in claimed.markers} == {marker.key: marker, newer.key: newer}
    assert [c.request.request_id for c in claimed.requests] == [request.request_id]


def test_recover_orphans_restores_by_name_even_when_the_content_is_corrupt(layout, clock):
    key = marker_key(Path("/w/a"))
    old_run = new_run_id(clock)
    (layout.processing_dir / f"{old_run}--dirty--{key}.json").write_bytes(b"{broken")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.restored_markers == (layout.dirty_dir / f"{key}.json",)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


def test_recover_orphans_on_an_empty_state_dir_is_a_no_op(layout, clock):
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert (report.restored_requests, report.restored_markers, report.dropped_superseded_markers, report.unknown) == ((), (), (), ())


def test_c8_corrupt_dirty_marker_is_deleted_only_by_a_successful_full_scope_run(layout, clock):
    key = marker_key(Path("/w/a"))
    path = _raw_marker(layout, key)
    claimed = _claim(layout, clock)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("reconcile", "all", ("corrupt_marker",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(succeeded=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(full_scope=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(), completed_marker_keys=frozenset()))
    assert not path.exists() and _names(layout.processing_dir) == []


def test_c8_corrupt_request_is_claimed_and_deleted_only_by_a_successful_rebuild(layout, clock):
    path = _raw_request(layout, clock)
    assert _claim(layout, clock, allow_rebuild=False).requests == ()
    claimed = _claim(layout, clock)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("rebuild", "all", ("corrupt_request",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild", succeeded=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild"), completed_marker_keys=frozenset()))
    assert not path.exists() and _names(layout.processing_dir) == []


def test_c8_unknown_processing_file_stays_until_a_rebuild_succeeds(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    unknown = recover_orphans(layout, current_run_id=new_run_id(clock)).unknown
    claimed = _claim(layout, clock, unknown=unknown)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("rebuild", "all", ("corrupt_processing",))
    for verdict in (_verdict("rebuild", succeeded=False), _verdict("reconcile"), None):
        apply_dispositions(layout, decide(claimed, full_sync=verdict, completed_marker_keys=frozenset()))
        assert stray.exists()
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild"), completed_marker_keys=frozenset()))
    assert not stray.exists()


def test_summary_of_an_empty_or_missing_state_dir_is_all_zero(tmp_path, layout):
    for target in (layout, StateLayout(tmp_path / "never-created")):
        summary = pending_summary(target)
        assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing) == (0, 0, 0, 0)
        assert summary.oldest_created_at is None
    assert not (tmp_path / "never-created").exists()


def test_summary_attributes_each_kind_of_work_to_its_track(layout, clock):
    _raw_marker(layout, marker_key(Path("/w/bad")))
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (1, 0, 1)
    _marker(layout, clock, "good.md")
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (1, 1, 1)
    _request(layout, clock)
    _raw_request(layout, clock)
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (3, 1, 2)


def test_summary_counts_processing_files_by_what_they_hold(layout, clock):
    _marker(layout, clock, "good.md")
    _request(layout, clock)
    _claim(layout, clock)
    (layout.processing_dir / "mystery.bin").write_bytes(b"?")
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing) == (2, 1, 1, 3)


def test_summary_reports_the_oldest_created_at(layout, clock):
    _marker(layout, clock, "old.md")
    clock.advance(60)
    _request(layout, clock)
    assert pending_summary(layout).oldest_created_at == clock.now() - timedelta(seconds=60)


def test_summary_does_not_modify_the_state_dir(layout, clock, dir_snapshot):
    _marker(layout, clock)
    _request(layout, clock)
    _raw_marker(layout, marker_key(Path("/w/bad")))
    before = dir_snapshot(layout.root)
    pending_summary(layout)
    assert dir_snapshot(layout.root) == before


def test_request_and_run_ids_follow_the_exact_wire_format(clock):
    clock.set(datetime(2026, 10, 8, 0, 0, 0, 123456, tzinfo=timezone.utc))
    for make_id in (new_request_id, new_run_id):
        value = make_id(clock)
        assert re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}", value)
        assert value.startswith("20261008T000000123456Z-")
        assert len({make_id(clock) for _ in range(50)}) == 50


def test_ids_are_stamped_in_utc_even_when_the_clock_reports_another_offset(clock):
    clock.set(datetime(2026, 10, 8, 8, 0, 0, tzinfo=timezone(timedelta(hours=8))))
    assert new_request_id(clock).startswith("20261008T000000000000Z-")
    assert new_run_id(clock).startswith("20261008T000000000000Z-")


def test_names_that_are_not_exactly_the_wire_format_are_not_protocol_files(layout, clock):
    request_id = new_request_id(clock)
    key = marker_key(Path("/w/a"))
    bad_request_names = [
        request_id[:-1] + "A" + ".yaml",
        "\u0662" + request_id[1:] + ".yaml",
        request_id + ".yaml\n",
        request_id[:-1] + ".yaml",
        request_id + "0.yaml",
        request_id + ".yml",
    ]
    bad_marker_names = [key[:-1] + "A" + ".json", key[:-1] + ".json", key + ".json\n", key + "0.json", key + ".yaml"]
    for name in bad_request_names:
        (layout.requests_pending_dir / name).write_text("operation: rebuild\n", encoding="utf-8")
    for name in bad_marker_names:
        (layout.dirty_dir / name).write_text("{}", encoding="utf-8")
    claimed = _claim(layout, clock)
    assert (claimed.requests, claimed.markers) == ((), ())
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (0, 0, 0)
    assert len(_names(layout.requests_pending_dir)) == len(bad_request_names)
    assert len(_names(layout.dirty_dir)) == len(bad_marker_names)


def test_a_processing_file_with_a_malformed_run_id_is_unknown(layout, clock):
    key = marker_key(Path("/w/a"))
    odd = layout.processing_dir / f"\u0662{new_run_id(clock)[1:]}--dirty--{key}.json"
    odd.write_text("{}", encoding="utf-8")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.unknown == (UnknownProcessing(odd),)
    assert odd.exists()


class _NaiveClock:
    def now(self):
        return datetime(2026, 10, 8)


def test_ids_are_never_stamped_from_a_naive_clock(taipei_tz):
    for make_id in (new_request_id, new_run_id):
        with pytest.raises(ValueError):
            make_id(_NaiveClock())


def test_a_marker_with_a_naive_timestamp_is_refused_and_leaves_nothing_behind(layout, taipei_tz):
    marker = new_marker(Path("/work/a.md"), reason="r", tool=None, clock=_NaiveClock())
    with pytest.raises(ValueError):
        write_marker(layout, marker)
    assert _names(layout.dirty_dir) == []


def test_a_request_from_a_naive_clock_is_refused_and_leaves_nothing_behind(layout, taipei_tz):
    with pytest.raises(ValueError):
        create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("r",), clock=_NaiveClock())
    assert _names(layout.requests_pending_dir) == []


def test_timestamps_written_under_a_non_utc_local_zone_stay_utc(layout, clock, taipei_tz):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    assert '"created_at": "2026-10-08T00:00:00+00:00"' in (layout.dirty_dir / f"{marker.key}.json").read_text(encoding="utf-8")
    claimed = _claim(layout, clock)
    assert claimed.markers[0].marker == marker and claimed.requests[0].request == request


def _fail_on_call(monkeypatch, number):
    """Make the number-th os.rename (counting from 1) raise; the others run for real."""
    real = pending_module.os.rename
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == number:
            raise OSError("rename failed")
        real(src, dst)

    monkeypatch.setattr(pending_module.os, "rename", flaky)


def test_apply_dispositions_syncs_every_touched_directory_when_a_later_item_fails(layout, clock, fsync_log, monkeypatch):
    _marker(layout, clock)
    _request(layout, clock)
    claimed = _claim(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 1)
    dispositions = {
        claimed.markers[0].processing_path: "delete",
        claimed.requests[0].processing_path: "restore",
    }
    with pytest.raises(OSError, match="rename failed"):
        apply_dispositions(layout, dispositions)
    assert not claimed.markers[0].processing_path.exists()
    assert claimed.requests[0].processing_path.exists()
    assert Counter(fsync_log) == Counter({layout.processing_dir: 1, layout.requests_pending_dir: 1})


def test_apply_dispositions_reports_the_original_error_even_if_syncing_fails_too(layout, clock, monkeypatch):
    _request(layout, clock)
    claimed = _claim(layout, clock)
    _fail_on_call(monkeypatch, 1)

    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(OSError, match="rename failed"):
        apply_dispositions(layout, {claimed.requests[0].processing_path: "restore"})


def test_claim_syncs_every_touched_directory_when_a_later_rename_fails_and_nothing_is_lost(
    layout, clock, fsync_log, monkeypatch,
):
    markers = [_marker(layout, clock, f"doc-{i}.md") for i in range(3)]
    fsync_log.clear()
    _fail_on_call(monkeypatch, 2)
    with pytest.raises(OSError, match="rename failed"):
        _claim(layout, clock)
    monkeypatch.undo()
    assert Counter(fsync_log) == Counter({layout.dirty_dir: 1, layout.processing_dir: 1})
    assert len(_names(layout.processing_dir)) == 1 and len(_names(layout.dirty_dir)) == 2
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert len(report.restored_markers) == 1
    assert {m.key for m in _claim(layout, clock).markers} == {m.key for m in markers}


def test_claim_of_requests_syncs_its_directories_when_a_later_rename_fails(layout, clock, fsync_log, monkeypatch):
    for _ in range(3):
        _request(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 3)
    with pytest.raises(OSError, match="rename failed"):
        _claim(layout, clock)
    assert Counter(fsync_log) == Counter({layout.requests_pending_dir: 1, layout.processing_dir: 1})


def test_recover_orphans_syncs_every_touched_directory_when_a_later_rename_fails(layout, clock, fsync_log, monkeypatch):
    requests = [_request(layout, clock) for _ in range(2)]
    _claim(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 2)
    with pytest.raises(OSError, match="rename failed"):
        recover_orphans(layout, current_run_id=new_run_id(clock))
    monkeypatch.undo()
    assert Counter(fsync_log) == Counter({layout.processing_dir: 1, layout.requests_pending_dir: 1})
    assert len(_names(layout.processing_dir)) == 1 and len(_names(layout.requests_pending_dir)) == 1
    recover_orphans(layout, current_run_id=new_run_id(clock))
    assert sorted(_names(layout.requests_pending_dir)) == sorted(f"{r.request_id}.yaml" for r in requests)
```

建立 `tests/runtime/test_pending_multiprocess.py`（以 `python -c` 子程序執行，因為專案使用 `--import-mode=importlib`，測試模組內的函式無法被 `multiprocessing` 的 spawn 模式 pickle）：

```python
import subprocess
import sys
from pathlib import Path

from agent_context.runtime.pending import claim, marker_key, new_run_id, pending_summary
from agent_context.runtime.statefiles import SYSTEM_CLOCK

_CREATE_REQUESTS = """
import sys
from pathlib import Path
from agent_context.runtime.pending import create_request
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

layout = StateLayout(Path(sys.argv[1]))
ids = [
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=(sys.argv[3],), clock=SYSTEM_CLOCK).request_id
    for _ in range(int(sys.argv[2]))
]
print(len(ids), flush=True)
"""

_WRITE_MARKERS = """
import sys
from pathlib import Path
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

layout = StateLayout(Path(sys.argv[1]))
count = int(sys.argv[2])
for round_number in range(2):
    for index in range(count):
        write_marker(layout, new_marker(Path(f"/work/doc-{index}.md"), reason=f"round-{round_number}", tool=None, clock=SYSTEM_CLOCK))
"""


def _run(script, child_env, *args):
    return subprocess.Popen(
        [sys.executable, "-c", script, *map(str, args)],
        env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _finish(proc):
    stdout, stderr = proc.communicate(timeout=60)
    assert proc.returncode == 0, stderr
    return stdout


def test_concurrent_launchers_never_lose_or_collide_on_requests(layout, child_env):
    procs = [_run(_CREATE_REQUESTS, child_env, layout.root, 50, f"launcher-{n}") for n in range(2)]
    for proc in procs:
        assert _finish(proc).strip() == "50"
    names = [p.name for p in layout.requests_pending_dir.iterdir()]
    assert len(names) == len(set(names)) == 100
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.corrupt) == (100, 0)
    claimed = claim(
        layout, new_run_id(SYSTEM_CLOCK), claim_requests=True, full_scope=True, sources=None,
        allow_rebuild=True, claim_markers=False, unknown=(),
    )
    reasons = sorted(r for item in claimed.requests for r in item.request.reasons)
    assert reasons == ["launcher-0"] * 50 + ["launcher-1"] * 50


def test_markers_written_while_a_writer_claims_are_never_lost_or_torn(layout, child_env):
    count = 150
    writer = _run(_WRITE_MARKERS, child_env, layout.root, count)
    claimed_keys: list[str] = []
    claimed_markers = []
    while True:
        finished = writer.poll() is not None
        claimed = claim(
            layout, new_run_id(SYSTEM_CLOCK), claim_requests=False, full_scope=True, sources=None,
            allow_rebuild=True, claim_markers=True, unknown=(),
        )
        claimed_keys += [item.key for item in claimed.markers]
        claimed_markers += [item.marker for item in claimed.markers]
        if finished:
            break
    _finish(writer)
    still_dirty = {p.stem for p in layout.dirty_dir.iterdir()}
    every_key = {marker_key(Path(f"/work/doc-{i}.md")) for i in range(count)}
    assert set(claimed_keys) | still_dirty == every_key
    assert all(marker is not None for marker in claimed_markers)
```

在 `tests/runtime/test_runtime_import_layering.py` 的 `LAYERED_MODULES` 加入 `pending`：

```python
LAYERED_MODULES = [
    "agent_context.runtime.statefiles",
    "agent_context.runtime.status",
    "agent_context.runtime.pending",
]
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

實際輸出（節錄）：

```text
==================================== ERRORS ====================================
________________ ERROR collecting tests/runtime/test_pending.py ________________
ImportError while importing test module '/private/tmp/plan2b-parta-verify/tests/runtime/test_pending.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/runtime/test_pending.py:12: in <module>
    from agent_context.runtime.pending import (
E   ModuleNotFoundError: No module named 'agent_context.runtime.pending'
_________ ERROR collecting tests/runtime/test_pending_multiprocess.py __________
ImportError while importing test module '/private/tmp/plan2b-parta-verify/tests/runtime/test_pending_multiprocess.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/runtime/test_pending_multiprocess.py:5: in <module>
    from agent_context.runtime.pending import claim, marker_key, new_run_id, pending_summary
E   ModuleNotFoundError: No module named 'agent_context.runtime.pending'
=========================== short test summary info ============================
ERROR tests/runtime/test_pending.py
ERROR tests/runtime/test_pending_multiprocess.py
!!!!!!!!!!!!!!!!!!! Interrupted: 2 errors during collection !!!!!!!!!!!!!!!!!!!!
2 errors in 0.81s
```

- [ ] **Step 3：實作 `pending.py`**

`src/agent_context/runtime/pending.py`：

```python
"""Pending work: dirty markers and reconcile requests (spec 6.3, C1/C8/C9/C15/C21).

The writer's life cycle is claim -> run -> decide -> apply_dispositions. decide() is a pure
function computed BEFORE the final status is written and apply_dispositions() touches the
files only AFTER it succeeded, so a crash between the two leaves every claimed file in
processing/ for the next writer to put back.

Only files whose names follow the protocol (`<sha256>.json` markers, `<request_id>.yaml`
requests, `<run_id>--<kind>--<id>` processing files) are pending work. A processing file
whose NAME is unrecognizable is the one exception: it is reported as `unknown` instead of
being ignored, because nothing else would ever look at it again.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml

from agent_context.runtime.statefiles import (
    Clock,
    StateLayout,
    atomic_write_json,
    format_utc,
    link_new,
    list_entries,
    parse_utc,
    require_utc,
    synced_dirs,
)

RequestOperation = Literal["reconcile", "rebuild"]
RequestScope = Literal["all", "sources"]
Disposition = Literal["delete", "restore", "keep"]
SynthesizedKind = Literal["no_index", "schema_older"]

# The wire format of request_id / run_id: YYYYMMDDTHHMMSSffffffZ-<16 lowercase hex>. Invalid
# names are ignored by the protocol, so the pattern is ASCII-only ([0-9], not \d) and every
# match uses fullmatch (a `$` would also accept a trailing newline).
_ID = r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}"
_MARKER_FILE = re.compile(r"(?P<key>[0-9a-f]{64})\.json")
_REQUEST_FILE = re.compile(rf"(?P<id>{_ID})\.yaml")
_PROCESSING_FILE = re.compile(
    rf"(?P<run_id>{_ID})--(?:dirty--(?P<key>[0-9a-f]{{64}})\.json|request--(?P<request_id>{_ID})\.yaml)"
)
_ID_ATTEMPTS = 8


def _new_id(clock: Clock) -> str:
    return f"{require_utc(clock.now()).strftime('%Y%m%dT%H%M%S%f')}Z-{secrets.token_hex(8)}"


def new_request_id(clock: Clock) -> str:
    return _new_id(clock)


def new_run_id(clock: Clock) -> str:
    return _new_id(clock)


def marker_key(canonical_path: Path) -> str:
    return hashlib.sha256(str(canonical_path).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PathMarker:
    key: str
    path: Path
    reason: str
    tool: str | None
    created_at: datetime


@dataclass(frozen=True)
class Request:
    request_id: str
    operation: RequestOperation
    scope: RequestScope
    sources: tuple[str, ...]
    reasons: tuple[str, ...]
    created_at: datetime


@dataclass(frozen=True)
class ClaimedMarker:
    processing_path: Path
    key: str
    marker: PathMarker | None


@dataclass(frozen=True)
class ClaimedRequest:
    processing_path: Path
    request: Request
    corrupt: bool


@dataclass(frozen=True)
class UnknownProcessing:
    processing_path: Path


@dataclass(frozen=True)
class Claimed:
    run_id: str
    requests: tuple[ClaimedRequest, ...]
    markers: tuple[ClaimedMarker, ...]
    unknown: tuple[UnknownProcessing, ...]


@dataclass(frozen=True)
class RecoveryReport:
    restored_requests: tuple[Path, ...]
    restored_markers: tuple[Path, ...]
    dropped_superseded_markers: tuple[Path, ...]
    unknown: tuple[UnknownProcessing, ...]


@dataclass(frozen=True)
class MergedRequest:
    operation: RequestOperation
    scope: RequestScope
    sources: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class FullSyncVerdict:
    operation: RequestOperation
    full_scope: bool
    succeeded: bool


@dataclass(frozen=True)
class PendingSummary:
    full_sync_work: int
    incremental_work: int
    corrupt: int
    processing: int
    oldest_created_at: datetime | None


def new_marker(canonical_path: Path, *, reason: str, tool: str | None, clock: Clock) -> PathMarker:
    return PathMarker(marker_key(canonical_path), canonical_path, reason, tool, clock.now())


def write_marker(layout: StateLayout, marker: PathMarker) -> None:
    if not marker.path.is_absolute() or marker.key != marker_key(marker.path):
        raise ValueError(f"marker key {marker.key!r} does not belong to path {marker.path!r}")
    atomic_write_json(
        layout.dirty_dir / f"{marker.key}.json",
        {
            "path": str(marker.path), "reason": marker.reason, "tool": marker.tool,
            "created_at": format_utc(marker.created_at),
        },
    )


def _parse_marker(raw: bytes, key: str) -> PathMarker | None:
    try:
        data = json.loads(raw)
        path, reason, tool = data["path"], data["reason"], data["tool"]
        if not (isinstance(path, str) and isinstance(reason, str) and (tool is None or isinstance(tool, str))):
            return None
        marker = PathMarker(key, Path(path), reason, tool, parse_utc(data["created_at"]))
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    # The file name is the identity; a payload for a different path is not this marker.
    if not marker.path.is_absolute() or marker_key(marker.path) != key:
        return None
    return marker


def _string_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("expected a list of non-empty strings")
    return tuple(value)


def _parse_request(raw: bytes, request_id: str) -> Request | None:
    try:
        data = yaml.safe_load(raw)
        operation, scope = data["operation"], data["scope"]
        sources, reasons = _string_list(data["sources"]), _string_list(data["reasons"])
        if operation not in ("reconcile", "rebuild") or scope not in ("all", "sources"):
            return None
        if (scope == "sources") != bool(sources) or (operation == "rebuild" and scope != "all"):
            return None
        return Request(request_id, operation, scope, sources, reasons, parse_utc(data["created_at"]))
    except (yaml.YAMLError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _corrupt_request(request_id: str, reason: str, path: Path) -> Request:
    return Request(request_id, "rebuild", "all", (), (reason,), _mtime_utc(path))


def _mtime_utc(path: Path) -> datetime:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except (OSError, OverflowError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc)


def _read_or_gone(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        # Unreadable content is handled exactly like unparseable content.
        return b""


def create_request(
    layout: StateLayout, *, operation: RequestOperation, scope: RequestScope,
    sources: tuple[str, ...], reasons: tuple[str, ...], clock: Clock,
) -> Request:
    if (scope == "sources") != bool(sources) or (operation == "rebuild" and scope != "all"):
        raise ValueError(f"invalid request: operation={operation!r} scope={scope!r} sources={sources!r}")
    for _ in range(_ID_ATTEMPTS):
        request = Request(
            new_request_id(clock), operation, scope, tuple(sorted(set(sources))), tuple(sorted(set(reasons))), clock.now(),
        )
        payload = yaml.safe_dump(
            {
                "operation": request.operation, "scope": request.scope, "sources": list(request.sources),
                "reasons": list(request.reasons), "created_at": format_utc(request.created_at),
            },
            sort_keys=False,
        )
        if link_new(layout.requests_pending_dir / f"{request.request_id}.yaml", payload.encode("utf-8")):
            return request
    raise RuntimeError("could not allocate a unique request id")


def _request_is_claimable(
    request: Request, *, corrupt: bool, full_scope: bool, sources: frozenset[str] | None, allow_rebuild: bool,
) -> bool:
    if corrupt or request.operation == "rebuild":
        return allow_rebuild
    if full_scope:
        return True
    return request.scope == "sources" and sources is not None and set(request.sources) <= sources


def claim(
    layout: StateLayout, run_id: str, *, claim_requests: bool, full_scope: bool, sources: frozenset[str] | None,
    allow_rebuild: bool, claim_markers: bool, unknown: tuple[UnknownProcessing, ...],
) -> Claimed:
    """Move eligible pending files into processing/ (spec 6.3 steps 1 and 3). The parameters
    come from the C21 claim matrix; claiming is deliberately separate from which phases will
    run, so a stage that does not run simply puts its files back (see decide())."""
    requests: list[ClaimedRequest] = []
    markers: list[ClaimedMarker] = []
    with synced_dirs() as touched:
        if claim_requests:
            for entry in list_entries(layout.requests_pending_dir):
                match = _REQUEST_FILE.fullmatch(entry.name)
                if match is None or not entry.is_file():
                    continue
                request_id = match["id"]
                raw = _read_or_gone(entry)
                if raw is None:
                    continue
                parsed = _parse_request(raw, request_id)
                request = parsed or _corrupt_request(request_id, "corrupt_request", entry)
                if not _request_is_claimable(
                    request, corrupt=parsed is None, full_scope=full_scope, sources=sources, allow_rebuild=allow_rebuild,
                ):
                    continue
                target = layout.processing_dir / f"{run_id}--request--{request_id}.yaml"
                touched.update((layout.requests_pending_dir, layout.processing_dir))
                os.rename(entry, target)
                requests.append(ClaimedRequest(target, request, corrupt=parsed is None))
        if claim_markers:
            for entry in list_entries(layout.dirty_dir):
                match = _MARKER_FILE.fullmatch(entry.name)
                if match is None or not entry.is_file():
                    continue
                key = match["key"]
                target = layout.processing_dir / f"{run_id}--dirty--{key}.json"
                touched.update((layout.dirty_dir, layout.processing_dir))
                try:
                    os.rename(entry, target)
                except FileNotFoundError:
                    continue
                raw = _read_or_gone(target)
                markers.append(ClaimedMarker(target, key, None if raw is None else _parse_marker(raw, key)))
    return Claimed(run_id, tuple(requests), tuple(markers), unknown if allow_rebuild else ())


def synthesize_full_sync(kind: SynthesizedKind) -> MergedRequest:
    if kind == "no_index":
        return MergedRequest("reconcile", "all", (), ("no_index",))
    return MergedRequest("rebuild", "all", (), ("schema_mismatch",))


def merge_claimed(
    claimed: Claimed, *, full_sync_eligible: bool, synthesized: MergedRequest | None = None,
) -> MergedRequest | None:
    """Spec 6.3 step 2 plus the C8 conversions. Returns None when this run owes no full sync."""
    if not full_sync_eligible:
        return None
    parts = [
        MergedRequest(item.request.operation, item.request.scope, item.request.sources, item.request.reasons)
        for item in claimed.requests
    ]
    parts += [MergedRequest("reconcile", "all", (), ("corrupt_marker",)) for item in claimed.markers if item.marker is None]
    parts += [MergedRequest("rebuild", "all", (), ("corrupt_processing",)) for _ in claimed.unknown]
    if synthesized is not None:
        parts.append(synthesized)
    if not parts:
        return None
    operation: RequestOperation = "rebuild" if any(part.operation == "rebuild" for part in parts) else "reconcile"
    scope: RequestScope = "all" if operation == "rebuild" or any(part.scope == "all" for part in parts) else "sources"
    sources = () if scope == "all" else tuple(sorted({source for part in parts for source in part.sources}))
    return MergedRequest(operation, scope, sources, tuple(sorted({reason for part in parts for reason in part.reasons})))


def decide(
    claimed: Claimed, *, full_sync: FullSyncVerdict | None, completed_marker_keys: frozenset[str],
) -> Mapping[Path, Disposition]:
    full_ok = full_sync is not None and full_sync.succeeded
    rebuilt = full_ok and full_sync.operation == "rebuild"
    full_scope_ok = full_ok and full_sync.full_scope
    result: dict[Path, Disposition] = {}
    for item in claimed.requests:
        deleted = rebuilt if item.corrupt else full_ok
        result[item.processing_path] = "delete" if deleted else "restore"
    for marker in claimed.markers:
        if marker.marker is None:
            result[marker.processing_path] = "delete" if full_scope_ok else "restore"
        else:
            result[marker.processing_path] = "delete" if marker.key in completed_marker_keys else "restore"
    for item in claimed.unknown:
        result[item.processing_path] = "delete" if rebuilt else "keep"
    return result


def _restore_marker(layout: StateLayout, processing_path: Path, key: str) -> bool:
    """Put a marker back unless dirty/ already holds a newer one for the same key. link()
    refuses to overwrite, so a marker written after the check can never be clobbered."""
    try:
        os.link(processing_path, layout.dirty_dir / f"{key}.json")
    except FileExistsError:
        processing_path.unlink()
        return False
    processing_path.unlink()
    return True


def apply_dispositions(layout: StateLayout, dispositions: Mapping[Path, Disposition]) -> None:
    with synced_dirs() as touched:
        for path in sorted(dispositions):
            action = dispositions[path]
            if action == "keep":
                continue
            touched.add(layout.processing_dir)
            if action == "delete":
                path.unlink(missing_ok=True)
                continue
            match = _PROCESSING_FILE.fullmatch(path.name)
            if match is None:
                raise ValueError(f"cannot restore unrecognized processing file {path.name!r}")
            if match["key"] is not None:
                touched.add(layout.dirty_dir)
                _restore_marker(layout, path, match["key"])
            else:
                touched.add(layout.requests_pending_dir)
                os.rename(path, layout.requests_pending_dir / f"{match['request_id']}.yaml")


def recover_orphans(layout: StateLayout, *, current_run_id: str) -> RecoveryReport:
    """Put processing files left behind by an earlier run back into pending (spec 6.3 step 6).
    Only call while holding the writer lease."""
    restored_requests: list[Path] = []
    restored_markers: list[Path] = []
    dropped: list[Path] = []
    unknown: list[UnknownProcessing] = []
    with synced_dirs() as touched:
        for entry in list_entries(layout.processing_dir):
            if not entry.is_file():
                continue
            match = _PROCESSING_FILE.fullmatch(entry.name)
            if match is None:
                unknown.append(UnknownProcessing(entry))
            elif match["run_id"] == current_run_id:
                continue
            elif match["key"] is not None:
                touched.update((layout.processing_dir, layout.dirty_dir))
                if _restore_marker(layout, entry, match["key"]):
                    restored_markers.append(layout.dirty_dir / f"{match['key']}.json")
                else:
                    dropped.append(entry)
            else:
                target = layout.requests_pending_dir / f"{match['request_id']}.yaml"
                touched.update((layout.processing_dir, layout.requests_pending_dir))
                os.rename(entry, target)
                restored_requests.append(target)
    return RecoveryReport(tuple(restored_requests), tuple(restored_markers), tuple(dropped), tuple(unknown))


def pending_summary(layout: StateLayout) -> PendingSummary:
    """Read-only census of pending work by track (C21). Takes no lock and tolerates files
    that a writer claims or removes while it is looking."""
    full_sync_work = incremental_work = corrupt = processing = 0
    oldest: datetime | None = None

    def note(created_at: datetime) -> None:
        nonlocal oldest
        oldest = created_at if oldest is None or created_at < oldest else oldest

    def count_marker(path: Path, key: str) -> None:
        nonlocal full_sync_work, incremental_work, corrupt
        raw = _read_or_gone(path)
        if raw is None:
            return
        marker = _parse_marker(raw, key)
        if marker is None:
            full_sync_work += 1
            corrupt += 1
            note(_mtime_utc(path))
        else:
            incremental_work += 1
            note(marker.created_at)

    def count_request(path: Path, request_id: str) -> None:
        nonlocal full_sync_work, corrupt
        raw = _read_or_gone(path)
        if raw is None:
            return
        request = _parse_request(raw, request_id)
        full_sync_work += 1
        if request is None:
            corrupt += 1
            note(_mtime_utc(path))
        else:
            note(request.created_at)

    for entry in list_entries(layout.dirty_dir):
        match = _MARKER_FILE.fullmatch(entry.name)
        if match is not None and entry.is_file():
            count_marker(entry, match["key"])
    for entry in list_entries(layout.requests_pending_dir):
        match = _REQUEST_FILE.fullmatch(entry.name)
        if match is not None and entry.is_file():
            count_request(entry, match["id"])
    for entry in list_entries(layout.processing_dir):
        if not entry.is_file():
            continue
        processing += 1
        match = _PROCESSING_FILE.fullmatch(entry.name)
        if match is None:
            full_sync_work += 1
            corrupt += 1
            note(_mtime_utc(entry))
        elif match["key"] is not None:
            count_marker(entry, match["key"])
        else:
            count_request(entry, match["request_id"])
    return PendingSummary(full_sync_work, incremental_work, corrupt, processing, oldest)
```

- [ ] **Step 4：執行 runtime 測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

預期：`183 passed`（本 Task 新增 `test_pending.py` 81、`test_pending_multiprocess.py` 2、分層測試 1）。

- [ ] **Step 5：全套測試**

```bash
.venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```
預期：兩個環境都是 `1011 passed`（Plan 2a 結束時的 828 個加上本 Task 累計的新測試），沒有 failed、error 或 warning。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/runtime/pending.py tests/runtime/test_pending.py tests/runtime/test_pending_multiprocess.py tests/runtime/test_runtime_import_layering.py
git commit -m "Add pending work protocol: markers, requests, claim and dispositions" -m "Canonical-path dirty markers, link-published requests, claim matrix inputs, C8 corrupt-file conversions, pure decide() with deferred apply_dispositions(), orphan recovery and the per-track pending summary."
```

### Task 3：observed state

**Files:**
- Create: `src/agent_context/runtime/observe.py`
- Modify: `tests/runtime/conftest.py`（新增 `make_db` fixture）、`tests/runtime/test_runtime_import_layering.py`（加入 `observe`）
- Test: `tests/runtime/test_observe.py`

**Interfaces:**
- Consumes: Task 1 的 `read_status`、`StatusCorruptError`、`HEARTBEAT_STALE_SECONDS`、`is_due`、`TrackState`、`Clock`；Task 2 的 `PendingSummary`、`pending_summary`；`store.schema.open_reader`、`SCHEMA_VERSION`、`SchemaMismatchError`、`JournalModeError`、`read_meta`。
- Produces：`DbState`、`classify_db`、`is_fatal`、`due_tracks`、`ObservedState`、`Observation`、`observe`、`notice_key`（簽名與骨架相同）。
- 設計要點：
  - `classify_db` 與 `observe` 共用私有的 `_probe_db(db_path) -> (DbState, last_clean_generation)`，在同一條唯讀連線上讀 `last_clean_generation`，不需要第二次開啟 DB。DB 檔案不存在 → `missing`（先以 `Path.exists()` 判斷，不嘗試連線，所以不會建立任何檔案）；`sqlite3.Error`（例如路徑是目錄）→ 路徑仍存在時是 `unrecognized`，不會被誤判為 `missing` 而被 rebuild 覆蓋。
  - `observe` 先讀 `status.json`；`status_generation` 在 status 可讀時也會填入 `unavailable` 與 `failed` 的結果（`status_corrupt` 為 `None`），讓 `notice_key` 在 DB 狀態與 status 都變動時仍能區分。
  - DB 位於 `state_dir` 之外時，整個 `state_dir` 在 `observe` 前後完全不變；DB 位於 `state_dir` 之內時（`LocalConfig` 允許，測試的預設 `runtime_config` 就是這樣），協定狀態檔與 DB 主檔的內容和 mtime 不變，只允許新增該 DB 自己的 `index.db-wal`、`index.db-shm`（C19）；無法辨識的 DB 在 `state_dir` 內時什麼都不會新增。
  - heartbeat 逾時以 `abs(now - heartbeat_at) > 60 秒` 判定，涵蓋時鐘回撥的未來時間戳，剛好 60 秒仍是 `running`（C17）。

- [ ] **Step 1：寫測試**

在 `tests/runtime/conftest.py` 做三處修改。

(1) 標準函式庫 import 加入 `sqlite3`：

```python
import hashlib
import os
import sqlite3
import time
from collections.abc import Callable
```

(2) 在 `from agent_context.runtime.statefiles import StateLayout` 之後加入：

```python
from agent_context.store import schema
```

(3) 檔案結尾新增 `make_db` fixture：

```python
@pytest.fixture
def make_db() -> Callable[..., Path]:
    """Builds a database with the real schema, then rewrites meta so a test can ask for an
    older or newer schema_version, a different journal mode, or a clean generation."""

    def build(
        path: Path, *, schema_version: int = schema.SCHEMA_VERSION, journal_mode: str = "WAL",
        last_clean_generation: int | None = None,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(f"PRAGMA journal_mode={journal_mode}")
            schema.create_schema(conn)
            conn.execute(
                "UPDATE meta SET schema_version = ?, last_clean_generation = ?", (schema_version, last_clean_generation),
            )
            conn.commit()
        finally:
            conn.close()
        return path

    return build
```

建立 `tests/runtime/test_observe.py`：

```python
import dataclasses
import fcntl
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime.observe import (
    classify_db,
    due_tracks,
    is_fatal,
    notice_key,
    observe,
)
from agent_context.runtime.pending import (
    PendingSummary,
    claim,
    create_request,
    marker_key,
    new_marker,
    new_run_id,
    write_marker,
)
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusFile,
    TrackState,
    write_status,
)
from agent_context.store import schema
from agent_context.store.lock import WriterLock


def _summary(*, full_sync=0, incremental=0):
    return PendingSummary(full_sync, incremental, 0, 0, None)


def _failed_track(now, *, retry_in):
    return TrackState("failed", 1, now + timedelta(seconds=retry_in), "transaction_failed", None, ())


def _idle(**tracks):
    return dataclasses.replace(StatusFile.initial(), **tracks)


def _running(clock, *, heartbeat_offset=0.0, generation=3):
    return dataclasses.replace(
        StatusFile.initial(), run_id="r1", state="running", operation="reconcile", started_at=clock.now(),
        heartbeat_at=clock.now() + timedelta(seconds=heartbeat_offset), status_generation=generation,
    )


def _failed(result="failed"):
    return TrackState(result, 1, None, "transaction_failed", None, ())


def _ok_db(runtime_config, make_db, *, last_clean_generation=1):
    return make_db(runtime_config.local.db_path, last_clean_generation=last_clean_generation)


def _observe(runtime_config, layout, clock):
    return observe(runtime_config, layout, clock=clock)


def _marker(layout, clock, name="a.md"):
    write_marker(layout, new_marker(Path("/work") / name, reason="post_tool_use", tool=None, clock=clock))


def test_classify_missing_db_creates_nothing_not_even_its_directory(tmp_path):
    db_path = tmp_path / "not-yet" / "index.db"
    assert classify_db(db_path) == "missing"
    assert not db_path.parent.exists()


@pytest.mark.parametrize(
    ("schema_version", "expected"),
    [(schema.SCHEMA_VERSION, "ok"), (schema.SCHEMA_VERSION - 1, "older"), (schema.SCHEMA_VERSION + 1, "newer")],
)
def test_classify_recognizes_our_database_by_schema_version_and_leaves_the_main_file_alone(
    tmp_path, make_db, dir_snapshot, schema_version, expected,
):
    db_path = make_db(tmp_path / "db" / "index.db", schema_version=schema_version)
    before = dir_snapshot(db_path.parent)
    assert classify_db(db_path) == expected
    after = dir_snapshot(db_path.parent)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) <= {"index.db-wal", "index.db-shm"}


def _foreign_sqlite(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.execute("INSERT INTO unrelated VALUES (1)")
    conn.commit()
    conn.close()
    return path


def _garbage(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not an sqlite database" * 20)
    return path


def _truncated(path, make_db):
    make_db(path)
    path.write_bytes(path.read_bytes()[:100])
    return path


def _non_wal(path, make_db):
    return make_db(path, journal_mode="DELETE")


@pytest.mark.parametrize("kind", ["foreign_sqlite", "garbage", "truncated", "non_wal"])
def test_classify_unrecognized_database_leaves_the_whole_directory_untouched(tmp_path, make_db, dir_snapshot, kind):
    path = tmp_path / "db" / "index.db"
    {
        "foreign_sqlite": lambda: _foreign_sqlite(path),
        "garbage": lambda: _garbage(path),
        "truncated": lambda: _truncated(path, make_db),
        "non_wal": lambda: _non_wal(path, make_db),
    }[kind]()
    before = dir_snapshot(path.parent)
    assert classify_db(path) == "unrecognized"
    assert dir_snapshot(path.parent) == before


def test_classify_a_directory_in_place_of_the_database_is_unrecognized(tmp_path):
    (tmp_path / "index.db").mkdir()
    assert classify_db(tmp_path / "index.db") == "unrecognized"


@pytest.mark.parametrize(
    ("state", "fatal"),
    [("missing", False), ("ok", False), ("older", False), ("newer", True), ("unrecognized", True)],
)
def test_only_newer_and_unrecognized_databases_are_fatal(state, fatal):
    assert is_fatal(state) is fatal


@pytest.mark.parametrize("state", ["newer", "unrecognized"])
def test_due_tracks_is_empty_for_a_fatal_database(clock, state):
    assert due_tracks(_summary(full_sync=2, incremental=3), None, state, now=clock.now()) == frozenset()


@pytest.mark.parametrize("state", ["missing", "older"])
def test_due_tracks_without_a_usable_index_turns_markers_into_full_sync_work(clock, state):
    assert due_tracks(_summary(incremental=1), None, state, now=clock.now()) == {"full_sync"}
    backoff = _idle(full_sync=_failed_track(clock.now(), retry_in=60))
    assert due_tracks(_summary(incremental=1), backoff, state, now=clock.now()) == frozenset()
    assert due_tracks(_summary(), None, state, now=clock.now()) == frozenset()


def test_due_tracks_with_a_usable_index_maps_each_kind_of_work_to_its_own_track(clock):
    now = clock.now()
    assert due_tracks(_summary(incremental=1), None, "ok", now=now) == {"incremental"}
    assert due_tracks(_summary(full_sync=1), None, "ok", now=now) == {"full_sync"}
    assert due_tracks(_summary(full_sync=1, incremental=1), None, "ok", now=now) == {"full_sync", "incremental"}
    assert due_tracks(_summary(), None, "ok", now=now) == frozenset()


def test_due_tracks_only_reports_the_track_that_is_past_its_backoff(clock):
    now = clock.now()
    mixed = _summary(full_sync=1, incremental=1)
    full_blocked = _idle(full_sync=_failed_track(now, retry_in=60))
    incremental_blocked = _idle(incremental=_failed_track(now, retry_in=60))
    assert due_tracks(mixed, full_blocked, "ok", now=now) == {"incremental"}
    assert due_tracks(mixed, incremental_blocked, "ok", now=now) == {"full_sync"}
    assert due_tracks(mixed, full_blocked, "ok", now=now + timedelta(seconds=61)) == {"full_sync", "incremental"}


def test_due_tracks_treats_a_deadline_far_in_the_future_as_due(clock):
    absurd = _idle(full_sync=_failed_track(clock.now(), retry_in=10**8))
    assert due_tracks(_summary(full_sync=1), absurd, "ok", now=clock.now()) == {"full_sync"}


def test_missing_database_is_unavailable_no_index(runtime_config, layout, clock):
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("unavailable", "no_index", None)


def test_unrecognized_older_and_newer_databases_are_unavailable(runtime_config, layout, clock, make_db):
    db_path = runtime_config.local.db_path
    make_db(db_path, journal_mode="DELETE")
    assert _observe(runtime_config, layout, clock).reason == "schema_mismatch"
    db_path.unlink()
    make_db(db_path, schema_version=schema.SCHEMA_VERSION - 1)
    assert _observe(runtime_config, layout, clock).reason == "schema_mismatch"
    db_path.unlink()
    make_db(db_path, schema_version=schema.SCHEMA_VERSION + 1)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("unavailable", "schema_newer")


def test_unavailable_wins_over_every_status_file_condition(runtime_config, layout, clock):
    layout.status.write_text("{broken")
    assert _observe(runtime_config, layout, clock).state == "unavailable"
    write_status(layout, _running(clock))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.status_generation) == ("unavailable", 3)


def test_corrupt_status_is_failed_status_corrupt_and_the_file_is_not_touched(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    layout.status.write_bytes(b"{truncated")
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("failed", "status_corrupt", None)
    assert layout.status.read_bytes() == b"{truncated"


def test_corrupt_status_wins_over_running_and_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    layout.status.write_text("[]")
    assert _observe(runtime_config, layout, clock).reason == "status_corrupt"


def test_running_with_a_fresh_heartbeat_is_running(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock, heartbeat_offset=-5))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("running", None, 3)


@pytest.mark.parametrize(
    ("offset_seconds", "expected_state"),
    [
        (-HEARTBEAT_STALE_SECONDS, "running"),
        (-HEARTBEAT_STALE_SECONDS - 0.000001, "failed"),
        (HEARTBEAT_STALE_SECONDS, "running"),
        (HEARTBEAT_STALE_SECONDS + 0.000001, "failed"),
    ],
)
def test_heartbeat_boundary_is_inclusive_in_both_time_directions(
    runtime_config, layout, clock, make_db, offset_seconds, expected_state,
):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock, heartbeat_offset=offset_seconds))
    obs = _observe(runtime_config, layout, clock)
    assert obs.state == expected_state
    assert obs.reason == ("stale_worker" if expected_state == "failed" else None)


def test_a_fresh_running_status_wins_over_recorded_failures_and_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    write_status(layout, dataclasses.replace(_running(clock), full_sync=_failed()))
    assert _observe(runtime_config, layout, clock).state == "running"


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_full_sync_failure_or_partial_is_failed(runtime_config, layout, clock, make_db, result):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(full_sync=_failed(result), incremental=_failed(result)))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("failed", "full_sync_failed")


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_incremental_failure_or_partial_is_failed(runtime_config, layout, clock, make_db, result):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(incremental=_failed(result)))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("failed", "incremental_failed")


def test_completed_with_errors_is_not_a_failure(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(full_sync=TrackState("completed_with_errors", 0, None, None, None, ())))
    assert _observe(runtime_config, layout, clock).state == "clean"


def test_recorded_failures_win_over_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    write_status(layout, _idle(incremental=_failed()))
    assert _observe(runtime_config, layout, clock).reason == "incremental_failed"


def test_pending_marker_is_requested_dirty_markers(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "dirty_markers")


def test_pending_request_or_corrupt_file_is_requested_reconcile_request(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").write_bytes(b"{broken")
    assert _observe(runtime_config, layout, clock).reason == "reconcile_request"
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").unlink()
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "reconcile_request")


def test_leftover_processing_files_count_as_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    claim(
        layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None,
        allow_rebuild=True, claim_markers=True, unknown=(),
    )
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "dirty_markers")


def test_a_database_that_never_completed_a_clean_reconcile_is_requested(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db, last_clean_generation=None)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "never_reconciled")


def test_everything_in_order_is_clean(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    assert _observe(runtime_config, layout, clock).state == "clean"
    write_status(layout, dataclasses.replace(StatusFile.initial(), status_generation=9))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("clean", None, 9)


def test_a_heartbeat_update_does_not_change_the_generation_or_the_notice_key(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    first = _observe(runtime_config, layout, clock)
    clock.advance(5)
    write_status(layout, _running(clock))
    second = _observe(runtime_config, layout, clock)
    assert first == second
    assert notice_key(first) == notice_key(second) == (3, "running", None)


def test_notice_key_changes_when_a_running_worker_is_observed_as_stale(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    running_key = notice_key(_observe(runtime_config, layout, clock))
    clock.advance(HEARTBEAT_STALE_SECONDS + 1)
    stale = _observe(runtime_config, layout, clock)
    assert notice_key(stale) == (3, "failed", "stale_worker") != running_key


def test_a_long_sleep_looks_stale_until_the_worker_heartbeats_again(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    clock.advance(8 * 3600)
    assert _observe(runtime_config, layout, clock).reason == "stale_worker"
    write_status(layout, _running(clock))
    assert _observe(runtime_config, layout, clock).state == "running"


def test_observe_changes_nothing_in_the_state_dir(runtime_config, tmp_path, layout, clock, make_db, dir_snapshot):
    config = dataclasses.replace(
        runtime_config, local=dataclasses.replace(runtime_config.local, db_path=tmp_path / "db" / "index.db"),
    )
    make_db(config.local.db_path, last_clean_generation=1)
    _marker(layout, clock)
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").write_bytes(b"{broken")
    create_request(layout, operation="rebuild", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(layout, _running(clock))
    state_before = dir_snapshot(layout.root)
    db_before = dir_snapshot(config.local.db_path.parent)
    for _ in range(2):
        observe(config, layout, clock=clock)
    assert dir_snapshot(layout.root) == state_before
    db_after = dir_snapshot(config.local.db_path.parent)
    assert {name: db_after[name] for name in db_before} == db_before
    assert set(db_after) - set(db_before) <= {"index.db-wal", "index.db-shm"}


def test_observe_does_not_create_a_missing_state_dir(runtime_config, tmp_path, make_db, clock):
    config = dataclasses.replace(
        runtime_config, local=dataclasses.replace(runtime_config.local, db_path=tmp_path / "db" / "index.db"),
    )
    make_db(config.local.db_path, last_clean_generation=1)
    layout = StateLayout(config.local.state_dir)
    assert observe(config, layout, clock=clock).state == "clean"
    assert not config.local.state_dir.exists()


def test_observe_neither_waits_for_nor_takes_the_writer_or_guard_lock(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    results = []
    with WriterLock(layout.writer_lock):
        with open(layout.wake_lock, "a+") as guard:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
            worker = threading.Thread(target=lambda: results.append(_observe(runtime_config, layout, clock)))
            worker.start()
            worker.join(timeout=10)
            assert not worker.is_alive()
    assert results[0].state == "clean"


def test_with_the_database_inside_state_dir_only_that_databases_sidecars_may_appear(
    runtime_config, layout, clock, make_db, dir_snapshot,
):
    db_path = make_db(runtime_config.local.db_path, last_clean_generation=1)
    assert db_path.parent == layout.root
    _marker(layout, clock)
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(layout, _running(clock))
    before = dir_snapshot(layout.root)
    for _ in range(2):
        _observe(runtime_config, layout, clock)
    after = dir_snapshot(layout.root)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) <= {"index.db-wal", "index.db-shm"}
    assert before["index.db"] == after["index.db"]
    assert before["status.json"] == after["status.json"]
    assert not any((layout.root / name).exists() for name in ("wake.token", "wake.lock", "writer.lock"))


@pytest.mark.parametrize("kind", ["foreign_sqlite", "non_wal"])
def test_with_an_unrecognized_database_inside_state_dir_nothing_at_all_appears(
    runtime_config, layout, clock, make_db, dir_snapshot, kind,
):
    db_path = runtime_config.local.db_path
    _foreign_sqlite(db_path) if kind == "foreign_sqlite" else make_db(db_path, journal_mode="DELETE")
    write_status(layout, dataclasses.replace(StatusFile.initial(), status_generation=2))
    before = dir_snapshot(layout.root)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("unavailable", "schema_mismatch")
    assert dir_snapshot(layout.root) == before
```

在 `LAYERED_MODULES` 加入 `observe`：

```python
LAYERED_MODULES = [
    "agent_context.runtime.statefiles",
    "agent_context.runtime.status",
    "agent_context.runtime.pending",
    "agent_context.runtime.observe",
]
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

實際輸出（節錄）：

```text
==================================== ERRORS ====================================
________________ ERROR collecting tests/runtime/test_observe.py ________________
ImportError while importing test module '/private/tmp/plan2b-parta-verify/tests/runtime/test_observe.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/runtime/test_observe.py:10: in <module>
    from agent_context.runtime.observe import (
E   ModuleNotFoundError: No module named 'agent_context.runtime.observe'
=========================== short test summary info ============================
ERROR tests/runtime/test_observe.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error in 0.70s
```

- [ ] **Step 3：實作 `observe.py`**

`src/agent_context/runtime/observe.py`：

```python
"""Read-only observed state (spec 6.7) and the shared DB-state / due-track decisions (C5, C21).

This module only ever reads: it takes neither the writer lock nor the guard lock, never
creates a directory, and opens the database through schema.open_reader, the one reader
that already refuses to leave anything next to a database that is not ours (C19). It may
import store.schema; importing the sync core would make every hook pay for it.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_context.runtime.pending import PendingSummary, pending_summary
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusCorruptError,
    StatusFile,
    TrackName,
    TrackState,
    is_due,
    read_status,
)
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.store import schema

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

DbState = Literal["missing", "ok", "older", "newer", "unrecognized"]
ObservedState = Literal["unavailable", "running", "failed", "requested", "clean"]


@dataclass(frozen=True)
class Observation:
    state: ObservedState
    reason: str | None
    status_generation: int | None


_UNAVAILABLE_REASON: dict[DbState, str] = {
    "missing": "no_index",
    "older": "schema_mismatch",
    "unrecognized": "schema_mismatch",
    "newer": "schema_newer",
}


def is_fatal(state: DbState) -> bool:
    return state in ("newer", "unrecognized")


def _probe_db(db_path: Path) -> tuple[DbState, int | None]:
    """Classify the database and, when it is ours and current, return its
    last_clean_generation from the same read-only connection."""
    if not db_path.exists():
        return "missing", None
    try:
        conn = schema.open_reader(db_path)
    except schema.SchemaMismatchError as exc:
        if exc.found is None:
            return "unrecognized", None
        return ("older" if exc.found < schema.SCHEMA_VERSION else "newer"), None
    except schema.JournalModeError:
        return "unrecognized", None
    except sqlite3.Error:
        # Lost a race with a deletion, or the path is unreadable; the second case must
        # never be mistaken for "no index yet" and rebuilt over.
        return ("missing" if not db_path.exists() else "unrecognized"), None
    try:
        return "ok", schema.read_meta(conn)["last_clean_generation"]
    finally:
        conn.close()


def classify_db(db_path: Path) -> DbState:
    return _probe_db(db_path)[0]


def due_tracks(
    summary: PendingSummary, status: StatusFile | None, db_state: DbState, *, now: datetime,
) -> frozenset[TrackName]:
    """Which tracks have pending work AND are past their backoff deadline (C21). `status` is
    None when status.json is absent or unreadable: both tracks then count as due."""
    if is_fatal(db_state):
        return frozenset()
    full_sync = status.full_sync if status is not None else TrackState.initial()
    incremental = status.incremental if status is not None else TrackState.initial()
    due: set[TrackName] = set()
    # Without a usable index every marker has to wait for a full sync, so it is full_sync work.
    needs_full_sync = summary.full_sync_work > 0 or (db_state != "ok" and summary.incremental_work > 0)
    if needs_full_sync and is_due(full_sync, now):
        due.add("full_sync")
    if db_state == "ok" and summary.incremental_work > 0 and is_due(incremental, now):
        due.add("incremental")
    return frozenset(due)


def _heartbeat_is_stale(status: StatusFile, now: datetime) -> bool:
    assert status.heartbeat_at is not None
    # Compared as an absolute distance so a heartbeat stamped in the future (clock moved
    # back) cannot keep a dead worker looking alive.
    return abs(now - status.heartbeat_at) > timedelta(seconds=HEARTBEAT_STALE_SECONDS)


def observe(config: AppConfig, layout: StateLayout, *, clock: Clock) -> Observation:
    now = clock.now()
    try:
        status = read_status(layout)
        corrupt = False
    except StatusCorruptError:
        status, corrupt = None, True
    generation = status.status_generation if status is not None else None

    db_state, last_clean_generation = _probe_db(config.local.db_path)
    if db_state != "ok":
        return Observation("unavailable", _UNAVAILABLE_REASON[db_state], generation)
    if corrupt:
        return Observation("failed", "status_corrupt", None)
    if status is not None:
        if status.state == "running":
            if _heartbeat_is_stale(status, now):
                return Observation("failed", "stale_worker", generation)
            return Observation("running", None, generation)
        if status.full_sync.last_result in ("failed", "partial"):
            return Observation("failed", "full_sync_failed", generation)
        if status.incremental.last_result in ("failed", "partial"):
            return Observation("failed", "incremental_failed", generation)
    summary = pending_summary(layout)
    if summary.full_sync_work or summary.incremental_work:
        return Observation("requested", "reconcile_request" if summary.full_sync_work else "dirty_markers", generation)
    if last_clean_generation is None:
        return Observation("requested", "never_reconciled", generation)
    return Observation("clean", None, generation)


def notice_key(observation: Observation) -> tuple[int | None, str, str | None]:
    return (observation.status_generation, observation.state, observation.reason)
```

- [ ] **Step 4：執行 runtime 測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

預期：`236 passed`（本 Task 新增 `test_observe.py` 52、分層測試 1）。

- [ ] **Step 5：全套測試**

```bash
.venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```
預期：兩個環境都是 `1064 passed`（Plan 2a 結束時的 828 個加上本 Task 累計的新測試），沒有 failed、error 或 warning。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/runtime/observe.py tests/runtime/conftest.py tests/runtime/test_observe.py tests/runtime/test_runtime_import_layering.py
git commit -m "Add observed state, DB state classification and due-track decision" -m "classify_db reuses open_reader's two-phase probe so foreign or non-WAL databases are left untouched; observe() follows the spec 6.7 order with status_corrupt and stale_worker, and never takes a lock or writes a file."
```

### Task 4：wake token 與 guard lock

**Files:**
- Create: `src/agent_context/runtime/wake.py`
- Modify: `tests/runtime/test_runtime_import_layering.py`（加入 `wake`）
- Test: `tests/runtime/test_wake.py`、`tests/runtime/test_wake_multiprocess.py`

**Interfaces:**
- Consumes: Task 1 的 `StateLayout`、`atomic_write_json`、`format_utc`、`parse_utc`、`fsync_dir`、`Clock`；`config.models.WakeSettings`。
- Produces：`WakeToken`、`Spawner`、`LaunchOutcome`、`read_token`、`try_launch`、`release_own_token`（簽名與骨架相同）。
- 設計要點：
  - guard lock 是私有的 `_guard(layout, wait_seconds=..., poll_seconds=...)`：`fcntl.flock(LOCK_EX | LOCK_NB)` 加有上限的輪詢（launcher 用 `guard_wait_ms`），逾時 raise 私有的 `_GuardBusy`。`release_own_token` 不設上限，以 `retry_interval_seconds` 重試直到刪除自己的 token 或確認已被取代、不存在。
  - 過期判定是 `abs(now - created_at) <= stale_seconds` 仍有效，同時涵蓋過去與未來方向（C17）。spawner 在釋放 guard 之後才呼叫；spawner 失敗時只刪除自己的 token。
  - 測試中的 guard 競爭，單程序檔（`test_wake.py`）用同一程序內另一個 file descriptor 持有 `wake.lock`（`flock` 以 open file description 為單位，等同另一個程序）；`test_wake_multiprocess.py` 再用真實子程序持有。

- [ ] **Step 1：寫測試**

建立 `tests/runtime/test_wake.py`：

```python
import fcntl
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agent_context.config.models import WakeSettings
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import atomic_write_json, format_utc
from agent_context.runtime.wake import read_token, release_own_token, try_launch

WAKE = WakeSettings()
STALE = timedelta(seconds=WAKE.stale_seconds)


class RecordingSpawner:
    def __init__(self, *, fail=False, before=None):
        self.calls: list[str] = []
        self._fail = fail
        self._before = before

    def __call__(self, token_id):
        self.calls.append(token_id)
        if self._before is not None:
            self._before()
        if self._fail:
            raise OSError("cannot spawn")


def _write_token(layout, token_id, created_at, *, owner_pid=4242):
    atomic_write_json(layout.wake_token, {"token_id": token_id, "owner_pid": owner_pid, "created_at": format_utc(created_at)})


def test_without_a_token_a_launcher_writes_one_and_spawns_a_worker(layout, clock):
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    token = read_token(layout)
    assert spawner.calls == [token.token_id]
    assert (token.owner_pid, token.created_at) == (os.getpid(), clock.now())
    assert sorted(p.name for p in layout.root.iterdir() if p.is_file()) == ["wake.lock", "wake.token"]


def test_a_live_token_means_a_worker_is_already_responsible(layout, clock):
    _write_token(layout, "A", clock.now() - timedelta(seconds=10))
    before = layout.wake_token.read_bytes()
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "already_pending"
    assert spawner.calls == [] and layout.wake_token.read_bytes() == before


def test_an_expired_token_is_replaced_by_a_new_one(layout, clock):
    _write_token(layout, "A", clock.now() - STALE - timedelta(seconds=1))
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    assert read_token(layout).token_id == spawner.calls[0] != "A"


@pytest.mark.parametrize(
    ("created_offset", "expected"),
    [
        (-STALE, "already_pending"),
        (-STALE - timedelta(microseconds=1), "spawned"),
        (STALE, "already_pending"),
        (STALE + timedelta(microseconds=1), "spawned"),
    ],
)
def test_expiry_boundaries_are_inclusive_in_the_past_and_in_the_future(layout, clock, created_offset, expected):
    _write_token(layout, "A", clock.now() + created_offset)
    assert try_launch(layout, WAKE, RecordingSpawner(), clock=clock) == expected


def test_the_stale_threshold_comes_from_the_wake_settings(layout, clock):
    _write_token(layout, "A", clock.now() - timedelta(seconds=11))
    assert try_launch(layout, replace(WAKE, stale_seconds=10), RecordingSpawner(), clock=clock) == "spawned"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{truncated",
        b"[]",
        b"{}",
        b'{"token_id": "A", "owner_pid": 1}',
        b'{"token_id": "A", "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "", "owner_pid": 1, "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "A", "owner_pid": "1", "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "A", "owner_pid": 1, "created_at": "2026-10-08T00:00:00"}',
    ],
)
def test_an_incomplete_unparseable_or_naive_token_is_replaced(layout, clock, content):
    layout.wake_token.write_bytes(content)
    assert read_token(layout) is None
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    assert read_token(layout).token_id == spawner.calls[0]


def test_a_failed_spawn_removes_the_launchers_own_token(layout, clock):
    spawner = RecordingSpawner(fail=True)
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert len(spawner.calls) == 1
    assert not layout.wake_token.exists()


def test_a_failed_spawn_never_removes_a_token_that_replaced_its_own(layout, clock):
    spawner = RecordingSpawner(fail=True, before=lambda: _write_token(layout, "B", clock.now()))
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert read_token(layout).token_id == "B"


def test_release_deletes_only_the_token_it_owns(layout, clock):
    first = RecordingSpawner()
    assert try_launch(layout, WAKE, first, clock=clock) == "spawned"
    clock.advance(WAKE.stale_seconds + 1)
    second = RecordingSpawner()
    assert try_launch(layout, WAKE, second, clock=clock) == "spawned"
    release_own_token(layout, first.calls[0])
    assert read_token(layout).token_id == second.calls[0]
    release_own_token(layout, second.calls[0])
    assert not layout.wake_token.exists()


def test_release_with_no_token_is_a_no_op(layout):
    release_own_token(layout, "A")
    assert not layout.wake_token.exists()


def test_read_token_reports_what_was_written_and_needs_no_lock(layout, clock):
    _write_token(layout, "A", clock.now(), owner_pid=77)
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        token = read_token(layout)
    assert (token.token_id, token.owner_pid, token.created_at) == ("A", 77, clock.now())


def test_a_launcher_gives_up_when_the_guard_stays_busy_and_leaves_pending_work_alone(layout, clock):
    write_marker(layout, new_marker(Path("/work/a.md"), reason="post_tool_use", tool=None, clock=clock))
    pending_before = sorted(p.name for p in layout.dirty_dir.iterdir())
    spawner = RecordingSpawner()
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        started = time.monotonic()
        outcome = try_launch(layout, WAKE, spawner, clock=clock)
        waited = time.monotonic() - started
    assert outcome == "guard_busy"
    assert waited >= WAKE.guard_wait_ms / 1000 * 0.8
    assert spawner.calls == [] and not layout.wake_token.exists()
    assert sorted(p.name for p in layout.dirty_dir.iterdir()) == pending_before


def _hold_guard_for(layout, seconds, *, then=None):
    handle = open(layout.wake_lock, "a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)

    def release():
        if then is not None:
            then()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()

    timer = threading.Timer(seconds, release)
    timer.start()
    return timer


def test_release_keeps_retrying_through_guard_contention_until_the_token_is_gone(layout, clock):
    _write_token(layout, "A", clock.now())
    timer = _hold_guard_for(layout, 0.3)
    started = time.monotonic()
    release_own_token(layout, "A", retry_interval_seconds=0.005)
    waited = time.monotonic() - started
    timer.join()
    assert waited >= 0.25
    assert not layout.wake_token.exists()


def test_release_stops_once_the_token_turns_out_to_belong_to_someone_else(layout, clock):
    _write_token(layout, "A", clock.now())
    timer = _hold_guard_for(layout, 0.2, then=lambda: _write_token(layout, "B", clock.now()))
    release_own_token(layout, "A", retry_interval_seconds=0.005)
    timer.join()
    assert read_token(layout).token_id == "B"


class _NaiveClock:
    def now(self):
        return datetime(2026, 10, 8)


def test_a_launcher_with_a_naive_clock_writes_no_token_and_spawns_nothing(layout, taipei_tz):
    spawner = RecordingSpawner()
    with pytest.raises(ValueError):
        try_launch(layout, WAKE, spawner, clock=_NaiveClock())
    assert spawner.calls == [] and not layout.wake_token.exists()
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_token_written_under_a_non_utc_local_zone_carries_the_utc_time(layout, clock, taipei_tz):
    assert try_launch(layout, WAKE, RecordingSpawner(), clock=clock) == "spawned"
    assert '"created_at": "2026-10-08T00:00:00+00:00"' in layout.wake_token.read_text(encoding="utf-8")
    assert read_token(layout).created_at == clock.now()
```

建立 `tests/runtime/test_wake_multiprocess.py`：

```python
import subprocess
import sys
import time
from dataclasses import replace

from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.wake import read_token, release_own_token, try_launch

_HOLD_GUARD = """
import fcntl, sys, time
handle = open(sys.argv[1], "a+")
fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
print("locked", flush=True)
time.sleep(float(sys.argv[2]))
"""

_LAUNCH = """
import os, sys, time
from pathlib import Path
from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout
from agent_context.runtime.wake import try_launch

layout = StateLayout(Path(sys.argv[1]))
counter = Path(sys.argv[2])
start_at = float(sys.argv[3])

def spawner(token_id):
    fd = os.open(counter, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    os.write(fd, (token_id + "\\n").encode())
    os.close(fd)

while time.time() < start_at:
    pass
print(try_launch(layout, WakeSettings(guard_wait_ms=5000), spawner, clock=SYSTEM_CLOCK), flush=True)
"""


def _spawn(script, child_env, *args):
    return subprocess.Popen(
        [sys.executable, "-c", script, *map(str, args)],
        env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _hold_guard(layout, child_env, seconds):
    proc = _spawn(_HOLD_GUARD, child_env, layout.wake_lock, seconds)
    assert proc.stdout.readline().strip() == "locked", proc.stderr.read()
    return proc


def _reap(proc):
    stdout, stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0, stderr
    return stdout


def test_a_guard_held_by_another_process_makes_a_launcher_give_up(layout, child_env):
    holder = _hold_guard(layout, child_env, 1.0)
    try:
        spawned = []
        outcome = try_launch(layout, replace(WakeSettings(), guard_wait_ms=50), spawned.append, clock=SYSTEM_CLOCK)
    finally:
        _reap(holder)
    assert outcome == "guard_busy"
    assert spawned == [] and not layout.wake_token.exists()


def test_a_worker_cleaning_up_waits_out_a_guard_held_by_another_process(layout, child_env):
    token_ids = []
    assert try_launch(layout, WakeSettings(), token_ids.append, clock=SYSTEM_CLOCK) == "spawned"
    holder = _hold_guard(layout, child_env, 0.6)
    try:
        started = time.monotonic()
        release_own_token(layout, token_ids[0])
        waited = time.monotonic() - started
    finally:
        _reap(holder)
    assert waited >= 0.3
    assert read_token(layout) is None and not layout.wake_token.exists()


def test_eight_simultaneous_launchers_start_exactly_one_worker(layout, tmp_path, child_env):
    counter = tmp_path / "spawns.txt"
    start_at = time.time() + 1.5
    procs = [_spawn(_LAUNCH, child_env, layout.root, counter, start_at) for _ in range(8)]
    outcomes = sorted(_reap(proc).strip() for proc in procs)
    assert outcomes == ["already_pending"] * 7 + ["spawned"]
    assert counter.read_text().split() == [read_token(layout).token_id]
```

在 `LAYERED_MODULES` 加入 `wake`，清單完成後如下：

```python
LAYERED_MODULES = [
    "agent_context.runtime.statefiles",
    "agent_context.runtime.status",
    "agent_context.runtime.pending",
    "agent_context.runtime.observe",
    "agent_context.runtime.wake",
]
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

實際輸出（節錄）：

```text
==================================== ERRORS ====================================
_________________ ERROR collecting tests/runtime/test_wake.py __________________
ImportError while importing test module '/private/tmp/plan2b-parta-verify/tests/runtime/test_wake.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/runtime/test_wake.py:14: in <module>
    from agent_context.runtime.wake import read_token, release_own_token, try_launch
E   ModuleNotFoundError: No module named 'agent_context.runtime.wake'
___________ ERROR collecting tests/runtime/test_wake_multiprocess.py ___________
ImportError while importing test module '/private/tmp/plan2b-parta-verify/tests/runtime/test_wake_multiprocess.py'.
Hint: make sure your test modules/packages have valid Python names.
Traceback:
tests/runtime/test_wake_multiprocess.py:8: in <module>
    from agent_context.runtime.wake import read_token, release_own_token, try_launch
E   ModuleNotFoundError: No module named 'agent_context.runtime.wake'
=========================== short test summary info ============================
ERROR tests/runtime/test_wake.py
ERROR tests/runtime/test_wake_multiprocess.py
!!!!!!!!!!!!!!!!!!! Interrupted: 2 errors during collection !!!!!!!!!!!!!!!!!!!!
2 errors in 1.06s
```

- [ ] **Step 3：實作 `wake.py`**

`src/agent_context/runtime/wake.py`：

```python
"""Wake token and guard lock (spec 6.4, C12, C17): at most one detached worker is started
per burst of pending work, and a worker only ever removes its own token.

Every create / replace / delete of wake.token happens inside the guard lock (wake.lock),
which is held for microseconds. A launcher gives up after guard_wait_ms and leaves the
work pending; a worker cleaning up its own token must not give up (release_own_token).
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

from agent_context.runtime.statefiles import Clock, StateLayout, atomic_write_json, format_utc, fsync_dir, parse_utc

if TYPE_CHECKING:
    from agent_context.config.models import WakeSettings

LaunchOutcome = Literal["spawned", "already_pending", "guard_busy", "spawn_failed"]

_GUARD_POLL_SECONDS = 0.002


@dataclass(frozen=True)
class WakeToken:
    token_id: str
    owner_pid: int
    created_at: datetime


class Spawner(Protocol):
    def __call__(self, token_id: str) -> None: ...


class _GuardBusy(Exception):
    pass


@contextmanager
def _guard(layout: StateLayout, *, wait_seconds: float, poll_seconds: float = _GUARD_POLL_SECONDS) -> Iterator[None]:
    handle = open(layout.wake_lock, "a+")
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise _GuardBusy from exc
                time.sleep(poll_seconds)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def read_token(layout: StateLayout) -> WakeToken | None:
    """Unlocked read. A token that is missing, unparseable, incomplete or carries a naive
    timestamp is None: all of them mean "no worker is responsible"."""
    try:
        data = json.loads(layout.wake_token.read_bytes())
        token_id, owner_pid = data["token_id"], data["owner_pid"]
        if not isinstance(token_id, str) or not token_id or isinstance(owner_pid, bool) or not isinstance(owner_pid, int):
            return None
        return WakeToken(token_id, owner_pid, parse_utc(data["created_at"]))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _is_live(token: WakeToken, now: datetime, stale_seconds: int) -> bool:
    # A creation time more than stale_seconds in the future (clock moved back) is as
    # untrustworthy as one that old, so the distance is measured in both directions.
    return abs(now - token.created_at) <= timedelta(seconds=stale_seconds)


def try_launch(layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clock: Clock) -> LaunchOutcome:
    now = clock.now()
    try:
        with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
            existing = read_token(layout)
            if existing is not None and _is_live(existing, now, wake.stale_seconds):
                return "already_pending"
            token = WakeToken(secrets.token_hex(16), os.getpid(), now)
            atomic_write_json(
                layout.wake_token,
                {"token_id": token.token_id, "owner_pid": token.owner_pid, "created_at": format_utc(token.created_at)},
            )
    except _GuardBusy:
        return "guard_busy"
    # Outside the guard on purpose: starting a process must never hold up other launchers.
    try:
        spawner(token.token_id)
    except Exception:
        release_own_token(layout, token.token_id)
        return "spawn_failed"
    return "spawned"


def release_own_token(layout: StateLayout, token_id: str, *, retry_interval_seconds: float = 0.01) -> None:
    """Delete wake.token only if it still carries `token_id`. Unlike a launcher this never
    gives up on a busy guard lock: leaving a live token behind would make later launchers
    believe a worker is on its way (spec 6.4)."""
    while True:
        try:
            with _guard(layout, wait_seconds=0, poll_seconds=retry_interval_seconds):
                current = read_token(layout)
                if current is not None and current.token_id == token_id:
                    layout.wake_token.unlink(missing_ok=True)
                    fsync_dir(layout.root)
                return
        except _GuardBusy:
            time.sleep(retry_interval_seconds)
```

- [ ] **Step 4：執行 runtime 測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

預期：`267 passed`（本 Task 新增 `test_wake.py` 27、`test_wake_multiprocess.py` 3、分層測試 1）。

- [ ] **Step 5：全套測試與 Part A 驗收**

```bash
.venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```
預期：兩個環境都是 `1095 passed`（Plan 2a 結束時的 828 個加上本 Task 累計的新測試），沒有 failed、error 或 warning。

Part A 驗收：

```bash
git status --short
git diff --stat 01f6d97 -- src tests
git diff 01f6d97 --name-only -- src | grep -v '^src/agent_context/runtime/' ; true
```

預期：`git status --short` 在 commit 前只列出本 Task 的檔案；`src` 底下被改動的檔案全在 `src/agent_context/runtime/`（最後一行指令沒有輸出），表示 Part A 沒有改動 Plan 2a 的程式碼，CLI 行為不變。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/runtime/wake.py tests/runtime/test_wake.py tests/runtime/test_wake_multiprocess.py tests/runtime/test_runtime_import_layering.py
git commit -m "Add wake token and guard lock" -m "try_launch elects at most one worker per burst of pending work under the wake.lock guard; release_own_token retries until its own token is gone or replaced. Token expiry is bounded in both time directions (C17)."
```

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
- 唯讀（C19）：DB 位於 `state_dir` 之外時，執行前後整個 `state_dir` 的檔案集合、內容 hash、mtime 完全相同；DB 位於 `state_dir` 之內時，協定狀態檔與 DB 主檔的內容和 mtime 不變，只允許新增該 DB 自己的 `-wal`／`-shm`；DB 目錄的其餘斷言依 C19；另一程序持有 writer lock 或 guard lock 時 `doctor` 照常完成。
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
