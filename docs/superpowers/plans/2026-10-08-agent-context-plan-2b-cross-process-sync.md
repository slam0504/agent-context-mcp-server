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
| **Plan 2b Part C（PR 3）** | Task 11：損壞 status 修復與 state I/O cooldown；Task 12：狀態檔特殊檔案防護；Task 10：`doctor`（依序） | 損壞的 `status.json` 會被修復、狀態目錄持續失敗時 hook 不再每次喚醒 worker；路徑類型穩定時，狀態檔讀取不再被 FIFO 等特殊檔案卡住；`agent-context doctor` |
| Plan 3 | query／MCP | 依 spec |
| Plan 4 | hooks：payload decoder、真實 payload fixture、SessionStart `source` 過濾、hook 註冊、8.4 第 2／4／5／10 項環境驗證 | 呼叫本計畫的 launcher |
| Plan 5 | 評估 | 依 spec |

拆分理由：Part A 是只碰狀態檔的協定原語，可用假的 spawner 與多程序測試獨立驗收；Part B 才把原語接上同步核心與 CLI；`doctor` 是唯讀的獨立功能，審查重點不同（混合 scope 拆票規則）；Task 12 的特殊檔案防護改的是 Part A／B 共用的讀取點，行為影響範圍與新增 `doctor` 不同，獨立成前置 Task（各自的 commit、完整測試與回退邊界）。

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

## 已裁決契約（審查結論：mailroom msg 1001、1004；C1–C17 由 Task 0 寫入 spec v3.7，C18 只約束本計畫的測試；C24 為 Part C 的裁決，msg 1138，由 Task 11 寫入 spec）

**C1 dirty marker 以 canonical 路徑為 key。** `dirty/<sha256(canonical_abs_path)>.json`，payload：`path`（canonical 絕對路徑；不存在的路徑依 Plan 2a `_resolve_target_path` 的祖先規則）、`reason`、`tool`、`created_at`。launcher 只做輕量前置過濾（位於任一 `roots[].path` 或 `scan_roots[].path` 之下，否則不建 marker）；identity 對應在 writer lease 內進行。

**C2 marker 完成條件由 sync 核心的同一份分類產生**（Task 5）。核心對每個 marker 路徑回報 `completed` 或 `unresolved`，不由呼叫端以 `claims ⊆ processed` 推算：
- completed：該路徑對應到的每個 identity 都是 `processed` 或已確認 `not_a_document`；或路徑可證明不屬於任何來源（零 identity，且不位於任何 discovery 失敗的 scan root 之下、也不位於 `PlannedRun.blocked_repo_paths` 的任何路徑之下）。
- unresolved：任一對應 identity 被 blocked（`planned_error`、`root_path is None`、不在 plan）或所屬 source 無法列舉；或零 identity 但路徑位於 discovery 失敗的 scan root、或 `blocked_repo_paths` 中某個路徑之下。unresolved 讓 incremental 結果為 `partial`。
- `blocked_repo_paths`（r2 審查第 1 項）：`RepoRecord` 在 `ambiguous`／`git_error` 時 `main_checkout` 為 `None`，`plan_run` 也沒有保留 `RepoEvidence`，核心無法判斷路徑是否位於壞 repo 之下。`plan_run` 新增 `PlannedRun.blocked_repo_paths: tuple[Path, ...]`：ambiguous repo 的每個 observed checkout toplevel、git_error repo 的 observed repo path，皆為 canonical 路徑、排序去重。同一個 scan root 內與壞 repo 無關的路徑不受影響，不得把整個 scan root 判成 unresolved。
- 判定所用的分類（每個路徑的 identity 集合與解析結果、無法證明路徑不屬於任何來源的根）在核心執行當下取得一次；核心結束後只使用這份紀錄，不再對路徑重新解析或重新認領，所以核心執行期間 symlink root 被改指，不會讓判定和核心實際處理的檔案不一致（Part B 程式碼審查的裁決，commit e278afb）。
- `claims` 只作診斷。Plan 2a 的 `index_identities*` 保留不刪，Plan 2b 不使用。

**C3 heartbeat。** `HEARTBEAT_INTERVAL_SECONDS = 5`、`HEARTBEAT_STALE_SECONDS = 60`，常數不開放設定。coordinator 在寫入 `running` 後啟動 heartbeat 執行緒（daemon 只作程序退出的保險），涵蓋 full-sync 與 marker 兩段 `plan_run`；status 寫入以程序內 `threading.Lock` 序列化；正常結束必須 set stop event → join → 再寫 idle。

**C4 退避。** `BASE_DELAY_SECONDS = 30`、`MAX_DELAY_SECONDS = 1800`，常數。`backoff_delay(n)` 以飽和方式計算（n 超過讓延遲達到上限的門檻時直接回上限，不計算任意大的 `2**(n-1)`）；損壞 status 中的極大或負數整數也有界。

**C5 DB 狀態分類。** launcher、coordinator、observe 共用同一個唯讀判定 `classify_db(db_path) -> DbState`（Task 3），`DbState = Literal["missing", "ok", "older", "newer", "unrecognized"]`：
- `missing`：DB 不存在 → 合併結果一律走 `rebuild_locked`（首次建置，spec 6.3）。
- `older`：`SchemaMismatchError.found` 為整數且小於目前版本 → 合併結果升級為 `rebuild`（reasons 加 `schema_mismatch`）。
- `newer`：`found` 大於目前版本 → 不降版。
- `unrecognized`：`found is None`（外來 SQLite、損壞、無法辨識）、`JournalModeError`，或通過主檔身分檢查（有可讀的整數 `meta.schema_version`）但 `meta` 的欄位版面不完整（讀取 `meta` 失敗；SQLite 可能已替它留下 `-wal`／`-shm`，見 C19）→ 保留檔案，不 rebuild、不覆寫（沿用 Plan 2a 的 fail-closed 契約與人工移除指示）。
- `newer`／`unrecognized` 合稱 fatal（r2 審查第 2 項）：PostToolUse launcher 與 `manual_index` 只寫 marker，不建立任何 request；`launch_session_start` 依 spec 6.9 確保 `requests/pending/` 有涵蓋全範圍 reconcile 的 request（已有就不重複建立，`processing/` 內的不算；fatal DB 照樣確保，留待修復後處理）。所有 launcher、`release_and_recheck`、`wake_if_pending`、逾時 worker 的重新檢查在 fatal 時都不做 wake election，避免 worker 反覆執行必然失敗的工作。observe 回 `unavailable`（`schema_newer`／`schema_mismatch`），`doctor` 給人工處理指示。coordinator 在 fatal 時的記帳依 C22。
- DB `missing` 或 `older`、而 pending 只有 marker 沒有 request（launcher 在兩步之間被終止）：`worker`、`manual_reconcile`、`manual_rebuild` 的 coordinator 合成一筆 full-sync 工作（`manual_index` 不得合成或執行 full sync，見 C20）（`missing` → `reconcile`／`all`／`no_index`，走首次建置；`older` → `rebuild`／`all`／`schema_mismatch`），在同一個 lease 內先完成 full sync 再處理 marker。合成工作不落檔；失敗時照常記 `full_sync` 失敗與退避，marker 放回。

**C6 lease 內的 `deferred`。** 核心在 lease 內回 `deferred` 時，只有實際認領並放回工作的 track 記一次 `failed`（保留原 `reason_code`）、設定退避；`lock_busy` 不記失敗。對外的 `CoordinatorResult.outcome` 保留 `deferred`（CLI exit 0），status track 記 `failed`；spec 6.6 明定這個對應。

**C7 track 狀態轉換**（取代 r1 骨架中只看 `RunResult` 的寫法）：
- 部分範圍 reconcile 成功：`full_sync` TrackState 完全不變（`last_result`、`consecutive_failures`、`next_retry_after` 都保留），避免隱藏既有失敗。
- `incremental.last_result` 為 `failed` 或 `partial` 都觀察為 `failed`／`incremental_failed`（spec 6.7 第 5 列 v3.7 改寫）。
- `status.json` 無法解析：reader 回 `failed`／`status_corrupt`（唯讀，判定順序在 `unavailable` 之後、`running` 之前）；只有取得 lease 的 writer 能修復它（C24：重建、`status_generation` 以 epoch 微秒數作為 seed、不算失敗）並寫 log；`doctor` exit 1。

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
- **R1** initial `running` status 實際寫入失敗（包括 C24 的損壞 status 修復寫入） → `failed`／`state_write_failed`，`status_write_failed` 為 `"initial"`，兩個階段都沒執行；本次 release 後不做 wake election。`state_write_failed` 與 `status_write_failed`（`"initial"`／`"final"`）只在真的有一次 `write_status` 失敗時出現。
- **R2** final status 寫入失敗（`status_write_failed` 為 `"final"`），或 `apply_dispositions` 中途失敗（`disposition_failed`）→ outcome 依下表由核心結果決定（不把已 commit 的 DB 變更改報成失敗），但本次 release 後不做 wake election，`CoordinatorResult.launch = None`，等下一次外部觸發復原；已套用的處置不回滾，其餘留在 `processing/`，寫 log。
- **R3** 其他 state dir I/O 失敗（`ensure_dirs`、建立 request、開啟 writer lock、讀取 `status.json`、列舉 pending、`recover_orphans`／`claim`、分支 A 建立 request、CLI 寫 marker）→ `failed`／`state_io_failed`，`status_write_failed` 為 `null`（沒有任何 status 寫入失敗），不呼叫核心，本次 release 後不做 wake election。`status.json` 讀取失敗（讀不到，不是解析失敗）必須先於 `recover_orphans` 判定，且不移動任何 pending 或 `processing/` 檔案；只有「可用」或「讀得到但無法解析」才繼續做遺留檔案的復原；後者先依 C24 修復。
- **R4** 手動 `reconcile`／`rebuild` 遇到 fatal DB（C5）→ 對外一律 `failed`／`schema_newer` 或 `schema_mismatch`（exit 1，沿用 Plan 2a），不論有沒有記帳、`full_sync` 是否仍在退避；JSON 帶人工處理指示。理由：指令沒有完成使用者要求的事，而且需要人工處理，exit 0 會讓腳本把沒執行的指令當成成功。detached worker 與手動 `index --paths`（C20）維持下表的 `deferred`。
- **R5** 同步核心（`_run_full_sync`、`index_marker_paths_locked`）丟出 `Exception`（Plan 2b 最終審查 I1；`BaseException` 不攔）→ 該階段視為 `ran(failed)`，`reason` 為 runtime 專用的 `internal_error`（不擴充 `store.sync.ReasonCode`）；記帳依 C6／C7（該階段所屬 track +1 並設定退避），`decide()` 照一般失敗放回認領的工作，錯誤堆疊寫入 worker log。heartbeat 照常停止並 join，final idle status 與處置的順序不變（C15），對外 outcome 由下表第 1 列決定為 `failed`／`internal_error`（CLI 印 JSON、exit 1，不丟錯誤堆疊）；釋放後的重新檢查照既有規則，失敗的 track 已在退避期限內，所以不會立刻再喚醒。例外訊息先轉成可編碼的字串再寫進 status。所有 `write_status` 的處理（R1、R2、分支 B）攔的是 `Exception`，不只 `OSError`，非 I/O 的錯誤（例如編碼錯誤）同樣依 R1／R2 的 `state_write_failed` 語意處理。

下表依序套用第一條成立的規則：

| 順序 | 條件 | outcome | reason_code |
|---|---|---|---|
| 1 | 任一階段 `failed` | `failed` | 該階段的 reason；兩段都 failed 取 full sync |
| 2 | 任一階段 `partial` | `partial` | 同上 |
| 3 | 任一階段為 lease 內 `deferred` | `deferred` | 該階段的 reason |
| 4 | 主要階段 `skipped_unavailable`（手動 `reconcile`／`rebuild` 遇到 fatal DB 除外，見 R4） | `deferred` | 該階段的 reason |
| 5 | 主要階段 `skipped_backoff` | `deferred` | `backoff` |
| 6 | 任一階段 `completed_with_errors` | `completed_with_errors` | `None` |
| 7 | 任一階段 `succeeded` | `succeeded` | `None` |
| 8 | 任一階段 `skipped_unavailable` | `deferred` | 該階段的 reason；兩段都是取 full sync |
| 9 | 所有需要執行的階段都 `skipped_backoff` | `deferred` | `backoff` |
| 10 | 兩段都 `not_needed` | `succeeded` | `None` |

`CoordinatorReason = ReasonCode | Literal["backoff", "state_write_failed", "state_io_failed", "internal_error"]`，定義在 `runtime/coordinator.py`，不擴充 `store.sync.ReasonCode`。`next_retry_after`：執行後仍在退避期限內的 track 中最早的 `next_retry_after`；沒有則為 `None`。CLI exit code 依 outcome 沿用 Plan 2a 的對應（`failed` 與 `partial` 為 1；`state_write_failed`、`state_io_failed`、`internal_error` 比照 `transaction_failed`；`config_error` 為 2；`identity_collision` 為 3；`deferred` 為 0）。

**C9 request 發布。** 暫存檔 → `fsync` → `os.link(tmp, final)`（不覆蓋）→ 刪暫存檔 → `fsync` 目錄。

**C10 手動執行與退避。** 手動 `reconcile`／`rebuild` 一律先建立 request（spec 6.3），沒帶 `--ignore-backoff` 且 `full_sync` 在退避期限內 → `deferred`／`backoff`（runtime 的 `CoordinatorReason`，不擴充 `store.sync.ReasonCode`；見 C16），exit 0，JSON 帶 `next_retry_after` 與提示；帶旗標 → 同一個 lease 內兩條 track 都略過退避。手動 `index --paths` 在 `incremental` 退避期限內 → 只留 marker，回 `deferred`／`backoff`。手動 `reconcile --source <id>` 在建立 request 之前先以目前設定驗證每個 id：有不存在的 id → `failed`／`config_error`（exit 2），不建立 request，DB 存在與否都一樣；驗證之後、執行之前 id 才消失（discovery 改變）時，依 C23：discovery 與 ownership 都完整時，核心略過它並處理其餘的 id，request 被刪除，這個指令回報 `failed`／`config_error`（exit 2），`full_sync` 記一次失敗；discovery 或 ownership 不完整時無法證明 id 已消失，不略過，結果為 `partial`，request 放回 pending，`full_sync` 記一次失敗。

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
- 只有一般 marker、沒有 full-sync request（在途 worker）→ 不記帳；full-sync 階段為 `not_needed`、marker 階段為 `skipped_unavailable(reason)`，依 C16 第 8 列回 `deferred`／對應 reason。只有損壞的 marker，或只有檔名無法辨識的 `processing/` 檔案（它們不是 request：`summary.requests == 0`）→ 同樣不記帳、不寫 status，但它們是無法進行的工作，所以 full-sync 階段是 `skipped_unavailable(reason)`，不是 `not_needed`；不可因為「不記帳」就回 `succeeded`。
- 有記帳時照 C15 寫 `running` → final status；沒有記帳時不寫 status。release 後一律不喚醒。
- 對外 `CoordinatorResult` 依 C16：主要階段 `skipped_unavailable` → `deferred`／對應 reason；`skipped_backoff` → `deferred`／`backoff`。例外（C16 R4）：手動 `reconcile`／`rebuild` 遇到 fatal DB 時，不論記帳與否、是否仍在退避，對外一律 `failed`／`schema_newer` 或 `schema_mismatch`（exit 1）；退避只影響要不要再 +1，不影響對外的 outcome。

**C23 source 範圍 request 的過期 id（codex-reviewer 第二輪審查；補充 C8、C15、C22）。** 部分範圍（`scope: sources`）的 request 可能比它的 source 活得久：來源被移除、discovery 的結果改變，或 request 因 DB 為 `missing`／`older`／fatal、lock 忙碌而等了很久才輪到某個程序。要求：只有在 discovery 與 ownership 都完整、沒有錯誤時，才能證明 request 內不在規劃中的 id 已經消失；這樣的 id 永遠不能讓 request 被放回 pending 重試。discovery 或 ownership 不完整時，這些 id 視為未解決：結果為 `partial`，request 保留並重試。兩種情況的結果都不取決於 DB 狀態，也不取決於由誰執行。機制：
- Plan 2a 的 `reconcile_locked` 新增選用的關鍵字 `skip_unknown_sources: bool = False`，預設仍是原本的 `config_error`（Plan 2a 的測試與語意不變）；為真且 discovery 與 ownership 都完整（與移除消失 source 的 `can_remove_vanished`／`clean` 邏輯同一個判斷：`_run_incomplete(run)` 為假，即 spec 3.3 的 fail-closed 規則）時，不在目前規劃中的 id 被略過、不算錯誤，其餘的 id 照常 reconcile；略過的 id 以排序、去重後記在新的 `RunResult.skipped_sources: tuple[str, ...] = ()`（只增不改）。所有 id 都不存在時什麼都不 reconcile，outcome 為 `succeeded`、`clean` 為 `False`、`index_generation` 不動。discovery 或 ownership 不完整時，「不在規劃中」無法與「scan root 暫時讀不到」區分，所以**不略過任何 id**：不存在的 id 列入 `failed_sources`、不進 `skipped_sources`，已知的 id 照常 reconcile，outcome 為 `partial`（全部未知時什麼都不 reconcile，同樣 `partial`、`index_generation` 不動），request 因此放回 pending、`full_sync` 依 C6／C7 記一次失敗。
- 完整範圍的核心（`rebuild_locked`、`reconcile_locked(sources=None)`）新增選用的 `requested_sources`（預設不變）：coordinator 把本次認領的 source 範圍 request 的 id 傳入，核心在**成功的乾淨 run**（rebuild 成功必然是 discovery 與 ownership 完整；reconcile 要 `clean`）之後，把其中不在規劃中的 id 記在 `skipped_sources`。因此 DB 為 `missing`／`older` 的首次建置與升級也會回報並 log 過期的 id，結果不取決於 DB 狀態。run 沒成功時不回報任何東西，request 本來就會放回。
- coordinator 對 source 範圍的合併工作一律以 `skip_unknown_sources=True` 呼叫（worker 與手動一樣，不多做任何一次 `plan_run`）；有略過的 id 就寫一行 worker log 列出它們。request 的處置走一般的 `decide`／`apply_dispositions`：已知 source 全部成功即視為完成而刪除（過期的 id 隨之被終止，不放回）；已知 source 真的失敗時才放回，下一次仍會略過過期的 id。一筆過期的 request 與有效的 request 合併時，不拖累有效的 request。
- DB 為 `missing`／`older` 時部分範圍的手動執行是 `skipped_unavailable`，request 留在 pending，由下一個 worker 的首次建置／升級（完整範圍）認領並刪除；fatal DB 修復後與 lock 忙碌後交接給 worker 的情況，同樣由那個 worker 以略過的方式處理。
- 手動 `reconcile --source`：維持 C10 的「建立 request 之前先驗證」；驗證之後 id 才消失、且 discovery 與 ownership 都完整時，核心略過它，request 被刪除，但因為指令指名要它，coordinator 把這一階段的結果改為 `failed`／`config_error`（exit 2）、`full_sync` 記一次失敗（核心本身的 outcome 仍用來決定 request 的處置，所以 request 不會放回）。這個清理不再依賴「這個 run 自己建立的 request」。驗證之後 id 才消失、但 discovery 或 ownership 不完整時，依第一點不略過：結果為 `partial`，request 放回 pending，不做 `config_error` 改寫。

**C24 損壞 status 的修復與 state I/O cooldown（Part C；codex-reviewer 裁決，mailroom msg 1138；補充 C7、C15、C16 R1／R3；Task 11 寫入 spec 6.4、6.6、6.7、6.8）。**

*修復損壞的 `status.json`*（Part B 程式碼審查確認的缺口 1）：
- writer 取得 lease 之後，若 `status.json` 讀得到但無法解析（`StatusCorruptError`），在 `recover_orphans`、pending census 與 A／B／C 任何分支之前，先以原子寫入寫出重建的 status。不論這次執行有沒有工作。讀取失敗（`StatusUnreadableError`：EIO、EACCES 等）絕不重建、絕不覆寫，仍是 R3 的 `state_io_failed`。
- 修復不算 `full_sync` 也不算 `incremental` 的失敗：兩條 track 都回到初始狀態，log 說明原有的退避資訊因檔案損壞而無法保留。
- 修復寫入失敗 → R1：`failed`／`state_write_failed`、`status_write_failed: "initial"`，不呼叫任何核心，pending 與 `processing/` 的檔案都不動。
- G2：重建後的 `status_generation` 以重建當下的 UTC Unix epoch 微秒數作為 seed（整數運算，不經浮點數；低於 JSON 安全整數上限 2^53 − 1，到 2255 年前成立），之後每次狀態轉換照常 +1。契約只有一句：`status_generation` 在同一份有效的 status 內單調遞增，損壞後重建開啟新的世代，seed 極可能與先前的值不同；**不**宣稱它一定大於損壞前無法讀取的舊值，也**不**用 epoch 秒。不從 1 重新開始（G1 被否決：會重複使用 reader 已經通知過的 `notice_key`）。
- `wake_if_due` 分辨「解析失敗」與「讀取失敗」：DB 不是 fatal 且 status 解析失敗時，即使沒有 pending work 也啟動一個 repair worker（跳過 pending census）；DB 為 fatal 時絕不自動喚醒（手動 writer 取得 lease 時仍會修復）；狀態讀取失敗本身不是修復工作，絕不單獨喚醒 worker；若另有已到期的 pending work，仍照既有的 due-tracks 判定（Part B 行為：讀不到的 status 視為沒有可用的退避資訊，照常做 pending census）喚醒，該 worker 之後回 `state_io_failed` 並依缺口 2 留下 cooldown；既有的 token／cooldown 去重照舊。修復後條件消失，不再喚醒。

*狀態無法被記錄時的 wake cooldown*（缺口 2；不新增 sidecar 檔、不寫任何 track）：
- 觸發：detached worker 的 `CoordinatorResult` 符合下列任一項 —— `reason_code == "state_io_failed"`、`status_write_failed` 為 `"initial"` 或 `"final"`、`disposition_failed` 為真。只有 detached worker 會安裝；手動指令直接回報真正的失敗。
- 安裝時機與形式：worker 在取得 `CoordinatorResult` 之後、`worker_main` 的 `finally` 清理自己原本的 token 之前，在 guard lock 內讀寫；cooldown 使用**新的** `token_id`，所以原 token 的所有權清理不會刪到它。token 格式相容：新增 `cooldown: true`，欄位不存在或為 false 就是一般 worker token。
- 已有另一個未過期的 token 時不覆蓋。worker 自己的原 token 不算「另一個」：執行在取得 writer lock 之前就失敗時（建立目錄或 request、開啟 writer lock），`run_writer` 還沒釋放它，這種情況由 cooldown 取代它，否則 cooldown 永遠裝不上。
- 寫入或 guard lock 失敗只寫 log，不取代原本的結果、不觸發另一個 worker、沒有備用檔案。
- `try_launch` 遇到未過期的 cooldown token 不 spawn，回傳新的 `LaunchOutcome` `"cooldown"`（不是 `"already_pending"`）。
- 到期邊界沿用 token 規則（C17）：`created_at` 與現在相差剛好 `wake.stale_seconds` 仍有效，超過才可被取代並 spawn。cooldown 時長就是 `wake.stale_seconds`，不新增設定。cooldown 不改變 `consecutive_failures` 或 `next_retry_after`。

**C18 crash matrix 的注入方式（r2 審查第 5 項）。** `src/` 下的正式程式碼不得讀取環境變數來終止自己，也不得含任何測試用 kill hook。kill point 由 `tests/runtime/` 的子程序 helper 在子程序內 monkeypatch durable boundary（`write_marker`、`create_request`、`try_launch`／spawner、`reconcile_locked`／`rebuild_locked` 回傳點、處置套用函式、`write_status`）：被包住的函式完成後，由 helper 對自己送 `SIGKILL`。環境變數只用來告訴測試 helper 要 patch 哪個 boundary。

**C13 Plan 4 邊界。** Plan 2b 只證明一般 POSIX detached 行為；真實 Claude Code payload、`source` 過濾、stdout 汙染與 host detach 留在 Plan 4，PR 描述明列未驗證。

**C14 `doctor` exit code。** `clean`／`running`／`requested` → 0；`failed`／`unavailable` → 1；`ConfigError` → 2；identity invariant → 3。JSON 與文字都明列 observed state；需要「只接受 clean」的腳本應讀 state 欄位，不只看 exit code。identity invariant 由 `doctor` 自己的 discovery 發現時（`RepoIdentityCollisionError`、`DuplicateSourceRootIdError`），報告照常輸出並在 discovery 區段帶出原因，exit 3；`ConfigError` 發生在報告產生之前，只有 stderr 一行與 exit 2（Task 10）。

---

## 檔案結構（新增／修改）

```
src/agent_context/
├── runtime/
│   ├── __init__.py
│   ├── statefiles.py   # Part A：Clock、StateLayout、atomic_write_*、link_new、list_entries；Part C（Task 12）：read_regular_file
│   ├── status.py       # Part A：TrackOutcome、TrackState、StatusFile、read_status、write_status、backoff、record_track_outcome、常數；Part C：StatusFile.rebuilt
│   ├── pending.py      # Part A：PathMarker、Request、claim／merge／complete／restore／recover_orphans、pending_summary、損壞檔處理
│   ├── observe.py      # Part A：Observation、observe、notice_key
│   ├── wake.py         # Part A：WakeToken、try_launch、release_own_token、read_token、Spawner；Part C：install_cooldown、LaunchOutcome "cooldown"
│   ├── coordinator.py  # Part B：RunRequest、CoordinatorResult、run_writer、heartbeat；Part C：損壞 status 的修復、state_not_recorded
│   ├── worker.py       # Part B：spawn_detached、worker_main、log 上限
│   ├── launch.py       # Part B：prefilter_path、launch_post_tool_use、launch_session_start、wake_if_pending
│   └── doctor.py       # Part C：DoctorReport、collect、exit_code、to_dict、render_text、render_json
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

- [ ] **Step 21a：編輯 E12a——6.9 第 1 步改為確保有 pending request 涵蓋（codex-reviewer 程式碼審查裁決）**

在 spec 中找到下列原文，整段取代為其後的新文字；並在 v3.7 修訂紀錄 Plan 2b 最終審查後的補充之後加一條「Plan 2b Part B 程式碼審查後的補充」。

原文：

````markdown
1. Hook 依 6.3 建立 `scope: all`、`reasons: [session_start]` 的 request 紀錄。
````

新文字：

````markdown
1. 確保 `requests/pending/` 內有一筆 request 涵蓋這次需求：已有涵蓋全範圍 reconcile 的 pending request（`scope: all` 的 reconcile、任何 rebuild，或損壞而會被視為 rebuild 的檔案）時不再建立；否則依 6.3 建立 `scope: all`、`reasons: [session_start]` 的 request。只有 `requests/pending/` 內的檔案算數，`processing/` 內由 writer 處理中的 request 不算，避免處理期間出現的新訊號遺失。兩個 SessionStart 同時進行時，偶爾多留一筆 request 可以接受（認領時會合併）。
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
  - 6.9：DB 為 fatal 時仍建立 request，但不啟動 worker；第 1 步改為「確保有 pending request 涵蓋這次需求」（見 Step 21a）。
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

> **此清單是 Part A 合併時的形態，Part B 之後不要照抄序列化的部分。** Part B 在 Task 6 Step 3 的 patch 對 `status.py` 再補兩件事：`StatusUnreadableError`／`read_status_lenient`，以及寫入前的 `_clean`（新增 `import re` 與 `_SURROGATES`；`run_id`、`operation`，以及兩條 track 的 `last_reason_code`、`last_message`、`failed_sources` 每個項目，在 `_track_to_dict`／`_status_to_dict` 內先把 lone surrogate 換成 U+FFFD，commit 5550ec9；spec 6.7）。下面的 `_track_to_dict`／`_status_to_dict` 直接序列化這些欄位，沒有 `_clean`：一個單獨的 surrogate 會使 `atomic_write_json` 的 UTF-8 編碼失敗，final status 寫不進去，status 停在 `running`。最終形態見 Task 6 Step 3 的 `status.py` patch。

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

> Part B 之後 `_parse_request` 不再呼叫 `yaml.safe_load`，改用 `yaml.load(raw, Loader=_YAML_LOADER)`：有 libyaml 時是 C loader，否則退回純 Python 的 `SafeLoader`（3df11e5、8dff4ca；Task 6 Step 3 的 `pending.py` patch）。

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

> Part B 之後，`due_tracks` 內「`running` 且 heartbeat 未逾時」的判斷抽成公開的 `writer_is_running(status, now)`，`trigger.wake_if_due` 用它在 pending census 之前就回答「不用喚醒」（3df11e5；Task 6 Step 3 的 `observe.py` patch）。行為不變。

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

### 展開說明（相對骨架補上的實作細節與偏離）

本節以下的 Task 5–9 已展開成逐步的 TDD 計畫，並在隔離的 git worktree（detached 於 `dd245a0`，即 PR #7 合併後的 main）依步驟順序重放過：每個 Task 先套用測試、確認失敗（輸出見各 Task 的 Step 2），再套用實作、確認轉綠，最後在 Python 3.14（repo 的 `.venv`）與 3.13（`~/.cache/agent-context-py313-venv`）各跑過全套 `pytest -q -W error`。計畫中的程式碼區塊與重放用的檔案逐字相同（從本文件抽出區塊重建 worktree，再與開發時的 worktree 以 `diff -r` 比對）。Part B 之後又經過 codex-reviewer 的程式碼審查，修了數處（見下方「Part B 程式碼審查後的修正與文件同步」表）；這些修正已併回各 Task 的區塊，所以現在從本文件抽出所有區塊、以 `dd245a0` 為底重放，得到的 `src/` 與 `tests/` 和 commit `b9c3be3` 逐位元組相同（下方各 Task 的測試數與步驟輸出已依此重新執行）。Task 9 沒有新的實作，只有整合測試，所以它的 Step 2 預期直接通過，並以變異檢查取代「先紅」。

**閱讀方式**
- 新檔案以完整內容給出（「建立 `path`：」）；既有檔案以 unified diff 給出，底稿是「前一個 Task 結束時的檔案」。套用方式：把區塊存成 `change.patch`，在 repo 根目錄執行 `git apply change.patch`（patch 沒有 `index` 行，`git apply` 不需要）。
- 指令沿用 Part A 的寫法：`PYTHONPATH=src .venv/bin/pytest ...`。3.13 的 venv 沒有安裝 `agent_context`，所以一律加 `PYTHONPATH=src`；3.14 的 `.venv` 是指向主 repo 的 editable install，在別的 worktree 裡以 `PYTHONPATH=src` 蓋過它。需要子程序的測試自行以 `PYTHONPATH=<repo>/src` 啟動子程序（`child_env` fixture），與 Python 版本無關。
- 專案使用 `--import-mode=importlib` 且 `tests/` 沒有 `__init__.py`，測試檔之間不能互相 import；共用的東西放在 `tests/runtime/conftest.py`（fixture）。子程序一律是 `python -c` 腳本（沿用 Part A），腳本開頭共用 `CHILD_PRELUDE`（Task 9 的 conftest）。
- 所有測試只使用 `tmp_path`，沒有讀寫 `~/.config`、`~/.claude`、`~/.codex` 或任何真實狀態目錄；CLI 測試一律明確傳 `--config-dir`／`--local-config`，並用 autouse fixture 擋住真正的 detached worker。

**各 Task 的測試數（pytest 項目數，含參數化）與累計**

| Task | 新增測試 | 其中 | 全套（Part A 結束時為 1131 個） |
|---|---|---|---|
| 5 | 28 | `test_sync_marker_paths` 12、`test_sync_skip_unknown_sources` 13、`test_pipeline` +3 | 1159 |
| 6 | 233 | `test_status_read` 9、`test_worklog` 10、`test_wake_logging` 4、`test_trigger` 13、`test_coordinator_matrix` 52、`test_coordinator` 34、`test_coordinator_damaged` 14、`test_coordinator_state_failures` 7、`test_coordinator_unavailable` 27、`test_coordinator_sources` 16、`test_coordinator_discovery` 4、`test_coordinator_internal_error` 13、`test_heartbeat` 3、分層 +2、Part A 測試檔：`test_status` +3、`test_pending` +22 | 1392 |
| 7 | 18 | `test_worker` 16、`test_worker_detached` 2 | 1410 |
| 8 | 117 | `test_launch` 87、`test_launch_import_weight` 1、`test_cli_runtime` 25、`test_cli_sync` +4 | 1527 |
| 9 | 35 | `test_concurrency` 13、`test_crash_matrix` 10、fault oracle +12 | 1562 |

另以變異檢查確認關鍵斷言有效：對 51 處核心邏輯各植入一個錯誤（例如 heartbeat 停止時不 join、fatal DB 在退避期內仍記帳、手動 `reconcile` 可認領 `rebuild` request、outcome 表漏掉一列、source 範圍的執行把損壞 marker 併入工作、status 讀不到時改用初始狀態、marker 判定忽略 `blocked_repo_paths`、`full_scope` 取自認領能力、錯誤情況下仍做釋放後喚醒、launcher 讓 `ValueError` 逃出、略過 `recover_orphans`、worker 不釋放 token、detached 不開新 session、先套用處置再寫 final status、incremental 成功清除 `full_sync`、逾時 worker 不重新檢查、marker 一律視為完成、`--ignore-backoff` 只作用於 `full_sync`、先復原遺留檔案再讀 status、不略過過期的 source id（核心預設行為被用在 request 上）、略過過期 id 後仍把 request 放回、手動 `--source` 略過 id 卻不回報、略過 `--source` 的 id 驗證、discovery 不完整時仍略過 id、rebuild 不回報過期 id、不完整的 reconcile 也回報過期 id、完整範圍的 run 不傳 `requested_sources`、手動完整 reconcile 也套用 `--source` 的錯誤改寫、手動 full sync 遇到 fatal DB 回 `deferred`、fatal 時把損壞 marker 當成 `not_needed`、把 `state_io_failed` 標成 `state_write_failed`），全部被測試抓到。過程中有一處發現測試太弱並修正：heartbeat 競爭測試最初讓 heartbeat 卡在 mutex 之內，但此時光靠 mutex 就能擋住晚到的覆寫，拿掉 `join` 也不會失敗；改成讓 heartbeat 停在**取 mutex 之前**才能區分兩者。

**相對骨架補上的細節（不改變任何契約）**
- `runtime/worklog.py`（新）：capped log（`LOG_MAX_BYTES`、`open_capped_log`、`log_event`）。骨架把 `LOG_MAX_BYTES`／`open_capped_log` 放在 Task 7 的 `worker.py`，但 Task 6 的 coordinator 與 Task 8 的 launcher 都要寫 log（結轉項目 4），所以提前到 Task 6 並獨立成模組；`log_event` 吞掉所有例外（寫 log 不能成為 hook 或 worker 失敗的原因）。
- `runtime/trigger.py`（新）：`wake_if_due`（launcher、釋放後重新檢查、`UserPromptSubmit`、逾時交接共用的「有沒有到期工作 → 做 wake election」；fatal DB 或 fresh running 時在 pending census 之前就回 `None`，啟動失敗的 `OSError` 記 log 後回 `None`）與 `ensure_full_sync_request`（`missing`／`older` 該有的 request，並以 `pending_request_covers` 去重）。coordinator 與 launcher 共用同一份，且不 import `store.sync`。
- `status.py`：新增 `StatusUnreadableError`（`StatusCorruptError` 的子類，`read_status` 遇到 `OSError` 時拋出）與 `read_status_lenient`（結轉項目 2、5）；寫入前的 `_clean` 把自由文字欄位中的 lone surrogate 換成 U+FFFD（spec 6.7，commit 5550ec9）。`wake.py`：`try_launch` 新增選用的 `log` 參數（結轉項目 4）。`pending.py`：新增 `pending_request_covers`，請求檔解析優先用 libyaml 的 C loader（3df11e5、8dff4ca）。`observe.py`：新增 `writer_is_running`（3df11e5）。除 `_clean` 與 libyaml 之外都只是加法，Part A 的測試與行為不變。`_clean` 只影響原本會寫入失敗的輸入（無法編碼的字元）。libyaml 存在時請求檔採 C loader 的語意：它接受冒號後的 raw tab 這類純 Python loader 會拒絕的輸入；寫入端產生的請求（`yaml.safe_dump`）兩者讀出相同，只有手動編輯或損壞的檔案可能在一個環境算損壞、在另一個環境有效，這個取捨寫在 `pending.py` 的註解，並由測試固定。
- `CoordinatorResult` 多一個 `message: str | None = None`：fatal DB 的人工處理指示（含檔案路徑與「確認後移除、再 rebuild」）要能傳到 CLI 的 JSON。`RunRequest` 在建構時驗證（`ignore_backoff` 只能用於手動 `reconcile`／`rebuild`、`sources` 只能用於手動 `reconcile` 且不得為空、`token_id` 只屬於 worker、`wait_seconds` 有限且非負）。
- `Eligibility`、`ClaimArgs`、`Stage`、`combine`、`eligibility`、`to_track_outcome` 都是 `coordinator.py` 的公開純函式／資料型別，C21 的認領矩陣與 C16 的 outcome 表各自可以逐列單元測試。`Eligibility.incremental` 已經把「沒有可用 index 時 marker 階段只能接在 full sync 之後」算進去。
- status 的 `operation` 欄位（spec 只說有這個欄位）：寫入 `reconcile`／`rebuild`／`index` 或以 `+` 串接（例如 `reconcile+index`）；fatal DB 記帳時為 `unavailable`。`idle` 狀態的 `heartbeat_at` 為 `null`。heartbeat 只改 `heartbeat_at`，重寫的是 `running` 當下的快照（track 狀態到 final status 才一起落盤）。
- 狀態目錄 I/O 失敗分兩種（C16 R1／R3，審查項目 3）：真的有一次 `write_status` 失敗才是 `state_write_failed`＋`status_write_failed: "initial"|"final"`；`ensure_dirs`、建立 request、開啟 lock、讀取 `status.json`、列舉 pending、`recover_orphans`／`claim`、分支 A 建立 request、CLI 寫 marker 的 `OSError` 是新增的 runtime 專用 reason `state_io_failed`，`status_write_failed` 為 `null`。兩者都不執行同步核心、不做釋放後喚醒。
- `worker_main` 的簽名是 `(config_dir, local_config, token_id, state_dir, *, clock, spawner)`，取代骨架含糊的 `argv_config`；hidden 的 `worker` 子命令在 `cli.py` 以獨立 parser 處理，不經過 `build_parser()`：argparse 的 `add_parser(..., help=argparse.SUPPRESS)` 在 Python 3.14 會把它以 `==SUPPRESS==` 印在 `--help`。
- CLI：`tests/test_cli_runtime.py` 改放 `tests/runtime/test_cli_runtime.py`（`project` 等 fixture 在 `tests/runtime/conftest.py`）。JSON 的 Plan 2a 欄位保留原意（各階段的加總，`processed`／`index_generation` 取 marker 階段，`clean` 取 full-sync 階段），另加 `next_retry_after`、`launch`、`status_write_failed`、`disposition_failed` 四欄。exit code 的對應函式改為 `_exit_code(outcome, reason_code)`（`state_write_failed` 比照 `transaction_failed` 為 1）。
- launcher 的 `spawner=None` 預設會以預設設定路徑啟動真正的 detached worker（`spawn_detached((), layout)`）；設定路徑不是預設值的呼叫端（Plan 4）自行以 `spawn_detached(config_args, layout)` 建 spawner 傳入。
- `launch_post_tool_use` 在前置過濾後沒有任何路徑可建 marker 時回傳 `None`、不做喚醒（spec 6.2 第 2 步「否則立刻結束」）；`prefilter_path` 的祖先規則與 `sync._resolve_target_path` 相同，因為 import 後者會載入整個同步核心而重複一份，並以測試比對兩者在存在、不存在、symlink 路徑上的結果。
- 會同時競爭 `wake.lock` 的子程序測試把 `wake.guard_wait_ms` 調到 10 秒：預設的 50 ms 在負載高的機器上可能讓 `already_pending` 變成 `guard_busy`，那是 launcher 的正確行為，但會讓「恰好一個 `spawned`」的斷言不穩。
- 「失敗 track」兩條（骨架在 Task 9）改放 Task 6 的 `test_coordinator.py`：它們只需要 `run_writer`，與子程序無關；Task 9 的 fault oracle 對每一列另斷言 track 的 `consecutive_failures`。「rebuild 失敗後自動重試仍執行 rebuild」放在 `test_concurrency.py`。

**偏離骨架之處（逐條，含理由）**
1. **新增 `runtime/worklog.py`、`runtime/trigger.py`**（檔案結構一節未列）：見上，理由是避免 coordinator 與 launcher 各自重複一份喚醒判定與 log。
2. **Plan 2a 的 CLI 行為有兩處依 spec v3.7 改變**（骨架已預告「需要調整的斷言逐一說明」）：(a) `reconcile` 在 DB 不存在時由 `deferred`／`no_index` 變成首次建置（spec 6.3「DB 不存在時任何 request 都走首次建置」）；(b) 所有 `reconcile`／`rebuild`／`index` 的 JSON 多四個欄位。手動 `rebuild`／`reconcile` 遇到外來或損壞的 index 檔維持 Plan 2a 的 `failed`／`schema_mismatch`（exit 1）（審查項目 5 的裁決，見下）；`reconcile --source` 的不存在 id 仍是 exit 2，但現在不留下 request。`tests/test_cli_sync.py` 的調整逐項寫在 Task 8。
3. **`worker_main` 簽名、hidden 子命令的 parser**：見上。
4. **`tests/test_cli_runtime.py` → `tests/runtime/test_cli_runtime.py`**：fixture 位置。
5. **逾時交接遇到 fatal DB 的測試**：骨架放在 Task 7；同時在 Task 6（coordinator 層，`run_writer`）與 Task 7（`worker_main`，真的經過 `lock_wait_seconds`）各一個。
6. **Task 9 沒有「先紅」**：它只新增整合測試，被測行為已由 Task 6–8 實作，以變異檢查證明測試有效（見 Task 9 Step 3）。

**審查（codex-reviewer）後的 5 項修訂**

| # | 裁決 | 計畫的改動 | 新增或改寫的測試 |
|---|---|---|---|
| 1 | `reconcile --source <不存在的 id>` 不得留下 request（第二輪審查擴大為：任何 source 範圍 request 的過期 id 都不得永遠重試，結果不取決於 DB 狀態或執行者） | 第一輪：`run_writer` 在建立 request 之前以 `_known_source_ids`（`plan_run`）驗證，回 `failed`／`config_error`（exit 2）。第二輪：以 C23 取代「只清除自己的 request」——`reconcile_locked(skip_unknown_sources=True)`＋`RunResult.skipped_sources`（Task 5），coordinator 對 source 範圍的工作一律這樣呼叫並記 log，request 走一般的 `decide`（已知 source 成功即刪除，過期的 id 隨之終止）；手動 `--source` 在核心略過 id 時回 `failed`／`config_error`（`full_sync` 記一次失敗）但 request 刪除；移除 `own_request`。DB `missing`／`older` 的 request 由下一個 worker 的首次建置／升級刪除。沒有第三次 `plan_run`。C10 改寫、新增 C23；spec 6.3／6.1 同步（Task 6 Step 6）。 | `test_sync_skip_unknown_sources.py`（Task 5，5 個）；`test_coordinator_sources.py`：`..._refused_before_a_request_is_published[missing|ok]`、`test_a_source_that_vanishes_between_the_check_and_the_run_leaves_no_request`、`test_a_manual_run_with_one_vanished_and_one_valid_source_...`、`..._consumed_by_the_first_build`、`..._consumed_by_the_upgrade_rebuild`、`test_a_stale_request_waiting_out_an_unusable_index_is_dropped_once_the_index_is_repaired`、`..._handed_to_a_worker_by_a_busy_lock_...`、`test_one_stale_request_does_not_poison_a_valid_one_merged_with_it`、`..._put_back_only_when_a_known_source_really_fails`、`test_a_worker_dropping_a_stale_request_plans_once_and_never_validates`、`test_a_manual_source_run_costs_exactly_the_one_known_extra_plan_run`；CLI 與 `test_cli_sync.py` 的 unknown-source 測試 |
| 2 | 結轉項目 2 沒做到：`recover_orphans` 在 `_load_status` 之前 | `_run_locked` 先讀 status，成功或「可重建」才復原遺留檔案；C16 R3 寫明順序 | `test_an_unreadable_status_file_leaves_a_dead_writers_leftovers_where_they_are`（status、`processing/`、`dirty/`、`requests/` 的 size／mtime 都不變，無核心、無喚醒） |
| 3 | 不要把所有 state dir I/O 失敗都叫 `state_write_failed` | 新增 `state_io_failed`（`CoordinatorReason`、C16 R3、CLI exit 1）；`state_write_failed`＋`status_write_failed` 只用於真的 `write_status` 失敗。C16 R1／R2 與 reason 清單改寫；spec 6.6 同步（Task 6 Step 6） | `test_coordinator_state_failures.py` 改為斷言 `state_io_failed`／`None`，新增 `test_a_writer_lock_that_cannot_be_opened_is_a_state_io_failure`；`test_cli_runtime.py::test_an_initial_status_write_failure_is_the_one_that_says_state_write_failed` 與 `test_a_state_directory_that_cannot_be_written_is_a_failed_json_...`（`state_io_failed`） |
| 4 | fatal DB 上只有損壞 marker／無法辨識的 processing 檔不得回 `succeeded` | `_branch_b` 以 `summary.full_sync_work`（有工作）與 `summary.requests`（才記帳）分開判斷：有工作但不是 request → 不記帳、不寫 status，full-sync 階段 `skipped_unavailable`；C22 補一條 | `test_a_damaged_marker_is_not_a_request_so_nothing_is_charged_but_the_work_is_still_unavailable`（取代錯誤的舊斷言）、`test_a_file_in_processing_nobody_can_name_is_unavailable_work_too_and_is_not_charged` |
| 5 | 手動 `rebuild`／`reconcile` 遇到 fatal DB 必須非 0 | 對外 `failed`／`schema_newer`｜`schema_mismatch`，exit 1（沿用 Plan 2a 對 `failed` 的對應），不論記帳與否、是否仍在退避；worker 與手動 `index --paths` 維持 `deferred`。C16 新增 R4、第 4 列註記，C22 末條改寫；spec 6.1、6.6 與修訂紀錄由 Task 6 Step 6 的 patch 更新。`tests/test_cli_sync.py` 的 Plan 2a 測試不再需要改名或改斷言（恢復原樣） | `test_a_manual_full_sync_on_a_fatal_index_fails_whether_or_not_it_was_charged[...]`、`test_c22_1/2/3_...`（改為 `failed`）、`test_cli_runtime.py::test_a_manual_full_sync_on_a_fatal_index_fails_with_exit_1_and_leaves_the_file_alone`、fault oracle `newer_schema_fails_closed`（不再有 writer 專屬期望值）、`test_cli_sync.py::test_cli_rebuild_reports_an_unusable_index_file_as_failed_and_exits_1_...`（Plan 2a 原測試） |

**第三輪審查（codex-reviewer）的 2 項**

| # | 裁決 | 計畫的改動 | 新增的測試 |
|---|---|---|---|
| P1 | 資料遺失：「不在規劃中」被當成「已消失」，scan root 暫時讀不到時 request 會被刪掉 | `reconcile_locked` 只在 discovery 與 ownership 完整（`not _run_incomplete(run)`，與 `can_remove_vanished`／`clean` 同一判斷，spec 3.3）時略過不存在的 id；否則不略過：id 列入 `failed_sources`、已知的 id 照常處理、outcome `partial`、request 放回、`full_sync` 依 C6／C7 記一次失敗。C23、spec 6.3 同步 | `test_sync_skip_unknown_sources.py`：`..._not_dropped_while_discovery_is_incomplete`、`..._mixed_request_runs_its_known_part_but_stays_unresolved_...`、`..._really_left_a_complete_discovery_is_skipped`、`test_the_default_still_fails_with_config_error_even_when_discovery_is_incomplete`；`test_coordinator_discovery.py`（真的 git repo 與暫時改名的 scan root）：(a) 單一 id、(b) 混合、(c) 完整 discovery 下真的刪除的 repo、手動 `--source` 對隱藏的 repo 被拒絕 |
| P2 | DB `missing`／`older` 走 `rebuild_locked`，過期的 id 沒有被回報也沒有 log | `rebuild_locked(requested_sources=)` 與 `reconcile_locked(requested_sources=)`（預設不變）：成功的乾淨 run 之後回報不在規劃中的 id；coordinator 從 `claimed.requests` 蒐集 id 傳入（`merged.sources` 在 scope all 時已清空），沿用同一行 log；手動 `--source` 的錯誤改寫只套用在 `--source` 的指令，手動完整 `reconcile` 順便處理別人的過期 request 不算錯誤 | `test_sync_skip_unknown_sources.py`：首次建置、升級 rebuild、預設與失敗時不回報、乾淨 vs 不完整的完整 reconcile；`test_coordinator_sources.py`：`..._consumed_by_the_first_build`／`..._upgrade_rebuild`（現在斷言 `skipped_sources` 與 log）、`test_a_full_scope_reconcile_that_satisfies_a_stale_request_reports_and_logs_the_ids`、`test_a_manual_full_reconcile_that_satisfies_someone_elses_stale_request_is_not_an_error` |

**Part B 程式碼審查（codex-reviewer）後的修正與文件同步**

這一輪的修正都已併回上面各 Task 的區塊（測試與實作），不另開 Task；以下各列是「改了什麼」，commit 是程式碼最終形態的來源。

| # | 裁決或 commit | 計畫的改動 | 新增或改寫的測試 |
|---|---|---|---|
| 1 | `3658ad9`：釋放後的喚醒失敗不得讓已完成的 run 丟出例外 | Task 6 `trigger.py`：`wake_if_due` 吸收 `try_launch` 的 `OSError`（wake.lock 或 token 不可用），記 log、回 `None`；`run_writer` 以真實 outcome 回傳，`launch` 為 `None` | `test_trigger.py` 2 個；`test_coordinator.py`：`test_a_committed_run_reports_its_outcome_when_the_recheck_cannot_launch`、`test_a_busy_lock_defers_even_when_the_hand_over_cannot_launch` |
| 2 | `d5bca3f`：核心丟出例外不得讓 status 停在 `running`（C16 R5，spec 6.6 `internal_error`） | Task 6 `coordinator.py`：兩個核心呼叫各自 `try`，例外記成 `failed`／`internal_error`（`_internal_error`），記帳、放回工作、final idle 照常寫入；`write_status` 的 `except` 攔 `Exception`；原本「例外原樣往外拋、狀態留給下一個 writer 復原」的說明與測試改寫 | 新增 `test_coordinator_internal_error.py`；`test_coordinator.py` 改寫 `test_an_unexpected_exception_in_the_core_is_a_charged_failure_and_the_next_writer_recovers`；`test_cli_runtime.py` +1 |
| 3 | `3df11e5`：fatal DB 與 fresh running 時不做 pending census；請求檔用 libyaml | `observe.writer_is_running`；`wake_if_due` 先判這兩個答案；`pending.py` 以 `CSafeLoader`（有的話）解析請求檔；寫入端產生的請求兩種 loader 讀出相同，語意差異見列 8 | `test_trigger.py` +3；`test_pending.py` +3 |
| 4 | `df966b5`：worker 派送在重型 import 之前 | Task 7 `cli.py` patch：`main()` 先處理 `worker`，之後才 import `config.loader`、`pipeline`、`ownership.identity` | `test_worker.py` +2 |
| 5 | `e278afb`：marker 判定只用核心當下的分類（C2） | Task 5 `sync.py`：核心之後不再呼叫 `_claim_raw_paths`／`_resolve_target_path`；`_claim_resolved_path`、`_merge_claims`、`_MarkerClassification` | `test_sync_marker_paths.py` +1、`test_coordinator.py` +1（symlink root 在列舉期間被改指） |
| 6 | `5550ec9`：status.json 的自由文字把 lone surrogate 換成 U+FFFD（spec 6.7） | Task 6 `status.py` patch：`_clean` 套在每個自由文字欄位；一般 Unicode 原樣保留 | `test_status.py` +3；`test_coordinator_internal_error.py` 內 2 個 |
| 7 | `d57c34d`：`launch_session_start` 不無條件建立 request（spec 6.9 第 1 步） | Task 8 `launch.py`：以 `pending_request_covers` 檢查（已於 `b9c3be3` 併入計畫與 spec Step 21a） | `test_launch.py`、`test_concurrency.py` |
| 8 | `8dff4ca`：記錄並固定 libyaml 的請求解析語意 | `pending.py` 註解：C loader 接受冒號後的 raw tab 等純 Python loader 會拒絕的輸入，所以手動編輯或損壞的請求檔在不同環境可能一個算損壞、一個有效；不改行為 | `test_pending.py` +1 |
| 9 | 文件同步（本次，codex-reviewer 的 P2 文件一致性裁決） | 上列 1–8 中仍留在計畫裡的舊版片段、測試與敘述全部換成最終形態：Task 1 Step 5／Task 2 Step 3／Task 3 Step 3 加註、Task 5 的 `sync.py` patch 與設計要點、Task 6 的 `status.py`／`pending.py`／`observe.py` patch、`trigger.py`、`coordinator.py`、各測試檔、Task 6 的 spec patch（補 `internal_error` 與 lone surrogate）、Task 7 的 `cli.py` patch、`test_cli_runtime.py`；各 Task 的測試數與步驟輸出依重放結果更新 | 以本文件抽出的區塊在 `dd245a0` 上重放，`src/` 與 `tests/` 與 `b9c3be3` 逐位元組相同；每個 Task 的 Step 2／4／5 在 Python 3.14 與 3.13 重跑 |

**結轉項目（Part A 審查紀錄的 Carry to Part B）的處理**

| # | 項目 | 處理 | 位置 |
|---|---|---|---|
| 1 | C22 以 `summary.requests > 0` 判定「有 full-sync request」，不用 `full_sync_work` | `_branch_b` 使用 `summary.requests`；`test_a_damaged_marker_is_not_a_full_sync_request_so_a_fatal_index_charges_nothing` 與變異檢查固定 | Task 6 |
| 2 | `read_status` 把任何 `OSError` 當成損壞 → 只有「讀得到但無法解析」才可由 `StatusFile.initial()` 重建 | `StatusUnreadableError`；`_load_status` 對它重新拋出，run 以 `failed`／`state_io_failed` 結束；`_load_status` 先於 `recover_orphans`，所以 `status.json`、`processing/` 與 pending 都不動（審查項目 2 補上順序） | Task 6 |
| 3 | 每個 launcher 入口對 Part A 可能拋出的所有例外都不得拋出、不得寫 stdout | `launch_*`／`wake_if_pending` 最外層 `except Exception` → `log_event`；明確的存活測試涵蓋 surrogate／NUL 路徑、不可列舉或不是目錄的狀態目錄、唯讀狀態目錄、損壞與不可讀的 `status.json`、各種 spawner 例外 | Task 8 |
| 4 | `try_launch` 清理失敗時靜默吞掉 `OSError` → Part B 負責 log | `try_launch(..., log=)` 記錄 spawn 失敗與清理失敗；coordinator 與 launcher 都傳入 `log_event` | Task 6、8 |
| 5 | `StatusCorruptError` → `None` 的小 helper（選用） | 採用：`read_status_lenient`，`wake_if_due` 與 lock busy 路徑使用 | Task 6 |
| 6 | C5 補上「通過主檔身分檢查、但 `meta` 版面不完整 → `unrecognized`（可能留下 `-wal`／`-shm`，見 C19）」 | 已寫入本文件「已裁決契約」C5；Part A 已執行的 Task 文字未動 | 契約一節 |

**未驗證項目與剩餘風險（明列）**
- 骨架「驗證策略」的真實來源驗證（以隔離的 `state_dir`／`db_path` 對真實來源跑 `launch_session_start` → worker → `doctor`，觀察 heartbeat 在兩段 `plan_run` 期間持續更新）**未執行**：需要使用者當次授權讀取真實來源，且 `doctor` 屬 Part C。heartbeat 只以注入 clock 與假核心驗證。
- 真實 Claude Code hook 環境的 detached 行為、stdout 汙染、睡眠與喚醒（8.4 第 2、10 項）不在本機驗證範圍（C13）；`test_worker_detached.py` 只證明一般 POSIX 行為。
- `reconcile --source` 的 id 驗證要先跑一次 `plan_run`（含 discovery；真實來源約 25–35 秒），核心執行時會再跑一次；兩次之間 id 才消失時依 C23 處理（discovery 與 ownership 完整才略過並刪除 request，不完整則保留重試），手動 `--source` 因此約多一倍等待。
- launcher 在 token 寫入後、spawn 前被終止，pending work 要等 token 過期（`wake.stale_seconds`，預設 60 秒）後的下一次觸發才會有人處理；這是 spec 6.4 規則的直接結果，`test_crash_matrix.py` 以注入 clock 固定其上限。
- 驗證通過但執行時 id 才消失（TOCTOU）的手動 `--source` 仍會對 `full_sync` 記一次失敗與退避（審查已接受這個記帳）；discovery 與 ownership 完整時 request 不會留下，不完整時 request 保留，等 scan root 恢復後重試。worker 略過過期 id 不記失敗（部分範圍成功不動 `full_sync`）。

### Task 5：sync 層的路徑 marker 分類 API 與過期 source 的略過

**Files:**
- Modify: `src/agent_context/adapters/discovery.py`（新增 `blocked_repo_paths`）
- Modify: `src/agent_context/pipeline.py`（`PlannedRun.blocked_repo_paths`）
- Modify: `src/agent_context/store/sync.py`（`index_marker_paths_locked`、`MarkerPathsResult`；`_index_claim_locked` 拆出 `_run_index_claim`；`reconcile_locked` 新增 `skip_unknown_sources`、`RunResult.skipped_sources`，見 C23）
- Create: `tests/store/test_sync_marker_paths.py`、`tests/store/test_sync_skip_unknown_sources.py`
- Modify: `tests/test_pipeline.py`（加 3 個 `blocked_repo_paths` 測試）、`tests/test_cli_sync.py`（Plan 2a 的 CLI 直接印出 `asdict(RunResult)`，新欄位 `skipped_sources` 讓欄位集合多一個）

**Interfaces:**
- Consumes: Plan 2a 的 `_resolve_target_path`、`_claim_raw_paths`（本 Task 把「單一路徑對應到哪些 identity」拆成 `_claim_resolved_path`，`_claim_raw_paths` 的行為不變）、`_index_claim_locked` 內部分類（`processed`、`not_a_document`、blocked／unlistable）、`PlannedRun.scan_root_errors`、`PlannedRun.scan_root_paths`。
- Produces:
  - `discovery.blocked_repo_paths(evidence: Iterable[RepoEvidence], records: Iterable[RepoRecord]) -> tuple[Path, ...]`
  - `PlannedRun.blocked_repo_paths: tuple[Path, ...]`（C2：ambiguous repo 的每個 observed checkout toplevel、git_error repo 的 observed repo path；canonical、排序去重）。`inventory` 與既有 `canonical_dump()` 輸出不變。
  - `@dataclass(frozen=True) class MarkerPathsResult: result: RunResult; completed_paths: frozenset[Path]; unresolved_paths: frozenset[Path]; claims: Mapping[Path, frozenset[tuple[str, str]]]`（`claims` 只作診斷）。
  - `index_marker_paths_locked(config, lease, paths: Sequence[Path]) -> MarkerPathsResult`：`paths` 是 marker 內的 canonical 絕對路徑（相對路徑 `ValueError`）；與 `index_paths_locked` 共用同一個核心與同一次 `plan_run`；`completed_paths ∪ unresolved_paths` 恰為輸入集合且互斥；`result.outcome` 為 `failed`／`deferred` 時 `completed_paths` 為空；有任何 unresolved 時 `succeeded` 升為 `partial`。
  - `reconcile_locked(config, lease, *, sources=None, skip_unknown_sources=False, requested_sources=None)`：預設行為（不存在的 id → `failed`／`config_error`）完全不變。`skip_unknown_sources` 為真**且 discovery 與 ownership 完整**（`not _run_incomplete(run)`，與移除消失 source 同一個判斷，spec 3.3）時，不存在的 id 被略過並記在 `RunResult.skipped_sources`（排序、去重，預設 `()`，只增不改），其餘 id 照常 reconcile；全部都不存在時不 reconcile、`succeeded`、`clean=False`、`index_generation` 不動、訊息列出這些 id。discovery 不完整時**不略過**：不存在的 id 進 `failed_sources`，已知的 id 照常 reconcile，outcome 為 `partial`（全部未知時什麼都不 reconcile，同樣 `partial`）。`requested_sources` 給完整範圍的 run 用（`sources=None`）：乾淨的 run 之後把其中不在規劃中的 id 記在 `skipped_sources`。
  - `rebuild_locked(config, lease, *, requested_sources=None)`：預設不變；成功的 rebuild 必然是 discovery 與 ownership 完整，所以 `requested_sources` 中不在規劃中的 id 記在 `skipped_sources`；失敗時什麼都不回報。
- 不修改 `ReasonCode`；`backoff`／`state_write_failed`／`state_io_failed`／`internal_error` 屬於 runtime 的 `CoordinatorReason`（C16）。

**設計要點：**
- `RepoRecord` 在 `ambiguous`／`git_error` 時沒有可用的路徑，`plan_run` 也沒有保留 evidence，所以 `blocked_repo_paths` 由同一份 evidence 與 `classify_repo_evidence` 的結果推導（不重做分類）：ambiguous 取每個 observed checkout 的 toplevel，git_error 取 `common_dir`（就是被 git 拒絕的目錄本身）。同一個 scan root 內與壞 repo 無關的路徑不受影響。
- `_index_claim_locked` 原本只回 `RunResult`。拆成 `_run_index_claim(...) -> _IndexRun`（`RunResult` 加上只有在跑到處理階段才有的 `run`、`processed`、`not_a_document`），`_index_claim_locked` 變成取 `.result` 的薄包裝，`index_paths_locked`／`index_identities_locked` 的行為不變（既有測試全綠為證）。
- 每個 marker 路徑的判定只用核心執行當下的那份分類（C2；codex-reviewer 程式碼審查的裁決，commit e278afb）：`index_marker_paths_locked` 交給 `_run_index_claim` 的認領函式，在核心拿到 `PlannedRun` 的當下，對每個路徑各解析一次（`_resolve_target_path`）、以 `_claim_resolved_path` 取得它的 identity 集合，並同時記下解析結果與「無法證明路徑不屬於任何來源」的根（discovery 失敗的 scan root、`run.blocked_repo_paths`），收成 `_MarkerClassification`。核心結束後的判定只使用這份紀錄，**不再**對路徑重新解析或重新認領，所以核心執行期間 symlink root 被改指，也不會讓判定和核心實際處理的檔案不一致。有 identity：全部落在 `processed ∪ not_a_document` 才 completed。沒有 identity：位於「discovery 失敗的 scan root」（`run.scan_root_errors`；路徑取 `run.scan_root_paths`，canonical 失敗的才由設定重新正規化）或 `run.blocked_repo_paths` 之下才 unresolved，其餘 completed（路徑可證明不屬於任何來源）；「位於其下」用的是上面記下的解析結果。
- marker 路徑已是 canonical 絕對路徑，`cwd` 對 `_resolve_target_path` 沒有意義，傳 `Path("/")`。
- **「不在規劃中」不等於「已經消失」**：scan root 暫時讀不到時，一個 discovered repo 的 id 也會不在規劃中。只有 discovery 與 ownership 都完整才能略過並刪除；否則 request 必須保留（否則是資料遺失：scan root 恢復後沒有 request 了）。測試用真的 git repo 與真的暫時改名的 scan root 驗證。
- `skip_unknown_sources` 是 coordinator 處理「存了很久的 source 範圍 request」用的（C23）：request 比它的 source 活得久時，過期的 id 不能讓整筆 request 被永遠放回重試。它是 Plan 2a 核心上的選用關鍵字與只增不改的結果欄位，不是新的核心路徑，所以不多一次 `plan_run`。

**測試對照（骨架 → 測試）：**
- 與 `index_paths_locked` 對同一組輸入的寫入、刪除、`processed`、generation 相同 → `test_marker_paths_do_the_same_work_as_index_paths`（兩份相同的 DB，比對 `RunResult`、`canonical_dump()`）。
- 存在但被 exclude／不在白名單的檔案 → `test_an_existing_file_outside_the_whitelist_is_completed`。
- discovery 失敗的 scan root → `test_a_path_under_a_scan_root_whose_discovery_failed_is_unresolved`。
- ambiguous／git_error repo 之下 unresolved、同 scan root 內無關路徑 completed → `test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed[ambiguous|git_error]`。
- `blocked_repo_paths` 的內容 → `tests/test_pipeline.py` 三個測試（正常 repo 不出現、ambiguous 只觀察到兩個 worktree、git_error）。
- 兩個重疊 root 一成一敗 → `test_two_overlapping_roots_one_of_which_cannot_be_listed_leave_the_marker_unresolved`。
- root／scan root 之外 → `test_a_path_outside_every_root_is_completed_with_no_identity`。
- 交易失敗 → `test_a_failed_transaction_completes_nothing`；另有 DB 不存在、空輸入、相對路徑三個邊界測試。
- 核心執行期間 symlink root 被改指 → `test_a_symlinked_root_re_pointed_during_enumeration_leaves_the_original_identity_unresolved`（判定沿用核心當下的分類；coordinator 層的對照見 Task 6 的 `test_a_marker_survives_a_symlinked_root_that_moves_during_enumeration`）。
- 略過過期 source（C23）→ `tests/store/test_sync_skip_unknown_sources.py`：預設仍 `config_error`（Plan 2a 語意不變，discovery 不完整時也是）、已知的照常處理且 `skipped_sources` 排序去重、全部未知時不寫入也不動 generation、全部已知時 `skipped_sources` 為空、完整範圍不受影響；真實 discovered repo：`test_an_unknown_id_is_not_dropped_while_discovery_is_incomplete`、`test_a_mixed_request_runs_its_known_part_but_stays_unresolved_while_discovery_is_incomplete`、`test_a_repo_that_really_left_a_complete_discovery_is_skipped`；`requested_sources`：首次建置、升級 rebuild、預設與失敗時不回報、乾淨的完整 reconcile 回報而不完整的不回報。

- [ ] **Step 1：寫測試**

建立 `tests/store/test_sync_marker_paths.py`：

```python
"""index_marker_paths_locked: the incremental core plus a per-path verdict (C2). A marker is
completed only when the core positively says so; everything else is unresolved and stays."""
from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.slug import canonical_path
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _approved_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path: Path, *, label: str = "main", roots=(), scan_roots=(), discovered_sources=()) -> AppConfig:
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources),
        wake=WakeSettings(), state_dir=tmp_path / f"state-{label}", db_path=tmp_path / f"state-{label}" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )


def _root(tmp_path: Path, source_root_id: str = "approved-memory", dirname: str = "approved") -> SourceRoot:
    return SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / dirname, canonical=True, required=True)


def _write(path: Path, text: str = "Body.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {path.stem}\n---\n{text}", encoding="utf-8")
    return path


def _dump(config: AppConfig) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _run(config: AppConfig, paths: list[Path]) -> sync.MarkerPathsResult:
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        return sync.index_marker_paths_locked(config, lease, paths)


def _assert_partition(result: sync.MarkerPathsResult, paths: list[Path]) -> None:
    assert result.completed_paths | result.unresolved_paths == frozenset(paths)
    assert result.completed_paths & result.unresolved_paths == frozenset()


def _canonical(path: Path) -> Path:
    return canonical_path(path, strict=False)


def _scan_config(tmp_path: Path, scan_dirname: str = "scan") -> AppConfig:
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / scan_dirname, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    return _config(
        tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")],
    )


def test_marker_paths_do_the_same_work_as_index_paths(tmp_path):
    root = _root(tmp_path)
    config_a = _config(tmp_path, label="a", roots=[root])
    config_b = _config(tmp_path, label="b", roots=[root])
    _write(tmp_path / "approved" / "keep.md")
    _write(tmp_path / "approved" / "change.md", "Old.\n")
    _write(tmp_path / "approved" / "gone.md")
    for config in (config_a, config_b):
        assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "change.md", "New.\n")
    _write(tmp_path / "approved" / "added.md")
    (tmp_path / "approved" / "gone.md").unlink()
    paths = [_canonical(tmp_path / "approved" / name) for name in ("keep.md", "change.md", "gone.md", "added.md")]

    with WriterLock(config_a.local.state_dir / "writer.lock") as lease:
        baseline = sync.index_paths_locked(config_a, lease, paths, cwd=tmp_path)
    marker = _run(config_b, paths)

    assert marker.result == baseline
    assert baseline.documents_written == 3 and baseline.documents_deleted == 1
    assert _dump(config_b) == _dump(config_a)
    assert marker.completed_paths == frozenset(paths)
    assert marker.unresolved_paths == frozenset()
    assert marker.claims[paths[1]] == frozenset({("approved-memory", "change.md")})
    _assert_partition(marker, paths)


def test_an_existing_file_outside_the_whitelist_is_completed(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    excluded = tmp_path / "approved" / "excluded.py"
    excluded.write_text("print('not a document')\n", encoding="utf-8")
    assert sync.rebuild(config).outcome == "succeeded"
    paths = [_canonical(excluded)]

    result = _run(config, paths)

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset(paths)
    assert result.unresolved_paths == frozenset()


def test_a_path_outside_every_root_is_completed_with_no_identity(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    outside = _canonical(tmp_path / "elsewhere" / "x.md")

    result = _run(config, [outside])

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset({outside})
    assert result.claims[outside] == frozenset()


def test_a_path_under_a_scan_root_whose_discovery_failed_is_unresolved(tmp_path):
    _write(tmp_path / "approved" / "a.md")
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "missing-scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    assert sync.rebuild(_config(tmp_path, roots=[_root(tmp_path)])).outcome == "succeeded"
    config = _config(tmp_path, roots=[_root(tmp_path)], scan_roots=[broken])
    under_broken = _canonical(tmp_path / "missing-scan") / "proj" / "note.md"
    healthy = _canonical(tmp_path / "approved" / "a.md")

    result = _run(config, [under_broken, healthy])

    assert result.result.outcome == "partial"
    assert result.unresolved_paths == frozenset({under_broken})
    assert result.completed_paths == frozenset({healthy})
    _assert_partition(result, [under_broken, healthy])


def _worktree_only_scan(tmp_path: Path, gitutil) -> tuple[AppConfig, Path]:
    main = tmp_path / "elsewhere" / "main-repo"
    gitutil.init_repo(main)
    worktree = tmp_path / "scan" / "wt"
    (tmp_path / "scan").mkdir(parents=True, exist_ok=True)
    gitutil.add_worktree(main, worktree, "feature")
    _write(worktree / "docs" / "superpowers" / "plans" / "p.md")
    return _scan_config(tmp_path), worktree


def _git_error_scan(tmp_path: Path, gitutil) -> tuple[AppConfig, Path]:
    repo = tmp_path / "scan" / "broken-repo"
    gitutil.init_repo(repo)
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    return _scan_config(tmp_path), repo


@pytest.mark.parametrize("kind", ["ambiguous", "git_error"])
def test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed(tmp_path, gitutil, kind):
    config, bad_repo = (_worktree_only_scan if kind == "ambiguous" else _git_error_scan)(tmp_path, gitutil)
    healthy_repo = tmp_path / "scan" / "healthy-repo"
    gitutil.init_repo(healthy_repo)
    _write(tmp_path / "approved" / "a.md")
    # The index only has to exist and be ours; a rebuild over the bad scan root would not be clean.
    assert sync.rebuild(_config(tmp_path, roots=[_root(tmp_path)])).outcome == "succeeded"
    config = replace(config, local=replace(config.local, roots=(_root(tmp_path),)))
    under_bad = _canonical(bad_repo) / "docs" / "superpowers" / "plans" / "p.md"
    unrelated = _canonical(tmp_path / "scan" / "healthy-repo") / "notes.txt"
    plain_dir_file = _canonical(tmp_path / "scan") / "loose.txt"

    result = _run(config, [under_bad, unrelated, plain_dir_file])

    assert result.unresolved_paths == frozenset({under_bad})
    assert result.completed_paths == frozenset({unrelated, plain_dir_file})
    assert result.result.outcome == "partial"
    _assert_partition(result, [under_bad, unrelated, plain_dir_file])


def test_two_overlapping_roots_one_of_which_cannot_be_listed_leave_the_marker_unresolved(tmp_path):
    outer = _root(tmp_path, "outer", "approved")
    nested = _root(tmp_path, "nested", "approved/nested")
    config = _config(tmp_path, roots=[outer, nested])
    _write(tmp_path / "approved" / "a.md")
    _write(tmp_path / "approved" / "nested" / "x.md")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved" / "nested")
    path = _canonical(tmp_path / "approved") / "nested" / "x.md"

    result = _run(config, [path])

    assert result.result.outcome == "partial"
    assert result.unresolved_paths == frozenset({path})
    assert result.completed_paths == frozenset()
    assert result.claims[path] == frozenset({("outer", "nested/x.md"), ("nested", "x.md")})


def test_a_failed_transaction_completes_nothing(tmp_path, monkeypatch):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", "Old.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", "New.\n")
    paths = [_canonical(tmp_path / "approved" / "a.md"), _canonical(tmp_path / "elsewhere" / "z.md")]

    def boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", boom)

    result = _run(config, paths)

    assert result.result.outcome == "failed"
    assert result.result.reason_code == "transaction_failed"
    assert result.completed_paths == frozenset()
    assert result.unresolved_paths == frozenset(paths)


def test_without_an_index_nothing_is_completed(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    paths = [_canonical(tmp_path / "approved" / "a.md")]

    result = _run(config, paths)

    assert (result.result.outcome, result.result.reason_code) == ("deferred", "no_index")
    assert result.completed_paths == frozenset()
    assert result.unresolved_paths == frozenset(paths)


def test_an_empty_input_succeeds_with_nothing_to_report(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md")
    assert sync.rebuild(config).outcome == "succeeded"

    result = _run(config, [])

    assert result.result.outcome == "succeeded"
    assert result.completed_paths == frozenset() == result.unresolved_paths


def test_a_relative_path_is_refused(tmp_path):
    config = _config(tmp_path, roots=[_root(tmp_path)])
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        with pytest.raises(ValueError, match="absolute"):
            sync.index_marker_paths_locked(config, lease, [Path("approved/a.md")])


def _repoint(link: Path, target: Path) -> None:
    link.unlink()
    link.symlink_to(target, target_is_directory=True)


def test_a_symlinked_root_re_pointed_during_enumeration_leaves_the_original_identity_unresolved(tmp_path, monkeypatch):
    """The verdict must come from the classification the core ran with: re-classifying after
    the core would see the root at its new place, find the marker under no source and call it
    a settled non-document."""
    first, second = tmp_path / "first", tmp_path / "second"
    _write(first / "docs" / "a.md")
    _write(second / "docs" / "other.md")
    link = tmp_path / "link"
    link.symlink_to(first, target_is_directory=True)  # an ancestor of the root: the adapter refuses a symlinked root itself
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=link / "docs", canonical=True, required=True)])
    assert sync.rebuild(config).outcome == "succeeded"
    before = _dump(config)
    path = _canonical(first / "docs" / "a.md")
    real_enumerate = sync.enumerate_source

    def repoint_then_fail(plan):
        _repoint(link, second)
        return replace(real_enumerate(plan), files=(), error="simulated enumeration failure")

    monkeypatch.setattr(sync, "enumerate_source", repoint_then_fail)

    result = _run(config, [path])

    assert result.result.outcome == "partial"
    assert result.result.failed_sources == ("approved-memory",)
    assert result.claims[path] == frozenset({("approved-memory", "a.md")})
    assert result.unresolved_paths == frozenset({path})
    assert result.completed_paths == frozenset()
    assert _dump(config) == before
```

在 `tests/test_pipeline.py` 加入三個測試：

```diff
diff --git a/tests/test_pipeline.py b/tests/test_pipeline.py
--- a/tests/test_pipeline.py
+++ b/tests/test_pipeline.py
@@ -155,6 +155,46 @@ def test_plan_run_scan_root_paths_maps_canonical_paths(tmp_path):
     assert run.scan_root_paths["pg"] == tmp_path.resolve()
 
 
+def _scan_config(tmp_path, scan_dir):
+    scan_root = ScanRoot(scan_root_id="scan", path=scan_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
+    return _config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")])
+
+
+def test_plan_run_blocked_repo_paths_is_empty_for_healthy_repos(tmp_path, gitutil):
+    gitutil.init_repo(tmp_path / "scan" / "repo-a")
+
+    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))
+
+    assert run.blocked_repo_paths == ()
+
+
+def test_plan_run_blocked_repo_paths_names_every_observed_checkout_of_an_ambiguous_repo(tmp_path, gitutil):
+    main = tmp_path / "elsewhere" / "main-repo"
+    gitutil.init_repo(main)
+    (tmp_path / "scan").mkdir()
+    gitutil.add_worktree(main, tmp_path / "scan" / "wt-b", "feature-b")
+    gitutil.add_worktree(main, tmp_path / "scan" / "wt-a", "feature-a")
+    gitutil.init_repo(tmp_path / "scan" / "healthy")
+
+    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))
+
+    canonical_scan = (tmp_path / "scan").resolve()
+    assert [repo.status for repo in run.repos if repo.status != "ok"] == ["ambiguous"]
+    assert run.blocked_repo_paths == (canonical_scan / "wt-a", canonical_scan / "wt-b")
+
+
+def test_plan_run_blocked_repo_paths_names_the_observed_directory_of_a_git_error_repo(tmp_path, gitutil):
+    broken = tmp_path / "scan" / "broken"
+    gitutil.init_repo(broken)
+    (broken / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
+    gitutil.init_repo(tmp_path / "scan" / "healthy")
+
+    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))
+
+    assert [repo.status for repo in run.repos if repo.status != "ok"] == ["git_error"]
+    assert run.blocked_repo_paths == (broken.resolve(),)
+
+
 def test_enumerate_source_returns_planned_error_without_touching_filesystem(tmp_path):
     policy = _superpowers_policy()
     plan = SourcePlan(
```

建立 `tests/store/test_sync_skip_unknown_sources.py`：

```python
"""reconcile_locked(skip_unknown_sources=True) and the requested_sources reporting of both
full-scope cores: a stored source-scoped request can outlive its sources. Without the flags the
Plan 2a behaviour (config_error) is unchanged. An id counts as gone only when discovery and
ownership finished; otherwise it is unresolved and nothing is dropped (spec 3.3, fail closed)."""
from __future__ import annotations

import shutil
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import plan_run
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _config(tmp_path: Path) -> AppConfig:
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    roots = tuple(
        SourceRoot(source_root_id=name, kind="approved_memory", path=tmp_path / name, canonical=True, required=True)
        for name in ("alpha", "beta")
    )
    local = LocalConfig(
        roots=roots, scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {path.stem}\n---\n{text}\n", encoding="utf-8")


def _built(tmp_path: Path) -> AppConfig:
    config = _config(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "Old a.")
    _write(tmp_path / "beta" / "b.md", "Old b.")
    assert sync.rebuild(config).outcome == "succeeded"
    return config


def _reconcile(config: AppConfig, **kwargs) -> sync.RunResult:
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        return sync.reconcile_locked(config, lease, **kwargs)


def _dump(config: AppConfig) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _generation(config: AppConfig) -> int:
    conn = schema.open_reader(config.local.db_path)
    try:
        return schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()


def _texts(config: AppConfig) -> dict[str, str]:
    return {doc["relative_path"]: doc["summary"] for doc in _dump(config)["documents"]}


def test_the_default_still_fails_with_config_error_for_an_unknown_source(tmp_path):
    config = _built(tmp_path)
    before = _generation(config)

    result = _reconcile(config, sources=["alpha", "ghost"])

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "ghost" in result.message and result.skipped_sources == ()
    assert _generation(config) == before


def test_unknown_sources_are_skipped_and_reported_while_the_known_ones_run(tmp_path):
    config = _built(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    _write(tmp_path / "beta" / "b.md", "New b.")

    result = _reconcile(config, sources=["alpha", "zzz", "ghost", "ghost"], skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.reason_code is None
    assert result.skipped_sources == ("ghost", "zzz")
    assert result.documents_written == 1 and result.clean is False
    texts = _texts(config)
    assert "New a" in texts["a.md"] and "Old b" in texts["b.md"], "only the known source was reconciled"


def test_when_no_requested_source_is_known_nothing_is_reconciled_and_the_generation_does_not_move(tmp_path):
    config = _built(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    before_dump, before_generation = _dump(config), _generation(config)

    result = _reconcile(config, sources=["ghost"], skip_unknown_sources=True)

    assert result.outcome == "succeeded"
    assert result.skipped_sources == ("ghost",)
    assert (result.documents_written, result.documents_deleted, result.ingest_errors) == (0, 0, 0)
    assert result.clean is False and result.index_generation == before_generation
    assert "ghost" in result.message
    assert _dump(config) == before_dump and _generation(config) == before_generation


def test_nothing_is_skipped_when_every_requested_source_is_known(tmp_path):
    config = _built(tmp_path)

    result = _reconcile(config, sources=["alpha", "beta"], skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.skipped_sources == ()


def test_skipping_changes_nothing_for_a_full_scope_run(tmp_path):
    config = _built(tmp_path)

    result = _reconcile(config, skip_unknown_sources=True)

    assert result.outcome == "succeeded" and result.skipped_sources == () and result.clean is True


# --- a real discovered repo: "not in the plan" is not "gone" unless discovery finished ----------------

def _discovered_config(tmp_path: Path, gitutil) -> tuple[AppConfig, str]:
    """A static root `alpha` plus one git repo found under the scan root `scan`."""
    config = _config(tmp_path)
    superpowers = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(config.local.roots[0],), scan_roots=(scan,),
        discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),), wake=WakeSettings(),
        state_dir=config.local.state_dir, db_path=config.local.db_path,
    )
    config = AppConfig(
        policies={**config.policies, "superpowers_docs": superpowers}, overrides=config.overrides, local=local,
    )
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", "Old plan.")
    _write(tmp_path / "alpha" / "a.md", "Old a.")
    repo_ids = [plan.source_root_id for plan in plan_run(config).sources if plan.repo is not None]
    assert len(repo_ids) == 1
    assert sync.rebuild(config).outcome == "succeeded"
    return config, repo_ids[0]


def test_an_unknown_id_is_not_dropped_while_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    before = _generation(config)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert result.outcome == "partial" and result.reason_code is None
    assert result.skipped_sources == () and result.failed_sources == (repo_id,)
    assert result.index_generation == before and _generation(config) == before
    assert repo_id in result.message

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    healed = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert healed.outcome == "succeeded" and healed.skipped_sources == ()


def test_a_mixed_request_runs_its_known_part_but_stays_unresolved_while_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    _write(tmp_path / "alpha" / "a.md", "New a.")
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=["alpha", repo_id], skip_unknown_sources=True)

    assert result.outcome == "partial"
    assert result.skipped_sources == () and repo_id in result.failed_sources
    assert result.documents_written == 1, "the known source is still reconciled"
    assert "New a" in _texts(config)["a.md"]


def test_a_repo_that_really_left_a_complete_discovery_is_skipped(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    shutil.rmtree(tmp_path / "scan" / "repo-a")

    result = _reconcile(config, sources=[repo_id], skip_unknown_sources=True)

    assert result.outcome == "succeeded"
    assert result.skipped_sources == (repo_id,) and result.failed_sources == ()


def test_the_default_still_fails_with_config_error_even_when_discovery_is_incomplete(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    result = _reconcile(config, sources=[repo_id])

    assert (result.outcome, result.reason_code) == ("failed", "config_error")


# --- requested_sources: what a full-scope run reports for the requests it satisfies -------------------

def test_a_first_build_reports_the_requested_ids_the_plan_does_not_have(tmp_path):
    config = _config(tmp_path)
    _write(tmp_path / "alpha" / "a.md", "A.")
    _write(tmp_path / "beta" / "b.md", "B.")

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        result = sync.rebuild_locked(config, lease, requested_sources=["ghost", "alpha", "ghost"])

    assert result.outcome == "succeeded" and result.skipped_sources == ("ghost",)


def test_an_upgrading_rebuild_reports_them_too(tmp_path):
    config = _built(tmp_path)
    conn = schema.open_writer(config.local.db_path)
    try:
        conn.execute("UPDATE meta SET schema_version = 0")
        conn.commit()
    finally:
        conn.close()

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        result = sync.rebuild_locked(config, lease, requested_sources=["ghost"])

    assert result.outcome == "succeeded" and result.skipped_sources == ("ghost",)


def test_rebuild_reports_nothing_by_default_and_nothing_when_it_failed(tmp_path):
    config = _built(tmp_path)

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        plain = sync.rebuild_locked(config, lease)
    assert plain.skipped_sources == ()

    shutil.rmtree(tmp_path / "beta")
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        failed = sync.rebuild_locked(config, lease, requested_sources=["ghost"])
    assert failed.outcome == "failed" and failed.skipped_sources == ()


def test_a_clean_full_reconcile_reports_the_stale_requested_ids_and_an_incomplete_one_does_not(tmp_path, gitutil):
    config, repo_id = _discovered_config(tmp_path, gitutil)

    clean = _reconcile(config, requested_sources=["ghost", repo_id])
    assert clean.outcome == "succeeded" and clean.clean is True and clean.skipped_sources == ("ghost",)

    (tmp_path / "scan").rename(tmp_path / "scan-away")
    incomplete = _reconcile(config, requested_sources=["ghost"])
    assert incomplete.outcome == "partial" and incomplete.skipped_sources == ()
```

Plan 2a 的 CLI 在這個 Task 還是印出 `dataclasses.asdict(RunResult)`，所以 `tests/test_cli_sync.py` 的欄位集合要加上 `skipped_sources`（Task 8 之後同樣的欄位由 CLI 自己的 payload 提供）：

```diff
diff --git a/tests/test_cli_sync.py b/tests/test_cli_sync.py
--- a/tests/test_cli_sync.py
+++ b/tests/test_cli_sync.py
@@ -60,7 +60,7 @@ def test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0(tmp
     payload = _json_line(captured)
     assert set(payload) == {
         "outcome", "reason_code", "documents_written", "documents_deleted", "ingest_errors",
-        "failed_sources", "clean", "index_generation", "message", "processed",
+        "failed_sources", "clean", "index_generation", "message", "processed", "skipped_sources",
     }
     assert payload["outcome"] == "succeeded"
     assert payload["documents_written"] == 1
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/store/test_sync_marker_paths.py tests/store/test_sync_skip_unknown_sources.py tests/test_pipeline.py -q -W error
```

實際輸出（節錄）：

```text
=========================== short test summary info ============================
FAILED tests/store/test_sync_marker_paths.py::test_marker_paths_do_the_same_work_as_index_paths
FAILED tests/store/test_sync_marker_paths.py::test_an_existing_file_outside_the_whitelist_is_completed
FAILED tests/store/test_sync_marker_paths.py::test_a_path_outside_every_root_is_completed_with_no_identity
FAILED tests/store/test_sync_marker_paths.py::test_a_path_under_a_scan_root_whose_discovery_failed_is_unresolved
FAILED tests/store/test_sync_marker_paths.py::test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed[ambiguous]
FAILED tests/store/test_sync_marker_paths.py::test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed[git_error]
FAILED tests/store/test_sync_marker_paths.py::test_two_overlapping_roots_one_of_which_cannot_be_listed_leave_the_marker_unresolved
FAILED tests/store/test_sync_marker_paths.py::test_a_failed_transaction_completes_nothing
FAILED tests/store/test_sync_marker_paths.py::test_without_an_index_nothing_is_completed
FAILED tests/store/test_sync_marker_paths.py::test_an_empty_input_succeeds_with_nothing_to_report
FAILED tests/store/test_sync_marker_paths.py::test_a_relative_path_is_refused
FAILED tests/store/test_sync_marker_paths.py::test_a_symlinked_root_re_pointed_during_enumeration_leaves_the_original_identity_unresolved
FAILED tests/store/test_sync_skip_unknown_sources.py::test_the_default_still_fails_with_config_error_for_an_unknown_source
FAILED tests/store/test_sync_skip_unknown_sources.py::test_unknown_sources_are_skipped_and_reported_while_the_known_ones_run
FAILED tests/store/test_sync_skip_unknown_sources.py::test_when_no_requested_source_is_known_nothing_is_reconciled_and_the_generation_does_not_move
FAILED tests/store/test_sync_skip_unknown_sources.py::test_nothing_is_skipped_when_every_requested_source_is_known
FAILED tests/store/test_sync_skip_unknown_sources.py::test_skipping_changes_nothing_for_a_full_scope_run
FAILED tests/store/test_sync_skip_unknown_sources.py::test_an_unknown_id_is_not_dropped_while_discovery_is_incomplete
FAILED tests/store/test_sync_skip_unknown_sources.py::test_a_mixed_request_runs_its_known_part_but_stays_unresolved_while_discovery_is_incomplete
...
FAILED tests/test_pipeline.py::test_plan_run_blocked_repo_paths_is_empty_for_healthy_repos
FAILED tests/test_pipeline.py::test_plan_run_blocked_repo_paths_names_every_observed_checkout_of_an_ambiguous_repo
FAILED tests/test_pipeline.py::test_plan_run_blocked_repo_paths_names_the_observed_directory_of_a_git_error_repo
27 failed, 19 passed
```

- [ ] **Step 3：實作**

`discovery.py`：新增 `blocked_repo_paths`（放在 `discover_repos` 之前）。`pipeline.py`：`PlannedRun` 新欄位，`plan_run` 把 evidence 先收成 list 再餵給兩個函式。`sync.py`：拆出 `_run_index_claim`、`_claim_resolved_path`、`_merge_claims`，新增 `MarkerPathsResult`、`_MarkerClassification` 與 `index_marker_paths_locked`；`RunResult.skipped_sources` 與 `reconcile_locked(skip_unknown_sources=)`。

```diff
diff --git a/src/agent_context/adapters/discovery.py b/src/agent_context/adapters/discovery.py
--- a/src/agent_context/adapters/discovery.py
+++ b/src/agent_context/adapters/discovery.py
@@ -232,5 +232,22 @@ def classify_repo_evidence(evidence: Iterable[RepoEvidence]) -> list[RepoRecord]
     return records
 
 
+def blocked_repo_paths(evidence: Iterable[RepoEvidence], records: Iterable[RepoRecord]) -> tuple[Path, ...]:
+    """Canonical paths a path-level verdict must treat as "inside a repo we could not
+    resolve" (C2). RepoRecord drops them: an ambiguous repo has no main checkout and a
+    git_error repo has only its common_dir, so they are recovered from the same evidence the
+    records were classified from. ambiguous -> every observed checkout's toplevel; git_error
+    -> the observed repo path (its common_dir). Sorted, unique."""
+    status_by_common_dir = {record.common_dir: record.status for record in records if record.status != "ok"}
+    paths: set[Path] = set()
+    for item in evidence:
+        status = status_by_common_dir.get(item.common_dir)
+        if status == "git_error":
+            paths.add(item.common_dir)
+        elif status == "ambiguous" and item.checkout is not None:
+            paths.add(item.checkout.toplevel)
+    return tuple(sorted(paths, key=str))
+
+
 def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
     return classify_repo_evidence(observe_repos(scan_root))
diff --git a/src/agent_context/pipeline.py b/src/agent_context/pipeline.py
--- a/src/agent_context/pipeline.py
+++ b/src/agent_context/pipeline.py
@@ -25,6 +25,7 @@ from agent_context.adapters.base import (
 from agent_context.adapters.discovery import (
     RepoEvidence,
     RepoRecord,
+    blocked_repo_paths,
     classify_repo_evidence,
     observe_repos,
     repo_source_root_id,
@@ -83,6 +84,10 @@ class PlannedRun:
     slug_index_errors: tuple[SlugIndexError, ...]
     scan_root_errors: Mapping[str, str]
     scan_root_paths: Mapping[str, Path]
+    blocked_repo_paths: tuple[Path, ...]
+    """Canonical paths of ambiguous / git_error repos (every observed checkout toplevel, or
+    the observed repo path). A marker path under one of them cannot be proven to belong to no
+    source (C2); an unrelated path in the same scan root is unaffected."""
     discovery_complete: bool
     """True iff EVERY config.local.scan_root completed observe_repos with no error --
     independent of whether any discovered_sources entry references it, so an unreferenced
@@ -149,7 +154,8 @@ def plan_run(config: AppConfig) -> PlannedRun:
         except OSError as exc:
             repo_cache_errors[scan_root.scan_root_id] = str(exc)
 
-    global_repos = classify_repo_evidence(item for items in repo_cache.values() for item in items)
+    all_evidence = [item for items in repo_cache.values() for item in items]
+    global_repos = classify_repo_evidence(all_evidence)
     global_repos_by_common_dir = {repo.common_dir: repo for repo in global_repos}
 
     discovered_by_kind: dict[str, list[DiscoveredSource]] = {}
@@ -201,6 +207,7 @@ def plan_run(config: AppConfig) -> PlannedRun:
     return PlannedRun(
         sources=tuple(sources), repos=tuple(global_repos), slug_index_errors=slug_index.errors,
         scan_root_errors=dict(repo_cache_errors), scan_root_paths=scan_root_paths,
+        blocked_repo_paths=blocked_repo_paths(all_evidence, global_repos),
         discovery_complete=not repo_cache_errors, ownership_complete=not slug_index.errors,
         project_resolver=project_resolver, policy_resolver=policy_resolver,
     )
diff --git a/src/agent_context/store/sync.py b/src/agent_context/store/sync.py
--- a/src/agent_context/store/sync.py
+++ b/src/agent_context/store/sync.py
@@ -10,7 +10,7 @@ from __future__ import annotations
 
 import datetime
 import sqlite3
-from collections.abc import Callable, Iterator, Sequence
+from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
 from contextlib import contextmanager
 from dataclasses import dataclass, replace
 from pathlib import Path
@@ -63,6 +63,11 @@ class RunResult:
     # runs fill it; a failed run leaves it empty because every claimed marker goes back
     # (re-running is safe).
     processed: tuple[tuple[str, str], ...] = ()
+    # Requested source ids that the current plan does not contain, sorted and unique. Filled
+    # by reconcile_locked(skip_unknown_sources=True) and by a successful clean full-scope run
+    # given requested_sources, and only after a complete error-free discovery and ownership;
+    # they were dropped, not failed.
+    skipped_sources: tuple[str, ...] = ()
 
 
 def _now_iso() -> str:
@@ -283,7 +288,11 @@ def _rebuild_first_build(config: AppConfig, gathered: _GatheredRun) -> RunResult
     )
 
 
-def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult:
+def rebuild_locked(config: AppConfig, lease: WriterLease, *, requested_sources: Sequence[str] | None = None) -> RunResult:
+    """`requested_sources` is for a caller that holds stored source-scoped requests which this
+    full-scope run is about to satisfy: the ids among them that are not in the plan are reported
+    in `skipped_sources`. A rebuild only succeeds on a clean run (discovery and ownership
+    complete), so on success those ids are provably gone. Default behaviour is unchanged."""
     lease.ensure_active(_writer_lock_path(config))
 
     try:
@@ -298,8 +307,13 @@ def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult:
         return replace(result, failed_sources=_failed_sources(gathered.enum_results))
 
     if config.local.db_path.exists():
-        return _rebuild_existing_db(config, gathered)
-    return _rebuild_first_build(config, gathered)
+        result = _rebuild_existing_db(config, gathered)
+    else:
+        result = _rebuild_first_build(config, gathered)
+    if requested_sources is not None and result.outcome in ("succeeded", "completed_with_errors"):
+        known = {plan.source_root_id for plan in gathered.run.sources}
+        result = replace(result, skipped_sources=tuple(sorted(set(requested_sources) - known)))
+    return result
 
 
 def rebuild(config: AppConfig, *, wait_seconds: float = 0.0) -> RunResult:
@@ -459,7 +473,25 @@ def _record_observed_manifest(
             writer.upsert_source_root(conn, plan.source_root_id, plan.kind, status, now)
 
 
-def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult:
+def reconcile_locked(
+    config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None, skip_unknown_sources: bool = False,
+    requested_sources: Sequence[str] | None = None,
+) -> RunResult:
+    """`skip_unknown_sources` is for a caller that holds a stored source-scoped request: a source
+    that has left the plan since the request was written can never be reconciled, so it is
+    skipped and reported in `skipped_sources` instead of failing the run with config_error (the
+    default, unchanged). The known sources run normally; if none is known nothing is
+    reconciled, the run is `succeeded` and index_generation does not move.
+
+    "Not in the plan" only proves "gone" when discovery and ownership finished (spec 3.3: old
+    sources may be dropped only after a complete, error-free discovery -- the same test that
+    gates removing vanished sources below). Otherwise an unknown id may merely be hidden by a
+    scan root that cannot be read right now: it is NOT skipped, it is reported in
+    `failed_sources`, the run is `partial` and the caller keeps its request.
+
+    `requested_sources` serves a full-scope run (sources=None) that satisfies stored
+    source-scoped requests: on a clean run the ids among them that are not in the plan are
+    reported in `skipped_sources`."""
     lease.ensure_active(_writer_lock_path(config))
 
     db_path = config.local.db_path
@@ -488,12 +520,33 @@ def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence
             return _failed_result("identity_collision", str(exc))
 
         known_ids = {plan.source_root_id for plan in run.sources}
+        skipped_sources: tuple[str, ...] = ()
+        unresolved_sources: tuple[str, ...] = ()
         if sources is not None:
             unknown = sorted(set(sources) - known_ids)
-            if unknown:
+            if unknown and not skip_unknown_sources:
                 conn.close()
                 return _failed_result("config_error", f"unknown source_root_id(s) requested: {unknown}")
+            if unknown and _run_incomplete(run):
+                unresolved_sources = tuple(unknown)
+            else:
+                skipped_sources = tuple(unknown)
             selected = [plan for plan in run.sources if plan.source_root_id in set(sources)]
+            if unknown and not selected:
+                generation = schema.read_meta(conn)["index_generation"]
+                conn.close()
+                if unresolved_sources:
+                    return RunResult(
+                        outcome="partial", reason_code=None, documents_written=0, documents_deleted=0, ingest_errors=0,
+                        failed_sources=unresolved_sources, clean=False, index_generation=generation,
+                        message=f"discovery is incomplete, so the requested source_root_id(s) cannot be told apart from gone ones: {list(unresolved_sources)}",
+                    )
+                return RunResult(
+                    outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0, ingest_errors=0,
+                    failed_sources=(), clean=False, index_generation=generation,
+                    message=f"none of the requested source_root_id(s) is in the current plan: {unknown}",
+                    skipped_sources=skipped_sources,
+                )
         else:
             selected = list(run.sources)
 
@@ -501,7 +554,7 @@ def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence
 
         enum_results = {plan.source_root_id: enumerate_source(plan) for plan in selected}
         failed_source_ids = [sid for sid, result in enum_results.items() if result.error is not None]
-        failed_sources = tuple(sorted({*failed_source_ids, *run.scan_root_errors}))
+        failed_sources = tuple(sorted({*failed_source_ids, *run.scan_root_errors, *unresolved_sources}))
         _record_observed_manifest(conn, run, selected, enum_results)
 
         for plan in selected:
@@ -528,6 +581,8 @@ def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence
 
         incomplete = bool(failed_source_ids) or _run_incomplete(run)
         clean = sources is None and not incomplete
+        if clean and requested_sources is not None:
+            skipped_sources = tuple(sorted(set(requested_sources) - known_ids))
         # A source absent from this run's plan is only provably gone when every other
         # source was enumerated, so any listing failure must keep removals off.
         can_remove_vanished = clean
@@ -575,7 +630,7 @@ def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence
     return RunResult(
         outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=documents_deleted,
         ingest_errors=ingest_errors_count, failed_sources=failed_sources, clean=clean,
-        index_generation=new_generation, message=None,
+        index_generation=new_generation, message=None, skipped_sources=skipped_sources,
     )
 
 
@@ -635,37 +690,53 @@ class _Claim:
     found_at: dict[Identity, Path]
 
 
-def _claim_raw_paths(run: PlannedRun, paths: Sequence[Path], cwd: Path) -> _Claim:
-    """Raw path layer (spec 6.2 point 2): a path that cannot be resolved, or that lies
-    outside every root of this plan, claims nothing. One path can map to several sources
-    (equal or nested roots); every identity is claimed once, however many spellings
-    (repeats, symlinks) name the same file."""
+def _claim_resolved_path(run: PlannedRun, resolved: Path) -> _Claim:
+    """The identities one already-resolved canonical path maps to under `run`'s plan."""
     claimed: set[Identity] = set()
     targets: dict[Identity, SourcePlan] = {}
     blocked: set[str] = set()
     found_at: dict[Identity, Path] = {}
-    for raw_path in paths:
-        resolved = _resolve_target_path(Path(raw_path), cwd)
-        if resolved is None:
+    for plan in run.sources:
+        if plan.root_path is None:
             continue
-        for plan in run.sources:
-            if plan.root_path is None:
-                continue
-            canonical_root = canonical_path(plan.root_path, strict=False)
-            try:
-                relative = resolved.relative_to(canonical_root).as_posix()
-            except ValueError:
-                continue  # this path is not under this plan's root at all
-            identity = (plan.source_root_id, relative)
-            claimed.add(identity)
-            found_at[identity] = resolved
-            if plan.planned_error is not None:
-                blocked.add(plan.source_root_id)  # fail closed for THIS plan only
-            else:
-                targets.setdefault(identity, plan)
+        canonical_root = canonical_path(plan.root_path, strict=False)
+        try:
+            relative = resolved.relative_to(canonical_root).as_posix()
+        except ValueError:
+            continue  # this path is not under this plan's root at all
+        identity = (plan.source_root_id, relative)
+        claimed.add(identity)
+        found_at[identity] = resolved
+        if plan.planned_error is not None:
+            blocked.add(plan.source_root_id)  # fail closed for THIS plan only
+        else:
+            targets.setdefault(identity, plan)
+    return _Claim(frozenset(claimed), targets, frozenset(blocked), found_at)
+
+
+def _merge_claims(claims: Iterable[_Claim]) -> _Claim:
+    claimed: set[Identity] = set()
+    targets: dict[Identity, SourcePlan] = {}
+    blocked: set[str] = set()
+    found_at: dict[Identity, Path] = {}
+    for claim in claims:
+        claimed |= claim.claimed
+        for identity, plan in claim.targets.items():
+            targets.setdefault(identity, plan)
+        blocked |= claim.blocked_sources
+        found_at.update(claim.found_at)
     return _Claim(frozenset(claimed), targets, frozenset(blocked), found_at)
 
 
+def _claim_raw_paths(run: PlannedRun, paths: Sequence[Path], cwd: Path) -> _Claim:
+    """Raw path layer (spec 6.2 point 2): a path that cannot be resolved, or that lies
+    outside every root of this plan, claims nothing. One path can map to several sources
+    (equal or nested roots); every identity is claimed once, however many spellings
+    (repeats, symlinks) name the same file."""
+    resolved_paths = (_resolve_target_path(Path(raw_path), cwd) for raw_path in paths)
+    return _merge_claims(_claim_resolved_path(run, resolved) for resolved in resolved_paths if resolved is not None)
+
+
 def _claim_identities(run: PlannedRun, identities: Sequence[Identity]) -> _Claim:
     """Identity layer (spec 6.6): every identity the caller hands over is a claim. One whose
     source is gone, has a planned_error or has no root_path stays unprocessed even when
@@ -695,7 +766,22 @@ def _exists_on_disk(path: Path | None) -> bool:
     return True
 
 
+@dataclass(frozen=True)
+class _IndexRun:
+    """What _run_index_claim hands back: the RunResult plus, only when the run got as far as
+    processing, the facts a per-path verdict (index_marker_paths_locked) needs."""
+
+    result: RunResult
+    run: PlannedRun | None = None
+    processed: frozenset[Identity] = frozenset()
+    not_a_document: frozenset[Identity] = frozenset()
+
+
 def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callable[[PlannedRun], _Claim]) -> RunResult:
+    return _run_index_claim(config, lease, claim_for).result
+
+
+def _run_index_claim(config: AppConfig, lease: WriterLease, claim_for: Callable[[PlannedRun], _Claim]) -> _IndexRun:
     """The processing core behind index_paths_locked and index_identities_locked (spec 6.6).
     The outcome depends only on the claim: `succeeded` when every claimed identity was
     processed (written, deleted, unchanged, or recorded in ingest_errors), `partial` when
@@ -709,9 +795,9 @@ def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callab
     try:
         conn = schema.open_writer(db_path)
     except FileNotFoundError:
-        return _deferred_result("no_index")
+        return _IndexRun(_deferred_result("no_index"))
     except schema.SchemaMismatchError as exc:
-        return _deferred_schema_mismatch(db_path, exc)
+        return _IndexRun(_deferred_schema_mismatch(db_path, exc))
 
     documents_written = 0
     documents_deleted = 0
@@ -721,7 +807,7 @@ def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callab
             run = plan_run(config)
         except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
             conn.close()
-            return _failed_result("identity_collision", str(exc))
+            return _IndexRun(_failed_result("identity_collision", str(exc)))
 
         normalizer = path_normalizer(run, config)
         claim = claim_for(run)
@@ -782,7 +868,7 @@ def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callab
             ingest_errors=ingest_errors_count, index_generation=_current_generation(conn),
         )
         conn.close()
-        return result
+        return _IndexRun(result)
     except Exception:
         conn.close()
         raise
@@ -792,13 +878,14 @@ def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callab
     conn.close()
 
     unprocessed = claim.claimed - processed - not_a_document
-    return RunResult(
+    result = RunResult(
         outcome="partial" if unprocessed else "succeeded", reason_code=None,
         documents_written=documents_written, documents_deleted=documents_deleted, ingest_errors=ingest_errors_count,
         failed_sources=tuple(sorted(claim.blocked_sources | unlistable_sources)), clean=False, index_generation=new_generation,
         message=f"{len(unprocessed)} claimed document(s) could not be processed" if unprocessed else None,
         processed=tuple(sorted(processed)),
     )
+    return _IndexRun(result, run, frozenset(processed), frozenset(not_a_document))
 
 
 def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult:
@@ -814,6 +901,94 @@ def index_identities_locked(config: AppConfig, lease: WriterLease, identities: S
     return _index_claim_locked(config, lease, lambda run: _claim_identities(run, identities))
 
 
+@dataclass(frozen=True)
+class MarkerPathsResult:
+    """index_marker_paths_locked's answer. `completed_paths` and `unresolved_paths` partition
+    the input: a marker may be deleted only if its path is in the first set. `claims`
+    (path -> identities it maps to) is diagnostic only."""
+
+    result: RunResult
+    completed_paths: frozenset[Path]
+    unresolved_paths: frozenset[Path]
+    claims: Mapping[Path, frozenset[Identity]]
+
+
+def _is_under(path: Path, root: Path) -> bool:
+    return path == root or root in path.parents
+
+
+def _failed_scan_root_paths(config: AppConfig, run: PlannedRun) -> list[Path]:
+    by_id = {scan_root.scan_root_id: scan_root for scan_root in config.local.scan_roots}
+    paths: list[Path] = []
+    for scan_root_id in run.scan_root_errors:
+        known = run.scan_root_paths.get(scan_root_id)
+        if known is not None:
+            paths.append(known)
+        elif scan_root_id in by_id:
+            paths.append(canonical_path(by_id[scan_root_id].path, strict=False))
+    return paths
+
+
+@dataclass(frozen=True)
+class _MarkerClassification:
+    """What the marker verdict is derived from, captured once from the plan the core runs
+    with: each path's identities, where it resolved to, and the roots whose failure leaves a
+    path-without-identity unproven. Nothing is re-resolved after the core, so a symlink that
+    moves meanwhile cannot change the answer."""
+
+    claims: Mapping[Path, frozenset[Identity]]
+    resolved: Mapping[Path, Path | None]
+    unproven_roots: tuple[Path, ...]
+
+
+def index_marker_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path]) -> MarkerPathsResult:
+    """index_paths_locked over marker paths (canonical, absolute), with the per-path verdict
+    of C2 computed from the SAME plan and the SAME classification the core ran with (taken once,
+    before it), never inferred by the caller. A path with identities is completed iff every
+    identity is processed or a confirmed non-document. A path with no identity is completed
+    unless it lies under a scan root whose discovery failed or under an ambiguous / git_error
+    repo: then nothing proves it belongs to no source. Any unresolved path makes a would-be
+    `succeeded` run `partial`."""
+    ordered = sorted(set(paths))
+    for path in ordered:
+        if not path.is_absolute():
+            raise ValueError(f"marker path must be absolute, got {path!r}")
+    inputs = frozenset(ordered)
+    cwd = Path("/")
+    captured: list[_MarkerClassification] = []
+
+    def claim_for(run: PlannedRun) -> _Claim:
+        resolved = {path: _resolve_target_path(path, cwd) for path in ordered}
+        per_path = {path: _claim_resolved_path(run, where) if where is not None else _merge_claims(()) for path, where in resolved.items()}
+        captured.append(_MarkerClassification(
+            {path: claim.claimed for path, claim in per_path.items()}, resolved,
+            (*_failed_scan_root_paths(config, run), *run.blocked_repo_paths),
+        ))
+        return _merge_claims(per_path.values())
+
+    outcome = _run_index_claim(config, lease, claim_for)
+    if outcome.run is None:
+        return MarkerPathsResult(outcome.result, frozenset(), inputs, {})
+
+    classification = captured[0]
+    finished = outcome.processed | outcome.not_a_document
+    unresolved: set[Path] = set()
+    for path in ordered:
+        identities = classification.claims[path]
+        if identities:
+            settled = identities <= finished
+        else:
+            where = classification.resolved[path] or path
+            settled = not any(_is_under(where, root) for root in classification.unproven_roots)
+        if not settled:
+            unresolved.add(path)
+
+    result = outcome.result
+    if unresolved and result.outcome == "succeeded":
+        result = replace(result, outcome="partial", message=f"{len(unresolved)} marker path(s) could not be resolved")
+    return MarkerPathsResult(result, inputs - unresolved, frozenset(unresolved), classification.claims)
+
+
 def _preflight_existing_index(config: AppConfig) -> RunResult | None:
     """Read-only check BEFORE attempting the writer lock (spec 6.2 point 4): a missing DB,
     or one whose schema or journal mode does not match, is full-sync's job (rebuild),
```

- [ ] **Step 4：執行測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/store tests/test_pipeline.py tests/adapters -q -W error
```

預期：`419 passed`（含 Plan 2a 既有的 store、pipeline、adapters 測試；本 Task 新增 `test_sync_marker_paths.py` 12 個、`test_sync_skip_unknown_sources.py` 13 個與 `test_pipeline.py` 3 個）。

- [ ] **Step 5：全套測試**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1159 passed`（Part A 結束時的 1131 個加上本 Task 新增的 28 個），沒有 failed、error 或 warning。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/adapters/discovery.py src/agent_context/pipeline.py src/agent_context/store/sync.py tests/store/test_sync_marker_paths.py tests/store/test_sync_skip_unknown_sources.py tests/test_pipeline.py tests/test_cli_sync.py
git commit -m "Add per-path marker verdicts to the sync core" -m "index_marker_paths_locked runs the incremental core once and reports, per marker path, whether it is completed or unresolved from the same classification (C2). PlannedRun.blocked_repo_paths lets a path under an ambiguous or git_error repo stay unresolved without poisoning the rest of its scan root. reconcile_locked can now skip source ids that have left the plan, but only after a complete discovery (opt-in, reported in RunResult.skipped_sources), and both full-scope cores can report the stale ids of the requests they satisfy, so a stored source-scoped request cannot retry for ever and a hidden scan root cannot make one disappear."
```

---

### Task 6：coordinator 與 heartbeat

**Files:**
- Create: `src/agent_context/runtime/coordinator.py`、`src/agent_context/runtime/worklog.py`、`src/agent_context/runtime/trigger.py`
- Modify: `src/agent_context/runtime/status.py`（`StatusUnreadableError`、`read_status_lenient`、寫入前的 `_clean`）、`src/agent_context/runtime/wake.py`（`try_launch(log=)`）、`src/agent_context/runtime/pending.py`（`pending_request_covers`、請求檔優先用 libyaml 的 C loader）、`src/agent_context/runtime/observe.py`（`writer_is_running`）
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（Step 6：spec v3.7 的 6.1、6.3、6.6、6.7 與修訂紀錄）
- Modify: `tests/runtime/conftest.py`（`Project`／`project`／`make_project`、`spawner`、`run_result`、`put_marker`）、`tests/runtime/test_runtime_import_layering.py`（加入 `worklog`、`trigger`）
- Create: `tests/runtime/test_status_read.py`、`test_worklog.py`、`test_wake_logging.py`、`test_trigger.py`、`test_coordinator_matrix.py`、`test_coordinator.py`、`test_coordinator_damaged.py`、`test_coordinator_state_failures.py`、`test_coordinator_unavailable.py`、`test_coordinator_sources.py`、`test_coordinator_discovery.py`、`test_coordinator_internal_error.py`、`test_heartbeat.py`（皆在 `tests/runtime/`）
- Modify: `tests/runtime/test_status.py`（lone surrogate 的 3 個測試）、`tests/runtime/test_pending.py`（請求檔解析在有無 libyaml 下的語意，4 個測試函式）

**Interfaces:**
- Consumes: Task 1–5；Plan 2a 的 `WriterLock`／`WriterLease`／`WriterLockBusy`、`rebuild_locked`、`reconcile_locked`、`RunResult`。以 Part A 的**現行程式碼**為準（`create_request` 驗證輸入、pending 忽略 `.` 開頭項目、`PendingSummary.requests`、`due_tracks` 在 heartbeat 未逾時的 `running` 下回空集合、`classify_db` 不拋例外），不是 Part A 計畫文字中的舊版片段。
- Produces（`coordinator.py`）:
  - `RunKind = Literal["worker", "manual_reconcile", "manual_rebuild", "manual_index"]`；`CoordinatorReason = ReasonCode | Literal["backoff", "state_write_failed", "state_io_failed", "internal_error"]`。
  - `@dataclass(frozen=True) class RunRequest: kind; sources: tuple[str, ...] | None = None; ignore_backoff: bool = False; wait_seconds: float = 0.0; token_id: str | None = None`（建構時驗證）。
  - `@dataclass(frozen=True) class CoordinatorResult: outcome; reason_code; full_sync: RunResult | None; incremental: RunResult | None; next_retry_after: datetime | None; launch: LaunchOutcome | None; status_write_failed: Literal["initial", "final"] | None; disposition_failed: bool; message: str | None = None`。
  - `Eligibility(full_sync: bool, incremental: bool)`、`ClaimArgs(claim_requests, full_scope, sources, allow_rebuild, claim_markers)`、`eligibility(kind, db_state, status, summary, *, sources, ignore_backoff, now) -> tuple[Eligibility, ClaimArgs]`：C21 認領矩陣的唯一實作。
  - `Stage(state, result, reason)`、`combine(kind, full, marker) -> (outcome, reason)`：C16 outcome 表的唯一實作。
  - `to_track_outcome(result, *, merged) -> TrackOutcome`：`RunResult` 到 runtime 快照的唯一轉換點（lease 內 `deferred` 依 C6 轉 `failed`；`full_scope = merged is not None and merged.scope == "all"`）。
  - `run_writer(config, request, *, spawner, clock=SYSTEM_CLOCK) -> CoordinatorResult`。
- Produces（其他）: `worklog.log_event(layout, clock, message)`（不拋例外）、`LOG_MAX_BYTES`、`open_capped_log(layout) -> int`；`trigger.wake_if_due(config, layout, spawner, *, clock, log=None)`（先看 fatal DB 與「heartbeat 未逾時的 `running`」，這兩個答案不需要 pending census，所以在 census 之前就回 `None`；`try_launch` 丟出 `OSError`［wake.lock 或 token 不可用］時記 log 並回 `None`，已經 commit 的 run 保有自己的 outcome，只吸收 `OSError`）、`trigger.ensure_full_sync_request(layout, db_state, clock)`；`observe.writer_is_running(status, now)`；`status.StatusUnreadableError`、`status.read_status_lenient(layout)`；`wake.try_launch(..., log=None)`；`pending.pending_request_covers(layout, operation)`。

**流程（spec 5.5、6.3、6.4、6.6–6.8 的唯一實作位置）：**
1. 手動 `reconcile --source` 先驗證 id（`_known_source_ids`＝目前設定的 `plan_run`；不存在 → `failed`／`config_error`，什麼都不寫）；手動 `reconcile`／`rebuild` 再 `create_request`（reasons 為 `manual`）；手動 `index` 的 marker 由呼叫端事先寫好。state dir 準備或開啟 lock 失敗 → `failed`／`state_io_failed`。
2. 取得 writer lock（worker：`wake.lock_wait_seconds`；手動：`--wait`）。
   - 取不到（`WriterLockBusy`）：worker 先刪自己的 token，然後所有種類都走 `wake_if_due`（受退避、fatal DB、「heartbeat 未逾時的 running」限制）後回 `deferred`／`lock_busy`。不記失敗、不寫 status。
   - 取得：worker 先 `release_own_token`。
3. lease 內共同前置：**先讀 status**（只有「讀得到但無法解析」才以 `StatusFile.initial()` 重建並寫 log；讀取失敗整個 run 以 `state_io_failed` 結束，此時還沒動任何檔案）→ `recover_orphans` → `classify_db` → `pending_summary`。接著**互斥**的三個分支：
   - **A：`manual_index` 且 DB 不是 `ok`**（C20）：`ensure_full_sync_request`（`missing`／`older`，已有涵蓋的 request 就不再建），不寫 status、不認領、不跑核心；marker 階段為 `skipped_unavailable`，釋放後做 `wake_if_due`（fatal 時它自然回 `None`）。
   - **B：DB 為 fatal**（C22；`worker`／`manual_reconcile`／`manual_rebuild`）：不呼叫 `claim`／`merge_claimed`／`decide`／`apply_dispositions`／同步核心，也不啟動 heartbeat。有 full-sync request（`summary.requests > 0`）且已到期或 `--ignore-backoff` → 寫 `running`、在記憶體對 `full_sync` 記一次 `failed`（`schema_newer`／`schema_mismatch`）、寫 final idle；仍在退避 → `skipped_backoff`；有工作但不是 request（損壞 marker、無法辨識的 processing 檔）→ 不記帳、不寫 status，full-sync 階段為 `skipped_unavailable`；完全沒有工作 → `not_needed`（只有一般 marker 時 marker 階段為 `skipped_unavailable`）。對外 outcome：手動 `reconcile`／`rebuild` 一律 `failed`／該 reason（C16 R4，exit 1），其餘依 `combine`。不做釋放後喚醒。
   - **C：其餘**（`ok`／`missing`／`older`）：`eligibility` → `claim`（`missing`／`older` 時 `merge_claimed` 帶入 `synthesize_full_sync`，即使只有 marker 也會有 full-sync 工作）→ 沒有任何階段會執行就直接放回、不寫 status → 否則寫 `running`（`status_generation += 1`；失敗即 R1）→ 啟動 heartbeat → full-sync 階段（`rebuild_locked`，或 `reconcile_locked(sources=...)`；DB 不存在一律 `rebuild_locked` 走首次建置）→ marker 階段（`index_marker_paths_locked`，只在 DB 為 `ok` 或本次 full sync 成功之後）；兩個核心呼叫各自包在 `try`，丟出 `Exception` 的階段記成 `failed`／`internal_error`（`_internal_error`，C16 R5）而不往外拋 → `decide`（只在記憶體）→ **停止並 join heartbeat** → 寫 final status（`idle`、`status_generation += 1`、兩條 track）→ 成功才 `apply_dispositions`。final status 失敗：不套用處置（R2）；套用處置失敗：已套用的不回滾（R2）。兩者都不做釋放後喚醒。
4. 釋放 lock 後（R1／R2／分支 B 以外）：`wake_if_due` 一次；它自己吸收啟動失敗的 `OSError`，所以 run 的 outcome 不受影響，`launch` 為 `None`。
5. outcome 依 `combine`（C16）；`next_retry_after` 是執行後仍在退避期限內的 track 中最早的期限。

**設計要點：**
- heartbeat 是 daemon 執行緒（只作程序退出的保險），在 `running` 寫入之後啟動、涵蓋兩個階段；`stop()` 先 set 再 join。所有 status 寫入經同一個 `threading.Lock`（`_StatusWriter`）。mutex 只能擋住「已經在寫的 heartbeat」；join 才能擋住「剛醒來、還沒寫」的 heartbeat，所以 Task 6 的競爭測試讓 heartbeat 停在**取 mutex 之前**。核心丟出未預期的 `Exception` 時（C16 R5），coordinator 在兩個核心呼叫處各自攔下，該階段記成 `failed`／`internal_error`，照一般失敗記帳與退避，認領的工作由 `decide` 放回；heartbeat 照常停止並 join，final idle status 寫入之後才套用處置，run 以 `failed`／`internal_error` 結束（CLI 印 JSON、exit 1，不印堆疊，堆疊寫進 worker log），不會停在 `running`，也不會每次觸發都重跑一遍。只有 `BaseException`（`KeyboardInterrupt`、`SystemExit`）不攔：這時 `finally` 仍會停止 heartbeat，例外往外拋，狀態留給下一個 writer 復原（與 `SIGKILL` 相同）。
- `Eligibility` 與 `claim` 的參數分開（C21）：`claim` 一次認領全部 marker，哪些階段會執行由 `Eligibility` 決定；沒有執行的階段，認領的檔案由 `decide` 一律放回（unknown 為 `keep`）。source 範圍的執行（`full_scope=False`）不能完成損壞 marker 所欠的完整範圍 full sync，所以把損壞 marker 從併入工作的 `Claimed` 中剔除（仍認領、仍由 `decide` 放回）。
- 寫進 `status.json` 的自由文字一律先在序列化邊界把 lone surrogate 換成 U+FFFD（`status._clean`，spec 6.7；一般 Unicode 與 emoji 原樣保留，`ensure_ascii` 仍關閉）。核心訊息可能帶有無法編碼的字元（例如來自無法解碼位元組的檔名）；不處理的話 final status 寫入失敗，status 停在 `running`。所有 `write_status` 的 `except` 攔 `Exception`，不只 `OSError`，非 I/O 的錯誤同樣依 R1／R2 處理。
- 損壞或不可讀的 `status.json` 是兩件事（結轉項目 2）：解析失敗 → 重建並記 log；讀取失敗 → 保留檔案、結束本次 run，而且發生在 `recover_orphans` 之前，不動 pending。
- 過期的 source id（C23）：coordinator 對 source 範圍的合併工作一律以 `skip_unknown_sources=True` 呼叫核心，不論是 worker 還是手動；完整範圍的 run（首次建置、升級、reconcile 全部）改傳 `requested_sources`（本次認領的 source 範圍 request 的 id，合併時 `merged.sources` 已被清空，所以由 `claimed.requests` 重新蒐集），所以結果不取決於 DB 之前處於什麼狀態；有略過就寫 log。discovery 不完整時核心不略過（C23），request 因 `partial` 放回。request 走一般的 `decide`：已知 source 成功就刪除，過期的 id 隨之終止；已知 source 真的失敗才放回。手動 `reconcile --source` 因為指名要那個 id，核心略過它時這一階段被改寫成 `failed`／`config_error`（`full_sync` 記一次失敗），但 request 的處置仍依核心本身的結果，所以刪除而不放回。不再需要「辨認自己建立的 request」，`_create_manual_request` 也不再回傳它。

**測試對照（骨架 → 測試）：**
- heartbeat 兩段都前進、generation 只在開始與結束各 +1 → `test_the_heartbeat_advances_during_both_stages_and_the_generation_moves_only_twice`。
- heartbeat final-write race（barrier，不靠 sleep 決定時序）→ `test_a_heartbeat_that_is_about_to_write_cannot_overwrite_the_final_idle_status`。
- C7 → `test_a_partial_scope_success_leaves_an_earlier_full_sync_failure_exactly_as_it_was`、`test_a_partial_incremental_run_is_observed_as_incremental_failed_until_one_succeeds`、`test_a_successful_incremental_run_does_not_clear_a_full_sync_failure`、`test_two_incremental_failures_with_a_success_between_count_from_scratch`。
- 退避 → `test_a_track_inside_its_backoff_is_not_claimed_while_the_other_one_still_runs`、`test_ignore_backoff_runs_both_tracks_inside_one_lease`、`test_manual_index_inside_the_incremental_backoff_...`、`test_a_manual_command_inside_the_full_sync_backoff_...`。
- 喚醒迴圈 → `test_a_deferred_core_is_charged_once_and_does_not_start_a_wake_loop`；釋放後重新檢查 → `test_work_that_arrives_while_the_core_runs_is_woken_for_exactly_once_after_release`。
- C5 → `test_manual_reconcile_without_an_index_is_a_first_build_not_a_deferral`、`..._on_an_older_index_upgrades_it_through_a_rebuild`、`test_a_worker_with_markers_only_and_no_usable_index_synthesizes_the_full_sync[missing|older]`，以及 `test_coordinator_unavailable.py` 的 fatal 案例（外來檔案 bytes 不變）。
- 損壞檔 → `test_coordinator_damaged.py`（損壞 status／request／marker／未知 processing 檔、遺留 processing、`.DS_Store`）。
- C15／C16 R1／R2 → `test_coordinator_state_failures.py`（initial 寫入失敗、DB commit 後 final 寫入失敗再復原、`apply_dispositions` 第二個檔案失敗；皆在恢復後以下一次外部 `run_writer` 復原，且最終 `canonical_dump()` 與 rebuild 相同）。
- 審查項目 1 → `test_coordinator_discovery.py`（真的 git repo 與暫時讀不到的 scan root：request 保留、不寫 dropping log、`full_sync` 記一次失敗、scan root 恢復後完成並刪除；混合的 request；完整 discovery 下真的消失的 repo 仍被略過；手動 `--source` 對隱藏的 repo 在建立 request 之前被拒絕）；`test_coordinator_sources.py`（驗證在先：DB `missing`／`ok` 各一；過期 id 的所有路徑：驗證後才消失、`missing`／`older` 的手動 run 之後由 worker 的首次建置／升級刪除、fatal 修復後、lock 忙碌後交接、與有效 request 合併不互相拖累、已知 source 真的失敗才放回、不相關的 request 不動；plan_run 次數：worker 一次、手動 `--source` 兩次，沒有第三次）；項目 2 → `test_an_unreadable_status_file_leaves_a_dead_writers_leftovers_where_they_are`；項目 3 → `test_coordinator_state_failures.py` 與 `test_coordinator_damaged.py` 內的 `state_io_failed`／`state_write_failed` 斷言；項目 4、5 → `test_coordinator_unavailable.py` 末段。
- C22 → `test_coordinator_unavailable.py`（四個必測案例＋在途 worker 只有 marker＋退避優先＋損壞 marker 與無法辨識的檔案不算 request 但仍是 unavailable；手動 `reconcile`／`rebuild` 一律 `failed`；以 spy 斷言 `claim`、`merge_claimed`、`decide`、`apply_dispositions`、三個核心、heartbeat 啟動與 spawner 都沒被呼叫）。
- `TrackOutcome.full_scope` → `test_a_worker_that_only_finds_a_source_scoped_request_does_not_touch_full_sync`、`test_to_track_outcome_takes_full_scope_from_the_merged_work`。
- C21 認領矩陣每一列 → `test_coordinator_matrix.py`；必測 (1)(2)(3) 與 `manual_index` 不認領損壞 request／unknown → `test_coordinator_damaged.py`。
- C16 outcome 表每一列 → `test_coordinator_matrix.py` 的 `test_row_N_*`；整合案例 → `test_coordinator.py` 末段四個（full `succeeded`＋incremental `partial`、full `partial`＋incremental `succeeded`、`completed_with_errors`＋`succeeded`、兩條都退避取較早的 `next_retry_after`）與 `test_manual_reconcile_with_a_backed_off_full_sync_but_a_runnable_marker_still_defers`。
- C12 逾時交接 → `test_a_worker_that_cannot_get_the_lock_clears_its_token_and_hands_over_pending_work`、`..._does_not_wake_anyone_when_the_index_is_fatal`、`..._while_a_fresh_writer_is_running`。
- C16 R5（核心丟出例外）→ `test_coordinator_internal_error.py`：`test_a_core_that_raises_is_a_charged_failure_not_a_stuck_running_status`、`test_the_failed_track_is_in_backoff_so_no_trigger_wakes_a_worker_for_it`、`test_a_second_failure_doubles_the_backoff`、`test_the_real_missing_parent_directory_reproduction_is_charged_and_backs_off`、`test_an_incremental_core_that_raises_charges_the_incremental_track`、`test_a_full_sync_that_raises_does_not_stop_the_marker_stage_on_a_usable_index`；`test_coordinator.py::test_an_unexpected_exception_in_the_core_is_a_charged_failure_and_the_next_writer_recovers`；CLI：`test_cli_runtime.py::test_a_sync_core_that_raises_is_a_failed_json_with_exit_1_not_a_traceback`。
- `write_status` 丟出非 `OSError` → `test_a_status_write_that_raises_something_other_than_oserror_is_a_failed_initial_write`、`test_a_final_status_write_that_raises_something_other_than_oserror_keeps_the_core_result`、`test_a_fatal_index_charge_survives_a_status_write_that_raises_something_other_than_oserror`。
- lone surrogate → `test_status.py` 的 `test_ordinary_non_ascii_text_is_written_and_read_back_unchanged`、`test_lone_surrogates_in_any_free_form_field_become_replacement_characters`、`test_a_failure_outcome_with_a_surrogate_message_is_recorded_and_writable`；coordinator 層：`test_an_exception_message_that_cannot_be_encoded_still_lets_the_final_status_be_written`、`test_a_failed_result_with_a_surrogate_in_its_message_still_ends_idle_and_charged`、`test_an_incremental_failure_with_a_surrogate_message_is_charged_to_the_incremental_track`。
- `wake_if_due` 吸收啟動失敗 → `test_trigger.py::test_a_launch_that_cannot_touch_the_wake_lock_is_logged_and_means_no_launch`、`test_only_oserror_from_the_launch_is_absorbed`；`test_coordinator.py::test_a_committed_run_reports_its_outcome_when_the_recheck_cannot_launch`、`test_a_busy_lock_defers_even_when_the_hand_over_cannot_launch`。
- `wake_if_due` 先判斷再做 census → `test_a_fatal_database_is_decided_before_the_pending_census`、`test_a_fresh_running_heartbeat_is_decided_before_the_pending_census`、`test_a_usable_index_with_no_running_writer_still_takes_the_census`。
- libyaml（有 C loader 時請求檔採它的語意；寫入端產生的請求兩者讀出相同）→ `test_pending.py` 的 `test_the_c_and_pure_python_loaders_read_a_request_identically`、`test_the_request_loader_is_the_c_loader_when_libyaml_is_available`、`test_the_request_loader_falls_back_to_the_pure_python_loader_without_libyaml`、`test_request_parsing_uses_the_c_loader_semantics_for_a_raw_tab`。

- [ ] **Step 1：寫測試**

`tests/runtime/conftest.py` 新增 `Project`（以 YAML 寫出真實設定，子程序載入同一份）、`spawner`、`run_result`、`put_marker`；分層測試加入 `worklog`、`trigger`：

```diff
diff --git a/tests/runtime/conftest.py b/tests/runtime/conftest.py
--- a/tests/runtime/conftest.py
+++ b/tests/runtime/conftest.py
@@ -7,15 +7,20 @@ import os
 import sqlite3
 import time
 from collections.abc import Callable
+from dataclasses import dataclass
 from datetime import datetime, timedelta, timezone
 from pathlib import Path
 
 import pytest
+import yaml
 
+from agent_context.config.loader import load_config
 from agent_context.config.models import AppConfig, LocalConfig, Overrides, WakeSettings
 from agent_context.runtime import statefiles
+from agent_context.runtime.pending import new_marker, write_marker
 from agent_context.runtime.statefiles import StateLayout
 from agent_context.store import schema
+from agent_context.store.sync import RunResult
 
 T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
 
@@ -140,3 +145,111 @@ def make_db() -> Callable[..., Path]:
         return path
 
     return build
+
+
+@dataclass(frozen=True)
+class Project:
+    """A real on-disk configuration (YAML, as the CLI loads it) with one approved_memory
+    root. Subprocess tests load the very same files, so parent and child see one config."""
+
+    root: Path
+    config_dir: Path
+    local_config: Path
+    approved: Path
+    state_dir: Path
+    db_path: Path
+
+    def load(self) -> AppConfig:
+        return load_config(self.config_dir, self.local_config)
+
+    @property
+    def layout(self) -> StateLayout:
+        return StateLayout(self.state_dir)
+
+    def write_doc(self, name: str, body: str = "Body.\n") -> Path:
+        path = self.approved / name
+        path.parent.mkdir(parents=True, exist_ok=True)
+        path.write_text(f"---\nname: {Path(name).stem}\n---\n{body}", encoding="utf-8")
+        return path
+
+    def canonical(self, name: str) -> Path:
+        from agent_context.ownership.slug import canonical_path
+
+        return canonical_path(self.approved / name, strict=False)
+
+
+def build_project(tmp_path: Path, wake: dict | None = None) -> Project:
+    config_dir = tmp_path / "config"
+    config_dir.mkdir(parents=True, exist_ok=True)
+    policies = {
+        "approved_memory": {
+            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
+            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
+            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
+        },
+    }
+    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
+    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
+    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")
+    approved = tmp_path / "approved"
+    approved.mkdir(exist_ok=True)
+    local = {
+        "roots": [{"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved), "canonical": True, "required": True}],
+        "scan_roots": [], "discovered_sources": [], "wake": wake or {},
+        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
+    }
+    local_config = tmp_path / "sources.local.yaml"
+    local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
+    return Project(tmp_path, config_dir, local_config, approved, tmp_path / "state", tmp_path / "state" / "index.db")
+
+
+@pytest.fixture
+def make_project(tmp_path: Path) -> Callable[..., Project]:
+    return lambda **kwargs: build_project(tmp_path, **kwargs)
+
+
+@pytest.fixture
+def project(make_project: Callable[..., Project]) -> Project:
+    return make_project()
+
+
+class RecordingSpawner:
+    """Stands in for the detached-worker spawner: records every token id it is asked to start
+    and never starts anything. Set `error` to make the next calls fail."""
+
+    def __init__(self) -> None:
+        self.calls: list[str] = []
+        self.error: Exception | None = None
+
+    def __call__(self, token_id: str) -> None:
+        self.calls.append(token_id)
+        if self.error is not None:
+            raise self.error
+
+
+@pytest.fixture
+def spawner() -> RecordingSpawner:
+    return RecordingSpawner()
+
+
+@pytest.fixture
+def run_result() -> Callable[..., RunResult]:
+    def build(
+        outcome: str = "succeeded", reason_code: str | None = None, *, written: int = 0, deleted: int = 0,
+        errors: int = 0, failed_sources: tuple[str, ...] = (), clean: bool = True, generation: int | None = 1,
+        message: str | None = None, processed: tuple[tuple[str, str], ...] = (),
+    ) -> RunResult:
+        return RunResult(
+            outcome, reason_code, written, deleted, errors, failed_sources, clean, generation, message, processed,
+        )
+
+    return build
+
+
+@pytest.fixture
+def put_marker(clock: "FakeClock") -> Callable[[StateLayout, Path], None]:
+    def put(state: StateLayout, path: Path) -> None:
+        write_marker(state, new_marker(path, reason="test", tool=None, clock=clock))
+
+    return put
+
diff --git a/tests/runtime/test_runtime_import_layering.py b/tests/runtime/test_runtime_import_layering.py
--- a/tests/runtime/test_runtime_import_layering.py
+++ b/tests/runtime/test_runtime_import_layering.py
@@ -14,6 +14,8 @@ LAYERED_MODULES = [
     "agent_context.runtime.pending",
     "agent_context.runtime.observe",
     "agent_context.runtime.wake",
+    "agent_context.runtime.worklog",
+    "agent_context.runtime.trigger",
 ]
 
 _PROBE = """
```

建立 `tests/runtime/test_status_read.py`：

```python
"""Reading status.json for a decision: a file we could not READ is not a file we know to be
damaged (carry-forward from Part A review)."""
import os

import pytest

from agent_context.runtime.status import (
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    read_status,
    read_status_lenient,
    write_status,
)

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")


def test_a_file_that_cannot_be_read_is_unreadable_not_just_corrupt(layout):
    write_status(layout, StatusFile.initial())
    layout.status.chmod(0o000)
    try:
        with pytest.raises(StatusUnreadableError):
            read_status(layout)
    finally:
        layout.status.chmod(0o600)


def test_unreadable_is_still_a_corrupt_error_for_the_readers_that_do_not_care(layout):
    assert issubclass(StatusUnreadableError, StatusCorruptError)


def test_unparseable_content_is_plain_corrupt(layout):
    layout.status.write_text("{not json", encoding="utf-8")
    with pytest.raises(StatusCorruptError) as excinfo:
        read_status(layout)
    assert not isinstance(excinfo.value, StatusUnreadableError)


def test_lenient_read_returns_the_status_when_it_is_fine(layout):
    write_status(layout, StatusFile.initial())
    assert read_status_lenient(layout) == StatusFile.initial()


@pytest.mark.parametrize("content", [None, b"{not json", b"[]", b'{"state": "idle"}'])
def test_lenient_read_turns_absent_and_damaged_files_into_none(layout, content):
    if content is not None:
        layout.status.write_bytes(content)
    assert read_status_lenient(layout) is None


def test_lenient_read_turns_an_unreadable_file_into_none(layout):
    write_status(layout, StatusFile.initial())
    layout.status.chmod(0o000)
    try:
        assert read_status_lenient(layout) is None
    finally:
        layout.status.chmod(0o600)
```

建立 `tests/runtime/test_worklog.py`：

```python
import os
import threading

from agent_context.runtime import worklog
from agent_context.runtime.worklog import LOG_MAX_BYTES, log_event, open_capped_log


def test_log_event_appends_one_timestamped_line_per_call(layout, clock):
    log_event(layout, clock, "first")
    clock.advance(1)
    log_event(layout, clock, "second\nwith a newline")

    lines = (layout.logs_dir / "worker.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0] == f"2026-10-08T00:00:00+00:00 pid={os.getpid()} first"
    assert lines[1].endswith("second with a newline")
    assert "2026-10-08T00:00:01+00:00" in lines[1]


def test_log_event_creates_the_logs_directory(tmp_path, clock):
    from agent_context.runtime.statefiles import StateLayout

    state = StateLayout(tmp_path / "fresh-state")
    log_event(state, clock, "hello")
    assert (state.logs_dir / "worker.log").exists()


def test_log_event_never_raises_when_the_state_dir_cannot_be_written(tmp_path, clock):
    from agent_context.runtime.statefiles import StateLayout

    blocker = tmp_path / "state"
    blocker.write_text("a file where the state directory should be", encoding="utf-8")
    log_event(StateLayout(blocker), clock, "lost, but harmless")


def test_log_event_survives_a_message_that_is_not_encodable(layout, clock):
    log_event(layout, clock, "bad path \udcff here")
    assert "bad path" in (layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_log_event_never_raises_on_a_naive_clock(layout):
    class NaiveClock:
        def now(self):
            from datetime import datetime

            return datetime(2026, 1, 1)

    log_event(layout, NaiveClock(), "dropped")


def test_a_log_over_the_cap_is_moved_aside_and_only_one_backup_is_kept(layout, clock):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    big = layout.logs_dir / "worker.log"
    big.write_bytes(b"x" * (LOG_MAX_BYTES + 1))
    (layout.logs_dir / "worker.log.1").write_bytes(b"older backup")

    log_event(layout, clock, "fresh start")

    assert sorted(path.name for path in layout.logs_dir.iterdir()) == ["worker.log", "worker.log.1"]
    assert (layout.logs_dir / "worker.log.1").stat().st_size == LOG_MAX_BYTES + 1
    assert "fresh start" in big.read_text(encoding="utf-8")
    assert big.stat().st_size < 1024


def test_a_log_exactly_at_the_cap_is_kept(layout):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (layout.logs_dir / "worker.log").write_bytes(b"x" * LOG_MAX_BYTES)

    os.close(open_capped_log(layout))

    assert [path.name for path in layout.logs_dir.iterdir()] == ["worker.log"]


def test_open_capped_log_returns_an_append_descriptor(layout):
    fd = open_capped_log(layout)
    try:
        os.write(fd, b"one\n")
    finally:
        os.close(fd)
    fd = open_capped_log(layout)
    try:
        os.write(fd, b"two\n")
    finally:
        os.close(fd)
    assert (layout.logs_dir / "worker.log").read_bytes() == b"one\ntwo\n"


def test_concurrent_writers_never_lose_a_line(layout, clock):
    threads = [threading.Thread(target=lambda n=n: [log_event(layout, clock, f"w{n}-{i}") for i in range(20)]) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len((layout.logs_dir / "worker.log").read_text(encoding="utf-8").splitlines()) == 80


def test_the_cap_is_one_mebibyte():
    assert worklog.LOG_MAX_BYTES == 1_048_576
```

建立 `tests/runtime/test_wake_logging.py`：

```python
"""try_launch reports a failed spawn and a failed cleanup to the caller's logger instead of
swallowing them (Part A left both silent; the launcher and coordinator own the log)."""
from agent_context.config.models import WakeSettings
from agent_context.runtime import wake
from agent_context.runtime.wake import read_token, try_launch

WAKE = WakeSettings()


def test_a_failed_spawn_is_logged_and_the_outcome_is_unchanged(layout, clock):
    lines: list[str] = []

    def spawner(token_id):
        raise OSError("no such interpreter")

    assert try_launch(layout, WAKE, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert len(lines) == 1
    assert "no such interpreter" in lines[0]
    assert read_token(layout) is None


def test_a_failed_cleanup_after_a_failed_spawn_is_logged_separately(layout, clock, monkeypatch):
    lines: list[str] = []

    def spawner(token_id):
        raise RuntimeError("spawn failed")

    def broken_cleanup(layout, token_id, *, wait_seconds):
        raise PermissionError("cannot unlink wake.token")

    monkeypatch.setattr(wake, "_release_launcher_token", broken_cleanup)

    assert try_launch(layout, WAKE, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert len(lines) == 2
    assert "spawn failed" in lines[0]
    assert "cannot unlink wake.token" in lines[1]
    assert read_token(layout) is not None


def test_nothing_is_logged_when_the_spawn_succeeds(layout, clock):
    lines: list[str] = []
    assert try_launch(layout, WAKE, lambda token_id: None, clock=clock, log=lines.append) == "spawned"
    assert lines == []


def test_log_is_optional(layout, clock):
    def spawner(token_id):
        raise OSError("x")

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
```

建立 `tests/runtime/test_trigger.py`：

```python
"""wake_if_due: the one wake decision every automatic trigger shares (C21)."""
import os
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.runtime.trigger import wake_if_due
from agent_context.runtime.wake import read_token
from agent_context.store import sync


@pytest.fixture
def config(project):
    return project.load()


def _request(layout, clock):
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)


def _build_index(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"


def test_nothing_pending_means_nothing_to_wake(config, project, spawner, clock):
    _build_index(project)
    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_due_request_starts_one_worker(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert spawner.calls == [read_token(project.layout).token_id]


def test_a_request_inside_the_full_sync_backoff_waits(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    failing = TrackState("failed", 1, clock.now() + timedelta(seconds=30), "transaction_failed", None, ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failing))

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    clock.advance(31)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_corrupt_status_file_counts_as_everything_due(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_fatal_database_never_wakes_a_worker(config, project, spawner, clock, make_db):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_running_writer_with_a_fresh_heartbeat_is_not_woken_for(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    running = replace(StatusFile.initial(), state="running", heartbeat_at=clock.now(), started_at=clock.now(), run_id="r")
    write_status(project.layout, running)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    clock.advance(61)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_failed_spawn_is_logged_through_the_given_logger(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    spawner.error = OSError("exec failed")
    lines: list[str] = []

    assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert any("exec failed" in line for line in lines)


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_an_unreadable_pending_directory_is_reported_and_means_nothing_to_do(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    project.layout.dirty_dir.chmod(0o000)
    lines: list[str] = []
    try:
        assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) is None
    finally:
        project.layout.dirty_dir.chmod(0o700)
    assert len(lines) == 1 and "cannot inspect pending work" in lines[0]
    assert spawner.calls == []


def test_a_launch_that_cannot_touch_the_wake_lock_is_logged_and_means_no_launch(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    project.layout.wake_lock.unlink(missing_ok=True)
    project.layout.wake_lock.mkdir()
    lines: list[str] = []

    assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) is None
    assert len(lines) == 1 and "cannot launch a worker" in lines[0]
    assert spawner.calls == []


def test_only_oserror_from_the_launch_is_absorbed(config, project, spawner, clock, monkeypatch):
    from agent_context.runtime import trigger

    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    def boom(*args, **kwargs):
        raise RuntimeError("a bug, not an I/O problem")

    monkeypatch.setattr(trigger, "try_launch", boom)
    with pytest.raises(RuntimeError):
        wake_if_due(config, project.layout, spawner, clock=clock)


@pytest.fixture
def census_calls(monkeypatch):
    """Counts the pending censuses (a YAML parse per request) wake_if_due takes."""
    from agent_context.runtime import trigger

    calls: list[object] = []
    real = trigger.pending_summary

    def counting(layout):
        calls.append(layout)
        return real(layout)

    monkeypatch.setattr(trigger, "pending_summary", counting)
    return calls


def test_a_fatal_database_is_decided_before_the_pending_census(config, project, spawner, clock, make_db, census_calls):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert census_calls == []


def test_a_fresh_running_heartbeat_is_decided_before_the_pending_census(config, project, spawner, clock, census_calls):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    running = replace(StatusFile.initial(), state="running", heartbeat_at=clock.now(), started_at=clock.now(), run_id="r")
    write_status(project.layout, running)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert census_calls == []

    clock.advance(61)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert len(census_calls) == 1


def test_a_usable_index_with_no_running_writer_still_takes_the_census(config, project, spawner, clock, census_calls):
    _build_index(project)
    project.layout.ensure_dirs()

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert len(census_calls) == 1
```

建立 `tests/runtime/test_coordinator_matrix.py`：

```python
"""The two pure decision tables of the coordinator: the C21 claim matrix (eligibility) and
the C16 outcome table (combine). One test per row, so a wrong row names itself."""
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime.coordinator import (
    ClaimArgs,
    Eligibility,
    RunRequest,
    Stage,
    combine,
    eligibility,
    to_track_outcome,
)
from agent_context.runtime.pending import MergedRequest, PendingSummary
from agent_context.runtime.status import StatusFile, TrackState


def _summary(*, full=0, incremental=0, requests=0):
    return PendingSummary(full, incremental, 0, 0, None, requests)


def _backoff(clock, seconds=30):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", None, ())


def _status(clock, *, full_wait=False, incremental_wait=False):
    base = StatusFile.initial()
    return replace(
        base,
        full_sync=_backoff(clock) if full_wait else base.full_sync,
        incremental=_backoff(clock) if incremental_wait else base.incremental,
    )


def _decide(clock, kind, db_state, *, status=None, summary=None, sources=None, ignore_backoff=False):
    return eligibility(
        kind, db_state, status or StatusFile.initial(), summary or _summary(), sources=sources,
        ignore_backoff=ignore_backoff, now=clock.now(),
    )


# --- C21 claim matrix ---------------------------------------------------------------------

def test_worker_on_a_usable_index_runs_both_phases_when_both_are_due(clock):
    result = _decide(clock, "worker", "ok", summary=_summary(full=1, incremental=2))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_worker_with_its_full_sync_in_backoff_still_takes_the_markers(clock):
    result = _decide(clock, "worker", "ok", status=_status(clock, full_wait=True), summary=_summary(full=1, incremental=1))
    assert result == (Eligibility(False, True), ClaimArgs(False, True, None, True, True))


def test_worker_with_no_full_sync_work_has_no_full_sync_eligibility(clock):
    result = _decide(clock, "worker", "ok", summary=_summary(incremental=1))
    assert result[0] == Eligibility(False, True)


def test_worker_with_both_tracks_in_backoff_claims_nothing(clock):
    status = _status(clock, full_wait=True, incremental_wait=True)
    result = _decide(clock, "worker", "ok", status=status, summary=_summary(full=1, incremental=1))
    assert result == (Eligibility(False, False), ClaimArgs(False, True, None, True, False))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_worker_without_a_usable_index_needs_the_full_sync_even_for_markers_only(clock, db_state):
    result = _decide(clock, "worker", db_state, summary=_summary(incremental=3))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_worker_without_a_usable_index_waits_for_the_full_sync_backoff_for_markers_too(clock, db_state):
    result = _decide(clock, "worker", db_state, status=_status(clock, full_wait=True), summary=_summary(incremental=3))
    assert result[0] == Eligibility(False, False)
    assert result[1].claim_markers is False


@pytest.mark.parametrize("db_state", ["newer", "unrecognized"])
@pytest.mark.parametrize("kind", ["worker", "manual_reconcile", "manual_rebuild"])
def test_a_fatal_index_has_no_eligibility_at_all(clock, kind, db_state):
    with pytest.raises(ValueError, match="fatal"):
        _decide(clock, kind, db_state)


def test_manual_reconcile_on_a_usable_index_does_not_take_rebuild_requests(clock):
    result = _decide(clock, "manual_reconcile", "ok", summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, False, True))


def test_manual_reconcile_ignore_backoff_makes_both_tracks_due(clock):
    status = _status(clock, full_wait=True, incremental_wait=True)
    assert _decide(clock, "manual_reconcile", "ok", status=status, summary=_summary(full=1))[0] == Eligibility(False, False)
    assert _decide(clock, "manual_reconcile", "ok", status=status, summary=_summary(full=1), ignore_backoff=True)[0] == Eligibility(
        True, True
    )


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_manual_reconcile_without_a_usable_index_may_become_a_first_build_or_upgrade(clock, db_state):
    result = _decide(clock, "manual_reconcile", db_state, summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_manual_reconcile_for_some_sources_only_takes_requests_its_sources_cover(clock):
    result = _decide(clock, "manual_reconcile", "ok", summary=_summary(full=1), sources=("a", "b"))
    assert result == (Eligibility(True, True), ClaimArgs(True, False, frozenset({"a", "b"}), False, True))


@pytest.mark.parametrize("db_state", ["missing", "older"])
def test_manual_reconcile_for_some_sources_cannot_build_or_upgrade(clock, db_state):
    result = _decide(clock, "manual_reconcile", db_state, summary=_summary(full=1), sources=("a",))
    assert result == (Eligibility(False, False), ClaimArgs(False, False, None, False, False))


@pytest.mark.parametrize("db_state", ["ok", "missing", "older"])
def test_manual_rebuild_takes_rebuild_requests_and_everything_full_scope(clock, db_state):
    result = _decide(clock, "manual_rebuild", db_state, summary=_summary(full=1))
    assert result == (Eligibility(True, True), ClaimArgs(True, True, None, True, True))


def test_manual_rebuild_in_backoff_without_the_flag_claims_nothing_but_markers_on_a_usable_index(clock):
    status = _status(clock, full_wait=True)
    assert _decide(clock, "manual_rebuild", "ok", status=status)[1] == ClaimArgs(False, True, None, True, True)
    assert _decide(clock, "manual_rebuild", "missing", status=status)[1] == ClaimArgs(False, True, None, True, False)


def test_manual_index_only_ever_takes_markers_and_only_on_a_usable_index(clock):
    assert _decide(clock, "manual_index", "ok", summary=_summary(full=2, incremental=1)) == (
        Eligibility(False, True), ClaimArgs(False, False, None, False, True),
    )
    waiting = _status(clock, incremental_wait=True)
    assert _decide(clock, "manual_index", "ok", status=waiting) == (
        Eligibility(False, False), ClaimArgs(False, False, None, False, False),
    )
    for db_state in ("missing", "older"):
        assert _decide(clock, "manual_index", db_state)[0] == Eligibility(False, False)


# --- to_track_outcome ----------------------------------------------------------------------

def test_to_track_outcome_takes_full_scope_from_the_merged_work(run_result):
    result = run_result("succeeded")
    assert to_track_outcome(result, merged=MergedRequest("reconcile", "all", (), ())).full_scope is True
    assert to_track_outcome(result, merged=MergedRequest("rebuild", "all", (), ())).full_scope is True
    assert to_track_outcome(result, merged=MergedRequest("reconcile", "sources", ("a",), ())).full_scope is False
    assert to_track_outcome(result, merged=None).full_scope is False


def test_to_track_outcome_records_a_deferred_result_as_a_failure_keeping_its_reason(run_result):
    outcome = to_track_outcome(run_result("deferred", "schema_mismatch", message="why"), merged=None)
    assert (outcome.result, outcome.reason_code, outcome.message) == ("failed", "schema_mismatch", "why")


@pytest.mark.parametrize("name", ["succeeded", "completed_with_errors", "partial", "failed"])
def test_to_track_outcome_keeps_every_other_outcome_and_the_failed_sources(run_result, name):
    outcome = to_track_outcome(run_result(name, failed_sources=("x", "y")), merged=None)
    assert outcome.result == name
    assert outcome.failed_sources == ("x", "y")


# --- C16 outcome table --------------------------------------------------------------------

@pytest.fixture
def ran(run_result):
    def build(outcome, reason=None):
        return Stage("ran", run_result(outcome, reason))

    return build


NOT_NEEDED = Stage("not_needed")
BACKOFF = Stage("skipped_backoff")


def _unavailable(reason):
    return Stage("skipped_unavailable", reason=reason)


def test_row_1_a_failed_stage_wins_and_the_full_sync_reason_is_preferred(ran):
    assert combine("worker", ran("failed", "transaction_failed"), ran("succeeded")) == ("failed", "transaction_failed")
    assert combine("worker", ran("succeeded"), ran("failed", "transaction_failed")) == ("failed", "transaction_failed")
    assert combine("worker", ran("failed", "incomplete_run"), ran("failed", "transaction_failed")) == ("failed", "incomplete_run")


def test_row_2_partial_in_either_stage_makes_the_run_partial(ran):
    assert combine("worker", ran("succeeded"), ran("partial")) == ("partial", None)
    assert combine("worker", ran("partial"), ran("succeeded")) == ("partial", None)
    assert combine("worker", ran("completed_with_errors"), ran("partial")) == ("partial", None)


def test_row_2_does_not_outrank_row_1(ran):
    assert combine("worker", ran("partial"), ran("failed", "transaction_failed")) == ("failed", "transaction_failed")


def test_row_3_a_deferred_inside_the_lease_stays_deferred_with_its_reason(ran):
    assert combine("worker", ran("deferred", "no_index"), NOT_NEEDED) == ("deferred", "no_index")
    assert combine("manual_index", NOT_NEEDED, ran("deferred", "schema_mismatch")) == ("deferred", "schema_mismatch")


def test_row_4_an_unavailable_main_stage_defers_with_its_reason(ran):
    assert combine("manual_index", NOT_NEEDED, _unavailable("schema_newer")) == ("deferred", "schema_newer")
    assert combine("manual_reconcile", _unavailable("no_index"), ran("succeeded")) == ("deferred", "no_index")
    assert combine("manual_rebuild", _unavailable("schema_mismatch"), NOT_NEEDED) == ("deferred", "schema_mismatch")


def test_row_5_a_backed_off_main_stage_defers_with_backoff_even_if_the_other_stage_ran(ran):
    assert combine("manual_reconcile", BACKOFF, ran("succeeded")) == ("deferred", "backoff")
    assert combine("manual_index", NOT_NEEDED, BACKOFF) == ("deferred", "backoff")
    assert combine("manual_rebuild", BACKOFF, NOT_NEEDED) == ("deferred", "backoff")


def test_row_6_completed_with_errors(ran):
    assert combine("worker", ran("completed_with_errors"), ran("succeeded")) == ("completed_with_errors", None)
    assert combine("worker", NOT_NEEDED, ran("completed_with_errors")) == ("completed_with_errors", None)


def test_row_7_succeeded_even_if_a_worker_stage_was_backed_off(ran):
    assert combine("worker", BACKOFF, ran("succeeded")) == ("succeeded", None)
    assert combine("worker", ran("succeeded"), NOT_NEEDED) == ("succeeded", None)


def test_row_8_an_unavailable_stage_of_a_worker_defers_and_the_full_sync_reason_is_preferred():
    assert combine("worker", NOT_NEEDED, _unavailable("schema_newer")) == ("deferred", "schema_newer")
    assert combine("worker", _unavailable("no_index"), _unavailable("schema_mismatch")) == ("deferred", "no_index")


def test_row_9_when_every_needed_stage_is_backed_off_the_run_defers_with_backoff():
    assert combine("worker", BACKOFF, BACKOFF) == ("deferred", "backoff")
    assert combine("worker", BACKOFF, NOT_NEEDED) == ("deferred", "backoff")
    assert combine("worker", NOT_NEEDED, BACKOFF) == ("deferred", "backoff")


def test_row_10_nothing_to_do_is_a_success():
    assert combine("worker", NOT_NEEDED, NOT_NEEDED) == ("succeeded", None)
    assert combine("manual_index", NOT_NEEDED, NOT_NEEDED) == ("succeeded", None)


# --- RunRequest validation ----------------------------------------------------------------

@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": "nonsense"},
        {"kind": "worker", "ignore_backoff": True},
        {"kind": "manual_index", "ignore_backoff": True},
        {"kind": "manual_rebuild", "sources": ("a",)},
        {"kind": "manual_reconcile", "sources": ()},
        {"kind": "manual_reconcile", "token_id": "t"},
        {"kind": "worker", "wait_seconds": float("nan")},
        {"kind": "worker", "wait_seconds": -1},
    ],
)
def test_a_run_request_refuses_combinations_that_make_no_sense(kwargs):
    with pytest.raises(ValueError):
        RunRequest(**kwargs)


def test_valid_run_requests_are_accepted():
    RunRequest("worker", wait_seconds=10, token_id="abc")
    RunRequest("manual_reconcile", sources=("a",), ignore_backoff=True)
    RunRequest("manual_rebuild", ignore_backoff=True)
    RunRequest("manual_index", wait_seconds=1.5)
```

建立 `tests/runtime/test_coordinator.py`：

```python
"""run_writer against the real sync core on a real (tmp_path) project: claim matrix, backoff,
track bookkeeping, wake re-check and the damaged-file conversions (C5-C8, C10, C12, C16, C21)."""
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project, *names):
    for name in names or ("a.md",):
        project.write_doc(name)
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _dump(project):
    conn = schema.open_reader(project.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _paths(dump):
    return sorted(doc["relative_path"] for doc in dump["documents"])


def _request(project, clock, *, operation="reconcile", scope="all", sources=(), reasons=("session_start",)):
    project.layout.ensure_dirs()
    return create_request(project.layout, operation=operation, scope=scope, sources=sources, reasons=reasons, clock=clock)


def _marker(project, put_marker, name="a.md"):
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical(name))


def _pending_names(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _wait(clock, seconds):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


class CoreSpy:
    """Replaces the three sync cores in the coordinator and counts the calls."""

    def __init__(self, monkeypatch, run_result):
        self.calls: list[str] = []
        self.rebuild_result = None
        self.reconcile_result = None
        self.marker_result = None
        self._run_result = run_result
        real_rebuild, real_reconcile, real_marker = coordinator.rebuild_locked, coordinator.reconcile_locked, coordinator.index_marker_paths_locked

        def rebuild(config, lease):
            self.calls.append("rebuild")
            return self.rebuild_result if self.rebuild_result is not None else real_rebuild(config, lease)

        def reconcile(config, lease, *, sources=None, skip_unknown_sources=False):
            self.calls.append("reconcile" if sources is None else f"reconcile:{','.join(sources)}")
            if self.reconcile_result is not None:
                return self.reconcile_result
            return real_reconcile(config, lease, sources=sources, skip_unknown_sources=skip_unknown_sources)

        def marker(config, lease, paths):
            self.calls.append("marker")
            if self.marker_result is not None:
                return self.marker_result
            return real_marker(config, lease, paths)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)
        monkeypatch.setattr(coordinator, "index_marker_paths_locked", marker)


@pytest.fixture
def cores(monkeypatch, run_result):
    return CoreSpy(monkeypatch, run_result)


# --- the basic manual and first-build runs ---------------------------------------------------

def test_manual_rebuild_without_an_index_builds_it_and_records_a_clean_run(project, spawner, clock):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, "manual_rebuild")

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.outcome == "succeeded" and result.incremental is None
    assert result.launch is None and result.status_write_failed is None and result.disposition_failed is False
    assert result.next_retry_after is None
    assert _paths(_dump(project)) == ["a.md"]
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    status = read_status(project.layout)
    assert (status.state, status.status_generation, status.operation) == ("idle", 2, "rebuild")
    assert status.full_sync.last_result == "succeeded" and status.full_sync.consecutive_failures == 0
    assert status.incremental == TrackState.initial()
    assert spawner.calls == []


def test_manual_reconcile_without_an_index_is_a_first_build_not_a_deferral(project, spawner, clock, cores):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild"]
    assert _paths(_dump(project)) == ["a.md"]


def test_manual_reconcile_on_an_older_index_upgrades_it_through_a_rebuild(project, spawner, clock, cores, make_db):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild"]
    conn = schema.open_reader(project.db_path)
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()
    assert _paths(_dump(project)) == ["a.md"]


@pytest.mark.parametrize("db", ["missing", "older"])
def test_a_worker_with_markers_only_and_no_usable_index_synthesizes_the_full_sync(project, spawner, clock, put_marker, cores, make_db, db):
    project.write_doc("a.md")
    if db == "older":
        make_db(project.db_path, schema_version=0)
    _marker(project, put_marker)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild", "marker"]
    assert result.incremental.processed == (("approved-memory", "a.md"),)
    assert _paths(_dump(project)) == ["a.md"]
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    assert read_status(project.layout).operation == ("reconcile+index" if db == "missing" else "rebuild+index")


def test_a_failed_synthesized_full_sync_is_charged_and_puts_the_marker_back(project, spawner, clock, put_marker, cores, run_result):
    project.write_doc("a.md")
    _marker(project, put_marker)
    cores.rebuild_result = run_result("failed", "incomplete_run", clean=False, generation=None)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "incomplete_run")
    assert cores.calls == ["rebuild"]
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.incremental == TrackState.initial()
    assert _pending_names(project)["dirty"] != []
    assert spawner.calls == []


def test_the_first_build_that_only_has_a_marker_gets_both_stages_in_one_lease(project, spawner, clock, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    _marker(project, put_marker, "b.md")

    result = _run(project, spawner, clock)

    assert result.full_sync.documents_written == 2
    assert result.incremental.outcome == "succeeded"


# --- the worker's token and the lock hand-over (C12) -------------------------------------------

def test_a_worker_removes_its_own_wake_token_before_anything_else(project, spawner, clock):
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    token_id = spawner.calls[0]

    result = _run(project, spawner, clock, token_id=token_id)

    assert result.outcome == "succeeded"
    assert read_token(project.layout) is None


def test_a_worker_that_cannot_get_the_lock_clears_its_token_and_hands_over_pending_work(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    config = project.load()
    assert try_launch(project.layout, config.local.wake, spawner, clock=clock) == "spawned"
    old_token = spawner.calls[0]

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, token_id=old_token)

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch == "spawned"
    assert len(spawner.calls) == 2 and spawner.calls[1] != old_token
    assert read_token(project.layout).token_id == spawner.calls[1]
    assert not project.layout.status.exists() or read_status(project.layout).full_sync == TrackState.initial()


def test_a_timed_out_worker_does_not_wake_anyone_when_the_index_is_fatal(project, spawner, clock, put_marker, make_db):
    make_db(project.db_path, schema_version=999)
    _marker(project, put_marker)
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    token = spawner.calls[0]

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, token_id=token)

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch is None and spawner.calls == [token]
    assert read_token(project.layout) is None


def test_a_timed_out_worker_does_not_wake_anyone_while_a_fresh_writer_is_running(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    write_status(
        project.layout,
        StatusFile("r", "running", "reconcile", clock.now(), clock.now(), 1, TrackState.initial(), TrackState.initial()),
    )

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock)

    assert result.outcome == "deferred" and result.launch is None and spawner.calls == []


def test_a_manual_command_that_finds_the_lock_busy_defers_and_keeps_its_request(project, spawner, clock):
    _build(project)

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert len(_pending_names(project)["requests"]) == 1
    assert not project.layout.status.exists()


# --- backoff (C10) -----------------------------------------------------------------------------

def test_a_track_inside_its_backoff_is_not_claimed_while_the_other_one_still_runs(project, spawner, clock, put_marker, cores):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120))

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and cores.calls == ["marker"]
    names = _pending_names(project)
    assert len(names["requests"]) == 1 and names["dirty"] == [] and names["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert spawner.calls == []


def test_a_manual_command_inside_the_full_sync_backoff_defers_and_leaves_status_alone(project, spawner, clock, cores):
    _build(project)
    deadline = clock.now() + timedelta(seconds=90)
    _set_status(project, full_sync=TrackState("failed", 2, deadline, "transaction_failed", "boom", ()))
    before = project.layout.status.read_bytes()

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == deadline
    assert cores.calls == []
    assert project.layout.status.read_bytes() == before
    assert len(_pending_names(project)["requests"]) == 1
    assert spawner.calls == []


def test_ignore_backoff_runs_both_tracks_inside_one_lease(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120), incremental=_wait(clock, 120))

    result = _run(project, spawner, clock, "manual_reconcile", ignore_backoff=True)

    assert result.outcome == "succeeded" and cores.calls == ["reconcile", "marker"]
    status = read_status(project.layout)
    assert status.full_sync == TrackState("succeeded", 0, None, None, None, ())
    assert status.incremental == TrackState("succeeded", 0, None, None, None, ())


def test_manual_index_inside_the_incremental_backoff_leaves_the_marker_and_defers(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, incremental=_wait(clock, 45))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == clock.now() + timedelta(seconds=45)
    assert cores.calls == []
    assert len(_pending_names(project)["dirty"]) == 1
    assert spawner.calls == []


def test_manual_reconcile_with_a_backed_off_full_sync_but_a_runnable_marker_still_defers(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120))

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert cores.calls == ["marker"]
    assert result.incremental.outcome == "succeeded"


def test_next_retry_after_is_the_earliest_deadline_still_ahead(project, spawner, clock, cores, run_result):
    _build(project)
    _request(project, clock)
    _set_status(project, incremental=_wait(clock, 600))
    cores.reconcile_result = run_result("failed", "transaction_failed", clean=False)

    result = _run(project, spawner, clock)

    assert result.next_retry_after == clock.now() + timedelta(seconds=30)


# --- the wake loop (focus 3) and the re-check ---------------------------------------------------

def test_a_deferred_core_is_charged_once_and_does_not_start_a_wake_loop(project, spawner, clock, cores, run_result):
    _build(project)
    _request(project, clock)
    cores.reconcile_result = run_result("deferred", "schema_mismatch", clean=False, generation=None, message="why")

    first = _run(project, spawner, clock)

    assert (first.outcome, first.reason_code) == ("deferred", "schema_mismatch")
    status = read_status(project.layout)
    assert (status.full_sync.last_result, status.full_sync.consecutive_failures) == ("failed", 1)
    assert status.full_sync.last_reason_code == "schema_mismatch"
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert len(_pending_names(project)["requests"]) == 1
    assert first.launch is None and spawner.calls == []

    second = _run(project, spawner, clock)

    assert (second.outcome, second.reason_code) == ("deferred", "backoff")
    assert cores.calls == ["reconcile"]
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert spawner.calls == []

    clock.advance(31)
    third = _run(project, spawner, clock)
    assert third.reason_code == "schema_mismatch"
    assert read_status(project.layout).full_sync.consecutive_failures == 2
    assert read_status(project.layout).full_sync.next_retry_after == clock.now() + timedelta(seconds=60)


def test_work_that_arrives_while_the_core_runs_is_woken_for_exactly_once_after_release(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    _request(project, clock)

    def reconcile_while_a_hook_writes_a_marker(config, lease, *, sources=None):
        write_marker(project.layout, new_marker(project.canonical("late.md"), reason="late", tool=None, clock=clock))
        return run_result("succeeded")

    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_while_a_hook_writes_a_marker)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.launch == "spawned"
    assert spawner.calls == [read_token(project.layout).token_id]
    assert len(_pending_names(project)["dirty"]) == 1


def test_nothing_left_after_a_run_means_no_wake(project, spawner, clock):
    _build(project)
    _request(project, clock)
    assert _run(project, spawner, clock).launch is None
    assert spawner.calls == []


def test_an_unexpected_exception_in_the_core_is_a_charged_failure_and_the_next_writer_recovers(project, spawner, clock, monkeypatch):
    import threading

    _build(project)
    _request(project, clock)

    def explode(config, lease, *, sources=None):
        raise RuntimeError("bug in the core")

    monkeypatch.setattr(coordinator, "reconcile_locked", explode)
    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    assert not [thread for thread in threading.enumerate() if thread.name == coordinator.HEARTBEAT_THREAD_NAME]
    assert read_status(project.layout).state == "idle"
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert len(_pending_names(project)["requests"]) == 1 and _pending_names(project)["processing"] == []
    with WriterLock(project.layout.writer_lock):
        pass

    monkeypatch.undo()
    clock.advance(31)
    recovered = _run(project, spawner, clock)
    assert recovered.outcome == "succeeded"
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    assert read_status(project.layout).state == "idle"
    assert read_status(project.layout).full_sync.consecutive_failures == 0


# --- C7: what a track keeps --------------------------------------------------------------------

def test_a_partial_scope_success_leaves_an_earlier_full_sync_failure_exactly_as_it_was(project, spawner, clock):
    _build(project)
    failure = TrackState("failed", 3, clock.now() + timedelta(seconds=100), "transaction_failed", "boom", ("x",))
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock, "manual_reconcile", sources=("approved-memory",), ignore_backoff=True)

    assert result.outcome == "succeeded"
    assert read_status(project.layout).full_sync == failure
    assert observe(project.load(), project.layout, clock=clock).reason == "full_sync_failed"


def test_a_worker_that_only_finds_a_source_scoped_request_does_not_touch_full_sync(project, spawner, clock, cores):
    _build(project)
    _request(project, clock, scope="sources", sources=("approved-memory",))
    failure = TrackState("failed", 2, clock.now() - timedelta(seconds=1), "transaction_failed", "boom", ())
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and cores.calls == ["reconcile:approved-memory"]
    assert read_status(project.layout).full_sync == failure
    assert _pending_names(project)["requests"] == []


def test_a_partial_incremental_run_is_observed_as_incremental_failed_until_one_succeeds(project, spawner, clock, put_marker):
    import shutil

    _build(project)
    _marker(project, put_marker)
    shutil.rmtree(project.approved)

    partial = _run(project, spawner, clock, "manual_index")

    assert partial.outcome == "partial"
    assert read_status(project.layout).incremental.last_result == "partial"
    assert (observe(project.load(), project.layout, clock=clock).state, observe(project.load(), project.layout, clock=clock).reason) == (
        "failed", "incremental_failed",
    )

    project.write_doc("a.md")
    clock.advance(31)
    ok = _run(project, spawner, clock, "manual_index")

    assert ok.outcome == "succeeded"
    assert read_status(project.layout).incremental == TrackState("succeeded", 0, None, None, None, ())
    assert observe(project.load(), project.layout, clock=clock).state == "clean"


def test_a_successful_incremental_run_does_not_clear_a_full_sync_failure(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    failure = TrackState("failed", 1, clock.now() + timedelta(seconds=600), "transaction_failed", "boom", ())
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock, "manual_index")

    assert result.outcome == "succeeded"
    assert read_status(project.layout).full_sync == failure


def test_two_incremental_failures_with_a_success_between_count_from_scratch(project, spawner, clock, put_marker, cores, run_result):
    from agent_context.store.sync import MarkerPathsResult

    _build(project)
    failing = MarkerPathsResult(run_result("failed", "transaction_failed", clean=False), frozenset(), frozenset(), {})

    def failures():
        return read_status(project.layout).incremental.consecutive_failures

    cores.marker_result = failing
    _marker(project, put_marker)
    _run(project, spawner, clock, "manual_index")
    assert failures() == 1

    cores.marker_result = None
    clock.advance(31)
    assert _run(project, spawner, clock, "manual_index").outcome == "succeeded"
    assert failures() == 0

    cores.marker_result = failing
    _marker(project, put_marker)
    _run(project, spawner, clock, "manual_index")
    assert failures() == 1


# --- C16 on real runs ----------------------------------------------------------------------------

def _partial_markers(run_result):
    from agent_context.store.sync import MarkerPathsResult

    return MarkerPathsResult(run_result("partial", None, clean=False, failed_sources=("approved-memory",)), frozenset(), frozenset(), {})


def test_full_sync_succeeded_and_incremental_partial_is_partial(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.marker_result = _partial_markers(run_result)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("partial", None)
    assert result.full_sync.outcome == "succeeded" and result.incremental.outcome == "partial"
    status = read_status(project.layout)
    assert status.full_sync.last_result == "succeeded" and status.incremental.last_result == "partial"
    assert status.incremental.failed_sources == ("approved-memory",)


def test_full_sync_partial_and_incremental_succeeded_is_partial(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.reconcile_result = run_result("partial", None, clean=False, failed_sources=("approved-memory",))

    result = _run(project, spawner, clock)

    assert result.outcome == "partial" and result.incremental.outcome == "succeeded"
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_completed_with_errors_in_one_stage_and_success_in_the_other(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.reconcile_result = run_result("completed_with_errors", None, errors=1)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("completed_with_errors", None)
    assert read_status(project.layout).full_sync.last_result == "completed_with_errors"
    assert read_status(project.layout).full_sync.consecutive_failures == 0


def test_a_worker_with_both_tracks_backed_off_defers_and_reports_the_earlier_deadline(project, spawner, clock, put_marker, cores):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 300), incremental=_wait(clock, 45))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == clock.now() + timedelta(seconds=45)
    assert cores.calls == [] and spawner.calls == []
    assert {name: len(files) for name, files in _pending_names(project).items()} == {"dirty": 1, "requests": 1, "processing": 0}


# --- a wake launch that cannot run never turns a finished run into an exception (R2) --------------

def _break_wake_lock(project):
    project.layout.ensure_dirs()
    project.layout.wake_lock.unlink(missing_ok=True)
    project.layout.wake_lock.mkdir()


def test_a_committed_run_reports_its_outcome_when_the_recheck_cannot_launch(project, spawner, clock):
    _build(project)
    _request(project, clock, operation="rebuild")
    _break_wake_lock(project)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.launch is None and spawner.calls == []
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.last_result == "succeeded"
    assert "cannot launch a worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_a_busy_lock_defers_even_when_the_hand_over_cannot_launch(project, spawner, clock):
    _build(project)
    _break_wake_lock(project)

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch is None and spawner.calls == []
    assert "cannot launch a worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_a_marker_survives_a_symlinked_root_that_moves_during_enumeration(project, spawner, clock, put_marker, monkeypatch):
    """The marker's verdict comes from the classification the core ran with; a root that is
    re-pointed while the run is in flight must not turn the marker into a deletable one."""
    import yaml

    from agent_context.ownership.slug import canonical_path

    first, second, link = project.root / "first", project.root / "second", project.root / "link"
    for base, name in ((first, "a.md"), (second, "other.md")):
        (base / "docs").mkdir(parents=True)
        (base / "docs" / name).write_text(f"---\nname: {name}\n---\nBody.\n", encoding="utf-8")
    link.symlink_to(first, target_is_directory=True)
    local = yaml.safe_load(project.local_config.read_text(encoding="utf-8"))
    local["roots"][0]["path"] = str(link / "docs")
    project.local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, canonical_path(first / "docs" / "a.md", strict=False))
    real_enumerate = sync.enumerate_source

    def repoint_then_fail(plan):
        link.unlink()
        link.symlink_to(second, target_is_directory=True)
        return replace(real_enumerate(plan), files=(), error="simulated enumeration failure")

    monkeypatch.setattr(sync, "enumerate_source", repoint_then_fail)

    result = _run(project, spawner, clock, "manual_index")

    assert result.outcome == "partial"
    assert len(_pending_names(project)["dirty"]) == 1 and _pending_names(project)["processing"] == []
    assert read_status(project.layout).incremental.last_result == "partial"
```

建立 `tests/runtime/test_coordinator_damaged.py`：

```python
"""Damaged and leftover state files (C8) and the mixed marker cases of the claim matrix
(C21): the coordinator never crashes, never drops a file silently, and only deletes what a
completed run covers."""
import os
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import claim, create_request, new_request_id, new_run_id
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _names(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _corrupt_marker(project, key="a" * 64):
    project.layout.ensure_dirs()
    path = project.layout.dirty_dir / f"{key}.json"
    path.write_text("{this is not a marker", encoding="utf-8")
    return path


def _corrupt_request(project, clock):
    project.layout.ensure_dirs()
    path = project.layout.requests_pending_dir / f"{new_request_id(clock)}.yaml"
    path.write_text("operation: [unterminated", encoding="utf-8")
    return path


def _unknown_processing(project):
    project.layout.ensure_dirs()
    path = project.layout.processing_dir / "left-by-hand.txt"
    path.write_text("not a protocol file name", encoding="utf-8")
    return path


class Spy:
    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        self.fail: dict[str, object] = {}
        real = {
            "rebuild": coordinator.rebuild_locked, "reconcile": coordinator.reconcile_locked,
            "marker": coordinator.index_marker_paths_locked,
        }

        def rebuild(config, lease):
            self.calls.append("rebuild")
            return self.fail.get("rebuild") or real["rebuild"](config, lease)

        def reconcile(config, lease, *, sources=None, skip_unknown_sources=False):
            self.calls.append("reconcile" if sources is None else "reconcile:sources")
            return self.fail.get("reconcile") or real["reconcile"](
                config, lease, sources=sources, skip_unknown_sources=skip_unknown_sources,
            )

        def marker(config, lease, paths):
            self.calls.append("marker")
            return real["marker"](config, lease, paths)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)
        monkeypatch.setattr(coordinator, "index_marker_paths_locked", marker)


@pytest.fixture
def spy(monkeypatch):
    return Spy(monkeypatch)


def test_a_corrupt_status_file_is_rebuilt_from_the_initial_state_and_logged(project, spawner, clock):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    project.layout.status.write_text("{not json", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    status = read_status(project.layout)
    assert (status.state, status.status_generation, status.full_sync.last_result) == ("idle", 2, "succeeded")
    assert "status.json is corrupt" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_an_unreadable_status_file_is_not_replaced_so_the_backoff_survives(project, spawner, clock, spy):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    failure = TrackState("failed", 4, clock.now() + timedelta(seconds=400), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failure))
    before = project.layout.status.read_bytes()
    project.layout.status.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.status.chmod(0o600)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert spy.calls == []
    assert project.layout.status.read_bytes() == before
    assert len(_names(project)["requests"]) == 1 and _names(project)["processing"] == []
    assert result.launch is None and spawner.calls == []


def _stat_snapshot(project):
    """Name, size and mtime of every protocol file (the log is the one thing a failed run may add to)."""
    root = project.state_dir
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.startswith("index.db") and "logs" not in path.relative_to(root).parts
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_an_unreadable_status_file_leaves_a_dead_writers_leftovers_where_they_are(project, spawner, clock, spy, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("b.md"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(project.layout, replace(StatusFile.initial(), status_generation=7))
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    before = _stat_snapshot(project)
    assert len(_names(project)["processing"]) == 2
    project.layout.status.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.status.chmod(0o600)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == [] and spy.calls == []
    assert _stat_snapshot(project) == before
    assert len(_names(project)["processing"]) == 2
    assert _names(project)["dirty"] == [] and _names(project)["requests"] == []


def test_a_corrupt_request_becomes_a_rebuild_and_is_deleted_only_when_it_succeeds(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_request(project, clock)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["rebuild"]
    assert not corrupt.exists() and _names(project) == {"dirty": [], "requests": [], "processing": []}


def test_a_corrupt_request_goes_back_to_pending_when_the_rebuild_fails(project, spawner, clock, spy, run_result):
    _build(project)
    corrupt = _corrupt_request(project, clock)
    spy.fail["rebuild"] = run_result("failed", "transaction_failed", clean=False)

    result = _run(project, spawner, clock)

    assert result.outcome == "failed"
    assert corrupt.exists() and _names(project)["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_an_unknown_processing_file_is_rebuilt_over_and_deleted_on_success_kept_on_failure(project, spawner, clock, spy, run_result):
    _build(project)
    unknown = _unknown_processing(project)
    spy.fail["rebuild"] = run_result("failed", "incomplete_run", clean=False)

    failed = _run(project, spawner, clock)

    assert failed.outcome == "failed" and unknown.exists()
    spy.fail.clear()
    clock.advance(31)

    succeeded = _run(project, spawner, clock)

    assert succeeded.outcome == "succeeded" and not unknown.exists()
    assert spy.calls == ["rebuild", "rebuild"]


def test_a_corrupt_marker_alone_makes_a_full_scope_reconcile_and_is_deleted_on_success(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_marker(project)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["reconcile"]
    assert not corrupt.exists()


def test_a_corrupt_marker_goes_back_to_dirty_when_the_full_sync_fails(project, spawner, clock, spy, run_result):
    _build(project)
    corrupt = _corrupt_marker(project)
    spy.fail["reconcile"] = run_result("partial", None, clean=False, failed_sources=("approved-memory",))

    result = _run(project, spawner, clock)

    assert result.outcome == "partial"
    assert corrupt.exists() and _names(project)["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_a_corrupt_marker_is_not_completed_by_a_source_scoped_reconcile(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_marker(project)

    result = _run(project, spawner, clock, "manual_reconcile", sources=("approved-memory",))

    assert result.outcome == "succeeded" and spy.calls == ["reconcile:sources"]
    assert corrupt.exists()


def test_with_good_and_corrupt_markers_and_only_full_sync_due_the_corrupt_one_is_cleared_and_the_good_one_waits(
    project, spawner, clock, spy, put_marker,
):
    _build(project)
    corrupt = _corrupt_marker(project)
    put_marker(project.layout, project.canonical("a.md"))
    write_status(
        project.layout,
        replace(StatusFile.initial(), incremental=TrackState("failed", 1, clock.now() + timedelta(seconds=90), "x", None, ())),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert spy.calls == ["reconcile"]
    assert not corrupt.exists()
    assert len(_names(project)["dirty"]) == 1 and _names(project)["processing"] == []


def test_with_good_and_corrupt_markers_and_only_incremental_due_only_the_good_one_runs(project, spawner, clock, spy, put_marker):
    _build(project)
    corrupt = _corrupt_marker(project)
    put_marker(project.layout, project.canonical("a.md"))
    write_status(
        project.layout,
        replace(StatusFile.initial(), full_sync=TrackState("failed", 1, clock.now() + timedelta(seconds=90), "x", None, ())),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert spy.calls == ["marker"]
    assert corrupt.exists()
    assert _names(project)["dirty"] == [corrupt.name] and _names(project)["processing"] == []


def test_manual_index_never_claims_a_corrupt_request_or_an_unknown_file_but_a_worker_does(project, spawner, clock, spy, put_marker):
    _build(project)
    corrupt_request = _corrupt_request(project, clock)
    unknown = _unknown_processing(project)
    put_marker(project.layout, project.canonical("a.md"))

    manual = _run(project, spawner, clock, "manual_index")

    assert manual.outcome == "succeeded" and spy.calls == ["marker"]
    assert corrupt_request.exists() and unknown.exists()

    worker = _run(project, spawner, clock)

    assert worker.outcome == "succeeded" and spy.calls == ["marker", "rebuild"]
    assert not corrupt_request.exists() and not unknown.exists()


def test_files_left_in_processing_by_a_dead_writer_are_put_back_and_handled(project, spawner, clock, spy, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("b.md"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    assert len(_names(project)["processing"]) == 2 and _names(project)["dirty"] == []

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["reconcile", "marker"]
    assert _names(project) == {"dirty": [], "requests": [], "processing": []}


def test_dot_files_in_the_protocol_directories_are_not_work_and_are_left_alone(project, spawner, clock, spy):
    _build(project)
    for directory in (project.layout.dirty_dir, project.layout.requests_pending_dir, project.layout.processing_dir):
        (directory / ".DS_Store").write_bytes(b"finder")

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == []
    for directory in (project.layout.dirty_dir, project.layout.requests_pending_dir, project.layout.processing_dir):
        assert (directory / ".DS_Store").read_bytes() == b"finder"
```

建立 `tests/runtime/test_coordinator_state_failures.py`：

```python
"""Write failures in the state directory (C15, C16 R1/R2, focus 7): a DB change that already
committed is never reported as a failure, nothing claimed is lost, and the next writer
recovers every time."""
import os
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import read_status
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _dump(db_path):
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _scenario(project, clock, put_marker):
    """An index with a.md; then b.md appears, a reconcile request and a marker for b.md wait."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))


def _processing(project):
    return sorted(path.name for path in project.layout.processing_dir.iterdir())


def _assert_recovered_like_a_rebuild(project, tmp_path):
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    reference = sync.rebuild(_clone_config(project, tmp_path / "reference"))
    assert reference.outcome == "succeeded"
    assert _dump(project.db_path) == _dump(tmp_path / "reference" / "index.db")


def _clone_config(project, state_dir: Path):
    config = project.load()
    return replace(config, local=replace(config.local, state_dir=state_dir, db_path=state_dir / "index.db"))


class FailingWrites:
    """Makes write_status raise for the chosen kind of write."""

    def __init__(self, monkeypatch, *, when):
        self.real = coordinator.write_status
        self.when = when
        self.failed = 0
        monkeypatch.setattr(coordinator, "write_status", self._write)

    def _write(self, layout, status):
        if threading.current_thread().name != coordinator.HEARTBEAT_THREAD_NAME and self.when(status):
            self.failed += 1
            raise OSError(28, "No space left on device")
        self.real(layout, status)


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the sync core must not run")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


def test_r1_when_the_initial_status_cannot_be_written_nothing_runs_and_nothing_is_lost(
    project, spawner, clock, put_marker, monkeypatch, tmp_path, forbid_cores,
):
    _scenario(project, clock, put_marker)
    failing = FailingWrites(monkeypatch, when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert result.full_sync is None and result.incremental is None and result.launch is None
    assert failing.failed == 1 and spawner.calls == []
    assert len(_processing(project)) == 2
    assert not project.layout.status.exists()

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    _assert_recovered_like_a_rebuild(project, tmp_path)


def test_r2_when_the_final_status_cannot_be_written_the_core_result_stands_and_the_claims_stay(
    project, spawner, clock, put_marker, monkeypatch, tmp_path,
):
    _scenario(project, clock, put_marker)
    failing = FailingWrites(monkeypatch, when=lambda status: status.state == "idle")
    real_reconcile = coordinator.reconcile_locked

    def reconcile_during_a_long_pause(config, lease, *, sources=None):
        # By the time the run ends the leftover `running` status looks abandoned, which is
        # exactly when a re-check would be tempted to start a worker.
        clock.advance(61)
        return real_reconcile(config, lease, sources=sources)

    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_during_a_long_pause)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.status_write_failed == "final" and result.disposition_failed is False
    assert result.launch is None and spawner.calls == []
    assert len(_processing(project)) == 2
    assert ["a.md", "b.md"] == sorted(doc["relative_path"] for doc in _dump(project.db_path)["documents"])
    assert read_status(project.layout).state == "running"
    stale = observe(project.load(), project.layout, clock=clock)
    assert (stale.state, stale.reason) == ("failed", "stale_worker")

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    assert read_status(project.layout).state == "idle"
    _assert_recovered_like_a_rebuild(project, tmp_path)


def test_r2_when_a_disposition_fails_midway_the_applied_ones_stay_and_the_rest_wait_in_processing(
    project, spawner, clock, put_marker, monkeypatch, tmp_path,
):
    _scenario(project, clock, put_marker)
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if "--request--" in self.name:
            raise PermissionError(13, "Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.disposition_failed is True and result.status_write_failed is None
    assert result.launch is None and spawner.calls == []
    names = _processing(project)
    assert len(names) == 1 and "--request--" in names[0]
    assert not list(project.layout.dirty_dir.iterdir())
    assert "applying dispositions failed" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    _assert_recovered_like_a_rebuild(project, tmp_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_state_directory_that_cannot_be_written_fails_the_manual_command_quietly(project, spawner, clock, forbid_cores):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    project.layout.requests_pending_dir.chmod(0o500)
    try:
        result = _run(project, spawner, clock, "manual_rebuild")
    finally:
        project.layout.requests_pending_dir.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []
    assert not project.db_path.exists()


def test_a_state_directory_path_that_is_a_file_fails_the_manual_command_quietly(project, spawner, clock, forbid_cores):
    project.state_dir.write_text("not a directory", encoding="utf-8")

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_writer_lock_that_cannot_be_opened_is_a_state_io_failure(project, spawner, clock, forbid_cores):
    project.layout.ensure_dirs()
    project.layout.root.chmod(0o500)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.root.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_pending_directory_that_cannot_be_listed_fails_a_worker_without_touching_anything(project, spawner, clock, forbid_cores):
    project.layout.ensure_dirs()
    project.layout.dirty_dir.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.dirty_dir.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []
```

建立 `tests/runtime/test_coordinator_unavailable.py`：

```python
"""An index that cannot be used: manual `index` (C20, branch A) and the fatal-index accounting
of C22 (branch B). The point of every test here is what does NOT happen: no claim, no core,
no heartbeat, no worker."""
from dataclasses import replace
from datetime import timedelta

import pytest
import yaml

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import schema, sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


@pytest.fixture
def untouchable(monkeypatch):
    """Everything a fatal or non-ok index must never reach."""
    calls: list[str] = []

    def trap(name):
        def forbidden(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be called")

        return forbidden

    for name in ("claim", "merge_claimed", "decide", "apply_dispositions", "rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, trap(name))
    monkeypatch.setattr(coordinator._Heartbeat, "start", trap("heartbeat"))
    return calls


def _db(project, make_db, state):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    if state == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
    elif state == "older":
        make_db(project.db_path, schema_version=0)
    elif state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    elif state == "unrecognized":
        project.db_path.parent.mkdir(parents=True, exist_ok=True)
        project.db_path.write_bytes(b"this is not an sqlite database\n" * 16)


def _requests(project):
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(project.layout.requests_pending_dir.iterdir())]


def _dirty(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir())


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _failure(clock, count, seconds):
    return TrackState("failed", count, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


FATAL = [("newer", "schema_newer"), ("unrecognized", "schema_mismatch")]


# --- C20: manual index on an index that is not ok ------------------------------------------------

def test_manual_index_without_an_index_keeps_the_marker_asks_for_a_first_build_and_wakes_a_worker(
    project, spawner, clock, put_marker, untouchable,
):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "no_index")
    assert result.launch == "spawned" and len(spawner.calls) == 1
    assert _requests(project) == [
        {"operation": "reconcile", "scope": "all", "sources": [], "reasons": ["no_index"], "created_at": clock.now().isoformat()},
    ]
    assert len(_dirty(project)) == 1
    assert not project.layout.status.exists()
    assert untouchable == []


def test_manual_index_on_an_older_index_asks_for_the_upgrade(project, spawner, clock, put_marker, make_db, untouchable):
    _db(project, make_db, "older")
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "schema_mismatch")
    assert result.launch == "spawned"
    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("rebuild", "all", ["schema_mismatch"])
    assert len(_dirty(project)) == 1 and not project.layout.status.exists()


@pytest.mark.parametrize("existing", [("reconcile", "all"), ("rebuild", "all")])
def test_manual_index_does_not_duplicate_a_request_that_already_covers_the_need(project, spawner, clock, put_marker, untouchable, existing):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    create_request(project.layout, operation=existing[0], scope=existing[1], sources=(), reasons=("session_start",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))

    _run(project, spawner, clock, "manual_index")

    assert len(_requests(project)) == 1


def test_manual_index_adds_a_reconcile_request_when_only_a_source_scoped_one_exists(project, spawner, clock, put_marker, untouchable):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    create_request(project.layout, operation="reconcile", scope="sources", sources=("x",), reasons=("manual",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))

    _run(project, spawner, clock, "manual_index")

    assert len(_requests(project)) == 2


def test_manual_index_on_a_missing_index_inside_the_full_sync_backoff_does_not_wake(project, spawner, clock, put_marker, untouchable):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    _set_status(project, full_sync=_failure(clock, 1, 30))

    result = _run(project, spawner, clock, "manual_index")

    assert result.reason_code == "no_index" and result.launch is None and spawner.calls == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_manual_index_on_a_fatal_index_only_leaves_the_marker(project, spawner, clock, put_marker, make_db, untouchable, state, reason):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))
    before = project.db_path.read_bytes()

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert result.launch is None and spawner.calls == []
    assert _requests(project) == [] and len(_dirty(project)) == 1
    assert not project.layout.status.exists()
    assert project.db_path.read_bytes() == before
    assert str(project.db_path) in result.message


# --- C22: fatal index accounting ---------------------------------------------------------------

@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_c22_1_manual_rebuild_on_a_fatal_index_that_is_due_is_charged_once_and_fails(project, spawner, clock, put_marker, make_db, untouchable, state, reason):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))
    before = project.db_path.read_bytes()

    result = _run(project, spawner, clock, "manual_rebuild")

    assert (result.outcome, result.reason_code) == ("failed", reason)
    assert result.launch is None and spawner.calls == [] and untouchable == []
    status = read_status(project.layout)
    assert (status.state, status.status_generation) == ("idle", 2)
    assert (status.full_sync.last_result, status.full_sync.consecutive_failures, status.full_sync.last_reason_code) == ("failed", 1, reason)
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert result.next_retry_after == status.full_sync.next_retry_after
    assert status.incremental == TrackState.initial()
    assert len(_requests(project)) == 1 and len(_dirty(project)) == 1
    assert list(project.layout.processing_dir.iterdir()) == []
    assert project.db_path.read_bytes() == before
    assert observe(project.load(), project.layout, clock=clock).state == "unavailable"


def test_c22_2_manual_reconcile_on_a_fatal_index_inside_the_backoff_is_not_charged_again_but_still_fails(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")
    _set_status(project, full_sync=_failure(clock, 2, 60), status_generation=5)
    before = project.layout.status.read_bytes()

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("failed", "schema_newer")
    assert project.layout.status.read_bytes() == before
    assert result.next_retry_after == clock.now() + timedelta(seconds=60)
    assert len(_requests(project)) == 1 and spawner.calls == [] and untouchable == []


def test_c22_3_ignore_backoff_charges_a_fatal_index_even_inside_the_backoff(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "unrecognized")
    _set_status(project, full_sync=_failure(clock, 2, 60))

    result = _run(project, spawner, clock, "manual_rebuild", ignore_backoff=True)

    assert (result.outcome, result.reason_code) == ("failed", "schema_mismatch")
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 3
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=120)
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_c22_4_a_worker_that_finds_the_index_fatal_charges_a_due_pending_request(project, spawner, clock, make_db, untouchable, state, reason):
    _db(project, make_db, "ok")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    project.db_path.unlink()
    _db(project, make_db, state)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_reason_code == reason
    assert len(_requests(project)) == 1
    assert result.launch is None and spawner.calls == [] and untouchable == []


def test_a_worker_on_a_fatal_index_with_the_request_inside_the_backoff_is_not_charged_again(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    _set_status(project, full_sync=_failure(clock, 1, 30))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_an_in_flight_worker_that_finds_only_ordinary_markers_does_not_charge_or_write_status(
    project, spawner, clock, put_marker, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert len(_dirty(project)) == 1 and list(project.layout.processing_dir.iterdir()) == []
    assert result.launch is None and spawner.calls == [] and untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_damaged_marker_is_not_a_request_so_nothing_is_charged_but_the_work_is_still_unavailable(
    project, spawner, clock, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    damaged = project.layout.dirty_dir / ("a" * 64 + ".json")
    damaged.write_text("{not a marker", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert damaged.exists() and result.launch is None and spawner.calls == []
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_file_in_processing_nobody_can_name_is_unavailable_work_too_and_is_not_charged(
    project, spawner, clock, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    mystery = project.layout.processing_dir / "left-by-hand.txt"
    mystery.write_text("not a protocol file name", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert mystery.exists() and result.launch is None and spawner.calls == []
    assert untouchable == []


@pytest.mark.parametrize("kind", ["manual_reconcile", "manual_rebuild"])
@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_manual_full_sync_on_a_fatal_index_fails_whether_or_not_it_was_charged(
    project, spawner, clock, make_db, untouchable, state, reason, kind,
):
    """C16 R4: it did not do what it was asked and needs a human, so it is not a deferral."""
    _db(project, make_db, state)

    first = _run(project, spawner, clock, kind)
    second = _run(project, spawner, clock, kind)

    assert (first.outcome, first.reason_code) == ("failed", reason)
    assert (second.outcome, second.reason_code) == ("failed", reason)
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert untouchable == []


def test_a_worker_on_a_fatal_index_with_nothing_pending_simply_succeeds(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert not project.layout.status.exists() and untouchable == []


def test_the_fatal_message_names_the_file_and_the_manual_way_out(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "unrecognized")
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    result = _run(project, spawner, clock, "manual_rebuild")

    assert str(project.db_path) in result.message
    assert "remove" in result.message and "rebuild" in result.message
```

建立 `tests/runtime/test_coordinator_sources.py`：

```python
"""`reconcile --source` is checked against the current configuration before anything is
published, so a typo never leaves a request behind. A stored source-scoped request can still
outlive its sources (they vanish between the check and the run, or the request waits out a
missing, older or unusable index, a busy lock, a hand-over to a worker): whoever runs it drops
the unknown ids, reconciles the known ones and deletes the request. Nothing retries for ever,
whatever the index state and whichever process executes it."""
import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import read_status
from agent_context.store import schema, sync
from agent_context.store.lock import WriterLock


def _run(project, spawner, clock, **kwargs):
    return run_writer(project.load(), RunRequest("manual_reconcile", **kwargs), spawner=spawner, clock=clock)


def _worker(project, spawner, clock, **kwargs):
    return run_writer(project.load(), RunRequest("worker", **kwargs), spawner=spawner, clock=clock)


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _stale_request(project, clock, *sources):
    project.layout.ensure_dirs()
    return create_request(
        project.layout, operation="reconcile", scope="sources", sources=sources or ("ghost",), reasons=("manual",), clock=clock,
    )


@pytest.fixture
def ghost_passes_the_check(monkeypatch):
    """The check sees `ghost` (discovery found it a moment ago); every run's own plan does not."""
    monkeypatch.setattr(coordinator, "_known_source_ids", lambda config: frozenset({"approved-memory", "ghost"}))


def _pending(project):
    directory = project.layout.requests_pending_dir
    return sorted(path.name for path in directory.iterdir()) if directory.exists() else []


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("an unknown source must be refused before any core runs")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


@pytest.mark.parametrize("index", ["missing", "ok"])
def test_an_unknown_source_is_refused_before_a_request_is_published(project, spawner, clock, forbid_cores, index):
    project.write_doc("a.md")
    if index == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
        project.layout.ensure_dirs()

    result = _run(project, spawner, clock, sources=("nope", "approved-memory"))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "nope" in result.message and "approved-memory" not in result.message
    assert result.full_sync is None and result.launch is None and spawner.calls == []
    assert _pending(project) == []
    assert not project.layout.status.exists()
    assert (project.db_path.exists()) == (index == "ok")


def test_a_known_source_is_still_accepted_without_an_index_but_waits_for_the_first_build(project, spawner, clock):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, sources=("approved-memory",))

    assert (result.outcome, result.reason_code) == ("deferred", "no_index")
    assert len(_pending(project)) == 1


def test_a_source_that_vanishes_between_the_check_and_the_run_leaves_no_request(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    bystanders = [
        create_request(project.layout, operation="reconcile", scope="sources", sources=("approved-memory",), reasons=("x",), clock=clock),
        create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("y",), clock=clock),
        create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("z",), clock=clock),
    ]
    # The check sees "ghost" (discovery found it a moment ago); the run's own plan does not.
    monkeypatch.setattr(coordinator, "_known_source_ids", lambda config: frozenset({"approved-memory", "ghost"}))

    result = _run(project, spawner, clock, sources=("ghost",))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert result.full_sync.reason_code == "config_error" and result.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == sorted(f"{request.request_id}.yaml" for request in bystanders), "only unrelated requests are left"
    assert list(project.layout.processing_dir.iterdir()) == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_a_real_core_failure_still_puts_every_request_back(project, spawner, clock, monkeypatch, run_result):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    elder = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    monkeypatch.setattr(
        coordinator, "reconcile_locked", lambda config, lease, *, sources=None: run_result("failed", "config_error", clean=False),
    )

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert _pending(project) == [f"{elder.request_id}.yaml"]


def test_a_manual_run_with_one_vanished_and_one_valid_source_reconciles_the_valid_one_and_still_reports_the_typo(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md", "Old.\n")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "New.\n")

    result = _run(project, spawner, clock, sources=("approved-memory", "ghost"))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "ghost" in result.message and "approved-memory" not in result.message
    assert result.full_sync.documents_written == 1, "the valid source was reconciled"
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert "ghost" in _log(project)


def test_a_stale_request_left_by_a_deferred_manual_run_is_consumed_by_the_first_build(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md")

    manual = _run(project, spawner, clock, sources=("ghost",))

    assert (manual.outcome, manual.reason_code) == ("deferred", "no_index")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded"
    assert worker.full_sync.skipped_sources == ("ghost",) and "ghost" in _log(project)
    assert project.db_path.exists() and _pending(project) == []
    assert list(project.layout.processing_dir.iterdir()) == []


def test_a_stale_request_left_by_a_deferred_manual_run_is_consumed_by_the_upgrade_rebuild(
    project, spawner, clock, make_db, ghost_passes_the_check,
):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    manual = _run(project, spawner, clock, sources=("ghost",))

    assert (manual.outcome, manual.reason_code) == ("deferred", "schema_mismatch")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded" and _pending(project) == []
    assert worker.full_sync.skipped_sources == ("ghost",) and "ghost" in _log(project)
    conn = schema.open_reader(project.db_path)
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()


def test_a_stale_request_waiting_out_an_unusable_index_is_dropped_once_the_index_is_repaired(
    project, spawner, clock, make_db,
):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    _stale_request(project, clock)

    blocked = _worker(project, spawner, clock)

    assert (blocked.outcome, blocked.reason_code) == ("deferred", "schema_newer")
    assert len(_pending(project)) == 1

    project.db_path.unlink()
    assert sync.rebuild(project.load()).outcome == "succeeded"
    clock.advance(31)
    repaired = _worker(project, spawner, clock)

    assert repaired.outcome == "succeeded"
    assert repaired.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert "ghost" in _log(project)
    assert spawner.calls == []


def test_a_stale_request_handed_to_a_worker_by_a_busy_lock_is_dropped_by_that_worker(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()

    with WriterLock(project.layout.writer_lock):
        busy = _run(project, spawner, clock, sources=("ghost",))

    assert (busy.outcome, busy.reason_code, busy.launch) == ("deferred", "lock_busy", "spawned")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock, token_id=spawner.calls[0])

    assert worker.outcome == "succeeded" and worker.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == []
    assert "ghost" in _log(project)


def test_one_stale_request_does_not_poison_a_valid_one_merged_with_it(project, spawner, clock):
    project.write_doc("a.md", "Old.\n")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "New.\n")
    _stale_request(project, clock, "ghost", "also-gone")
    valid = _stale_request(project, clock, "approved-memory")
    assert len(_pending(project)) == 2

    result = _worker(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.documents_written == 1, "the valid request's source was reconciled"
    assert result.full_sync.skipped_sources == ("also-gone", "ghost")
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert "also-gone" in _log(project) and "ghost" in _log(project)
    assert valid.request_id not in "".join(path.name for path in project.layout.requests_pending_dir.iterdir())


def test_a_stale_request_is_put_back_only_when_a_known_source_really_fails(project, spawner, clock, monkeypatch, run_result):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock, "ghost", "approved-memory")
    monkeypatch.setattr(
        coordinator, "reconcile_locked",
        lambda config, lease, *, sources=None, skip_unknown_sources=False: run_result(
            "partial", None, clean=False, failed_sources=("approved-memory",),
        ),
    )

    result = _worker(project, spawner, clock)

    assert result.outcome == "partial"
    assert len(_pending(project)) == 1, "the failure is real, so the request waits for the retry"


def _count_plan_runs(monkeypatch):
    calls = {"check": 0, "core": 0}
    real_check, real_core = coordinator.plan_run, sync.plan_run

    def counting(name, real):
        def wrapper(config):
            calls[name] += 1
            return real(config)

        return wrapper

    monkeypatch.setattr(coordinator, "plan_run", counting("check", real_check))
    monkeypatch.setattr(sync, "plan_run", counting("core", real_core))
    return calls


def test_a_worker_dropping_a_stale_request_plans_once_and_never_validates(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock)
    calls = _count_plan_runs(monkeypatch)

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded"
    assert calls == {"check": 0, "core": 1}


def test_a_manual_source_run_costs_exactly_the_one_known_extra_plan_run(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    calls = _count_plan_runs(monkeypatch)

    result = _run(project, spawner, clock, sources=("approved-memory",))

    assert result.outcome == "succeeded"
    assert calls == {"check": 1, "core": 1}


def test_a_full_scope_reconcile_that_satisfies_a_stale_request_reports_and_logs_the_ids(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _stale_request(project, clock, "ghost")

    result = _worker(project, spawner, clock)

    assert result.outcome == "succeeded" and result.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == [] and "ghost" in _log(project)


def test_a_manual_full_reconcile_that_satisfies_someone_elses_stale_request_is_not_an_error(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock, "ghost")

    result = run_writer(project.load(), RunRequest("manual_reconcile"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.skipped_sources == ("ghost",) and _pending(project) == []
```

建立 `tests/runtime/test_coordinator_discovery.py`：

```python
"""A stored source-scoped request for a DISCOVERED repo (a real git repo under a scan root).
"Not in the plan" only means "gone" when discovery finished without errors (spec 3.3, fail
closed): while the scan root cannot be read the request must survive, and a healthy run must
still complete and delete it afterwards."""
from dataclasses import replace

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import plan_run
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import read_status
from agent_context.store import sync


@pytest.fixture
def world(project, gitutil, tmp_path):
    """(config, repo source_root_id, repo path) -- an index built over `approved-memory` and one repo."""
    base = project.load()
    superpowers = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = replace(
        base,
        policies={**base.policies, "superpowers_docs": superpowers},
        local=replace(
            base.local, scan_roots=(scan,), discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),),
        ),
    )
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plan = repo / "docs" / "superpowers" / "plans" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nOld plan.\n", encoding="utf-8")
    project.write_doc("a.md", "Old.\n")
    [repo_id] = [item.source_root_id for item in plan_run(config).sources if item.repo is not None]
    assert sync.rebuild(config).outcome == "succeeded"
    project.layout.ensure_dirs()
    return config, repo_id, repo


def _worker(config, spawner, clock):
    return run_writer(config, RunRequest("worker"), spawner=spawner, clock=clock)


def _pending(project):
    return sorted(path.name for path in project.layout.requests_pending_dir.iterdir())


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _request(project, clock, *sources):
    return create_request(project.layout, operation="reconcile", scope="sources", sources=sources, reasons=("x",), clock=clock)


def test_a_request_for_a_discovered_repo_survives_an_unreadable_scan_root_and_completes_afterwards(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    request = _request(project, clock, repo_id)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    during = _worker(config, spawner, clock)

    assert during.outcome == "partial"
    assert _pending(project) == [f"{request.request_id}.yaml"], "nothing is dropped while the repo may only be hidden"
    assert "dropping" not in _log(project)
    assert during.full_sync.skipped_sources == () and during.full_sync.failed_sources == (repo_id,)
    assert read_status(project.layout).full_sync.consecutive_failures == 1

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    clock.advance(31)
    after = _worker(config, spawner, clock)

    assert after.outcome == "succeeded" and after.full_sync.skipped_sources == ()
    assert _pending(project) == [] and "dropping" not in _log(project)


def test_a_mixed_request_keeps_its_unresolved_part_pending_and_still_reconciles_the_known_one(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    project.write_doc("a.md", "New.\n")
    request = _request(project, clock, "approved-memory", repo_id)
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    during = _worker(config, spawner, clock)

    assert during.outcome == "partial" and during.full_sync.documents_written == 1
    assert _pending(project) == [f"{request.request_id}.yaml"]
    assert "dropping" not in _log(project)

    (tmp_path / "scan-away").rename(tmp_path / "scan")
    clock.advance(31)
    after = _worker(config, spawner, clock)

    assert after.outcome == "succeeded" and _pending(project) == []


def test_a_repo_that_really_disappeared_from_a_complete_discovery_is_dropped_and_logged(world, project, spawner, clock, tmp_path):
    import shutil

    config, repo_id, repo = world
    _request(project, clock, repo_id)
    shutil.rmtree(repo)

    result = _worker(config, spawner, clock)

    assert result.outcome == "succeeded" and result.full_sync.skipped_sources == (repo_id,)
    assert _pending(project) == [] and "dropping" in _log(project) and repo_id in _log(project)


def test_a_manual_source_run_for_a_hidden_repo_is_refused_up_front_and_publishes_nothing(world, project, spawner, clock, tmp_path):
    config, repo_id, repo = world
    (tmp_path / "scan").rename(tmp_path / "scan-away")
    # The pre-publish check cannot see the repo either: refusing is safe (nothing is dropped, nothing is
    # published), and the user can simply run it again once the scan root is back.
    refused = run_writer(config, RunRequest("manual_reconcile", sources=(repo_id,)), spawner=spawner, clock=clock)

    assert (refused.outcome, refused.reason_code) == ("failed", "config_error")
    assert _pending(project) == []
```

建立 `tests/runtime/test_heartbeat.py`：

```python
"""The heartbeat thread (C3): it covers both stages, never moves status_generation, and is
stopped and joined before the final idle status is written."""
import threading
import time
from datetime import datetime, timedelta, timezone

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.status import read_status
from agent_context.store import sync


class TickingClock:
    """Every reading is one second later than the previous one, from any thread."""

    def __init__(self) -> None:
        self._now = datetime(2026, 10, 8, tzinfo=timezone.utc)
        self._mutex = threading.Lock()

    def now(self) -> datetime:
        with self._mutex:
            self._now += timedelta(seconds=1)
            return self._now


def _prepare(project, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_marker(project.layout, new_marker(project.canonical("a.md"), reason="x", tool=None, clock=clock))


def _wait_for_a_new_heartbeat(layout, *, timeout=60.0):
    first = read_status(layout)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = read_status(layout)
        if current.heartbeat_at > first.heartbeat_at:
            return first, current
        time.sleep(0.005)
    raise AssertionError("the heartbeat never advanced")


def test_the_heartbeat_advances_during_both_stages_and_the_generation_moves_only_twice(project, spawner, monkeypatch, run_result):
    clock = TickingClock()
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.01)
    observed = {}

    def slow_reconcile(config, lease, *, sources=None):
        observed["full"] = _wait_for_a_new_heartbeat(project.layout)
        return run_result("succeeded")

    def slow_markers(config, lease, paths):
        observed["marker"] = _wait_for_a_new_heartbeat(project.layout)
        return sync.MarkerPathsResult(run_result("succeeded"), frozenset(paths), frozenset(), {})

    monkeypatch.setattr(coordinator, "reconcile_locked", slow_reconcile)
    monkeypatch.setattr(coordinator, "index_marker_paths_locked", slow_markers)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    for stage in ("full", "marker"):
        before, after = observed[stage]
        assert before.state == after.state == "running"
        assert after.heartbeat_at > before.heartbeat_at
        assert before.status_generation == after.status_generation == 1
    final = read_status(project.layout)
    assert (final.state, final.status_generation, final.heartbeat_at) == ("idle", 2, None)
    assert not [thread for thread in threading.enumerate() if thread.name == coordinator.HEARTBEAT_THREAD_NAME]


def test_a_heartbeat_that_is_about_to_write_cannot_overwrite_the_final_idle_status(project, spawner, clock, monkeypatch, run_result):
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.005)
    about_to_write = threading.Event()
    release = threading.Event()
    heartbeat_done = threading.Event()
    events: list[str] = []
    real_write = coordinator._StatusWriter.write

    def write(self, status):
        if threading.current_thread().name == coordinator.HEARTBEAT_THREAD_NAME:
            events.append("heartbeat-begins")
            about_to_write.set()
            # Only a safety net so a broken implementation cannot hang the suite. A correct
            # coordinator is blocked in join() until this write has finished; a broken one
            # writes idle first and is overwritten here.
            release.wait(timeout=1.0)
            real_write(self, status)
            events.append("heartbeat-ends")
            heartbeat_done.set()
        else:
            if status.state == "idle":
                events.append("final-write")
            real_write(self, status)

    def reconcile_once_the_heartbeat_is_about_to_write(config, lease, *, sources=None):
        assert about_to_write.wait(timeout=60)
        return run_result("succeeded")

    monkeypatch.setattr(coordinator._StatusWriter, "write", write)
    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_once_the_heartbeat_is_about_to_write)

    run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)
    assert heartbeat_done.wait(timeout=30)

    assert events.index("heartbeat-ends") < events.index("final-write")
    assert read_status(project.layout).state == "idle"


def test_a_failing_heartbeat_write_is_logged_and_does_not_fail_the_run(project, spawner, clock, monkeypatch, run_result):
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.005)
    failed = threading.Event()
    real_write = coordinator.write_status

    def write(layout, status):
        if threading.current_thread().name == coordinator.HEARTBEAT_THREAD_NAME:
            failed.set()
            raise OSError("disk full")
        real_write(layout, status)

    def reconcile(config, lease, *, sources=None):
        assert failed.wait(timeout=60)
        return run_result("succeeded")

    monkeypatch.setattr(coordinator, "write_status", write)
    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    assert "heartbeat write failed" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    assert read_status(project.layout).state == "idle"
```

建立 `tests/runtime/test_coordinator_internal_error.py`（核心拋出例外時的契約：C16 R5，以及寫進 status.json 的字串一律先換掉 lone surrogate）：

```python
"""An exception the sync core did not turn into a result (final review I1): the run is
charged like any failed stage, the status goes back to idle with a reason, the claims are
restored, the traceback reaches the worker log and the caller still gets a result."""
import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import due_tracks
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import TrackState, read_status
from agent_context.runtime.worklog import LOG_NAME
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _request(project, clock):
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)


def _names(directory):
    return sorted(path.name for path in directory.iterdir())


def _log(project):
    return (project.layout.logs_dir / LOG_NAME).read_text(encoding="utf-8")


def _raising(message="boom"):
    def raiser(*args, **kwargs):
        raise RuntimeError(message)

    return raiser


def _assert_charged_once(project, clock, track):
    status = read_status(project.layout)
    assert status.state == "idle" and status.heartbeat_at is None
    state = getattr(status, track)
    assert state.consecutive_failures == 1
    assert state.last_result == "failed" and state.last_reason_code == "internal_error"
    assert state.next_retry_after == clock.now() + timedelta(seconds=30)
    return status


def test_a_core_that_raises_is_a_charged_failure_not_a_stuck_running_status(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising("boom"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    assert result.status_write_failed is None and result.disposition_failed is False
    assert "RuntimeError" in result.message and "boom" in result.message
    status = _assert_charged_once(project, clock, "full_sync")
    assert status.incremental == TrackState.initial()
    assert result.next_retry_after == clock.now() + timedelta(seconds=30)
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    log = _log(project)
    assert "Traceback" in log and "RuntimeError: boom" in log
    assert result.launch is None and spawner.calls == []
    assert [t for t in threading.enumerate() if t.name == coordinator.HEARTBEAT_THREAD_NAME] == []


def test_the_failed_track_is_in_backoff_so_no_trigger_wakes_a_worker_for_it(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())
    _run(project, spawner, clock)

    summary = pending_summary(project.layout)
    clock.advance(10)
    assert due_tracks(summary, read_status(project.layout), "ok", now=clock.now()) == set()
    clock.advance(61)
    assert due_tracks(summary, read_status(project.layout), "ok", now=clock.now()) == {"full_sync"}


def test_a_second_failure_doubles_the_backoff(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())
    _run(project, spawner, clock)
    clock.advance(31)

    _run(project, spawner, clock)

    full = read_status(project.layout).full_sync
    assert full.consecutive_failures == 2 and full.next_retry_after == clock.now() + timedelta(seconds=60)


def test_the_real_missing_parent_directory_reproduction_is_charged_and_backs_off(project, spawner, clock):
    project.write_doc("a.md")
    config = project.load()
    broken = replace(config, local=replace(config.local, db_path=project.root / "no-such-dir" / "index.db"))
    project.layout.ensure_dirs()
    _request(project, clock)

    result = run_writer(broken, RunRequest("worker"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    _assert_charged_once(project, clock, "full_sync")
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    assert spawner.calls == []
    assert "Traceback" in _log(project)

    clock.advance(10)
    inside_backoff = run_writer(broken, RunRequest("worker"), spawner=spawner, clock=clock)
    assert inside_backoff.outcome == "deferred" and inside_backoff.reason_code == "backoff"
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_an_incremental_core_that_raises_charges_the_incremental_track(project, spawner, clock, put_marker, monkeypatch):
    _build(project)
    put_marker(project.layout, project.canonical("a.md"))
    monkeypatch.setattr(coordinator, "index_marker_paths_locked", _raising("marker boom"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    status = _assert_charged_once(project, clock, "incremental")
    assert status.full_sync == TrackState.initial()
    assert len(_names(project.layout.dirty_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    assert "RuntimeError: marker boom" in _log(project)
    assert spawner.calls == []


def test_a_full_sync_that_raises_does_not_stop_the_marker_stage_on_a_usable_index(project, spawner, clock, put_marker, monkeypatch):
    _build(project)
    _request(project, clock)
    put_marker(project.layout, project.canonical("a.md"))
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_reason_code == "internal_error"
    assert status.incremental.last_result == "succeeded"
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.dirty_dir) == []


def test_an_exception_message_that_cannot_be_encoded_still_lets_the_final_status_be_written(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising("bad path /tmp/\udcff"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "internal_error", None)
    _assert_charged_once(project, clock, "full_sync")


class RaisingWrites:
    """Makes write_status raise `error` for the chosen kind of write (never in the heartbeat)."""

    def __init__(self, monkeypatch, error, *, when):
        self.real = coordinator.write_status
        self.error, self.when, self.failed = error, when, 0
        monkeypatch.setattr(coordinator, "write_status", self._write)

    def _write(self, layout, status):
        if threading.current_thread().name != coordinator.HEARTBEAT_THREAD_NAME and self.when(status):
            self.failed += 1
            raise self.error
        self.real(layout, status)


@pytest.mark.parametrize(
    "error", [UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed"), ValueError("not an OSError")],
)
def test_a_status_write_that_raises_something_other_than_oserror_is_a_failed_initial_write(project, spawner, clock, monkeypatch, error):
    _build(project)
    _request(project, clock)
    failing = RaisingWrites(monkeypatch, error, when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert failing.failed == 1 and spawner.calls == []
    assert len(_names(project.layout.processing_dir)) == 1


def test_a_final_status_write_that_raises_something_other_than_oserror_keeps_the_core_result(project, spawner, clock, monkeypatch):
    _build(project)
    project.write_doc("b.md")
    _request(project, clock)
    failing = RaisingWrites(monkeypatch, ValueError("not an OSError"), when=lambda status: status.state == "idle")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.status_write_failed) == ("succeeded", "final")
    assert failing.failed == 1 and result.launch is None and spawner.calls == []
    assert len(_names(project.layout.processing_dir)) == 1


def test_a_fatal_index_charge_survives_a_status_write_that_raises_something_other_than_oserror(project, spawner, clock, monkeypatch, make_db):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project, clock)
    RaisingWrites(monkeypatch, ValueError("not an OSError"), when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert spawner.calls == []


# --- a failed result whose text cannot be encoded (code review P1-2) -----------------------

_LONE_SURROGATE_MESSAGE = "bad \ud800 text \u4e2d\u6587 \U0001f600"


def test_a_failed_result_with_a_surrogate_in_its_message_still_ends_idle_and_charged(project, spawner, clock, monkeypatch, run_result):
    _build(project)
    _request(project, clock)
    failed = run_result(
        "failed", "transaction_failed", clean=False, message=_LONE_SURROGATE_MESSAGE, failed_sources=("approved-memory\udc80",),
    )
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *args, **kwargs: failed)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "transaction_failed")
    assert result.status_write_failed is None and result.disposition_failed is False
    status = read_status(project.layout)
    assert status.state == "idle" and status.heartbeat_at is None
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_result == "failed"
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert result.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.full_sync.last_message == "bad \ufffd text \u4e2d\u6587 \U0001f600"
    assert status.full_sync.failed_sources == ("approved-memory\ufffd",)
    assert status.incremental == TrackState.initial()
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []


def test_an_incremental_failure_with_a_surrogate_message_is_charged_to_the_incremental_track(project, spawner, clock, put_marker, monkeypatch, run_result):
    from agent_context.store.sync import MarkerPathsResult

    _build(project)
    put_marker(project.layout, project.canonical("a.md"))
    failed = run_result("failed", "transaction_failed", clean=False, message=_LONE_SURROGATE_MESSAGE)
    monkeypatch.setattr(
        coordinator, "index_marker_paths_locked",
        lambda config, lease, paths: MarkerPathsResult(failed, frozenset(), frozenset(paths), {}),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "failed" and result.status_write_failed is None
    status = read_status(project.layout)
    assert status.state == "idle"
    assert status.incremental.consecutive_failures == 1
    assert status.incremental.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.incremental.last_message == "bad \ufffd text \u4e2d\u6587 \U0001f600"
    assert len(_names(project.layout.dirty_dir)) == 1 and _names(project.layout.processing_dir) == []
```

Part A 的兩個測試檔各加幾個測試（`status.json` 的 lone surrogate 處理；請求檔解析在有無 libyaml 下的語意）：

```diff
diff --git a/tests/runtime/test_status.py b/tests/runtime/test_status.py
--- a/tests/runtime/test_status.py
+++ b/tests/runtime/test_status.py
@@ -162,6 +162,41 @@ def test_status_round_trips_through_the_file(layout):
     assert [p.name for p in layout.root.iterdir() if p.is_file()] == ["status.json"]
 
 
+def test_ordinary_non_ascii_text_is_written_and_read_back_unchanged(layout):
+    text = "壞掉了 \u00e9 \U0001f600 \u2028"
+    track = TrackState("failed", 1, NOW, text, text, (text,))
+    status = StatusFile("r1", "idle", "reconcile", None, None, 3, track, TrackState.initial())
+
+    write_status(layout, status)
+
+    assert read_status(layout) == status
+    assert "壞掉了".encode("utf-8") in layout.status.read_bytes()  # ensure_ascii stays off
+
+
+def test_lone_surrogates_in_any_free_form_field_become_replacement_characters(layout):
+    bad = "x\ud800y\udfffz 中文"
+    clean = "x\ufffdy\ufffdz 中文"
+    track = TrackState("failed", 1, NOW, bad, bad, (bad, "ok"))
+    status = StatusFile(bad, "running", bad, NOW, NOW, 3, track, track)
+
+    write_status(layout, status)
+
+    back = read_status(layout)
+    expected_track = TrackState("failed", 1, NOW, clean, clean, (clean, "ok"))
+    assert back == StatusFile(clean, "running", clean, NOW, NOW, 3, expected_track, expected_track)
+
+
+def test_a_failure_outcome_with_a_surrogate_message_is_recorded_and_writable(layout):
+    outcome = _outcome("failed", reason="weird\ud800", message="bad \udc80 text", sources=("s\ud800",))
+
+    track = record_track_outcome(TrackState.initial(), "full_sync", outcome, now=NOW)
+    write_status(layout, StatusFile(None, "idle", None, None, None, 1, track, TrackState.initial()))
+
+    back = read_status(layout).full_sync
+    assert (back.last_reason_code, back.last_message, back.failed_sources) == ("weird\ufffd", "bad \ufffd text", ("s\ufffd",))
+    assert back.consecutive_failures == 1
+
+
 def test_read_status_returns_none_when_the_file_does_not_exist(tmp_path):
     layout = StateLayout(tmp_path / "state")
     assert read_status(layout) is None
diff --git a/tests/runtime/test_pending.py b/tests/runtime/test_pending.py
--- a/tests/runtime/test_pending.py
+++ b/tests/runtime/test_pending.py
@@ -285,6 +285,25 @@ def test_a_request_missing_a_field_or_not_a_mapping_is_a_corrupt_request(layout,
     assert [c.corrupt for c in claimed.requests] == [True, True, True]
 
 
+@pytest.mark.skipif(not hasattr(yaml, "CSafeLoader"), reason="libyaml is not available")
+def test_request_parsing_uses_the_c_loader_semantics_for_a_raw_tab(layout, clock):
+    """A raw tab after a colon is a scan error for the pure-Python loader but valid for libyaml;
+    requests deliberately follow libyaml when it is present (see _YAML_LOADER)."""
+    content = (
+        "operation:\treconcile\nscope: all\nsources: []\nreasons: [session_start]\n"
+        "created_at: '2026-10-08T00:00:00Z'\n"
+    ).encode("utf-8")
+    with pytest.raises(yaml.YAMLError):
+        yaml.load(content, Loader=yaml.SafeLoader)
+    path = _raw_request(layout, clock, content)
+
+    claimed = _claim(layout, clock, full_scope=True)
+
+    [item] = claimed.requests
+    assert item.corrupt is False and item.request.request_id == path.stem
+    assert (item.request.operation, item.request.scope, item.request.reasons) == ("reconcile", "all", ("session_start",))
+
+
 def test_a_marker_whose_payload_names_a_different_path_is_corrupt(layout, clock):
     other = _marker(layout, clock, "other.md")
     key = marker_key(Path("/work/victim.md"))
@@ -908,3 +927,68 @@ def test_an_orphaned_marker_whose_path_cannot_be_encoded_is_recovered_and_claime
     assert report.restored_markers == (layout.dirty_dir / f"{key}.json",)
     claimed = _claim(layout, clock)
     assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]
+
+
+# --- the request loader: libyaml when there is one, the same answers either way ---------------------
+
+_VALID = (
+    b"operation: reconcile\nscope: all\nsources: []\nreasons:\n- session_start\ncreated_at: '2026-10-08T00:00:00Z'\n"
+)
+_REQUEST_CONTENTS = {
+    "valid": _VALID,
+    "valid_sources": (
+        b"operation: reconcile\nscope: sources\nsources:\n- approved-memory\nreasons:\n- manual\n"
+        b"created_at: '2026-10-08T00:00:00.123456+00:00'\n"
+    ),
+    "unquoted_timestamp": b"operation: reconcile\nscope: all\nsources: []\nreasons: [x]\ncreated_at: 2026-10-08T00:00:00Z\n",
+    "empty": b"",
+    "not_a_mapping": b"- a\n- b\n",
+    "scalar": b"just text\n",
+    "missing_key": b"operation: reconcile\nscope: all\nsources: []\nreasons: [x]\n",
+    "bad_operation": _VALID.replace(b"reconcile", b"explode"),
+    "rebuild_with_sources": b"operation: rebuild\nscope: sources\nsources: [a]\nreasons: [x]\ncreated_at: '2026-10-08T00:00:00Z'\n",
+    "non_string_reason": b"operation: reconcile\nscope: all\nsources: []\nreasons: [1]\ncreated_at: '2026-10-08T00:00:00Z'\n",
+    "bad_timestamp": _VALID.replace(b"2026-10-08T00:00:00Z", b"yesterday"),
+    "broken_syntax": b"operation: [reconcile\nscope: {\n",
+    "tab_indent": b"operation: reconcile\n\tscope: all\n",
+    "python_tag": b"operation: !!python/object/apply:os.system ['true']\n",
+    "invalid_utf8": b"operation: reconcile\nscope: \xff\xfe\n",
+    "nul_byte": b"operation: reconcile\x00\nscope: all\n",
+    "utf16": _VALID.decode().encode("utf-16"),
+    "alias_loop": b"a: &x [*x]\n",
+    "deeply_nested": b"[" * 5000 + b"]" * 5000,
+}
+
+
+@pytest.mark.parametrize("name", sorted(_REQUEST_CONTENTS))
+def test_the_c_and_pure_python_loaders_read_a_request_identically(name, monkeypatch):
+    if not hasattr(yaml, "CSafeLoader"):
+        pytest.skip("libyaml is not available, so there is no C loader to compare")
+    raw = _REQUEST_CONTENTS[name]
+    outcomes = []
+    for loader in (yaml.SafeLoader, yaml.CSafeLoader):
+        monkeypatch.setattr(pending_module, "_YAML_LOADER", loader)
+        outcomes.append(pending_module._parse_request(raw, "id"))
+    assert outcomes[0] == outcomes[1]
+    assert (outcomes[0] is not None) == (name in ("valid", "valid_sources", "utf16"))
+
+
+def test_the_request_loader_is_the_c_loader_when_libyaml_is_available():
+    expected = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
+    assert pending_module._YAML_LOADER is expected
+
+
+def test_the_request_loader_falls_back_to_the_pure_python_loader_without_libyaml(child_env):
+    import subprocess
+    import sys
+
+    script = (
+        "import yaml\n"
+        "if hasattr(yaml, 'CSafeLoader'):\n"
+        "    del yaml.CSafeLoader\n"
+        "from agent_context.runtime import pending\n"
+        "assert pending._YAML_LOADER is yaml.SafeLoader\n"
+        "assert pending._parse_request(" + repr(_VALID) + ", 'id') is not None\n"
+    )
+    completed = subprocess.run([sys.executable, "-c", script], env=child_env, capture_output=True, text=True, check=False)
+    assert completed.returncode == 0, completed.stderr
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

實際輸出（節錄）：

```text
=========================== short test summary info ============================
ERROR tests/runtime/test_coordinator.py
ERROR tests/runtime/test_coordinator_damaged.py
ERROR tests/runtime/test_coordinator_discovery.py
ERROR tests/runtime/test_coordinator_internal_error.py
ERROR tests/runtime/test_coordinator_matrix.py
ERROR tests/runtime/test_coordinator_sources.py
ERROR tests/runtime/test_coordinator_state_failures.py
ERROR tests/runtime/test_coordinator_unavailable.py
ERROR tests/runtime/test_heartbeat.py
ERROR tests/runtime/test_status_read.py
ERROR tests/runtime/test_trigger.py
ERROR tests/runtime/test_worklog.py
!!!!!!!!!!!!!!!!!!! Interrupted: 12 errors during collection !!!!!!!!!!!!!!!!!!!
12 errors
```

- [ ] **Step 3：實作**

先是既有模組的加法（`StatusUnreadableError`／`read_status_lenient` 與寫入前的 `_clean`、`try_launch(log=)`、`pending_request_covers` 與 libyaml 的 C loader、`writer_is_running`）：

```diff
diff --git a/src/agent_context/runtime/observe.py b/src/agent_context/runtime/observe.py
--- a/src/agent_context/runtime/observe.py
+++ b/src/agent_context/runtime/observe.py
@@ -110,7 +110,7 @@ def due_tracks(
         return frozenset()
     # The running writer's own processing files are pending work to a census, but a worker
     # started for them could only time out on the lock. Only a stale heartbeat (recovery) lifts this.
-    if status is not None and status.state == "running" and not _heartbeat_is_stale(status, now):
+    if writer_is_running(status, now):
         return frozenset()
     full_sync = status.full_sync if status is not None else TrackState.initial()
     incremental = status.incremental if status is not None else TrackState.initial()
@@ -124,6 +124,12 @@ def due_tracks(
     return frozenset(due)
 
 
+def writer_is_running(status: StatusFile | None, now: datetime) -> bool:
+    """A writer that says it is running and has a fresh heartbeat. A stale heartbeat means the
+    writer is gone and its leftovers are due for recovery."""
+    return status is not None and status.state == "running" and not _heartbeat_is_stale(status, now)
+
+
 def _heartbeat_is_stale(status: StatusFile, now: datetime) -> bool:
     assert status.heartbeat_at is not None
     # Compared as an absolute distance so a heartbeat stamped in the future (clock moved
diff --git a/src/agent_context/runtime/pending.py b/src/agent_context/runtime/pending.py
--- a/src/agent_context/runtime/pending.py
+++ b/src/agent_context/runtime/pending.py
@@ -53,6 +53,14 @@ _PROCESSING_FILE = re.compile(
     rf"(?P<run_id>{_ID})--(?:dirty--(?P<key>[0-9a-f]{{64}})\.json|request--(?P<request_id>{_ID})\.yaml)"
 )
 _ID_ATTEMPTS = 8
+# Reading every pending request is the cost of each census; libyaml is about an order of
+# magnitude faster than the pure-Python loader. Deliberately, request parsing takes the C
+# loader's semantics whenever libyaml is present: it accepts some inputs the pure-Python loader
+# rejects (a raw tab after a colon, for one). Requests the writer produced (yaml.safe_dump)
+# read the same either way; only a hand-edited or damaged file can be corrupt on one
+# installation and valid on another, so how corrupt requests are handled may differ by
+# environment. A test pins the C-loader behavior.
+_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
 
 
 def _new_id(clock: Clock) -> str:
@@ -192,7 +200,7 @@ def _string_list(value: object) -> tuple[str, ...]:
 
 def _parse_request(raw: bytes, request_id: str) -> Request | None:
     try:
-        data = yaml.safe_load(raw)
+        data = yaml.load(raw, Loader=_YAML_LOADER)  # noqa: S506 -- a safe loader
         operation, scope = data["operation"], data["scope"]
         sources, reasons = _string_list(data["sources"]), _string_list(data["reasons"])
         if operation not in ("reconcile", "rebuild") or scope not in ("all", "sources"):
@@ -391,6 +399,26 @@ def apply_dispositions(layout: StateLayout, dispositions: Mapping[Path, Disposit
                 os.rename(path, layout.requests_pending_dir / f"{match['request_id']}.yaml")
 
 
+def pending_request_covers(layout: StateLayout, operation: RequestOperation) -> bool:
+    """True if requests/pending/ already holds a request that makes a new `operation`/all
+    request redundant: a `scope: all` request of that operation, or any rebuild (a rebuild
+    covers a reconcile). A damaged request counts as a rebuild: that is what the writer will
+    turn it into (C8). Read-only; requests held in processing/ by a running writer do not count."""
+    for entry in list_entries(layout.requests_pending_dir):
+        match = _REQUEST_FILE.fullmatch(entry.name)
+        if match is None or not entry.is_file():
+            continue
+        raw = _read_or_gone(entry)
+        if raw is None:
+            continue
+        request = _parse_request(raw, match["id"])
+        if request is None or request.operation == "rebuild":
+            return True
+        if request.scope == "all" and request.operation == operation:
+            return True
+    return False
+
+
 def _is_processing_candidate(entry: Path) -> bool:
     # Valid protocol names never start with a dot, so ".DS_Store" and ".tmp-*" are somebody
     # else's files, not corrupt protocol files.
diff --git a/src/agent_context/runtime/status.py b/src/agent_context/runtime/status.py
--- a/src/agent_context/runtime/status.py
+++ b/src/agent_context/runtime/status.py
@@ -6,6 +6,7 @@ the sync core; the coordinator converts a RunResult into one.
 from __future__ import annotations
 
 import json
+import re
 from dataclasses import dataclass
 from datetime import datetime, timedelta
 from typing import Literal
@@ -74,6 +75,12 @@ class StatusCorruptError(ValueError):
     """status.json exists but cannot be trusted (spec 6.7: observed as failed/status_corrupt)."""
 
 
+class StatusUnreadableError(StatusCorruptError):
+    """status.json could not be read at all (EACCES, EIO, ...): its content is unknown, not
+    known to be damaged. A writer must not replace it with the initial state, which would
+    forget every backoff; only a file that was read and failed to parse is rebuilt."""
+
+
 def backoff_delay(consecutive_failures: int) -> timedelta:
     if consecutive_failures <= 0:
         return timedelta(0)
@@ -116,22 +123,33 @@ def record_track_outcome(track: TrackState, name: TrackName, outcome: TrackOutco
     )
 
 
+_SURROGATES = re.compile("[\ud800-\udfff]")
+
+
+def _clean(text: str | None) -> str | None:
+    """status.json is strict UTF-8 (ensure_ascii stays off so Chinese stays readable), and a
+    lone surrogate cannot be encoded: one in a core's message would fail the final status write
+    and leave `running` behind. Every free-form string is cleaned here, at the serialization
+    boundary; everything else, emoji included, passes through byte for byte."""
+    return None if text is None else _SURROGATES.sub("\ufffd", text)
+
+
 def _track_to_dict(track: TrackState) -> dict[str, object]:
     return {
         "last_result": track.last_result,
         "consecutive_failures": track.consecutive_failures,
         "next_retry_after": None if track.next_retry_after is None else format_utc(track.next_retry_after),
-        "last_reason_code": track.last_reason_code,
-        "last_message": track.last_message,
-        "failed_sources": list(track.failed_sources),
+        "last_reason_code": _clean(track.last_reason_code),
+        "last_message": _clean(track.last_message),
+        "failed_sources": [_clean(source) for source in track.failed_sources],
     }
 
 
 def _status_to_dict(status: StatusFile) -> dict[str, object]:
     return {
-        "run_id": status.run_id,
+        "run_id": _clean(status.run_id),
         "state": status.state,
-        "operation": status.operation,
+        "operation": _clean(status.operation),
         "started_at": None if status.started_at is None else format_utc(status.started_at),
         "heartbeat_at": None if status.heartbeat_at is None else format_utc(status.heartbeat_at),
         "status_generation": status.status_generation,
@@ -202,7 +220,7 @@ def read_status(layout: StateLayout) -> StatusFile | None:
     except FileNotFoundError:
         return None
     except OSError as exc:
-        raise StatusCorruptError(f"cannot read {layout.status}: {exc}") from exc
+        raise StatusUnreadableError(f"cannot read {layout.status}: {exc}") from exc
     try:
         return _status_from_dict(json.loads(raw))
     except (ValueError, KeyError, RecursionError) as exc:
@@ -211,3 +229,13 @@ def read_status(layout: StateLayout) -> StatusFile | None:
 
 def write_status(layout: StateLayout, status: StatusFile) -> None:
     atomic_write_json(layout.status, _status_to_dict(status))
+
+
+def read_status_lenient(layout: StateLayout) -> StatusFile | None:
+    """For callers that only decide whether to wake a worker (launchers, the re-check after a
+    run): an absent, damaged or unreadable status.json all mean "no usable backoff", so both
+    tracks count as due (spec 6.3)."""
+    try:
+        return read_status(layout)
+    except StatusCorruptError:
+        return None
diff --git a/src/agent_context/runtime/wake.py b/src/agent_context/runtime/wake.py
--- a/src/agent_context/runtime/wake.py
+++ b/src/agent_context/runtime/wake.py
@@ -14,7 +14,7 @@ import json
 import os
 import secrets
 import time
-from collections.abc import Iterator
+from collections.abc import Callable, Iterator
 from contextlib import contextmanager
 from dataclasses import dataclass
 from datetime import datetime, timedelta
@@ -87,7 +87,11 @@ def _is_live(token: WakeToken, now: datetime, stale_seconds: int) -> bool:
     return abs(now - token.created_at) <= timedelta(seconds=stale_seconds)
 
 
-def try_launch(layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clock: Clock) -> LaunchOutcome:
+def try_launch(
+    layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clock: Clock, log: Callable[[str], None] | None = None,
+) -> LaunchOutcome:
+    """`log`, when given, receives one line for a failed spawn and one for a failed token
+    cleanup; neither changes the returned outcome."""
     now = clock.now()
     try:
         with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
@@ -104,13 +108,16 @@ def try_launch(layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clo
     # Outside the guard on purpose: starting a process must never hold up other launchers.
     try:
         spawner(token.token_id)
-    except Exception:
+    except Exception as exc:
+        if log is not None:
+            log(f"spawning the worker for token {token.token_id} failed: {exc!r}")
         # A failing cleanup must not replace the outcome: the spawner failed, and the
         # leftover token (if any) expires on its own after stale_seconds.
         try:
             _release_launcher_token(layout, token.token_id, wait_seconds=wake.guard_wait_ms / 1000)
-        except OSError:
-            pass
+        except OSError as cleanup_exc:
+            if log is not None:
+                log(f"removing token {token.token_id} after the failed spawn failed: {cleanup_exc!r}")
         return "spawn_failed"
     return "spawned"
 
```

建立 `src/agent_context/runtime/worklog.py`：

```python
"""The one capped log shared by the launcher, the coordinator and the detached worker
(spec 6.9). Writing a log line must never be the reason a hook or a worker fails, so
log_event swallows every error."""
from __future__ import annotations

import os

from agent_context.runtime.statefiles import Clock, StateLayout, format_utc

LOG_NAME = "worker.log"
LOG_BACKUP_NAME = "worker.log.1"
LOG_MAX_BYTES = 1_048_576


def _rotate_if_needed(layout: StateLayout) -> None:
    current = layout.logs_dir / LOG_NAME
    try:
        if current.stat().st_size > LOG_MAX_BYTES:
            os.replace(current, layout.logs_dir / LOG_BACKUP_NAME)
    except FileNotFoundError:
        pass


def open_capped_log(layout: StateLayout) -> int:
    """A descriptor for appending to worker.log. A log above the cap is first moved to
    worker.log.1 (replacing the previous backup), so at most two files of about the cap exist."""
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    _rotate_if_needed(layout)
    return os.open(layout.logs_dir / LOG_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)


def log_event(layout: StateLayout, clock: Clock, message: str) -> None:
    try:
        line = f"{format_utc(clock.now())} pid={os.getpid()} {message.replace(chr(10), ' ')}\n"
        fd = open_capped_log(layout)
        try:
            os.write(fd, line.encode("utf-8", errors="backslashreplace"))
        finally:
            os.close(fd)
    except Exception:
        pass
```

建立 `src/agent_context/runtime/trigger.py`：

```python
"""The wake decision shared by every automatic trigger (C21): launchers, the re-check after a
writer releases its lock, UserPromptSubmit and a timed-out worker's hand-over all ask the
same question -- is there pending work whose track is past its backoff, on a usable index? --
and then run the wake-token protocol. It only reads and creates the token (spec 6.4), so a
hook can import it without loading the sync core."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from agent_context.runtime.observe import DbState, classify_db, due_tracks, is_fatal, writer_is_running
from agent_context.runtime.pending import create_request, pending_request_covers, pending_summary
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.runtime.status import read_status_lenient
from agent_context.runtime.wake import LaunchOutcome, Spawner, try_launch

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig


def wake_if_due(
    config: AppConfig, layout: StateLayout, spawner: Spawner, *, clock: Clock, log: Callable[[str], None] | None = None,
) -> LaunchOutcome | None:
    """None when nothing is due. An unreadable state directory is reported to `log` and also
    means "nothing to do now", and so does a wake lock or token that cannot be used: the next
    trigger looks again, and a caller that has already finished a run keeps that run's outcome."""
    try:
        status = read_status_lenient(layout)
        db_state = classify_db(config.local.db_path)
        now = clock.now()
        # The census parses every pending request, so the two answers that need no census come first.
        if is_fatal(db_state) or writer_is_running(status, now):
            return None
        due = due_tracks(pending_summary(layout), status, db_state, now=now)
    except OSError as exc:
        if log is not None:
            log(f"cannot inspect pending work: {exc!r}")
        return None
    if not due:
        return None
    try:
        return try_launch(layout, config.local.wake, spawner, clock=clock, log=log)
    except OSError as exc:
        if log is not None:
            log(f"cannot launch a worker: {exc!r}")
        return None


def ensure_full_sync_request(layout: StateLayout, db_state: DbState, clock: Clock) -> None:
    """The request a missing or older index is owed (C5): a first build for `missing`, an
    upgrade rebuild for `older`. Nothing for any other state, and nothing new when a pending
    request already covers it (a duplicate would be merged harmlessly, but a burst of hooks
    during a backoff should not pile up files)."""
    if db_state == "missing":
        operation, reason = "reconcile", "no_index"
    elif db_state == "older":
        operation, reason = "rebuild", "schema_mismatch"
    else:
        return
    if not pending_request_covers(layout, operation):
        create_request(layout, operation=operation, scope="all", sources=(), reasons=(reason,), clock=clock)
```

建立 `src/agent_context/runtime/coordinator.py`：

```python
"""The one writer: takes the writer lease, recovers, claims, runs the sync core, records the
two tracks and releases (spec 5.5, 6.3, 6.4, 6.6-6.8). Every other entry point -- the manual
CLI commands and the detached worker -- is a thin caller of run_writer().

One run is: (manual commands) check sources, publish own request -> lock -> release own wake
token -> read status -> recover leftovers -> classify the DB, census pending work -> one of three
exclusive branches (A manual index on an unusable DB, B fatal DB accounting, C the normal
run) -> unlock -> re-check and maybe wake a worker.
"""
from __future__ import annotations

import math
import threading
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from agent_context.config.models import AppConfig
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError, plan_run
from agent_context.runtime.observe import DbState, classify_db, is_fatal
from agent_context.runtime.pending import (
    Disposition,
    FullSyncVerdict,
    MergedRequest,
    PendingSummary,
    UnknownProcessing,
    apply_dispositions,
    claim,
    create_request,
    decide,
    merge_claimed,
    new_run_id,
    pending_summary,
    recover_orphans,
    synthesize_full_sync,
)
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.status import (
    HEARTBEAT_INTERVAL_SECONDS,
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    TrackOutcome,
    is_due,
    read_status,
    read_status_lenient,
    record_track_outcome,
    write_status,
)
from agent_context.runtime.trigger import ensure_full_sync_request, wake_if_due
from agent_context.runtime.wake import LaunchOutcome, Spawner, release_own_token
from agent_context.runtime.worklog import log_event
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy
from agent_context.store.sync import (
    ReasonCode,
    RunOutcome,
    RunResult,
    index_marker_paths_locked,
    rebuild_locked,
    reconcile_locked,
)

RunKind = Literal["worker", "manual_reconcile", "manual_rebuild", "manual_index"]
CoordinatorReason = ReasonCode | Literal["backoff", "state_write_failed", "state_io_failed", "internal_error"]
StageState = Literal["ran", "skipped_backoff", "skipped_unavailable", "not_needed"]
Log = Callable[[str], None]

HEARTBEAT_THREAD_NAME = "agent-context-heartbeat"
_KINDS = ("worker", "manual_reconcile", "manual_rebuild", "manual_index")
_FINISHED = ("succeeded", "completed_with_errors")
_UNAVAILABLE_REASON: dict[str, ReasonCode] = {
    "missing": "no_index", "older": "schema_mismatch", "unrecognized": "schema_mismatch", "newer": "schema_newer",
}


@dataclass(frozen=True)
class RunRequest:
    kind: RunKind
    sources: tuple[str, ...] | None = None
    ignore_backoff: bool = False
    wait_seconds: float = 0.0
    token_id: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"unknown run kind {self.kind!r}")
        if self.ignore_backoff and self.kind not in ("manual_reconcile", "manual_rebuild"):
            raise ValueError("ignore_backoff is only valid for manual reconcile / rebuild")
        if self.sources is not None and (self.kind != "manual_reconcile" or not self.sources):
            raise ValueError("sources must be a non-empty tuple and only valid for manual reconcile")
        if self.token_id is not None and self.kind != "worker":
            raise ValueError("token_id belongs to a detached worker")
        if not math.isfinite(self.wait_seconds) or self.wait_seconds < 0:
            raise ValueError(f"wait_seconds must be a finite number >= 0, got {self.wait_seconds!r}")


@dataclass(frozen=True)
class CoordinatorResult:
    outcome: RunOutcome
    reason_code: CoordinatorReason | None
    full_sync: RunResult | None
    incremental: RunResult | None
    next_retry_after: datetime | None
    launch: LaunchOutcome | None
    status_write_failed: Literal["initial", "final"] | None
    disposition_failed: bool
    message: str | None = None


@dataclass(frozen=True)
class Eligibility:
    full_sync: bool
    incremental: bool


@dataclass(frozen=True)
class ClaimArgs:
    claim_requests: bool
    full_scope: bool
    sources: frozenset[str] | None
    allow_rebuild: bool
    claim_markers: bool


@dataclass(frozen=True)
class Stage:
    state: StageState
    result: RunResult | None = None
    reason: CoordinatorReason | None = None


_NOT_NEEDED = Stage("not_needed")
_SKIPPED_BACKOFF = Stage("skipped_backoff")


def unavailable_reason(db_state: DbState) -> ReasonCode:
    return _UNAVAILABLE_REASON[db_state]


def eligibility(
    kind: RunKind, db_state: DbState, status: StatusFile, summary: PendingSummary, *,
    sources: tuple[str, ...] | None, ignore_backoff: bool, now: datetime,
) -> tuple[Eligibility, ClaimArgs]:
    """The C21 claim matrix. Fatal DBs never get here (branch B); manual_index on a DB that
    is not ok is branch A. `incremental` already includes "the marker phase can only follow a
    full sync when there is no usable index"."""
    if is_fatal(db_state):
        raise ValueError("a fatal DB has no claim eligibility")
    nothing = (Eligibility(False, False), ClaimArgs(False, False, None, False, False))
    ready = db_state == "ok"
    full_due = ignore_backoff or is_due(status.full_sync, now)
    incremental_due = ignore_backoff or is_due(status.incremental, now)

    if kind == "manual_index":
        if not ready:
            return nothing
        return Eligibility(False, incremental_due), ClaimArgs(False, False, None, False, incremental_due)

    if kind == "worker":
        has_work = summary.full_sync_work > 0 or (not ready and summary.incremental_work > 0)
        full = full_due and has_work
    elif kind == "manual_rebuild":
        full = full_due
    elif sources is not None:
        if not ready:
            return nothing
        return (
            Eligibility(full_due, incremental_due),
            ClaimArgs(full_due, False, frozenset(sources), False, full_due or incremental_due),
        )
    else:
        full = full_due
    incremental = incremental_due and (ready or full)
    allow_rebuild = kind != "manual_reconcile" or not ready
    return Eligibility(full, incremental), ClaimArgs(full, True, None, allow_rebuild, full or incremental)


def to_track_outcome(result: RunResult, *, merged: MergedRequest | None) -> TrackOutcome:
    """The only place a RunResult becomes the runtime's snapshot. A `deferred` from inside the
    lease (C6) is a failure of the track that put work back. `full_scope` comes from the work
    actually merged (scope == all), never from what the run was allowed to claim."""
    outcome = "failed" if result.outcome == "deferred" else result.outcome
    full_scope = merged is not None and merged.scope == "all"
    return TrackOutcome(outcome, result.reason_code, result.message, result.failed_sources, full_scope)


def combine(kind: RunKind, full: Stage, marker: Stage) -> tuple[RunOutcome, CoordinatorReason | None]:
    """C16: the first matching row of the outcome table."""
    stages = (full, marker)
    ran = [stage for stage in stages if stage.state == "ran"]
    for wanted in ("failed", "partial"):
        for stage in ran:
            if stage.result.outcome == wanted:
                return wanted, stage.result.reason_code
    for stage in ran:
        if stage.result.outcome == "deferred":
            return "deferred", stage.result.reason_code
    main = {"manual_reconcile": full, "manual_rebuild": full, "manual_index": marker}.get(kind)
    if main is not None and main.state == "skipped_unavailable":
        return "deferred", main.reason
    if main is not None and main.state == "skipped_backoff":
        return "deferred", "backoff"
    for wanted in ("completed_with_errors", "succeeded"):
        if any(stage.result.outcome == wanted for stage in ran):
            return wanted, None
    for stage in stages:
        if stage.state == "skipped_unavailable":
            return "deferred", stage.reason
    if any(stage.state == "skipped_backoff" for stage in stages):
        return "deferred", "backoff"
    return "succeeded", None


@dataclass(frozen=True)
class _Locked:
    result: CoordinatorResult
    recheck: bool


class _StatusWriter:
    """Every status write of this process goes through one mutex (C3), so the heartbeat
    thread and the coordinator can never interleave inside write_status()."""

    def __init__(self, layout: StateLayout) -> None:
        self._layout = layout
        self._mutex = threading.Lock()

    def write(self, status: StatusFile) -> None:
        with self._mutex:
            write_status(self._layout, status)


class _Heartbeat:
    def __init__(self, writer: _StatusWriter, running: StatusFile, clock: Clock, log: Log) -> None:
        self._writer = writer
        self._running = running
        self._clock = clock
        self._log = log
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=HEARTBEAT_THREAD_NAME, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Set, then join: once this returns no heartbeat write is running or can start, so
        the final idle status can never be overwritten by a late one."""
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(HEARTBEAT_INTERVAL_SECONDS):
            try:
                self._writer.write(replace(self._running, heartbeat_at=self._clock.now()))
            except Exception as exc:
                self._log(f"heartbeat write failed: {exc!r}")


def _failure(
    reason: CoordinatorReason, *, write_failed: Literal["initial", "final"] | None = None, message: str | None = None,
) -> CoordinatorResult:
    return CoordinatorResult("failed", reason, None, None, None, None, write_failed, False, message)


def _io_failure(message: str) -> CoordinatorResult:
    """Any state-directory I/O failure that is not a failed status write (C16 R3): nothing ran,
    nothing is woken, and status_write_failed stays null because no status write failed."""
    return _failure("state_io_failed", message=message)


def _initial_write_failure(message: str) -> CoordinatorResult:
    return _failure("state_write_failed", write_failed="initial", message=message)


def _earliest_retry(status: StatusFile, now: datetime) -> datetime | None:
    waiting = [
        track.next_retry_after for track in (status.full_sync, status.incremental)
        if track.next_retry_after is not None and not is_due(track, now)
    ]
    return min(waiting) if waiting else None


def _fatal_message(config: AppConfig, db_state: DbState) -> str | None:
    db_path = config.local.db_path.absolute()
    if db_state == "newer":
        return (
            f"{db_path} was written by a newer agent-context and is never downgraded; upgrade this tool, or "
            "once you have confirmed the file can go, remove it by hand and run rebuild"
        )
    if db_state == "unrecognized":
        return (
            f"cannot confirm that {db_path} is an index created by this tool (its schema version cannot be "
            "read, or it is not in WAL journal mode); once you have confirmed that, remove the file by hand "
            "and run rebuild"
        )
    return None


def _pick_message(*stages: Stage) -> str | None:
    for stage in stages:
        if stage.result is not None and stage.result.message is not None:
            return stage.result.message
    return None


def _create_manual_request(layout: StateLayout, request: RunRequest, clock: Clock) -> None:
    if request.kind == "manual_rebuild":
        create_request(layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)
        return
    sources = request.sources or ()
    create_request(
        layout, operation="reconcile", scope="sources" if sources else "all", sources=sources, reasons=("manual",),
        clock=clock,
    )


def _known_source_ids(config: AppConfig) -> frozenset[str]:
    return frozenset(plan.source_root_id for plan in plan_run(config).sources)


def _refuse_unknown_sources(config: AppConfig, sources: tuple[str, ...]) -> CoordinatorResult | None:
    """`reconcile --source` is checked against the CURRENT configuration (static roots plus
    what discovery finds now) before anything is published: a typo must not leave a request
    behind. Discovery can still change before the run, and a stored request can outlive its
    sources; both are handled by the core skipping unknown ids (see _branch_c)."""
    try:
        known = _known_source_ids(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _failure("identity_collision", message=str(exc))
    unknown = sorted(set(sources) - known)
    if unknown:
        return _failure("config_error", message=f"unknown source_root_id(s) requested: {unknown}")
    return None


def _release_token(layout: StateLayout, token_id: str, log: Log) -> None:
    try:
        release_own_token(layout, token_id)
    except OSError as exc:
        log(f"cannot remove wake token {token_id}: {exc!r}")


def run_writer(
    config: AppConfig, request: RunRequest, *, spawner: Spawner, clock: Clock = SYSTEM_CLOCK,
) -> CoordinatorResult:
    layout = StateLayout.for_config(config)

    def log(message: str) -> None:
        log_event(layout, clock, message)

    if request.kind == "manual_reconcile" and request.sources is not None:
        refused = _refuse_unknown_sources(config, request.sources)
        if refused is not None:
            return refused
    try:
        layout.ensure_dirs()
        if request.kind in ("manual_reconcile", "manual_rebuild"):
            _create_manual_request(layout, request, clock)
    except OSError as exc:
        log(f"cannot prepare {layout.root}: {exc!r}")
        return _io_failure(str(exc))

    lock = WriterLock(layout.writer_lock, wait_seconds=request.wait_seconds)
    try:
        lease = lock.__enter__()
    except WriterLockBusy:
        if request.token_id is not None:
            _release_token(layout, request.token_id, log)
        status = read_status_lenient(layout) or StatusFile.initial()
        launch = wake_if_due(config, layout, spawner, clock=clock, log=log)
        return CoordinatorResult(
            "deferred", "lock_busy", None, None, _earliest_retry(status, clock.now()), launch, None, False,
            "writer lock busy",
        )
    except OSError as exc:
        log(f"cannot open the writer lock: {exc!r}")
        return _io_failure(str(exc))
    try:
        locked = _run_locked(config, layout, lease, request, clock, log)
    finally:
        lock.__exit__(None, None, None)

    if not locked.recheck:
        return locked.result
    return replace(locked.result, launch=wake_if_due(config, layout, spawner, clock=clock, log=log))


def _run_locked(
    config: AppConfig, layout: StateLayout, lease: WriterLease, request: RunRequest, clock: Clock, log: Log,
) -> _Locked:
    run_id = new_run_id(clock)
    kind = request.kind
    if request.token_id is not None:
        _release_token(layout, request.token_id, log)
    try:
        # The status comes first: when it cannot be read, putting leftovers back into pending
        # would already be a change made on top of state we do not understand.
        status = _load_status(layout, log)
        recovery = recover_orphans(layout, current_run_id=run_id)
        db_state = classify_db(config.local.db_path)
        summary = pending_summary(layout)
    except (StatusUnreadableError, OSError) as exc:
        log(f"cannot read the state directory, nothing was run: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)
    now = clock.now()

    if kind == "manual_index" and db_state != "ok":
        return _branch_a(config, layout, db_state, clock, log)
    if is_fatal(db_state):
        return _branch_b(config, layout, request, status, db_state, summary, clock, log)
    return _branch_c(config, layout, lease, request, run_id, recovery.unknown, status, db_state, summary, now, clock, log)


def _load_status(layout: StateLayout, log: Log) -> StatusFile:
    """Only a file that was read and could not be parsed is rebuilt from the initial state.
    A read error (StatusUnreadableError) propagates: replacing a status we merely failed to
    read would erase every backoff."""
    try:
        status = read_status(layout)
    except StatusUnreadableError:
        raise
    except StatusCorruptError as exc:
        log(f"status.json is corrupt, rebuilding it from the initial state: {exc}")
        return StatusFile.initial()
    return status if status is not None else StatusFile.initial()


def _branch_a(config: AppConfig, layout: StateLayout, db_state: DbState, clock: Clock, log: Log) -> _Locked:
    """C20: manual index on an index that is not ok. Never a full sync, never a status write."""
    reason = unavailable_reason(db_state)
    try:
        ensure_full_sync_request(layout, db_state, clock)
    except OSError as exc:
        log(f"cannot record the request for a {db_state} index: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)
    outcome, outcome_reason = combine("manual_index", _NOT_NEEDED, Stage("skipped_unavailable", reason=reason))
    result = CoordinatorResult(
        outcome, outcome_reason, None, None, None, None, None, False, _fatal_message(config, db_state),
    )
    return _Locked(result, recheck=True)


def _fatal_outcome(kind: RunKind, full: Stage, marker: Stage, reason: ReasonCode) -> tuple[RunOutcome, CoordinatorReason | None]:
    """C16 R4: a manual reconcile / rebuild that cannot touch a fatal index did not do what it
    was asked and needs a human, so it is `failed` (exit 1) whether or not the attempt was
    charged. A worker and a manual index keep the table's `deferred`."""
    if kind in ("manual_reconcile", "manual_rebuild"):
        return "failed", reason
    return combine(kind, full, marker)


def _branch_b(
    config: AppConfig, layout: StateLayout, request: RunRequest, status: StatusFile, db_state: DbState,
    summary: PendingSummary, clock: Clock, log: Log,
) -> _Locked:
    """C22: the DB is fatal. Nothing is claimed or run. A pending full-sync REQUEST that is
    past its backoff is charged once against full_sync; other pending work (a damaged marker,
    a processing file nobody can name) is not a request and is not charged, but it is still
    work that cannot be done, so its stage is skipped_unavailable rather than not_needed."""
    reason = unavailable_reason(db_state)
    message = _fatal_message(config, db_state)
    now = clock.now()
    marker = Stage("skipped_unavailable", reason=reason) if summary.incremental_work > 0 else _NOT_NEEDED
    final = status
    if summary.full_sync_work == 0:
        full = _NOT_NEEDED
    elif summary.requests == 0:
        full = Stage("skipped_unavailable", reason=reason)
    elif not (request.ignore_backoff or is_due(status.full_sync, now)):
        full = _SKIPPED_BACKOFF
    else:
        full = Stage("skipped_unavailable", reason=reason)
        writer = _StatusWriter(layout)
        running = replace(
            status, run_id=new_run_id(clock), state="running", operation="unavailable", started_at=now,
            heartbeat_at=now, status_generation=status.status_generation + 1,
        )
        try:
            writer.write(running)
        except Exception as exc:
            log(f"cannot write the initial status: {exc!r}")
            return _Locked(_initial_write_failure(str(exc)), recheck=False)
        charged = record_track_outcome(
            status.full_sync, "full_sync", TrackOutcome("failed", reason, message, (), True), now=clock.now(),
        )
        final = replace(
            running, state="idle", heartbeat_at=None, full_sync=charged, status_generation=running.status_generation + 1,
        )
        try:
            writer.write(final)
        except Exception as exc:
            log(f"cannot write the final status: {exc!r}")
            outcome, outcome_reason = _fatal_outcome(request.kind, full, marker, reason)
            return _Locked(
                CoordinatorResult(outcome, outcome_reason, None, None, None, None, "final", False, message), recheck=False,
            )
    outcome, outcome_reason = _fatal_outcome(request.kind, full, marker, reason)
    result = CoordinatorResult(
        outcome, outcome_reason, None, None, _earliest_retry(final, clock.now()), None, None, False, message,
    )
    return _Locked(result, recheck=False)


def _run_full_sync(
    config: AppConfig, lease: WriterLease, merged: MergedRequest, db_state: DbState, requested: tuple[str, ...],
) -> RunResult:
    """`requested` are the ids of the stored source-scoped requests being satisfied. A full-scope
    run (rebuild, or a reconcile of everything) covers them whatever they say, and reports the
    ones the plan no longer has; a source-scoped run skips them itself."""
    extra = {"requested_sources": requested} if requested else {}
    if db_state == "missing" or merged.operation == "rebuild":
        return rebuild_locked(config, lease, **extra)
    if merged.scope == "sources":
        return reconcile_locked(config, lease, sources=merged.sources, skip_unknown_sources=True)
    return reconcile_locked(config, lease, **extra)


def _internal_error(exc: Exception, stage: str, log: Log) -> RunResult:
    """A sync core is meant to return a RunResult for everything it expects; an exception that
    still gets out (a bug, an unusable db_path, ...) is recorded as a failed stage with the
    runtime-only reason internal_error, so it is charged and backs off like any other failure
    and the traceback reaches the worker log."""
    log(f"the {stage} stage raised, it is recorded as failed: " + " | ".join(traceback.format_exc().strip().splitlines()))
    # A message that cannot be encoded would make the final status write fail and leave `running` behind.
    message = f"{type(exc).__name__}: {exc}".encode("utf-8", errors="replace").decode("utf-8")
    return RunResult("failed", "internal_error", 0, 0, 0, (), False, None, message)


def _branch_c(
    config: AppConfig, layout: StateLayout, lease: WriterLease, request: RunRequest, run_id: str,
    unknown: tuple[UnknownProcessing, ...], status: StatusFile, db_state: DbState, summary: PendingSummary,
    now: datetime, clock: Clock, log: Log,
) -> _Locked:
    kind = request.kind
    eligible, args = eligibility(
        kind, db_state, status, summary, sources=request.sources, ignore_backoff=request.ignore_backoff, now=now,
    )
    try:
        claimed = claim(
            layout, run_id, claim_requests=args.claim_requests, full_scope=args.full_scope, sources=args.sources,
            allow_rebuild=args.allow_rebuild, claim_markers=args.claim_markers, unknown=unknown,
        )
    except OSError as exc:
        log(f"claiming pending work failed, leftovers stay in processing/: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)

    synthesized = None
    if eligible.full_sync and db_state != "ok":
        synthesized = synthesize_full_sync("no_index" if db_state == "missing" else "schema_older")
    # A damaged marker is owed a full-scope reconcile; a run limited to some sources cannot
    # pay it, so it is claimed (and put back by decide()) but never folded into the work.
    mergeable = claimed if args.full_scope else replace(
        claimed, markers=tuple(item for item in claimed.markers if item.marker is not None),
    )
    merged = merge_claimed(mergeable, full_sync_eligible=eligible.full_sync, synthesized=synthesized)
    parsable = [item for item in claimed.markers if item.marker is not None]
    plans_markers = eligible.incremental and bool(parsable)

    full_work = kind != "manual_index" and (
        summary.full_sync_work > 0 or (db_state != "ok" and summary.incremental_work > 0)
    )
    marker_work = summary.incremental_work > 0
    sources_blocked = kind == "manual_reconcile" and request.sources is not None and db_state != "ok"

    if merged is None and not plans_markers:
        full = _stage_without_run(eligible.full_sync, full_work, sources_blocked, db_state)
        marker = _marker_stage_without_run(eligible, marker_work, db_state, full)
        dispositions = decide(claimed, full_sync=None, completed_marker_keys=frozenset())
        return _finish_unrun(layout, kind, status, full, marker, dispositions, clock, log)

    operation = "+".join([*([merged.operation] if merged is not None else []), *(["index"] if plans_markers else [])])
    writer = _StatusWriter(layout)
    running = replace(
        status, run_id=run_id, state="running", operation=operation, started_at=now, heartbeat_at=now,
        status_generation=status.status_generation + 1,
    )
    try:
        writer.write(running)
    except Exception as exc:
        log(f"cannot write the initial status, nothing was run: {exc!r}")
        return _Locked(_initial_write_failure(str(exc)), recheck=False)

    heartbeat = _Heartbeat(writer, running, clock, log)
    heartbeat.start()
    full_result: RunResult | None = None
    marker_result: RunResult | None = None
    verdict: FullSyncVerdict | None = None
    completed_keys: frozenset[str] = frozenset()
    full_track, incremental_track = status.full_sync, status.incremental
    try:
        if merged is not None:
            requested = tuple(sorted({
                source for item in claimed.requests if item.request.scope == "sources" for source in item.request.sources
            }))
            try:
                full_result = _run_full_sync(config, lease, merged, db_state, requested)
            except Exception as exc:
                full_result = _internal_error(exc, "full sync", log)
            core_finished = full_result.outcome in _FINISHED
            if full_result.skipped_sources:
                # A stored request can outlive its sources. The ids are dropped for good (the
                # request is deleted below like any finished one), never retried.
                log(f"dropping source id(s) that are not in the current plan: {list(full_result.skipped_sources)}")
                if kind == "manual_reconcile" and request.sources is not None:
                    # The command asked for them by name, so it did not do what was asked.
                    full_result = replace(
                        full_result, outcome="failed", reason_code="config_error",
                        message=f"unknown source_root_id(s) requested: {list(full_result.skipped_sources)}",
                    )
            full_track = record_track_outcome(
                full_track, "full_sync", to_track_outcome(full_result, merged=merged), now=clock.now(),
            )
            verdict = FullSyncVerdict(merged.operation, merged.scope == "all", core_finished)
        full_finished = full_result is not None and full_result.outcome in _FINISHED
        if plans_markers and (db_state == "ok" or full_finished):
            try:
                marker_run = index_marker_paths_locked(config, lease, [item.marker.path for item in parsable])
            except Exception as exc:
                marker_result, completed_paths = _internal_error(exc, "marker", log), frozenset()
            else:
                marker_result, completed_paths = marker_run.result, marker_run.completed_paths
            incremental_track = record_track_outcome(
                incremental_track, "incremental", to_track_outcome(marker_result, merged=None), now=clock.now(),
            )
            completed_keys = frozenset(item.key for item in parsable if item.marker.path in completed_paths)
        dispositions = decide(claimed, full_sync=verdict, completed_marker_keys=completed_keys)
    finally:
        heartbeat.stop()

    final = replace(
        running, state="idle", heartbeat_at=None, full_sync=full_track, incremental=incremental_track,
        status_generation=running.status_generation + 1,
    )
    status_write_failed: Literal["final"] | None = None
    disposition_failed = False
    try:
        writer.write(final)
    except Exception as exc:
        status_write_failed = "final"
        log(f"cannot write the final status, claimed files stay in processing/: {exc!r}")
    else:
        try:
            apply_dispositions(layout, dispositions)
        except (OSError, ValueError) as exc:
            disposition_failed = True
            log(f"applying dispositions failed, the rest stays in processing/: {exc!r}")

    full = Stage("ran", full_result) if full_result is not None else _stage_without_run(
        eligible.full_sync, full_work, sources_blocked, db_state,
    )
    full_finished = full_result is not None and full_result.outcome in _FINISHED
    if marker_result is not None:
        marker = Stage("ran", marker_result)
    else:
        marker = _marker_stage_without_run(eligible, marker_work, db_state, full, full_ran_ok=full_finished)
    outcome, reason = combine(kind, full, marker)
    result = CoordinatorResult(
        outcome, reason, full_result, marker_result, _earliest_retry(final, clock.now()), None, status_write_failed,
        disposition_failed, _pick_message(full, marker),
    )
    return _Locked(result, recheck=status_write_failed is None and not disposition_failed)


def _stage_without_run(full_eligible: bool, full_work: bool, sources_blocked: bool, db_state: DbState) -> Stage:
    if sources_blocked:
        return Stage("skipped_unavailable", reason=unavailable_reason(db_state))
    if not full_eligible:
        return _SKIPPED_BACKOFF if full_work else _NOT_NEEDED
    return _NOT_NEEDED


def _marker_stage_without_run(
    eligible: Eligibility, marker_work: bool, db_state: DbState, full: Stage, *, full_ran_ok: bool = False,
) -> Stage:
    if not marker_work:
        return _NOT_NEEDED
    if db_state != "ok" and not full_ran_ok:
        return full if full.state in ("skipped_backoff", "skipped_unavailable") else _NOT_NEEDED
    if not eligible.incremental:
        return _SKIPPED_BACKOFF
    return _NOT_NEEDED


def _finish_unrun(
    layout: StateLayout, kind: RunKind, status: StatusFile, full: Stage, marker: Stage,
    dispositions: Mapping[Path, Disposition], clock: Clock, log: Log,
) -> _Locked:
    """Nothing runs: no status write is needed, so whatever was claimed (all of it restored by
    decide()) goes back immediately."""
    disposition_failed = False
    try:
        apply_dispositions(layout, dispositions)
    except (OSError, ValueError) as exc:
        disposition_failed = True
        log(f"applying dispositions failed, the rest stays in processing/: {exc!r}")
    outcome, reason = combine(kind, full, marker)
    result = CoordinatorResult(
        outcome, reason, None, None, _earliest_retry(status, clock.now()), None, None, disposition_failed, None,
    )
    return _Locked(result, recheck=not disposition_failed)
```

- [ ] **Step 4：執行 runtime 與 store 測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime tests/store tests/test_pipeline.py -q -W error
```

預期：`813 passed`（本 Task 新增 233 個，含分層測試 +2 與 Part A 的 `test_status.py`／`test_pending.py` 共 +25；各檔個數見上方表格）。

- [ ] **Step 5：全套測試**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1392 passed`。

- [ ] **Step 6：更新 spec v3.7（對應 C10、C16 R1／R3／R4／R5、C22）**

審查裁決讓 spec 需要跟著改（行為，不寫實作名稱）：6.1 補 `reconcile --source` 的驗證與 fatal DB 的 exit 1；6.3 補「request 內過期的 source id 被略過、不再重試」；6.6 補 `state_io_failed`、`internal_error`（核心丟出未預期的例外）、第 4 列的例外與只有損壞檔案時的記帳；6.7 補「寫入 `status.json` 的自由文字一律把 lone surrogate 換成 U+FFFD」；修訂紀錄補兩行。（6.9 第 1 步改為確保有 pending request 涵蓋，見 Task 0 的 Step 21a。）

```diff
diff --git a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
--- a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
+++ b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
@@ -549,6 +549,10 @@ Golden test 使用正規化後的 logical identity。同一台機器上的等價
 
 手動 `reconcile`／`rebuild` 一律先依 6.3 建立自己的 request，再取得 writer lock 執行。`full_sync` 仍在退避期限內（6.8）且未帶 `--ignore-backoff` 時不執行：request 留在 `requests/pending/`，以 `outcome: deferred`、`reason_code: backoff` 回報，exit 0，輸出的 JSON 帶有 `next_retry_after` 與提示。帶 `--ignore-backoff` 時，同一次持有 writer lock 的期間內，`full_sync` 與後續 marker 階段的 `incremental` 兩條 track 都略過退避。`index --paths` 沒有這個旗標。
 
+手動 `reconcile --source <id>...` 在建立自己的 request 之前，先以目前的設定（static root，以及目前 discovery 找到的 source）檢查每個 `source_root_id`；有不存在的 id 時以 `outcome: failed`、`reason_code: config_error`（exit 2）回報，不建立 request，DB 是否存在都一樣。若 id 在檢查之後、執行之前才消失（discovery 的結果改變），而且 discovery 與 ownership 都完整、沒有錯誤，這次執行照 6.3 略過不存在的 id、處理其餘的 id，request 被刪除，但這個指令回報 `outcome: failed`、`reason_code: config_error`（exit 2），並對 `full_sync` 記一次失敗；discovery 或 ownership 不完整時，依 6.3 不略過，結果為 `partial`，request 放回 pending。
+
+DB 為 fatal（6.3）時，手動 `reconcile`／`rebuild` 不執行，以 `outcome: failed`、`reason_code: schema_newer` 或 `schema_mismatch` 回報，exit 1，輸出的 JSON 帶有人工處理指示。這個指令沒有完成使用者要求的事，而且需要人工處理，所以不能以 exit 0 回報。
+
 `doctor` 的 exit code：observed state（6.7）為 `clean`、`running`、`requested` 時為 0；`failed`、`unavailable` 時為 1；設定檔錯誤為 2；identity invariant 違反為 3。JSON 與文字輸出都明列 observed state；需要「只接受 clean」的腳本應讀輸出中的 state 欄位，不能只看 exit code。
 
 ### 6.2 `index --paths`（PostToolUse 路徑）
@@ -619,6 +623,8 @@ Dirty marker 與 reconcile request 都放在 DB 外，因為取不到 lock 的
    - `reasons` 取聯集。
    - DB 不存在時，不論合併結果是 `reconcile` 或 `rebuild`，一律執行 5.5 的首次建置流程。
 3. 只處理部分 source 的執行（例如 `reconcile --source X`），只認領 `operation: reconcile` 且 scope 完全被涵蓋的 request；`scope: all` 的 request 只能由完整範圍的執行認領；`operation: rebuild` 的 request 只能由 rebuild 認領。
+   - 在 discovery 與 ownership 都完整、沒有錯誤的前提下（見下一點），request 內的 `source_root_id` 在執行當時已不在規劃中（來源被移除，或 discovery 的結果改變）時，這些 id 被略過並寫入 log（DB 不存在或 schema 較舊時由首次建置、升級的完整範圍執行處理，同樣寫入 log），其餘的 id 照常處理。已存在的 source 全部成功後（包含所有 id 都不存在、沒有任何 source 可處理的情況），這筆 request 照一般成功的規則刪除；過期的 id 不會讓 request 被放回 pending，所以不會永遠重試。這個結果不取決於 DB 狀態，也不取決於由誰來執行（手動指令、detached worker、lock 忙碌後交接給 worker、fatal DB 修復之後）。DB 不存在或 schema 較舊時，部分範圍的 request 不能執行，要等首次建置或升級的完整範圍執行認領並刪除。
+   - 「不在規劃中」只有在 discovery 與 ownership 都完整、沒有錯誤時才代表來源已經消失（3.3：舊 source 只能在完整、無錯誤的 discovery 之後移除）。scan root 暫時讀不到時，該 id 與「真的消失」無法區分，所以不略過也不刪除：已知的 id 照常處理，結果是 `partial`，不存在的 id 列入失敗的 source，這筆 request 放回 pending、`full_sync` 記一次失敗，等 scan root 恢復後再處理。
 4. 一次執行包含兩個階段：full-sync 階段（reconcile 或 rebuild）與 marker 階段（6.6 的 `incremental`）。哪些階段會執行，取決於各 track 的退避期限與 DB 狀態（見下方「Pending work 的 track 歸屬與認領資格」）；沒有執行的階段，其認領的檔案一律放回或留在原處。
 5. Writer 先在記憶體中算出每個認領檔案的處置（刪除、放回、留在 `processing/`），停止 heartbeat 並成功寫入最後的 idle status（6.7）之後，才實際套用處置：
    - 執行成功：只刪除本次認領、且已涵蓋的 processing 檔案；marker 只有在同步核心明確回報該路徑為 `completed`（6.6）時才刪除。執行期間新出現在 `dirty/` 或 `requests/pending/` 的檔案不受影響。
@@ -776,8 +782,10 @@ incremental 的結果只依本次認領的目標路徑判定；與目標無關
 
 **status 寫入失敗**：
 
-- 開始時寫入 `running` status 失敗：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_write_failed`，本次結束後不做 6.4 的喚醒。
+- 開始時寫入 `running` status 失敗：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_write_failed`，回報中標明是開始時的 status 寫入失敗，本次結束後不做 6.4 的喚醒。
 - 最後的 status 寫入失敗，或套用處置中途失敗：outcome 仍依下方的合併規則由同步核心的結果決定（不把已 commit 的 DB 變更改報成失敗），但本次結束後不做喚醒，等下一次外部觸發復原；已套用的處置不回退，其餘檔案留在 `processing/`，並寫入 log。
+- 其他狀態目錄的 I/O 失敗（建立目錄或 request、開啟 lock、讀取 `status.json`、列舉 pending、放回遺留檔案、認領）：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_io_failed`，回報中不標示 status 寫入失敗（沒有任何 status 寫入失敗），本次結束後不做喚醒。`status.json` 讀取失敗（讀不到，而不是解析失敗）時，必須在動任何 pending 或 `processing/` 檔案之前結束，包括不放回上一個 writer 遺留的 `processing/` 檔案。
+- 同步核心丟出它沒有轉成結果的未預期例外（例如 `db_path` 的上層目錄不存在或不可寫）：該階段視為已執行且 `failed`，`reason_code: internal_error`。依 6.8 對該階段所屬的 track 記一次失敗並設定退避，認領的工作放回 pending，status 回到 `idle`（不停在 `running`），完整的錯誤堆疊寫入 log。指令以 `failed`（exit 1）結束並印出 JSON，不輸出錯誤堆疊。結束後的重新檢查照一般規則：該 track 已在退避期限內，不會立刻再喚醒 worker。
 
 **合併 outcome**：一次執行可能包含 full-sync 與 marker 兩個階段，每個階段的狀態為「已執行」（帶有上方的結果分類）、`skipped_backoff`（仍在退避期限內）、`skipped_unavailable`（因 DB 狀態而不能執行，原因為 `no_index`、`schema_mismatch` 或 `schema_newer`），或 `not_needed`（沒有工作）。「主要階段」：手動 `reconcile`／`rebuild` 為 full-sync 階段，手動 `index --paths` 為 marker 階段，detached worker 沒有主要階段。對外 outcome 依序套用第一條成立的規則：
 
@@ -786,7 +794,7 @@ incremental 的結果只依本次認領的目標路徑判定；與目標無關
 | 1 | 任一階段 `failed` | `failed` | 該階段的 reason；兩段都 failed 取 full-sync 階段 |
 | 2 | 任一階段 `partial` | `partial` | 同上 |
 | 3 | 任一階段為取得 lock 後的 `deferred` | `deferred` | 該階段的 reason |
-| 4 | 主要階段 `skipped_unavailable` | `deferred` | 該階段的 reason |
+| 4 | 主要階段 `skipped_unavailable`（手動 `reconcile`／`rebuild` 遇到 fatal DB 除外，見表後） | `deferred` | 該階段的 reason |
 | 5 | 主要階段 `skipped_backoff` | `deferred` | `backoff` |
 | 6 | 任一階段 `completed_with_errors` | `completed_with_errors` | 無 |
 | 7 | 任一階段 `succeeded` | `succeeded` | 無 |
@@ -794,13 +802,15 @@ incremental 的結果只依本次認領的目標路徑判定；與目標無關
 | 9 | 所有需要執行的階段都 `skipped_backoff` | `deferred` | `backoff` |
 | 10 | 兩段都 `not_needed` | `succeeded` | 無 |
 
-`backoff` 與 `state_write_failed` 是這張表新增的 `reason_code`，只用於對外回報，不寫入 DB。回報的 `next_retry_after` 是執行後仍在退避期限內的 track 中最早的期限，沒有則為空。`deferred` 一律以 exit 0 結束。
+`backoff`、`state_write_failed`、`state_io_failed` 與 `internal_error` 是這張表新增的 `reason_code`，只用於對外回報，不寫入 DB。回報的 `next_retry_after` 是執行後仍在退避期限內的 track 中最早的期限，沒有則為空。`deferred` 一律以 exit 0 結束。
+
+手動 `reconcile`／`rebuild` 遇到 fatal DB（6.3）時不套用第 4、5 列：不論這次是否記帳、是否仍在退避期限內，對外一律是 `failed`，`reason_code` 為 `schema_newer` 或 `schema_mismatch`，exit 1。detached worker 與手動 `index --paths` 維持上表的 `deferred`。
 
 **DB 無法使用時的記帳**：writer 取得 lock 後判定 DB 為 fatal（6.3）時，不認領任何 marker 與 request（request 留在 `requests/pending/`），也不執行任何同步核心：
 
 - 同一階段內，backoff 優先於 unavailable：有 full-sync request（手動 `reconcile`／`rebuild` 自己剛建立的，或 pending 中的），且 `full_sync` 仍在退避期限內、又沒有手動 `--ignore-backoff` 時，該階段為 `skipped_backoff`，不再增加失敗次數。
 - 有 full-sync request，且 `full_sync` 已到期或帶有 `--ignore-backoff` 時，`full_sync` 記一次 `failed`（`reason_code` 為 `schema_newer` 或 `schema_mismatch`）、`consecutive_failures` 加 1、設定 `next_retry_after`，該階段為 `skipped_unavailable`；status 照常先寫 `running`，再寫最後的 idle。
-- 只有一般 marker、沒有 full-sync request（在途的 detached worker）時，不記帳也不寫 status；full-sync 階段為 `not_needed`，marker 階段為 `skipped_unavailable`，outcome 依上表第 8 列回報 `deferred`。
+- 只有一般 marker、沒有 full-sync request（在途的 detached worker）時，不記帳也不寫 status；full-sync 階段為 `not_needed`，marker 階段為 `skipped_unavailable`，outcome 依上表第 8 列回報 `deferred`。pending 裡只有損壞的 marker，或只有檔名無法辨識的 `processing/` 檔案時（它們不是 request），同樣不記帳也不寫 status，但它們是無法進行的工作，所以 full-sync 階段是 `skipped_unavailable` 而不是 `not_needed`，outcome 同樣依上表第 8 列回報 `deferred`（手動 `reconcile`／`rebuild` 見上）。
 - 一律不做 6.4 的喚醒。
 
 ### 6.7 Status file 與 observed state
@@ -811,6 +821,8 @@ Writer 以原子方式更新 `state/status.json`，內容包含：`run_id`、`st
 
 兩條 track 的 `last_result` 只由各自的工作更新，規則見 6.6。
 
+寫入 `status.json` 的每個自由文字欄位（`run_id`、`operation`，以及兩條 track 的失敗原因、訊息與 `failed_sources` 的每個項目）在序列化時，字串中的 lone surrogate code point（單獨出現、無法以 UTF-8 編碼的 surrogate，例如含有無法解碼位元組的檔名轉成字串後會出現）一律替換為 U+FFFD；其他 Unicode（包含中文與 emoji）維持原樣，檔案仍以 UTF-8 寫出，不改用跳脫字元。若不處理，無法編碼的字元會使最後的 status 寫入失敗，status 就停在 `running`。
+
 **Heartbeat**：writer 在寫入 `running` 後啟動 heartbeat 執行緒，每 5 秒更新一次 `heartbeat_at`，涵蓋 full-sync 與 marker 兩個階段；逾時門檻為 60 秒。這兩個值是常數，不開放設定。程序內對 status 的寫入以 mutex 序列化。正常結束時必須先通知 heartbeat 執行緒停止並等它結束，才寫入最後的 idle status，避免晚到的 heartbeat 把 `idle` 覆寫回 `running`。
 
 **時間戳**：status、marker、request、wake token 中所有時間戳都必須帶有 UTC offset；出現沒有時區的時間戳視為該檔損壞（status 見下表第 2 列，其餘見 6.3 與 6.4）。寫入這些時間戳的程式遇到沒有時區的 datetime 時直接拒絕，不會把它當成本機時間轉換。未來的時間戳只影響到期判定，本身不增加失敗次數。等號邊界一律是「仍有效」：`heartbeat_at` 與現在相差剛好 60 秒（不論過去或未來）仍視為 `running`，超過才是 `stale_worker`。
@@ -1233,6 +1245,9 @@ eval/
   - 8.3：補 writer 被終止的三個時間點（認領後、DB commit 後、最後的 status 寫入後）。
   - 一致性校正：6.2 第 2 步改為只做輕量前置過濾、第 5 步釐清 `UserPromptSubmit`；6.4 與 4.1 的敘述改為 launcher 不取得 writer lock；8.2 第一個 PostToolUse 的測試改為 hook 不輸出任何內容（`deferred` 只屬於手動 `index --paths`）。
   - Plan 2b Part A 審查後的補充（codex-reviewer）：6.3 明定 `dirty/`、`requests/pending/`、`processing/` 中以點開頭的項目（如 `.DS_Store`）不是協定檔案，不算 pending work；到期判定新增「`running` 且 heartbeat 未逾時時沒有任何 track 到期」；6.3 DB 狀態分類與 6.7 唯讀探測契約釐清：通過主檔身分檢查的檔案即使之後因 `meta` 版面不完整歸為 `unrecognized`，SQLite 仍可能建立 `-wal`、`-shm`，主檔內容與 mtime 不變。
+  - Plan 2b Part B 審查後的補充（codex-reviewer）：6.1 `reconcile --source` 先以目前設定驗證 id、不存在時 `failed`／`config_error`（exit 2）且不留下 request，request 內已不存在的 source id 在 discovery 完整、無錯誤時略過並隨 request 刪除、寫入 log（6.3），不論 DB 狀態與執行者都不再放回重試；discovery 不完整時不略過、request 保留，手動指令在檢查之後才發現時仍回報 `failed`／`config_error`；手動 `reconcile`／`rebuild` 遇到 fatal DB 為 `failed`（exit 1），worker 與 `index --paths` 維持 `deferred`。6.6 新增 `state_io_failed`（其他狀態目錄 I/O 失敗；`state_write_failed` 只用於 status 寫入失敗），`status.json` 讀取失敗時先於放回遺留檔案結束；只有損壞 marker 或無法辨識的 `processing/` 檔案時，fatal DB 的 full-sync 階段是 `skipped_unavailable`。
+  - Plan 2b 最終審查後的補充：6.6 新增 `internal_error`（同步核心丟出未預期的例外）：該階段記一次 `failed` 並設定退避、認領的工作放回、status 回到 `idle`、錯誤堆疊寫入 log，指令以 `failed`（exit 1）結束；status 寫入發生任何錯誤（不只 I/O 錯誤）都依 `state_write_failed` 處理。
+  - Plan 2b Part B 文件同步後的補充：6.7 規定寫入 `status.json` 的每個自由文字欄位，其中的 lone surrogate code point 在序列化時一律替換為 U+FFFD，其他 Unicode 原樣保留；原本只在 `internal_error` 的訊息上處理，現在涵蓋所有自由文字欄位。
 
 - v3.6（2026-10-08）：依真實資料量測結果修正（使用者決定）。
   - 3.7：ownership resolver 指紋的拓撲部分，從「整個 slug index」縮小為「該文件自己的 `claude_slug` 對應的 slug」。每列納入 canonical 目錄字串；pre-read slug 與 `parse()` 的 hint 共用同一個 adapter 方法，每個 adapter 都要明確實作（codex-reviewer msg 993）。v3.5 的做法在真實資料上，每次執行都要對約 20,000 個目錄執行 git（約 505 秒）；這只涉及被引用的 slug，正確性不變。
```

```bash
spec=docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
grep -nE 'claims|SIGKILL|coordinator|lease|inline|state_io_failed' $spec
zhtw-mcp lint $spec | tail -4
```

預期：第一個 `grep` 只列出 `state_io_failed` 的行（6.6 的 reason 說明與修訂紀錄），沒有 `claims`、`SIGKILL`、`coordinator`、`lease`、`inline`；`zhtw-mcp lint` 的 issue 數與修改前相同（88，皆為既有的用詞慣例與提示）。

- [ ] **Step 7：commit**

```bash
git add src/agent_context/runtime tests/runtime docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
git commit -m "Add the coordinator, the heartbeat and the shared wake decision" -m "run_writer is the single place that takes the writer lease, recovers, claims, runs the sync core, records the full_sync and incremental tracks and wakes at most one worker afterwards (C3-C8, C10, C12, C15, C16, C20-C22). The status is written before dispositions are applied, the heartbeat is joined before the final status, and an unusable index is charged once without being claimed or touched."
```

---

### Task 7：detached worker

**Files:**
- Create: `src/agent_context/runtime/worker.py`
- Modify: `src/agent_context/cli.py`（hidden 的 `worker --token-id <id> --state-dir <path>`，另帶 `--config-dir`／`--local-config`；`cli.py` 已有 `if __name__ == "__main__"`，`python -m agent_context.cli` 可直接執行）
- Create: `tests/runtime/test_worker.py`、`tests/runtime/test_worker_detached.py`

**Interfaces:**
- Produces:
  - `spawn_detached(config_args: Sequence[str], layout: StateLayout) -> Spawner`：`subprocess.Popen([sys.executable, "-m", "agent_context.cli", "worker", "--token-id", token_id, "--state-dir", str(layout.root), *config_args], start_new_session=True, stdin=DEVNULL, stdout=log_fd, stderr=log_fd, close_fds=True)`；`log_fd` 來自 `worklog.open_capped_log`（Task 6），Popen 之後父程序立刻關掉自己那份，不等待子程序。
  - `worker_main(config_dir, local_config, token_id, state_dir, *, clock=SYSTEM_CLOCK, spawner=None) -> int`：永遠回 0。設定載入失敗 → 以 `--state-dir` 寫 log、釋放 token；設定中的 `state_dir` 與命令列不同 → 寫 log、以命令列值釋放 token；成功載入 → 記錄 token `created_at` 到開始等待 writer lock 的耗時，超過 `spawn_timeout_seconds` 寫 log（只診斷）→ `run_writer(RunRequest("worker", wait_seconds=lock_wait_seconds, token_id=...))`。`finally` 一定以 `release_own_token` 釋放 token（已被 coordinator 釋放時是 no-op）；任何例外只寫 log（含 traceback），不寫 stdout／stderr。`spawner=None` 時，worker 逾時交接所需的 spawner 沿用自己的設定路徑。
- 第一行 log 是 `worker started token=<id> sid=<session id>`；`log_event` 自己加上 `pid=`，所以 detached 測試能確認 worker 是 session leader（`sid == pid`）。

**設計要點：**
- `worker.py` 只在 `worker_main` 內才 import `config.loader` 與 `coordinator`：launcher 會 import `spawn_detached`，模組層級不得載入同步核心（Task 8 的 import 重量測試）。
- hidden 子命令不經過 `build_parser()`：`main()` 先看 `argv[0] == "worker"` 才用獨立的 parser，所以 `agent-context --help` 不出現它，其餘子命令的 parser 不變。這個派送在 `main()` 的重型 import（`config.loader`、`pipeline`、`ownership.identity`）**之前**：那些模組載入失敗時，worker 還沒進到 `worker_main`，就沒有人釋放 wake token（commit df966b5；`test_the_worker_command_reaches_worker_main_before_any_heavy_module_is_imported`、`test_an_import_failure_in_a_heavy_module_cannot_stop_the_worker_from_releasing_its_token`）。
- `os.path.abspath` 比較設定的 `state_dir` 與命令列的 `--state-dir`：launcher 傳的就是 `layout.root`，正常情況字串相同；不同代表設定在 spawn 後被改過，worker 不該照新設定去動舊目錄。

**測試對照（骨架 → 測試）：**
- 真實 detached（中介程序呼叫 spawner 後 `os._exit(0)`；有上限的輪詢確認 DB 建立、pending 清空、token 清除；只驗證 POSIX session 行為，C13）→ `test_a_worker_started_by_a_process_that_exits_right_away_still_finishes_the_work_in_its_own_session`。
- stdout／stderr 不繼承 → `test_the_worker_does_not_hold_the_intermediarys_stdout_or_stderr_pipes`（worker 被持有的 writer lock 擋住 15 秒；若它繼承了 pipe，中介程序的 `communicate()` 要等到它放棄才會 EOF）。
- log 上限 → `test_starting_a_worker_moves_an_oversized_log_aside_and_keeps_one_backup`（另有 `test_worklog.py`）。
- spawn 逾時診斷 → `test_a_slow_start_is_written_to_the_log_but_the_work_is_still_done`、`test_a_start_within_the_limit_is_not_reported`。
- 設定檔消失／state_dir 不一致 → `test_a_configuration_that_vanished_after_the_spawn_...`、`test_a_configuration_with_another_state_dir_...`。
- 逾時交接遇到 fatal DB → `test_a_worker_that_times_out_does_not_start_another_when_the_index_is_fatal`（對照組：`..._hands_over_to_a_new_worker`）。
- 另有：run 中途崩潰只寫 log 且釋放 token；hidden 子命令的參數轉送、必填參數、不出現在 `--help`；`Popen` 失敗時 log 描述符仍關閉；hidden 子命令在重型 import 之前派送（見上，含一個讓重型模組 import 失敗的子程序測試）。

- [ ] **Step 1：寫測試**

建立 `tests/runtime/test_worker.py`：

```python
"""spawn_detached's command line and worker_main's guarantees: it always returns 0, writes only
to the log, and releases its token on every path."""
import json
import os
import subprocess
import sys

import pytest

from agent_context.cli import build_parser, main
from agent_context.runtime import coordinator, worker
from agent_context.runtime.pending import create_request
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import spawn_detached, worker_main
from agent_context.runtime.worklog import LOG_MAX_BYTES
from agent_context.store import schema, sync
from agent_context.store.lock import WriterLock


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _start(project, spawner, clock):
    """What a launcher does: a live token, then a worker is started with its id."""
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def _work(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


# --- spawn_detached ------------------------------------------------------------------------------

class FakePopen:
    instances: list["FakePopen"] = []

    def __init__(self, argv, **kwargs):
        self.argv, self.kwargs = argv, kwargs
        FakePopen.instances.append(self)


@pytest.fixture
def fake_popen(monkeypatch):
    FakePopen.instances = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    return FakePopen


def test_the_worker_is_started_detached_with_no_stdin_and_the_log_as_its_output(layout, fake_popen):
    spawn = spawn_detached(("--config-dir", "/c", "--local-config", "/l.yaml"), layout)

    spawn("token-1")

    [popen] = fake_popen.instances
    assert popen.argv == [
        sys.executable, "-m", "agent_context.cli", "worker", "--token-id", "token-1",
        "--state-dir", str(layout.root), "--config-dir", "/c", "--local-config", "/l.yaml",
    ]
    kwargs = popen.kwargs
    assert kwargs["start_new_session"] is True and kwargs["close_fds"] is True
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == kwargs["stderr"]
    with pytest.raises(OSError):
        os.fstat(kwargs["stdout"])


def test_the_log_descriptor_is_closed_even_when_the_process_cannot_be_started(layout, monkeypatch):
    seen = []

    def boom(argv, **kwargs):
        seen.append(kwargs["stdout"])
        raise FileNotFoundError("no such interpreter")

    monkeypatch.setattr(subprocess, "Popen", boom)

    with pytest.raises(FileNotFoundError):
        spawn_detached((), layout)("t")

    with pytest.raises(OSError):
        os.fstat(seen[0])


def test_starting_a_worker_moves_an_oversized_log_aside_and_keeps_one_backup(layout, fake_popen):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (layout.logs_dir / "worker.log").write_bytes(b"x" * (LOG_MAX_BYTES + 1))

    spawn_detached((), layout)("t")

    assert sorted(path.name for path in layout.logs_dir.iterdir()) == ["worker.log", "worker.log.1"]
    assert (layout.logs_dir / "worker.log").stat().st_size == 0
    assert (layout.logs_dir / "worker.log.1").stat().st_size == LOG_MAX_BYTES + 1


# --- worker_main ---------------------------------------------------------------------------------

def test_a_worker_does_the_pending_work_and_releases_its_token(project, spawner, clock, put_marker, capfd):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    assert _work(project, token_id, spawner, clock) == 0

    assert project.db_path.exists()
    assert read_token(project.layout) is None
    assert list(project.layout.dirty_dir.iterdir()) == []
    assert f"worker started token={token_id} sid=" in _log(project)
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_slow_start_is_written_to_the_log_but_the_work_is_still_done(project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("x",), clock=clock)
    token_id = _start(project, spawner, clock)
    clock.advance(6)

    assert _work(project, token_id, spawner, clock) == 0

    assert "over wake.spawn_timeout_seconds=5" in _log(project)
    assert project.db_path.exists()


def test_a_start_within_the_limit_is_not_reported(project, spawner, clock):
    token_id = _start(project, spawner, clock)
    clock.advance(5)

    _work(project, token_id, spawner, clock)

    assert "spawn_timeout" not in _log(project)


def test_a_configuration_that_vanished_after_the_spawn_is_logged_and_the_token_still_released(project, spawner, clock, put_marker, capfd):
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)
    project.local_config.unlink()

    assert _work(project, token_id, spawner, clock) == 0

    assert "cannot load the configuration" in _log(project)
    assert read_token(project.layout) is None
    assert len(list(project.layout.dirty_dir.iterdir())) == 1
    assert not project.db_path.exists()
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_configuration_with_another_state_dir_is_not_obeyed_and_the_token_is_released_by_the_command_line_value(
    project, spawner, clock, tmp_path,
):
    token_id = _start(project, spawner, clock)
    other = tmp_path / "other-state"
    text = project.local_config.read_text(encoding="utf-8").replace(str(project.state_dir), str(other))
    project.local_config.write_text(text, encoding="utf-8")

    assert _work(project, token_id, spawner, clock) == 0

    assert "differs from --state-dir" in _log(project)
    assert read_token(project.layout) is None
    assert not other.exists()


def test_a_crash_inside_the_run_is_logged_with_its_traceback_and_the_token_is_released(project, spawner, clock, monkeypatch, capfd):
    token_id = _start(project, spawner, clock)

    def explode(config, request, *, spawner, clock):
        raise RuntimeError("bug in the coordinator")

    monkeypatch.setattr(coordinator, "run_writer", explode)

    assert _work(project, token_id, spawner, clock) == 0

    log = _log(project)
    assert "worker failed" in log and "bug in the coordinator" in log and "Traceback" in log
    assert read_token(project.layout) is None
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_worker_that_times_out_on_the_lock_hands_over_to_a_new_worker(make_project, spawner, clock, put_marker):
    project = make_project(wake={"lock_wait_seconds": 1})
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    with WriterLock(project.layout.writer_lock):
        assert _work(project, token_id, spawner, clock) == 0

    assert len(spawner.calls) == 2 and spawner.calls[1] != token_id
    assert read_token(project.layout).token_id == spawner.calls[1]


def test_a_worker_that_times_out_does_not_start_another_when_the_index_is_fatal(make_project, spawner, clock, put_marker, make_db):
    project = make_project(wake={"lock_wait_seconds": 1})
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    with WriterLock(project.layout.writer_lock):
        assert _work(project, token_id, spawner, clock) == 0

    assert spawner.calls == [token_id]
    assert read_token(project.layout) is None
    assert len(list(project.layout.dirty_dir.iterdir())) == 1


# --- the hidden command ------------------------------------------------------------------------

def test_the_worker_command_passes_its_arguments_to_worker_main_and_returns_its_exit_code(monkeypatch, tmp_path):
    seen = {}

    def fake_worker_main(config_dir, local_config, token_id, state_dir):
        seen.update(config_dir=config_dir, local_config=local_config, token_id=token_id, state_dir=state_dir)
        return 0

    monkeypatch.setattr(worker, "worker_main", fake_worker_main)

    code = main(["worker", "--token-id", "t1", "--state-dir", str(tmp_path / "s"), "--config-dir", str(tmp_path / "c"),
                 "--local-config", str(tmp_path / "l.yaml")])

    assert code == 0
    assert seen == {"config_dir": tmp_path / "c", "local_config": tmp_path / "l.yaml", "token_id": "t1", "state_dir": tmp_path / "s"}


def test_the_worker_command_needs_a_token_and_a_state_dir(capsys):
    for argv in (["worker"], ["worker", "--token-id", "t"], ["worker", "--state-dir", "/x"]):
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2
    capsys.readouterr()


def test_the_worker_command_is_not_advertised_in_the_help():
    text = build_parser().format_help()
    assert "worker" not in text
    assert "reconcile" in text


# --- the worker dispatch happens before the heavy imports (final review M4) -------------------------

_HEAVY = ("agent_context.pipeline", "agent_context.ownership.identity", "agent_context.config.loader")

_DISPATCH_PROBE = """
import json, sys

heavy = json.loads(sys.argv[1])
import agent_context.cli as cli
import agent_context.runtime.worker as worker

seen = {}

def fake_worker_main(*args, **kwargs):
    seen["loaded"] = sorted(name for name in heavy if name in sys.modules)
    return 0

worker.worker_main = fake_worker_main
code = cli.main(["worker", "--token-id", "t", "--state-dir", sys.argv[2]])
print(json.dumps({"code": code, **seen}))
"""

_BROKEN_IMPORT_PROBE = """
import sys

for name in ("agent_context.pipeline", "agent_context.ownership.identity"):
    sys.modules[name] = None  # importing it now raises ImportError

import agent_context.cli as cli

sys.exit(cli.main([
    "worker", "--token-id", sys.argv[1], "--state-dir", sys.argv[2],
    "--config-dir", sys.argv[3], "--local-config", sys.argv[4],
]))
"""


def test_the_worker_command_reaches_worker_main_before_any_heavy_module_is_imported(project, child_env):
    completed = subprocess.run(
        [sys.executable, "-c", _DISPATCH_PROBE, json.dumps(_HEAVY), str(project.state_dir)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report == {"code": 0, "loaded": []}


def test_an_import_failure_in_a_heavy_module_cannot_stop_the_worker_from_releasing_its_token(project, spawner, clock, child_env):
    token_id = _start(project, spawner, clock)
    assert read_token(project.layout) is not None

    completed = subprocess.run(
        [sys.executable, "-c", _BROKEN_IMPORT_PROBE, token_id, str(project.state_dir), str(project.config_dir), str(project.local_config)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert read_token(project.layout) is None
    assert "worker failed" in _log(project)
```

建立 `tests/runtime/test_worker_detached.py`：

```python
"""A real detached worker, started through spawn_detached by an intermediary process that
exits at once. This only shows ordinary POSIX behaviour -- new session, no inherited pipes,
survives its parent. It is NOT evidence about Claude Code's hook environment (C13)."""
import os
import re
import subprocess
import sys
import time

from agent_context.runtime.wake import read_token, try_launch
from agent_context.store.lock import WriterLock

_INTERMEDIARY = """
import os, sys
from pathlib import Path
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.worker import spawn_detached

layout = StateLayout(Path(sys.argv[1]))
spawn = spawn_detached(("--config-dir", sys.argv[2], "--local-config", sys.argv[3]), layout)
spawn(sys.argv[4])
print("intermediary-sid", os.getsid(0), flush=True)
os._exit(0)
"""


def _start_intermediary(project, token_id, child_env):
    return subprocess.Popen(
        [sys.executable, "-c", _INTERMEDIARY, str(project.state_dir), str(project.config_dir), str(project.local_config), token_id],
        env=child_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _wait_for(predicate, *, timeout=90.0, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _prepare(project, spawner, clock, put_marker):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[0]


def test_a_worker_started_by_a_process_that_exits_right_away_still_finishes_the_work_in_its_own_session(
    project, spawner, clock, put_marker, child_env,
):
    token_id = _prepare(project, spawner, clock, put_marker)

    intermediary = _start_intermediary(project, token_id, child_env)
    stdout, stderr = intermediary.communicate(timeout=60)
    assert intermediary.returncode == 0, stderr

    _wait_for(
        lambda: project.db_path.exists() and read_token(project.layout) is None and not list(project.layout.dirty_dir.iterdir())
        and not list(project.layout.processing_dir.iterdir()),
        what="the detached worker to build the index and clear the pending work",
    )
    log = (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    [(pid, sid)] = re.findall(rf"pid=(\d+) worker started token={token_id} sid=(\d+)", log)
    assert pid == sid, "start_new_session makes the worker a session leader"
    assert int(sid) != os.getsid(0)


def test_the_worker_does_not_hold_the_intermediarys_stdout_or_stderr_pipes(make_project, spawner, clock, put_marker, child_env):
    project = make_project(wake={"lock_wait_seconds": 15})
    token_id = _prepare(project, spawner, clock, put_marker)

    with WriterLock(project.layout.writer_lock):
        started = time.monotonic()
        intermediary = _start_intermediary(project, token_id, child_env)
        intermediary.communicate(timeout=60)
        elapsed = time.monotonic() - started
        # The worker is now blocked on the lock we hold for up to 15 s. Had it inherited the
        # pipes, communicate() would not have returned before it gave up.
        assert elapsed < 12
        assert not project.db_path.exists()

    _wait_for(lambda: project.db_path.exists() and read_token(project.layout) is None, what="the worker to take the lock and finish")
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_worker.py tests/runtime/test_worker_detached.py -q -W error
```

實際輸出（節錄）：

```text
=========================== short test summary info ============================
ERROR tests/runtime/test_worker.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error
```

- [ ] **Step 3：實作**

建立 `src/agent_context/runtime/worker.py`：

```python
"""The detached worker (spec 6.4, 6.9): how a launcher starts one, and what the hidden
`agent-context worker` command does once it is running. Import-light on purpose -- a hook
reaches spawn_detached through the launcher -- so the sync core and the config loader are
only imported inside worker_main."""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.wake import Spawner, read_token, release_own_token
from agent_context.runtime.worklog import log_event, open_capped_log


def spawn_detached(config_args: Sequence[str], layout: StateLayout) -> Spawner:
    """A Spawner that starts `agent-context worker` in its own session, with stdin closed and
    stdout/stderr appended to the capped worker log, and does not wait for it (spec 6.9)."""

    def spawn(token_id: str) -> None:
        log_fd = open_capped_log(layout)
        try:
            subprocess.Popen(
                [sys.executable, "-m", "agent_context.cli", "worker", "--token-id", token_id,
                 "--state-dir", str(layout.root), *config_args],
                start_new_session=True, stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd, close_fds=True,
            )
        finally:
            os.close(log_fd)

    return spawn


def worker_main(
    config_dir: Path, local_config: Path, token_id: str, state_dir: Path, *,
    clock: Clock = SYSTEM_CLOCK, spawner: Spawner | None = None,
) -> int:
    """Always returns 0: a worker has no caller to tell. Whatever goes wrong is written to the
    log, and the token is released on every path so a later launcher is not misled into
    thinking a worker is on its way. `state_dir` comes from the command line because the
    configuration may be the very thing that cannot be loaded."""
    layout = StateLayout(state_dir)
    try:
        _work(config_dir, local_config, token_id, layout, clock, spawner)
    except Exception:
        log_event(layout, clock, "worker failed: " + " | ".join(traceback.format_exc().strip().splitlines()))
    finally:
        try:
            release_own_token(layout, token_id)
        except OSError as exc:
            log_event(layout, clock, f"cannot remove wake token {token_id}: {exc!r}")
    return 0


def _work(
    config_dir: Path, local_config: Path, token_id: str, layout: StateLayout, clock: Clock, spawner: Spawner | None,
) -> None:
    log_event(layout, clock, f"worker started token={token_id} sid={os.getsid(0)}")
    from agent_context.config.loader import load_config

    try:
        config = load_config(config_dir, local_config)
    except Exception as exc:
        log_event(layout, clock, f"cannot load the configuration, giving up: {exc}")
        return
    if os.path.abspath(config.local.state_dir) != os.path.abspath(layout.root):
        log_event(
            layout, clock,
            f"configured state_dir {config.local.state_dir} differs from --state-dir {layout.root}, giving up",
        )
        return

    token = read_token(layout)
    if token is not None and token.token_id == token_id:
        elapsed = (clock.now() - token.created_at).total_seconds()
        if elapsed > config.local.wake.spawn_timeout_seconds:
            log_event(
                layout, clock,
                f"worker start took {elapsed:.1f}s, over wake.spawn_timeout_seconds={config.local.wake.spawn_timeout_seconds}",
            )

    from agent_context.runtime.coordinator import RunRequest, run_writer

    if spawner is None:
        spawner = spawn_detached(("--config-dir", str(config_dir), "--local-config", str(local_config)), layout)
    run_writer(
        config,
        RunRequest("worker", wait_seconds=config.local.wake.lock_wait_seconds, token_id=token_id),
        spawner=spawner, clock=clock,
    )
```

`cli.py`：

```diff
diff --git a/src/agent_context/cli.py b/src/agent_context/cli.py
--- a/src/agent_context/cli.py
+++ b/src/agent_context/cli.py
@@ -64,6 +64,17 @@ def build_parser() -> argparse.ArgumentParser:
     return parser
 
 
+def _build_worker_parser() -> argparse.ArgumentParser:
+    """The detached worker is started by launchers, never typed, so it is parsed on its own
+    and stays out of `agent-context --help`."""
+    parser = argparse.ArgumentParser(prog="agent-context worker")
+    parser.add_argument("--token-id", required=True)
+    parser.add_argument("--state-dir", type=Path, required=True)
+    parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
+    parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
+    return parser
+
+
 def _wait_seconds(text: str) -> float:
     try:
         value = float(text)
@@ -127,12 +138,21 @@ def _run_sync_command(args: argparse.Namespace) -> int:
 
 
 def main(argv: Sequence[str] | None = None) -> int:
+    arguments = list(sys.argv[1:] if argv is None else argv)
+    # Before the heavy imports below: a module that fails to import must not kill the worker
+    # before worker_main can release its wake token.
+    if arguments[:1] == ["worker"]:
+        from agent_context.runtime.worker import worker_main
+
+        worker_args = _build_worker_parser().parse_args(arguments[1:])
+        return worker_main(worker_args.config_dir, worker_args.local_config, worker_args.token_id, worker_args.state_dir)
+
     from agent_context.config.loader import ConfigError
     from agent_context.pipeline import DuplicateSourceRootIdError
     from agent_context.ownership.identity import RepoIdentityCollisionError
 
     parser = build_parser()
-    args = parser.parse_args(argv)
+    args = parser.parse_args(arguments)
 
     if args.command in ("inventory", "rebuild", "reconcile", "index"):
         try:
```

- [ ] **Step 4：執行 runtime 測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime tests/test_cli.py tests/test_cli_sync.py -q -W error
```

預期：`604 passed`（本 Task 新增 `test_worker.py` 16 個、`test_worker_detached.py` 2 個）。

- [ ] **Step 5：全套測試**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1410 passed`。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/runtime/worker.py src/agent_context/cli.py tests/runtime/test_worker.py tests/runtime/test_worker_detached.py
git commit -m "Add the detached worker" -m "spawn_detached starts agent-context worker in its own session with stdin closed and the capped log as stdout/stderr. worker_main always exits 0, logs instead of printing, and releases its token on every path, including a configuration that can no longer be loaded."
```

---

### Task 8：launcher 與 CLI 改線

**Files:**
- Create: `src/agent_context/runtime/launch.py`
- Modify: `src/agent_context/cli.py`
- Create: `tests/runtime/test_launch.py`、`tests/runtime/test_launch_import_weight.py`、`tests/runtime/test_cli_runtime.py`
- Modify: `tests/test_cli_sync.py`

**Interfaces:**
- Produces（Plan 4 的 hook 只呼叫這些函式）：
  - `prefilter_path(config, raw_path: Path, cwd: Path) -> Path | None`：相對路徑以 `cwd` 解析並 canonical（不存在時沿用祖先規則），位於任一 `roots[].path` 或 `scan_roots[].path` 之下才回傳。
  - `record_paths(config, layout, raw_paths, *, cwd, reason, tool, clock) -> list[Path]`：對通過前置過濾的路徑各寫一個 marker，回傳寫入的 canonical 路徑。無法取 marker key 的路徑（NUL 字元、不是合法 UTF-8 的 surrogate escape）記 log 後略過，不影響其他路徑；寫入失敗（`OSError`）往外拋。
  - `launch_post_tool_use(config, paths, *, cwd, tool, spawner=None, clock=SYSTEM_CLOCK) -> LaunchOutcome | None`：`ensure_dirs` → 前置過濾＋寫 marker（沒有任何 marker 就結束）→ `classify_db`（fatal：不建 request、不喚醒；`missing`／`older`：`ensure_full_sync_request`）→ `wake_if_due`（fatal 或 fresh running 時在 census 之前就回 `None`；啟動失敗的 `OSError` 由它吸收）。不取 writer lock、不跑同步核心、不輸出 stdout、不拋例外。
  - `launch_session_start(config, *, reasons=("session_start",), spawner=None, clock=SYSTEM_CLOCK)`：以 `pending_request_covers(layout, "reconcile")` 檢查，`requests/pending/` 沒有涵蓋的 request 才建立 `reconcile`／`all` request（fatal DB 照樣確保，留待修復後）；只有 `requests/pending/` 內的檔案算涵蓋，`processing/` 內的不算，所以處理期間出現的新訊號不會遺失；兩個 SessionStart 同時進行時偶爾多留一筆可接受（認領時合併）→ `wake_if_due`。
  - `wake_if_pending(config, *, spawner=None, clock=SYSTEM_CLOCK)`：只做 `wake_if_due`，不寫任何檔案、不建立目錄。
- CLI：
  - `reconcile [--source ...] [--wait N] [--ignore-backoff]`、`rebuild [--wait N] [--ignore-backoff]` → `run_writer(kind="manual_*")`；`index --paths ... [--wait N]` 寫 marker 後 `run_writer(kind="manual_index")`，沒有 `--ignore-backoff`。
  - exit code 沿用 Plan 2a（`_exit_code(outcome, reason_code)`：`identity_collision` 3、`config_error` 2、`failed`／`partial` 1、其餘 0；`state_write_failed`、`state_io_failed`、`internal_error` 比照 `transaction_failed` 為 1）；JSON 為單行，Plan 2a 欄位保留原意，另一律加上 `next_retry_after`、`launch`、`status_write_failed`（只有真的 status 寫入失敗才是 `"initial"`／`"final"`）、`disposition_failed`；`skipped_sources`（各階段略過的過期 source id，排序去重）沿用 Task 5 起的 `RunResult` 欄位。手動 `reconcile`／`rebuild` 遇到 fatal DB 是 `failed`／`schema_*`、exit 1（C16 R4）；`reconcile --source` 的不存在 id 是 `failed`／`config_error`、exit 2，且不留下 request。

**設計要點：**
- launcher 模組只 import `ownership.slug`、`runtime` 內的輕量模組與 `worker`（輕量）；`test_launch_import_weight.py` 在子程序裡 import 並執行三個入口，斷言 `store.sync`、`pipeline`、`adapters`、`runtime.coordinator`、`inventory` 都沒被載入、stdout 為空。
- 每個入口最外層 `except Exception` → `log_event` → 回 `None`。`KeyboardInterrupt`／`SystemExit` 不攔。`write_marker` 對 surrogate 路徑拋的 `UnicodeEncodeError` 是 `ValueError`，`record_paths` 逐路徑攔下；其他 `OSError`（不可寫的狀態目錄、`NotADirectoryError`、`PermissionError`）由最外層攔下。損壞或不可讀的 `status.json` 經 `read_status_lenient` 視為「兩條 track 都到期」。
- CLI 的 `index --paths` 先用 `record_paths` 寫 marker（原因 `manual_index`）；marker 寫入失敗回 `failed`／`state_io_failed`（exit 1，`status_write_failed` 為 `null`）的 JSON，不丟 traceback。CLI 啟動 worker 用的是帶著同一組 `--config-dir`／`--local-config` 的 `spawn_detached`。

**`tests/test_cli_sync.py` 的調整（逐項說明原因）：**
1. 新增 autouse fixture，把 `worker.spawn_detached` 換成不啟動任何東西的 spawner：命令現在會像 hook 一樣喚醒 detached worker，測試不得真的啟動。
2. `test_cli_rebuild_prints_one_json_line_...`：欄位集合加上四個 runtime 欄位，並斷言它們在一般成功時為 `null`／`null`／`null`／`false`。
3. `test_cli_reconcile_without_an_index_is_deferred_and_exits_0` → `..._is_a_first_build_and_exits_0`：spec 6.3（v3.7）DB 不存在時任何 full sync 都是首次建置。
4. `test_cli_reconcile_source_option_is_repeatable`、`test_cli_exit_code_table`、`test_cli_wait_must_be_finite_...`：Plan 2a 以 `sync.reconcile`／`sync.rebuild`／`sync.WriterLock` 當 seam，現在 seam 是 `coordinator.run_writer`／`coordinator.WriterLock`。exit code 表另加 `deferred`／`backoff`、`failed`／`state_write_failed`、`failed`／`state_io_failed` 三列。
5. `test_cli_reconcile_unknown_source_exits_2` 多斷言訊息含該 id 且 `requests/pending/` 為空；新增 `..._without_an_index_exits_2_and_leaves_no_request`（審查項目 1）。
6. `test_cli_rebuild_reports_an_unusable_index_file_as_failed_and_exits_1_...` **維持 Plan 2a 原樣**（審查項目 5：手動 `rebuild` 遇到無法使用的 index 檔仍是 `failed`／`schema_mismatch`、exit 1）。

**測試對照（骨架 → 測試）：**
- import 重量 → `test_launch_import_weight.py`。launcher 安靜、不拋例外 → `test_launchers_print_nothing`、`test_a_launcher_survives_any_broken_state_directory_without_raising_or_printing`（3 個入口 × 9 種壞掉的狀態：狀態目錄是檔案或唯讀、`dirty/` 是檔案／唯讀／不可讀、`requests/`／`processing/` 不可讀、`status.json` 損壞／不可讀）、`test_a_spawner_that_raises_gives_spawn_failed_and_leaves_no_token`（3 個入口 × 3 種例外）、`test_a_path_that_cannot_be_encoded_is_skipped_and_the_others_still_get_markers`。
- launcher 不取 writer lock → `test_a_launcher_never_waits_for_a_writer_that_holds_the_lock`（真實子程序持有 lock）。
- DB 不存在／較舊／fatal 四種 → `test_without_an_index_...`、`test_with_an_older_index_the_request_is_a_rebuild`、`test_a_worker_started_this_way_builds_the_index_and_then_processes_the_marker`、`test_a_fatal_index_gets_a_marker_only_no_request_no_worker[newer|foreign_sqlite|truncated|not_wal]`（主檔 bytes 與 mtime 不變；非 `newer` 的三種不得出現 `-wal`／`-shm`，C19）。
- `launch_session_start`／`wake_if_pending` 在 fatal DB → `test_session_start_on_a_fatal_index_keeps_its_request_...`、`test_wake_if_pending_on_a_fatal_index_wakes_nobody`。
- SessionStart 去重 → `test_consecutive_session_starts_leave_one_pending_request`、`test_consecutive_session_starts_on_a_fatal_index_leave_one_pending_request[...]`、`test_session_starts_after_a_create_that_published_the_file_but_failed_leave_one_request`、`test_session_starts_while_every_spawn_fails_leave_one_pending_request`、`test_a_request_held_in_processing_does_not_cover_a_new_session_start`、`test_a_pending_rebuild_covers_a_session_start`。
- CLI JSON：`test_a_final_status_write_failure_is_visible_although_the_outcome_is_succeeded`、`test_a_failed_disposition_is_visible_...`、`test_the_runtime_fields_are_present_on_every_command_...`。
- 核心丟出例外 → `test_a_sync_core_that_raises_is_a_failed_json_with_exit_1_not_a_traceback`（`failed`／`internal_error`、exit 1、stdout 只有一行 JSON、`requests/pending/` 內的 request 放回）。
- CLI `index --paths` 四種 DB 狀態（C20）→ `test_index_on_a_usable_index_...`、`test_index_without_an_index_defers_...`、`test_index_on_an_older_index_...`、`test_index_on_a_fatal_index_only_leaves_the_marker[newer|unrecognized]`；以 monkeypatch 讓 `rebuild_locked`／`reconcile_locked` 一呼叫就失敗，斷言 `missing`／`older` 時 CLI 程序內沒有呼叫。
- `incremental` 退避 → `test_index_inside_the_incremental_backoff_only_leaves_the_marker`。手動 `reconcile` 退避 → `test_reconcile_inside_the_backoff_leaves_its_request_and_says_when_to_come_back`、`test_reconcile_ignore_backoff_runs_and_the_marker_stage_of_the_same_lease_ignores_the_backoff_too`。

- [ ] **Step 1：寫測試**

建立 `tests/runtime/test_launch.py`：

```python
"""The launchers (spec 6.2, 6.9): what they leave on disk, when they wake a worker, and that
nothing a Part A function can raise ever reaches a hook."""
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from agent_context.config.models import ScanRoot
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import (
    launch_post_tool_use,
    launch_session_start,
    prefilter_path,
    record_paths,
    wake_if_pending,
)
from agent_context.runtime.pending import pending_summary
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token
from agent_context.store import schema, sync


@pytest.fixture
def config(project):
    return project.load()


def _launch(config, project, spawner, clock, names=("a.md",), tool="Edit"):
    return launch_post_tool_use(
        config, [project.approved / name for name in names], cwd=project.root, tool=tool, spawner=spawner, clock=clock,
    )


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir()) if project.layout.dirty_dir.exists() else []


def _requests(project):
    directory = project.layout.requests_pending_dir
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(directory.iterdir())] if directory.exists() else []


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _backoff(clock, seconds=30):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


# --- prefilter ------------------------------------------------------------------------------------

def test_prefilter_resolves_relative_paths_against_the_given_cwd(config, project):
    project.write_doc("sub/a.md")

    assert prefilter_path(config, Path("sub/a.md"), project.approved) == project.canonical("sub/a.md")


def test_prefilter_accepts_paths_under_a_source_root_or_a_scan_root_only(config, project, tmp_path):
    scan = tmp_path / "scan"
    scan.mkdir()
    config = replace(config, local=replace(config.local, scan_roots=(ScanRoot("scan", scan, 3, (), False),)))

    assert prefilter_path(config, project.approved / "x.md", tmp_path) is not None
    assert prefilter_path(config, scan / "repo" / "note.md", tmp_path) is not None
    assert prefilter_path(config, tmp_path / "elsewhere" / "x.md", tmp_path) is None
    assert prefilter_path(config, tmp_path / "approved-but-not-really" / "x.md", tmp_path) is None


def test_prefilter_accepts_the_root_itself_and_a_path_that_does_not_exist_yet(config, project):
    assert prefilter_path(config, project.approved, project.root) == project.canonical("")
    assert prefilter_path(config, project.approved / "new" / "deep" / "doc.md", project.root) == project.canonical("new/deep/doc.md")


def test_prefilter_sees_through_a_symlinked_spelling_of_a_root(config, project, tmp_path):
    link = tmp_path / "alias"
    link.symlink_to(project.approved, target_is_directory=True)
    project.write_doc("a.md")

    assert prefilter_path(config, link / "a.md", tmp_path) == project.canonical("a.md")


def test_prefilter_gives_the_same_canonical_path_as_the_sync_core(config, project, tmp_path):
    project.write_doc("a.md")
    link = tmp_path / "alias"
    link.symlink_to(project.approved, target_is_directory=True)
    for raw in (project.approved / "a.md", link / "a.md", project.approved / "missing" / "x.md", link / "missing.md"):
        assert prefilter_path(config, raw, tmp_path) == sync._resolve_target_path(raw, tmp_path)


# --- post tool use ---------------------------------------------------------------------------------

def test_a_usable_index_gets_a_marker_and_one_worker(config, project, spawner, clock):
    _build(project)

    assert _launch(config, project, spawner, clock) == "spawned"

    assert len(_markers(project)) == 1 and _requests(project) == []
    assert spawner.calls == [read_token(project.layout).token_id]
    assert not project.layout.status.exists()


def test_a_second_launch_in_the_same_burst_reuses_the_worker_already_on_its_way(config, project, spawner, clock):
    _build(project)
    _launch(config, project, spawner, clock)

    assert _launch(config, project, spawner, clock, names=("b.md",)) == "already_pending"

    assert len(spawner.calls) == 1 and len(_markers(project)) == 2


def test_the_marker_records_the_canonical_path_the_reason_and_the_tool(config, project, spawner, clock):
    import json

    _build(project)
    _launch(config, project, spawner, clock, tool="MultiEdit")

    [marker_file] = project.layout.dirty_dir.iterdir()
    payload = json.loads(marker_file.read_text(encoding="utf-8"))
    assert payload["path"] == str(project.canonical("a.md"))
    assert (payload["reason"], payload["tool"]) == ("post_tool_use", "MultiEdit")


def test_the_same_file_twice_is_one_marker(config, project, spawner, clock):
    _build(project)
    _launch(config, project, spawner, clock, names=("a.md", "a.md"))
    _launch(config, project, spawner, clock)

    assert len(_markers(project)) == 1


def test_a_path_outside_every_root_leaves_nothing_and_wakes_nobody(config, project, spawner, clock, tmp_path):
    _build(project)

    outcome = launch_post_tool_use(config, [tmp_path / "elsewhere" / "x.md"], cwd=tmp_path, tool="Edit", spawner=spawner, clock=clock)

    assert outcome is None and spawner.calls == [] and _markers(project) == []


def test_without_an_index_the_launcher_leaves_a_marker_and_a_first_build_request_and_charges_nothing(config, project, spawner, clock):
    project.write_doc("a.md")

    assert _launch(config, project, spawner, clock) == "spawned"
    assert _launch(config, project, spawner, clock, names=("b.md",)) == "already_pending"

    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("reconcile", "all", ["no_index"])
    assert len(_markers(project)) == 2
    assert not project.layout.status.exists()


def test_with_an_older_index_the_request_is_a_rebuild(config, project, spawner, clock, make_db):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    assert _launch(config, project, spawner, clock) == "spawned"

    [request] = _requests(project)
    assert (request["operation"], request["reasons"]) == ("rebuild", ["schema_mismatch"])


def test_a_worker_started_this_way_builds_the_index_and_then_processes_the_marker(config, project, spawner, clock):
    project.write_doc("a.md")
    _launch(config, project, spawner, clock)
    token_id = spawner.calls[0]

    result = run_writer(config, RunRequest("worker", token_id=token_id), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and result.incremental.processed == (("approved-memory", "a.md"),)
    assert summary_is_empty(project)
    assert read_token(project.layout) is None
    assert read_status(project.layout).incremental == TrackState("succeeded", 0, None, None, None, ())


def summary_is_empty(project):
    summary = pending_summary(project.layout)
    return (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)


def _unusable(project, kind):
    project.db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "newer":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        schema.create_schema(conn)
        conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        conn.commit()
        conn.close()
    elif kind == "foreign_sqlite":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.commit()
        conn.close()
    elif kind == "truncated":
        _unusable(project, "newer")
        project.db_path.write_bytes(project.db_path.read_bytes()[:60])
        for sidecar in project.db_path.parent.glob("index.db-*"):
            sidecar.unlink()
    elif kind == "not_wal":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("PRAGMA journal_mode=DELETE")
        schema.create_schema(conn)
        conn.commit()
        conn.close()
    else:
        raise AssertionError(kind)


FATAL_KINDS = ["newer", "foreign_sqlite", "truncated", "not_wal"]


def _db_files(project):
    return sorted(path.name for path in project.db_path.parent.glob("index.db*"))


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_a_fatal_index_gets_a_marker_only_no_request_no_worker(config, project, spawner, clock, kind):
    project.write_doc("a.md")
    _unusable(project, kind)
    before = (project.db_path.read_bytes(), project.db_path.stat().st_mtime_ns)

    assert _launch(config, project, spawner, clock) is None

    assert len(_markers(project)) == 1 and _requests(project) == []
    assert spawner.calls == [] and read_token(project.layout) is None
    assert (project.db_path.read_bytes(), project.db_path.stat().st_mtime_ns) == before
    allowed = ["index.db"] if kind != "newer" else None
    if allowed is not None:
        assert _db_files(project) == allowed
    else:
        assert set(_db_files(project)) <= {"index.db", "index.db-wal", "index.db-shm"}


def test_an_incremental_backoff_keeps_the_marker_but_wakes_nobody(config, project, spawner, clock):
    _build(project)
    _set_status(project, incremental=_backoff(clock))

    assert _launch(config, project, spawner, clock) is None
    assert len(_markers(project)) == 1 and spawner.calls == []

    clock.advance(31)
    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_missing_index_follows_the_full_sync_track_so_an_incremental_backoff_does_not_matter(config, project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    _set_status(project, incremental=_backoff(clock, 600))

    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_missing_index_waits_for_the_full_sync_backoff_but_still_leaves_its_marker_and_request(config, project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    _set_status(project, full_sync=_backoff(clock, 600))

    assert _launch(config, project, spawner, clock) is None

    assert spawner.calls == [] and len(_markers(project)) == 1 and len(_requests(project)) == 1


def test_a_fresh_running_writer_is_left_alone(config, project, spawner, clock):
    _build(project)
    project.layout.ensure_dirs()
    _set_status(project, state="running", run_id="r", operation="reconcile", started_at=clock.now(), heartbeat_at=clock.now())

    assert _launch(config, project, spawner, clock) is None
    assert len(_markers(project)) == 1


_HOLD = """
import sys
from pathlib import Path
from agent_context.store.lock import WriterLock

with WriterLock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read()
"""


def test_a_launcher_never_waits_for_a_writer_that_holds_the_lock(config, project, spawner, clock, child_env):
    _build(project)
    project.layout.ensure_dirs()
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(project.layout.writer_lock)], env=child_env, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert _launch(config, project, spawner, clock) == "spawned"
        assert len(_markers(project)) == 1
    finally:
        holder.communicate(timeout=30)


def test_launchers_print_nothing(config, project, spawner, clock, capfd):
    _build(project)
    spawner.error = RuntimeError("cannot spawn")

    _launch(config, project, spawner, clock)
    launch_session_start(config, spawner=spawner, clock=clock)
    wake_if_pending(config, spawner=spawner, clock=clock)

    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


# --- survival: nothing Part A can raise reaches the hook ---------------------------------------------

@pytest.mark.parametrize("entry", ["post_tool_use", "session_start", "wake_if_pending"])
@pytest.mark.parametrize("error", [OSError("exec failed"), RuntimeError("boom"), ValueError("bad")])
def test_a_spawner_that_raises_gives_spawn_failed_and_leaves_no_token(config, project, spawner, clock, entry, error):
    _build(project)
    project.layout.ensure_dirs()
    spawner.error = error
    if entry == "wake_if_pending":
        record_paths(config, project.layout, [project.approved / "a.md"], cwd=project.root, reason="test", tool=None, clock=clock)

    outcome = {
        "post_tool_use": lambda: _launch(config, project, spawner, clock),
        "session_start": lambda: launch_session_start(config, spawner=spawner, clock=clock),
        "wake_if_pending": lambda: wake_if_pending(config, spawner=spawner, clock=clock),
    }[entry]()

    assert outcome == "spawn_failed"
    assert read_token(project.layout) is None
    assert "spawning the worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def _break_state(project, how):
    layout = project.layout
    layout.ensure_dirs()
    if how == "state_dir_is_a_file":
        shutil.rmtree(layout.root)
        layout.root.write_text("a file where the state directory should be", encoding="utf-8")
    elif how == "state_dir_read_only":
        layout.root.chmod(0o500)
    elif how == "dirty_read_only":
        layout.dirty_dir.chmod(0o500)
    elif how == "dirty_is_a_file":
        shutil.rmtree(layout.dirty_dir)
        layout.dirty_dir.write_text("a file", encoding="utf-8")
    elif how == "dirty_unreadable":
        layout.dirty_dir.chmod(0o000)
    elif how == "requests_unreadable":
        layout.requests_pending_dir.chmod(0o000)
    elif how == "processing_unreadable":
        layout.processing_dir.chmod(0o000)
    elif how == "status_corrupt":
        layout.status.write_text("{not json", encoding="utf-8")
    elif how == "status_unreadable":
        write_status(layout, StatusFile.initial())
        layout.status.chmod(0o000)
    else:
        raise AssertionError(how)


def _restore_state(project):
    for path in (
        project.layout.root, project.layout.dirty_dir, project.layout.requests_pending_dir,
        project.layout.processing_dir, project.layout.status,
    ):
        if path.exists() and not path.is_symlink():
            path.chmod(0o700 if path.is_dir() else 0o600)


BROKEN_STATES = [
    "state_dir_is_a_file", "state_dir_read_only", "dirty_is_a_file", "dirty_read_only", "dirty_unreadable",
    "requests_unreadable", "processing_unreadable", "status_corrupt", "status_unreadable",
]


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
@pytest.mark.parametrize("how", BROKEN_STATES)
@pytest.mark.parametrize("entry", ["post_tool_use", "session_start", "wake_if_pending"])
def test_a_launcher_survives_any_broken_state_directory_without_raising_or_printing(config, project, spawner, clock, capfd, entry, how):
    _build(project)
    _break_state(project, how)
    call = {
        "post_tool_use": lambda: _launch(config, project, spawner, clock),
        "session_start": lambda: launch_session_start(config, spawner=spawner, clock=clock),
        "wake_if_pending": lambda: wake_if_pending(config, spawner=spawner, clock=clock),
    }[entry]
    try:
        outcome = call()
    finally:
        _restore_state(project)

    assert outcome in (None, "spawned", "already_pending", "guard_busy", "spawn_failed")
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_corrupt_status_file_counts_as_everything_due_for_a_launcher(config, project, spawner, clock):
    _build(project)
    project.layout.ensure_dirs()
    project.layout.status.write_text("{not json", encoding="utf-8")

    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_path_that_cannot_be_encoded_is_skipped_and_the_others_still_get_markers(config, project, spawner, clock):
    _build(project)
    bad = project.approved / os.fsdecode(b"bad-\xff-name.md")
    nul = project.approved / "nul\x00.md"

    outcome = launch_post_tool_use(
        config, [bad, nul, project.approved / "a.md"], cwd=project.root, tool="Edit", spawner=spawner, clock=clock,
    )

    assert outcome == "spawned" and len(_markers(project)) == 1
    log = (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    assert log.count("skipping a path that cannot be recorded") == 2


def test_only_unencodable_paths_means_no_marker_and_no_worker(config, project, spawner, clock, capfd):
    _build(project)
    bad = project.approved / os.fsdecode(b"bad-\xff-name.md")

    assert launch_post_tool_use(config, [bad], cwd=project.root, tool=None, spawner=spawner, clock=clock) is None
    assert _markers(project) == [] and spawner.calls == []
    assert capfd.readouterr() == ("", "")


def test_record_paths_reports_which_canonical_paths_were_written(config, project, clock):
    project.layout.ensure_dirs()
    written = record_paths(
        config, project.layout, [project.approved / "a.md", project.root / "elsewhere.md"], cwd=project.root,
        reason="manual_index", tool=None, clock=clock,
    )
    assert written == [project.canonical("a.md")]


# --- session start -------------------------------------------------------------------------------------

def test_session_start_leaves_a_full_scope_request_and_wakes_a_worker(config, project, spawner, clock):
    _build(project)

    assert launch_session_start(config, spawner=spawner, clock=clock) == "spawned"

    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["sources"], request["reasons"]) == ("reconcile", "all", [], ["session_start"])
    assert len(spawner.calls) == 1


def test_session_start_reasons_are_the_callers(config, project, spawner, clock):
    _build(project)
    launch_session_start(config, reasons=("session_start", "resume"), spawner=spawner, clock=clock)
    assert _requests(project)[0]["reasons"] == ["resume", "session_start"]


def test_session_start_inside_the_full_sync_backoff_still_leaves_its_request(config, project, spawner, clock):
    _build(project)
    _set_status(project, full_sync=_backoff(clock))

    assert launch_session_start(config, spawner=spawner, clock=clock) is None
    assert len(_requests(project)) == 1 and spawner.calls == []


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_session_start_on_a_fatal_index_keeps_its_request_for_after_the_repair_and_wakes_nobody(config, project, spawner, clock, kind):
    _unusable(project, kind)

    assert launch_session_start(config, spawner=spawner, clock=clock) is None

    assert len(_requests(project)) == 1 and spawner.calls == []


def test_consecutive_session_starts_leave_one_pending_request(config, project, spawner, clock):
    _build(project)

    for _ in range(3):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_consecutive_session_starts_on_a_fatal_index_leave_one_pending_request(config, project, spawner, clock, kind):
    _unusable(project, kind)

    for _ in range(3):
        assert launch_session_start(config, spawner=spawner, clock=clock) is None

    assert len(_requests(project)) == 1 and spawner.calls == []


def test_session_starts_after_a_create_that_published_the_file_but_failed_leave_one_request(config, project, spawner, clock, monkeypatch):
    from agent_context.runtime import statefiles

    _build(project)
    real_fsync_dir = statefiles.fsync_dir

    def failing_fsync(directory):
        if directory == project.layout.requests_pending_dir:
            raise OSError(5, "simulated directory fsync failure")
        real_fsync_dir(directory)

    monkeypatch.setattr(statefiles, "fsync_dir", failing_fsync)

    assert launch_session_start(config, spawner=spawner, clock=clock) is None  # swallowed after the file was published
    for _ in range(2):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


def test_session_starts_while_every_spawn_fails_leave_one_pending_request(config, project, spawner, clock):
    _build(project)
    spawner.error = OSError("cannot start a worker")

    for _ in range(3):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


def test_a_request_held_in_processing_does_not_cover_a_new_session_start(config, project, spawner, clock):
    from agent_context.runtime.pending import create_request, new_run_id

    _build(project)
    project.layout.ensure_dirs()
    held = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    (project.layout.requests_pending_dir / f"{held.request_id}.yaml").rename(
        project.layout.processing_dir / f"{new_run_id(clock)}--request--{held.request_id}.yaml"
    )

    launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1
    assert len(list(project.layout.processing_dir.iterdir())) == 1


def test_a_pending_rebuild_covers_a_session_start(config, project, spawner, clock):
    from agent_context.runtime.pending import create_request

    _build(project)
    project.layout.ensure_dirs()
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    launch_session_start(config, spawner=spawner, clock=clock)

    [request] = _requests(project)
    assert request["operation"] == "rebuild"


# --- wake_if_pending -----------------------------------------------------------------------------------

def test_wake_if_pending_with_nothing_pending_does_nothing(config, project, spawner, clock):
    _build(project)
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []


def test_wake_if_pending_without_a_state_directory_creates_nothing(config, project, spawner, clock):
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert not project.state_dir.exists()


def test_wake_if_pending_wakes_a_worker_for_due_work_and_writes_no_files_of_its_own(config, project, spawner, clock, put_marker):
    _build(project)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"

    assert len(_markers(project)) == 1 and _requests(project) == []


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_wake_if_pending_on_a_fatal_index_wakes_nobody(config, project, spawner, clock, put_marker, kind):
    _unusable(project, kind)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []


def test_wake_if_pending_respects_the_incremental_backoff(config, project, spawner, clock, put_marker):
    _build(project)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    _set_status(project, incremental=_backoff(clock))

    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    clock.advance(31)
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
```

建立 `tests/runtime/test_launch_import_weight.py`：

```python
"""A hook must not pay for the sync core (spec 6.2 step 2): importing the launcher and running
every launcher entry point leaves the heavy modules unloaded."""
import json
import subprocess
import sys

FORBIDDEN = (
    "agent_context.store.sync", "agent_context.pipeline", "agent_context.adapters",
    "agent_context.runtime.coordinator", "agent_context.inventory",
)

_PROBE = """
import json, sys
from pathlib import Path

forbidden = json.loads(sys.argv[5])

def loaded():
    return sorted(
        name for name in sys.modules if any(name == bad or name.startswith(bad + ".") for bad in forbidden)
    )

import agent_context.runtime.launch as launch
after_import = loaded()

from agent_context.config.loader import load_config
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
spawned = []
launch.launch_post_tool_use(config, [Path(sys.argv[3]) / "a.md"], cwd=Path(sys.argv[3]), tool="Edit", spawner=spawned.append)
launch.launch_session_start(config, spawner=spawned.append)
launch.wake_if_pending(config, spawner=spawned.append)
print(json.dumps({"after_import": after_import, "after_calls": loaded(), "spawned": len(spawned)}))
"""


def test_importing_and_running_the_launchers_loads_none_of_the_heavy_modules(project, child_env):
    project.write_doc("a.md")

    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, str(project.config_dir), str(project.local_config), str(project.approved), "unused", json.dumps(FORBIDDEN)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report["after_import"] == []
    assert report["after_calls"] == []
    assert report["spawned"] >= 1
    assert completed.stdout.strip().count("\n") == 0, "the launchers must not print"
```

建立 `tests/runtime/test_cli_runtime.py`：

```python
"""The CLI on top of the coordinator (spec 6.1, 6.2, 6.8): JSON surface, backoff flags and the
four index states of manual `index --paths`. No test here may start a real worker."""
import json
import shutil
from dataclasses import replace
from datetime import timedelta

import pytest
import yaml

from agent_context.cli import main
from agent_context.runtime import coordinator, worker
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import schema, sync


@pytest.fixture(autouse=True)
def spawned(monkeypatch):
    """Every worker the CLI would start is recorded instead."""
    calls: list[str] = []
    monkeypatch.setattr(worker, "spawn_detached", lambda config_args, layout: calls.append)
    return calls


def _cli(project, capsys, command, *extra):
    code = main([command, "--config-dir", str(project.config_dir), "--local-config", str(project.local_config), *extra])
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, captured.out
    assert captured.err == ""
    return code, json.loads(lines[0])


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _requests(project):
    directory = project.layout.requests_pending_dir
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(directory.iterdir())] if directory.exists() else []


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir()) if project.layout.dirty_dir.exists() else []


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _backoff(seconds):
    return TrackState("failed", 2, SYSTEM_CLOCK.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


# --- the JSON surface -------------------------------------------------------------------------------

def test_the_runtime_fields_are_present_on_every_command_and_neutral_on_a_clean_run(project, capsys):
    project.write_doc("a.md")
    for command, extra in (("rebuild", ()), ("reconcile", ()), ("index", ("--paths", str(project.approved / "a.md")))):
        _, payload = _cli(project, capsys, command, *extra)
        assert (payload["next_retry_after"], payload["launch"], payload["status_write_failed"], payload["disposition_failed"]) == (
            None, None, None, False,
        )


def test_a_final_status_write_failure_is_visible_although_the_outcome_is_succeeded(project, capsys, monkeypatch):
    project.write_doc("a.md")
    real = coordinator.write_status

    def failing(layout, status):
        if status.state == "idle":
            raise OSError(28, "No space left on device")
        real(layout, status)

    monkeypatch.setattr(coordinator, "write_status", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 0
    assert (payload["outcome"], payload["status_write_failed"], payload["disposition_failed"]) == ("succeeded", "final", False)
    assert payload["launch"] is None


def test_a_failed_disposition_is_visible_although_the_outcome_is_succeeded(project, capsys, monkeypatch):
    project.write_doc("a.md")

    def failing(layout, dispositions):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(coordinator, "apply_dispositions", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 0
    assert (payload["outcome"], payload["disposition_failed"], payload["status_write_failed"]) == ("succeeded", True, None)


def test_a_state_directory_that_cannot_be_written_is_a_failed_json_not_a_traceback(project, capsys):
    project.state_dir.write_text("a file where the state directory should be", encoding="utf-8")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "state_io_failed", None)


def test_an_initial_status_write_failure_is_the_one_that_says_state_write_failed(project, capsys, monkeypatch):
    project.write_doc("a.md")
    real = coordinator.write_status

    def failing(layout, status):
        if status.state == "running":
            raise OSError(28, "No space left on device")
        real(layout, status)

    monkeypatch.setattr(coordinator, "write_status", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "state_write_failed", "initial")


@pytest.mark.parametrize("command", ["rebuild", "reconcile"])
@pytest.mark.parametrize("state", ["newer", "unrecognized"])
def test_a_manual_full_sync_on_a_fatal_index_fails_with_exit_1_and_leaves_the_file_alone(project, capsys, spawned, make_db, command, state):
    project.write_doc("a.md")
    if state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    else:
        project.db_path.parent.mkdir(parents=True)
        project.db_path.write_bytes(b"not an sqlite database\n" * 8)
    before = project.db_path.read_bytes()

    code, payload = _cli(project, capsys, command)

    assert code == 1
    assert (payload["outcome"], payload["reason_code"]) == ("failed", "schema_newer" if state == "newer" else "schema_mismatch")
    assert str(project.db_path) in payload["message"]
    assert payload["launch"] is None and spawned == []
    assert project.db_path.read_bytes() == before


@pytest.mark.parametrize("index", ["missing", "ok"])
def test_reconcile_of_an_unknown_source_exits_2_and_leaves_no_request(project, capsys, spawned, index):
    project.write_doc("a.md")
    if index == "ok":
        _build(project)

    code, payload = _cli(project, capsys, "reconcile", "--source", "nope")

    assert code == 2
    assert (payload["outcome"], payload["reason_code"]) == ("failed", "config_error")
    assert "nope" in payload["message"]
    assert _requests(project) == [] and spawned == []


# --- index --paths over the four index states (C20) --------------------------------------------------

def test_index_on_a_usable_index_processes_the_marker_and_leaves_no_request(project, capsys):
    _build(project)
    project.write_doc("b.md")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "b.md"))

    assert code == 0 and payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]
    assert _markers(project) == [] and _requests(project) == []


@pytest.fixture
def full_sync_cores_forbidden(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("manual index must never run a full sync")

    monkeypatch.setattr(coordinator, "rebuild_locked", forbidden)
    monkeypatch.setattr(coordinator, "reconcile_locked", forbidden)
    monkeypatch.setattr(sync, "rebuild_locked", forbidden)
    monkeypatch.setattr(sync, "reconcile_locked", forbidden)


def test_index_without_an_index_defers_keeps_the_marker_and_asks_for_a_first_build(project, capsys, spawned, full_sync_cores_forbidden):
    project.write_doc("a.md")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", "no_index", "spawned")
    assert len(spawned) == 1 and len(_markers(project)) == 1
    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("reconcile", "all", ["no_index"])
    assert not project.db_path.exists() and not project.layout.status.exists()


def test_index_on_an_older_index_defers_and_asks_for_the_upgrade(project, capsys, spawned, make_db, full_sync_cores_forbidden):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", "schema_mismatch", "spawned")
    [request] = _requests(project)
    assert (request["operation"], request["reasons"]) == ("rebuild", ["schema_mismatch"])
    assert len(_markers(project)) == 1


@pytest.mark.parametrize(
    ("state", "reason"), [("newer", "schema_newer"), ("unrecognized", "schema_mismatch")],
)
def test_index_on_a_fatal_index_only_leaves_the_marker(project, capsys, spawned, make_db, full_sync_cores_forbidden, state, reason):
    project.write_doc("a.md")
    if state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    else:
        project.db_path.parent.mkdir(parents=True)
        project.db_path.write_bytes(b"not an sqlite database\n" * 8)
    before = project.db_path.read_bytes()

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", reason, None)
    assert spawned == [] and _requests(project) == [] and len(_markers(project)) == 1
    assert project.db_path.read_bytes() == before


def test_index_inside_the_incremental_backoff_only_leaves_the_marker(project, capsys, spawned):
    _build(project)
    project.write_doc("b.md")
    _set_status(project, incremental=_backoff(120))

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "b.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"]) == ("deferred", "backoff")
    assert payload["next_retry_after"] is not None
    assert len(_markers(project)) == 1 and spawned == []


def test_index_has_no_ignore_backoff_flag(project, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["index", "--config-dir", str(project.config_dir), "--local-config", str(project.local_config),
              "--paths", "a.md", "--ignore-backoff"])
    assert excinfo.value.code == 2
    assert "--ignore-backoff" in capsys.readouterr().err


# --- reconcile / rebuild and the backoff (C10) --------------------------------------------------------

def test_reconcile_inside_the_backoff_leaves_its_request_and_says_when_to_come_back(project, capsys, spawned):
    _build(project)
    _set_status(project, full_sync=_backoff(300))

    code, payload = _cli(project, capsys, "reconcile")

    assert code == 0
    assert (payload["outcome"], payload["reason_code"]) == ("deferred", "backoff")
    assert payload["next_retry_after"] is not None
    assert len(_requests(project)) == 1
    assert read_status(project.layout).full_sync.consecutive_failures == 2
    assert spawned == []


def test_reconcile_ignore_backoff_runs_and_the_marker_stage_of_the_same_lease_ignores_the_backoff_too(project, capsys):
    _build(project)
    project.write_doc("b.md")
    from agent_context.runtime.launch import record_paths

    record_paths(project.load(), project.layout, [project.approved / "b.md"], cwd=project.root, reason="test", tool=None, clock=SYSTEM_CLOCK)
    _set_status(project, full_sync=_backoff(300), incremental=_backoff(300))

    code, payload = _cli(project, capsys, "reconcile", "--ignore-backoff")

    assert code == 0 and payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 0 and status.incremental.consecutive_failures == 0
    assert _requests(project) == [] and _markers(project) == []


def test_rebuild_ignore_backoff_is_accepted(project, capsys):
    _build(project)
    _set_status(project, full_sync=_backoff(300))

    code, payload = _cli(project, capsys, "rebuild", "--ignore-backoff")

    assert code == 0 and payload["outcome"] == "succeeded"


def test_ignore_backoff_reaches_the_coordinator(project, capsys, monkeypatch):
    seen = []

    def fake(config, request, *, spawner, clock=None):
        seen.append(request)
        return coordinator.CoordinatorResult("succeeded", None, None, None, None, None, None, False)

    monkeypatch.setattr(coordinator, "run_writer", fake)

    _cli(project, capsys, "rebuild", "--ignore-backoff")
    _cli(project, capsys, "reconcile", "--source", "x")

    assert seen == [
        coordinator.RunRequest("manual_rebuild", ignore_backoff=True),
        coordinator.RunRequest("manual_reconcile", sources=("x",)),
    ]


def test_rebuild_failure_leaves_its_request_and_charges_the_full_sync_track(project, capsys):
    project.write_doc("a.md")
    shutil.rmtree(project.approved)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 1 and (payload["outcome"], payload["reason_code"]) == ("failed", "incomplete_run")
    assert len(_requests(project)) == 1 and _requests(project)[0]["operation"] == "rebuild"
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert payload["next_retry_after"] is not None


def test_a_busy_writer_lock_is_a_deferred_exit_zero(project, capsys):
    from agent_context.store.lock import WriterLock

    _build(project)
    with WriterLock(project.layout.writer_lock):
        code, payload = _cli(project, capsys, "reconcile")

    assert code == 0 and (payload["outcome"], payload["reason_code"]) == ("deferred", "lock_busy")


def test_a_sync_core_that_raises_is_a_failed_json_with_exit_1_not_a_traceback(project, capsys, monkeypatch):
    _build(project)
    project.write_doc("b.md")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(coordinator, "reconcile_locked", boom)

    code, payload = _cli(project, capsys, "reconcile")

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "internal_error", None)
    assert "RuntimeError" in payload["message"]
    assert payload["next_retry_after"] is not None
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.consecutive_failures == 1
    assert len(_requests(project)) == 1
```

調整 `tests/test_cli_sync.py`（原因見上）：

```diff
diff --git a/tests/test_cli_sync.py b/tests/test_cli_sync.py
--- a/tests/test_cli_sync.py
+++ b/tests/test_cli_sync.py
@@ -7,7 +7,13 @@ import pytest
 import yaml
 
 from agent_context.cli import main
-from agent_context.store import sync
+from agent_context.runtime import coordinator, worker
+
+
+@pytest.fixture(autouse=True)
+def _never_start_a_real_worker(monkeypatch):
+    """The commands now wake detached workers like a hook would; none of these tests may start one."""
+    monkeypatch.setattr(worker, "spawn_detached", lambda config_args, layout: (lambda token_id: None))
 
 
 def _write_project_config(tmp_path):
@@ -61,7 +67,11 @@ def test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0(tmp
     assert set(payload) == {
         "outcome", "reason_code", "documents_written", "documents_deleted", "ingest_errors",
         "failed_sources", "clean", "index_generation", "message", "processed", "skipped_sources",
+        "next_retry_after", "launch", "status_write_failed", "disposition_failed",
     }
+    assert (payload["next_retry_after"], payload["launch"], payload["status_write_failed"], payload["disposition_failed"]) == (
+        None, None, None, False,
+    )
     assert payload["outcome"] == "succeeded"
     assert payload["documents_written"] == 1
     assert payload["index_generation"] == 1
@@ -69,13 +79,15 @@ def test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0(tmp
     assert payload["processed"] == []
 
 
-def test_cli_reconcile_without_an_index_is_deferred_and_exits_0(tmp_path, capsys):
+def test_cli_reconcile_without_an_index_is_a_first_build_and_exits_0(tmp_path, capsys):
+    # Plan 2a deferred this as no_index; spec 6.3 (v3.7) turns any full sync on a missing index into the first build.
     exit_code, captured = _run(tmp_path, capsys, "reconcile")
 
     assert exit_code == 0
     payload = _json_line(captured)
-    assert payload["outcome"] == "deferred"
-    assert payload["reason_code"] == "no_index"
+    assert payload["outcome"] == "succeeded"
+    assert payload["documents_written"] == 1
+    assert payload["index_generation"] == 1
 
 
 def test_cli_reconcile_after_rebuild_writes_nothing(tmp_path, capsys):
@@ -99,22 +111,33 @@ def test_cli_reconcile_unknown_source_exits_2(tmp_path, capsys):
     payload = _json_line(captured)
     assert payload["outcome"] == "failed"
     assert payload["reason_code"] == "config_error"
+    assert "nope" in payload["message"]
+    assert list((tmp_path / "state" / "requests" / "pending").iterdir()) == []
+
+
+def test_cli_reconcile_unknown_source_without_an_index_exits_2_and_leaves_no_request(tmp_path, capsys):
+    exit_code, captured = _run(tmp_path, capsys, "reconcile", "--source", "nope")
+
+    assert exit_code == 2
+    payload = _json_line(captured)
+    assert (payload["outcome"], payload["reason_code"]) == ("failed", "config_error")
+    assert not (tmp_path / "state" / "requests").exists()
+    assert not (tmp_path / "state" / "index.db").exists()
 
 
 def test_cli_reconcile_source_option_is_repeatable(tmp_path, capsys, monkeypatch):
     seen = {}
 
-    def _fake_reconcile(config, *, sources=None, wait_seconds=0.0):
-        seen["sources"] = sources
-        seen["wait_seconds"] = wait_seconds
-        return sync.RunResult("succeeded", None, 0, 0, 0, (), True, 1, None)
+    def _fake_run_writer(config, request, *, spawner, clock=None):
+        seen["request"] = request
+        return coordinator.CoordinatorResult("succeeded", None, None, None, None, None, None, False)
 
-    monkeypatch.setattr(sync, "reconcile", _fake_reconcile)
+    monkeypatch.setattr(coordinator, "run_writer", _fake_run_writer)
 
     exit_code, _ = _run(tmp_path, capsys, "reconcile", "--source", "a", "--source", "b", "--wait", "2.5")
 
     assert exit_code == 0
-    assert seen == {"sources": ["a", "b"], "wait_seconds": 2.5}
+    assert seen["request"] == coordinator.RunRequest("manual_reconcile", sources=("a", "b"), wait_seconds=2.5)
 
 
 def test_cli_reconcile_partial_exits_1(tmp_path, capsys):
@@ -257,7 +280,7 @@ def test_cli_wait_must_be_a_finite_non_negative_number_and_never_tries_the_lock(
     def _must_not_lock(*args, **kwargs):
         raise AssertionError("an invalid --wait must be rejected before any lock attempt")
 
-    monkeypatch.setattr(sync, "WriterLock", _must_not_lock)
+    monkeypatch.setattr(coordinator, "WriterLock", _must_not_lock)
 
     with pytest.raises(SystemExit) as excinfo:
         _run(tmp_path, capsys, command_args[0], *command_args[1:], "--wait", wait)
@@ -300,19 +323,22 @@ def test_cli_repo_identity_collision_exits_3_with_identity_collision_reason(tmp_
         ("deferred", "lock_busy", 0),
         ("deferred", "no_index", 0),
         ("deferred", "schema_mismatch", 0),
+        ("deferred", "backoff", 0),
         ("partial", None, 1),
         ("failed", "transaction_failed", 1),
         ("failed", "incomplete_run", 1),
         ("failed", "schema_newer", 1),
         ("failed", "schema_mismatch", 1),
+        ("failed", "state_write_failed", 1),
+        ("failed", "state_io_failed", 1),
         ("failed", "config_error", 2),
         ("failed", "identity_collision", 3),
     ],
 )
 def test_cli_exit_code_table(tmp_path, capsys, monkeypatch, outcome, reason_code, expected_exit):
     monkeypatch.setattr(
-        sync, "rebuild",
-        lambda config, *, wait_seconds=0.0: sync.RunResult(outcome, reason_code, 0, 0, 0, (), False, None, None),
+        coordinator, "run_writer",
+        lambda config, request, *, spawner, clock=None: coordinator.CoordinatorResult(outcome, reason_code, None, None, None, None, None, False),
     )
 
     exit_code, captured = _run(tmp_path, capsys, "rebuild")
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_launch.py tests/runtime/test_launch_import_weight.py tests/runtime/test_cli_runtime.py tests/test_cli_sync.py -q -W error
```

實際輸出（節錄）：

```text
=========================== short test summary info ============================
ERROR tests/runtime/test_launch.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 error
```

- [ ] **Step 3：實作**

建立 `src/agent_context/runtime/launch.py`：

```python
"""Launchers: the only functions a hook calls (spec 6.2, 6.9; Plan 4 wires them to Claude Code).

A launcher writes its marker or request, asks "is anything due?", wakes at most one detached
worker and returns. It takes no writer lock, runs no sync core, prints nothing, and swallows
every exception into the capped log: a hook must never fail or pollute stdout. It is also
import-light -- sync core, pipeline and adapters are never loaded here (spec 6.2 step 2); the
test_launch_import_weight test pins that.
"""
from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_context.ownership.slug import canonical_path
from agent_context.runtime.observe import classify_db, is_fatal
from agent_context.runtime.pending import create_request, new_marker, pending_request_covers, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.trigger import ensure_full_sync_request, wake_if_due
from agent_context.runtime.wake import LaunchOutcome, Spawner
from agent_context.runtime.worker import spawn_detached
from agent_context.runtime.worklog import log_event

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig


def _resolve(path: Path) -> Path | None:
    """The canonical spelling of a path that may not exist yet: the nearest existing ancestor
    is canonicalized and the missing tail re-attached. It is the same rule as the sync core's
    _resolve_target_path, repeated here because importing that module would load the whole
    core into every hook; a test pins the two together."""
    current = path
    missing: list[str] = []
    while True:
        try:
            current.lstat()
            break
        except OSError:
            parent = current.parent
            if parent == current:
                return None
            missing.append(current.name)
            current = parent
    try:
        resolved = canonical_path(current, strict=True)
    except OSError:
        return None
    for segment in reversed(missing):
        resolved = resolved / segment
    return resolved


def prefilter_path(config: AppConfig, raw_path: Path, cwd: Path) -> Path | None:
    """Spec 6.2 step 2: the canonical absolute path when it lies under a configured source
    root or scan root, else None. Whitelists, excludes and document identities are the sync
    core's business, not a hook's."""
    resolved = _resolve(raw_path if raw_path.is_absolute() else cwd / raw_path)
    if resolved is None:
        return None
    roots = [root.path for root in config.local.roots] + [scan.path for scan in config.local.scan_roots]
    for root in roots:
        canonical_root = canonical_path(root, strict=False)
        if resolved == canonical_root or canonical_root in resolved.parents:
            return resolved
    return None


def record_paths(
    config: AppConfig, layout: StateLayout, raw_paths: Sequence[Path], *, cwd: Path, reason: str, tool: str | None,
    clock: Clock,
) -> list[Path]:
    """Writes one marker per path that passes the prefilter; returns those canonical paths.
    A path that cannot even be named in a marker (a NUL byte, or bytes that are not valid
    UTF-8, which the key hash needs) is logged and skipped so it cannot cost the other paths
    their markers. A failure to write a marker is an OSError and propagates."""
    written: list[Path] = []
    for raw_path in raw_paths:
        try:
            path = prefilter_path(config, Path(raw_path), cwd)
            if path is None:
                continue
            write_marker(layout, new_marker(path, reason=reason, tool=tool, clock=clock))
        except ValueError as exc:
            log_event(layout, clock, f"skipping a path that cannot be recorded: {exc!r}")
            continue
        written.append(path)
    return written


def _spawner(layout: StateLayout, spawner: Spawner | None) -> Spawner:
    return spawner if spawner is not None else spawn_detached((), layout)


def launch_post_tool_use(
    config: AppConfig, paths: Sequence[Path], *, cwd: Path, tool: str | None, spawner: Spawner | None = None,
    clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """Spec 6.2 steps 2-5. `spawner=None` starts the real detached worker with the default
    configuration paths; a caller with non-default paths builds one with spawn_detached()."""
    layout = StateLayout.for_config(config)
    try:
        layout.ensure_dirs()
        written = record_paths(config, layout, paths, cwd=cwd, reason="post_tool_use", tool=tool, clock=clock)
        if not written:
            return None
        db_state = classify_db(config.local.db_path)
        if is_fatal(db_state):
            return None
        ensure_full_sync_request(layout, db_state, clock)
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"launch_post_tool_use failed: {exc!r}")
        return None


def launch_session_start(
    config: AppConfig, *, reasons: Sequence[str] = ("session_start",), spawner: Spawner | None = None,
    clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """Spec 6.9 steps 1-2: make sure a pending request covers a full-scope reconcile (create
    one unless requests/pending/ already holds a covering request; one a writer is processing
    does not count, so a new signal is never lost); wake a worker if the index is usable and
    the full-sync track is past its backoff. On a fatal index the request waits for the
    repair, and nobody is woken. Two SessionStarts racing may both create one: harmless, the
    writer merges them."""
    layout = StateLayout.for_config(config)
    try:
        layout.ensure_dirs()
        if not pending_request_covers(layout, "reconcile"):
            create_request(layout, operation="reconcile", scope="all", sources=(), reasons=tuple(reasons), clock=clock)
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"launch_session_start failed: {exc!r}")
        return None


def wake_if_pending(
    config: AppConfig, *, spawner: Spawner | None = None, clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """For UserPromptSubmit (spec 7.6): writes no marker or request, only wakes a worker when
    pending work is due."""
    layout = StateLayout.for_config(config)
    try:
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"wake_if_pending failed: {exc!r}")
        return None
```

`cli.py`（`--ignore-backoff`、`_exit_code`、`_payload`、`_run_sync_command` 改走 coordinator）：

```diff
diff --git a/src/agent_context/cli.py b/src/agent_context/cli.py
--- a/src/agent_context/cli.py
+++ b/src/agent_context/cli.py
@@ -9,7 +9,6 @@ at a nonexistent path; such installs must always pass --config-dir explicitly.
 from __future__ import annotations
 
 import argparse
-import dataclasses
 import json
 import math
 import sys
@@ -18,7 +17,7 @@ from pathlib import Path
 from typing import TYPE_CHECKING
 
 if TYPE_CHECKING:
-    from agent_context.store.sync import RunResult
+    from agent_context.runtime.coordinator import CoordinatorResult
 
 
 def _default_config_dir() -> Path:
@@ -47,9 +46,11 @@ def build_parser() -> argparse.ArgumentParser:
 
     rebuild_parser = subparsers.add_parser("rebuild", help="Full index rebuild (spec 5.5)")
     _add_sync_common_arguments(rebuild_parser)
+    _add_ignore_backoff_argument(rebuild_parser)
 
     reconcile_parser = subparsers.add_parser("reconcile", help="Enumerate sources and apply differences (spec 6.5)")
     _add_sync_common_arguments(reconcile_parser)
+    _add_ignore_backoff_argument(reconcile_parser)
     reconcile_parser.add_argument("--source", action="append", default=None, metavar="ID", help="Limit to this source_root_id; repeatable")
 
     index_parser = subparsers.add_parser("index", help="Incrementally update specific paths (spec 6.2)")
@@ -92,6 +93,13 @@ def _add_sync_common_arguments(parser: argparse.ArgumentParser) -> None:
     parser.add_argument("--wait", type=_wait_seconds, default=0.0, metavar="N", help="Wait up to N seconds for the writer lock (default: do not wait)")
 
 
+def _add_ignore_backoff_argument(parser: argparse.ArgumentParser) -> None:
+    parser.add_argument(
+        "--ignore-backoff", action="store_true",
+        help="Run even if the full-sync track (and the marker stage of the same run) is inside its retry backoff (spec 6.8)",
+    )
+
+
 def _run_inventory_command(args: argparse.Namespace) -> int:
     from agent_context.config.loader import load_config
     from agent_context.inventory import report_to_json, report_to_markdown, run_inventory
@@ -110,31 +118,72 @@ def _run_inventory_command(args: argparse.Namespace) -> int:
     return 1 if has_enumeration_error or report.slug_index_errors else 0
 
 
-def _sync_exit_code(result: "RunResult") -> int:
-    if result.reason_code == "identity_collision":
+def _exit_code(outcome: str, reason_code: str | None) -> int:
+    if reason_code == "identity_collision":
         return 3
-    if result.reason_code == "config_error":
+    if reason_code == "config_error":
         return 2
-    if result.outcome in ("partial", "failed"):
+    if outcome in ("partial", "failed"):
         return 1
     return 0
 
 
+def _payload(result: "CoordinatorResult") -> dict[str, object]:
+    """One JSON object per run. The RunResult fields keep their Plan 2a meaning (sums over the
+    stages that ran); the last four are the runtime's and are always present."""
+    stages = [stage for stage in (result.full_sync, result.incremental) if stage is not None]
+    generations = [stage.index_generation for stage in (result.incremental, result.full_sync) if stage is not None and stage.index_generation is not None]
+    return {
+        "outcome": result.outcome,
+        "reason_code": result.reason_code,
+        "documents_written": sum(stage.documents_written for stage in stages),
+        "documents_deleted": sum(stage.documents_deleted for stage in stages),
+        "ingest_errors": sum(stage.ingest_errors for stage in stages),
+        "failed_sources": sorted({source for stage in stages for source in stage.failed_sources}),
+        "clean": result.full_sync.clean if result.full_sync is not None else False,
+        "index_generation": generations[0] if generations else None,
+        "message": result.message,
+        "processed": [list(identity) for identity in result.incremental.processed] if result.incremental is not None else [],
+        "skipped_sources": sorted({source for stage in stages for source in stage.skipped_sources}),
+        "next_retry_after": result.next_retry_after.isoformat() if result.next_retry_after is not None else None,
+        "launch": result.launch,
+        "status_write_failed": result.status_write_failed,
+        "disposition_failed": result.disposition_failed,
+    }
+
+
 def _run_sync_command(args: argparse.Namespace) -> int:
     from agent_context.config.loader import load_config
-    from agent_context.store import sync
+    from agent_context.runtime import coordinator
+    from agent_context.runtime.launch import record_paths
+    from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout
+    from agent_context.runtime.worker import spawn_detached
 
     config = load_config(args.config_dir, args.local_config)
+    layout = StateLayout.for_config(config)
+    spawner = spawn_detached(("--config-dir", str(args.config_dir), "--local-config", str(args.local_config)), layout)
+
     if args.command == "rebuild":
-        result = sync.rebuild(config, wait_seconds=args.wait)
+        request = coordinator.RunRequest("manual_rebuild", ignore_backoff=args.ignore_backoff, wait_seconds=args.wait)
     elif args.command == "reconcile":
-        result = sync.reconcile(config, sources=args.source, wait_seconds=args.wait)
+        sources = tuple(args.source) if args.source else None
+        request = coordinator.RunRequest(
+            "manual_reconcile", sources=sources, ignore_backoff=args.ignore_backoff, wait_seconds=args.wait,
+        )
     else:
+        request = coordinator.RunRequest("manual_index", wait_seconds=args.wait)
         cwd = args.cwd if args.cwd is not None else Path.cwd()
-        result = sync.index_paths(config, args.paths, cwd=cwd, wait_seconds=args.wait)
-
-    print(json.dumps(dataclasses.asdict(result), sort_keys=True))
-    return _sync_exit_code(result)
+        try:
+            layout.ensure_dirs()
+            record_paths(config, layout, args.paths, cwd=cwd, reason="manual_index", tool=None, clock=SYSTEM_CLOCK)
+        except OSError as exc:
+            result = coordinator.CoordinatorResult("failed", "state_io_failed", None, None, None, None, None, False, str(exc))
+            print(json.dumps(_payload(result), sort_keys=True))
+            return _exit_code(result.outcome, result.reason_code)
+
+    result = coordinator.run_writer(config, request, spawner=spawner)
+    print(json.dumps(_payload(result), sort_keys=True))
+    return _exit_code(result.outcome, result.reason_code)
 
 
 def main(argv: Sequence[str] | None = None) -> int:
```

- [ ] **Step 4：執行測試**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime tests/test_cli.py tests/test_cli_sync.py -q -W error
```

預期：`721 passed`（本 Task 新增 `test_launch.py` 87 個、`test_launch_import_weight.py` 1 個、`test_cli_runtime.py` 25 個；`test_cli_sync.py` 多 4 個：exit code 表三列與 `test_cli_reconcile_unknown_source_without_an_index_exits_2_and_leaves_no_request`）。

- [ ] **Step 5：全套測試**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1527 passed`。

- [ ] **Step 6：commit**

```bash
git add src/agent_context/runtime/launch.py src/agent_context/cli.py tests/runtime/test_launch.py tests/runtime/test_launch_import_weight.py tests/runtime/test_cli_runtime.py tests/test_cli_sync.py
git commit -m "Route the CLI through the coordinator and add the launchers" -m "reconcile, rebuild and index now run under run_writer; hooks get launch_post_tool_use, launch_session_start and wake_if_pending, which only write markers or requests and wake one worker. test_cli_sync changes: reconcile on a missing index is now the first build (spec 6.3); an unusable index file is deferred, not failed (C16/C22); the seams moved from sync.* to coordinator.*; a no-spawn fixture keeps the CLI from starting real workers."
```

---

### Task 9：fault oracle 補欄與並行／crash 整合測試

**Files:**
- Modify: `tests/store/test_sync_fault_oracle.py`（Plan 2a 的 fault oracle，以 `grep -rln "fault oracle" tests/` 找到）、`tests/runtime/conftest.py`（子程序用的 `CHILD_PRELUDE`、`start_child`、`finish_child`、`wait_for_file`）
- Create: `tests/runtime/test_concurrency.py`、`tests/runtime/test_crash_matrix.py`
- 沒有 `src/` 變更：這一組是整合測試，驗收 Task 6–8 已經實作的協定；Step 2 預期直接全綠，Step 3 以變異檢查證明它們會抓到錯誤。

**內容與設計要點：**
- **fault oracle**：每一列除了原本的 `RunResult` 斷言，再透過 `run_writer` 重跑一次，斷言 spec 8.3 的另外三欄——request（`deleted`／`pending` 且 operation 不變／`absent`，marker 是否放回 `dirty/`）、`full_sync` 與 `incremental` 的 `consecutive_failures`、observed state 與原因——並確認 `processing/` 為空、DB 的資料斷言（`check`）同樣成立。`newer_schema_fails_closed` 在 coordinator 同樣是 `failed`／`schema_newer`（C22＋C16 R4：核心不執行，request 原封不動，`full_sync` 記一次失敗），observed state 為 `unavailable`／`schema_newer`。「`rebuild` 失敗後自動重試」的重試部分在 `test_concurrency.py`；三個「writer 被終止」的列在 `test_crash_matrix.py`，以真實 `SIGKILL`。
- **子程序的撰寫方式**（C18）：`CHILD_PRELUDE` 提供 `kill_after(module, name, when)`——在子程序內把 durable boundary 函式包一層，原函式完成後對自己送 `SIGKILL`；`src/` 沒有任何 kill hook，也不讀環境變數終止自己。ordering 一律用 ready-file／go-file：子程序寫 `ready-<name>`，等父程序建立 `go`；其餘「卡在某個點」用 `entered-*`／`release` 檔案。子程序一律使用固定 clock（`T0`），token 與 heartbeat 的新舊由測試決定，與機器快慢無關。
- **crash matrix — launcher**：`write_marker` 後（request 前）、`create_request` 後（token 前）、token 寫入後（spawn 前）；DB `missing` 三個點、DB `ok` 兩個點（沒有 request 步驟）。每個點之後：`wake_if_pending` 必須讓有人負責（token 殘留的情況是 `already_pending`，要等 `stale_seconds` 後才會重新啟動，測試以注入 clock 固定這個上限），再跑一次 `run_writer`，斷言 pending 為空、`canonical_dump()` 與另建的 rebuild 相同、spawner 只被呼叫一次。
- **crash matrix — writer**：`claim` 後、initial `running` status 後、核心回傳後（DB 已 commit、final status 前）、final status 後（處置前）、`apply_dispositions` 後。每個點檢查被終止當下的磁碟狀態與 reader 的觀察（`running` → 時間往後 120 秒後是 `failed`／`stale_worker`，final status 之後是 `requested` 而不是 `running`／`stale_worker`；reader 不得改動任何協定狀態檔），再 `wake_if_pending` ＋ `run_writer`，斷言最終結果同上。
- **並行**：兩個 hook 同時、同一檔案的兩個 hook、兩個 `SessionStart`、六種觸發點同時（只啟動一個 worker）；兩個程序同時認領 40 個 marker（每個只被認領一次）；兩個手動 `index` 同時；writer 執行期間新出現的 request 與 marker（request 不被刪除、釋放後被喚醒一次）；C12 交接時序；request 合併（`rebuild` 優先、DB 不存在走首次建置、`rebuild` 失敗後重試仍是 `rebuild`、source 範圍的執行不消耗 `scope: all` 的 request、手動 `reconcile` 不消耗 `rebuild` request）。
- **C12 交接時序**（focus 3(b)）怎麼固定：父程序先建立 token T；子程序 W（writer）在 `index_marker_paths_locked` 內卡住並持有 lock；等待中的子程序 X 帶著 T，它的 `WriterLock` 被換成「收到 `x-proceed` 才宣告等待逾時」的替身；父程序在 W 認領之後才寫入新 marker，放行 W。W 釋放 lock 後重新檢查，看到活著的 T，回報 `already_pending`、沒有 spawn；之後父程序才放行 X：X 刪除 T、重新檢查、啟動新的 worker T2。斷言新 token 是 T2 且只有 X 的 spawner 被呼叫一次——如果 X 逾時後不重新檢查，這份工作就沒有人負責。

**測試對照（骨架 → 測試）：**
- fault oracle 補欄 → `test_fault_oracle_through_the_coordinator[...]`（12 列）。
- launcher kill point → `test_a_launcher_killed_between_two_durable_steps_never_leaves_work_without_an_owner[...]`（5 個）；writer kill point → `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[...]`（5 個）。
- 兩個 launcher 同時 → `test_two_hooks_firing_together_...`、`test_two_hooks_for_the_same_file_...`；marker 認領競爭 → `test_two_markers_claimed_by_two_processes_at_once_...`；兩個 launcher 同時建立 request → `test_two_session_starts_together_...`；writer 執行期間新建的 request 與 marker → `test_work_that_appears_while_a_writer_runs_...`；部分 source 的執行不清除 `scope: all` → `test_a_run_limited_to_some_sources_does_not_consume_a_request_for_everything`；C12 交接 → `test_a_writer_that_released_just_before_a_waiting_worker_gives_up_...`；只啟動一個 worker → `test_many_different_triggers_at_once_start_a_single_worker`；request 合併與重試 → 最後五個測試；失敗 track 在 Task 6。

- [ ] **Step 1：寫測試**

`tests/runtime/conftest.py` 加入子程序共用設施：

```diff
diff --git a/tests/runtime/conftest.py b/tests/runtime/conftest.py
--- a/tests/runtime/conftest.py
+++ b/tests/runtime/conftest.py
@@ -4,7 +4,10 @@ from __future__ import annotations
 
 import hashlib
 import os
+import signal
 import sqlite3
+import subprocess
+import sys
 import time
 from collections.abc import Callable
 from dataclasses import dataclass
@@ -253,3 +256,100 @@ def put_marker(clock: "FakeClock") -> Callable[[StateLayout, Path], None]:
 
     return put
 
+
+# Source text prepended to every subprocess script of the concurrency and crash tests. Kill
+# points are injected HERE, by wrapping a durable boundary inside the child; src/ has no hook
+# for it (C18). All clocks in children are fixed, so token and heartbeat ages are decided by
+# the test, not by how long a loaded machine takes.
+CHILD_PRELUDE = r"""
+import json, os, signal, sys, time
+from datetime import datetime, timezone
+from pathlib import Path
+
+from agent_context.config.loader import load_config
+
+T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
+
+
+class FixedClock:
+    def now(self):
+        return T0
+
+
+def wait_for(path, timeout=120):
+    deadline = time.monotonic() + timeout
+    while not Path(path).exists():
+        if time.monotonic() > deadline:
+            raise SystemExit("timed out waiting for " + str(path))
+        time.sleep(0.01)
+
+
+def touch(path):
+    Path(path).write_text("1")
+
+
+def rendezvous(directory, name):
+    # Every child announces itself, then waits for the parent's go-file: a start line, not a sleep.
+    touch(Path(directory) / ("ready-" + name))
+    wait_for(Path(directory) / "go")
+
+
+def kill_after(module, name, when=lambda *args, **kwargs: True):
+    real = getattr(module, name)
+
+    def wrapper(*args, **kwargs):
+        result = real(*args, **kwargs)
+        if when(*args, **kwargs):
+            os.kill(os.getpid(), signal.SIGKILL)
+        return result
+
+    setattr(module, name, wrapper)
+
+
+class FileSpawner:
+    def __init__(self, path):
+        self.path = path
+
+    def __call__(self, token_id):
+        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
+        os.write(fd, (token_id + "\n").encode())
+        os.close(fd)
+"""
+
+
+@pytest.fixture
+def start_child(child_env: dict[str, str]):
+    """Starts `python -c PRELUDE+body args...` with captured text pipes."""
+
+    def start(body: str, *args: object) -> subprocess.Popen:
+        return subprocess.Popen(
+            [sys.executable, "-c", CHILD_PRELUDE + body, *map(str, args)], env=child_env,
+            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
+        )
+
+    return start
+
+
+@pytest.fixture
+def finish_child():
+    def finish(proc: subprocess.Popen, *, killed: bool = False, timeout: float = 180) -> str:
+        stdout, stderr = proc.communicate(timeout=timeout)
+        if killed:
+            assert proc.returncode == -signal.SIGKILL, f"expected SIGKILL, got {proc.returncode}: {stderr}"
+        else:
+            assert proc.returncode == 0, stderr
+        return stdout
+
+    return finish
+
+
+@pytest.fixture
+def wait_for_file():
+    def wait(path: Path, timeout: float = 120) -> None:
+        deadline = time.monotonic() + timeout
+        while not Path(path).exists():
+            if time.monotonic() > deadline:
+                raise AssertionError(f"timed out waiting for {path}")
+            time.sleep(0.01)
+
+    return wait
```

fault oracle 補欄：

```diff
diff --git a/tests/store/test_sync_fault_oracle.py b/tests/store/test_sync_fault_oracle.py
--- a/tests/store/test_sync_fault_oracle.py
+++ b/tests/store/test_sync_fault_oracle.py
@@ -1,7 +1,11 @@
-"""Table-driven fault oracle (spec 8.3, restricted to the sync rows -- request/marker/
-wake-token/status-file columns belong to Plan 2b). Every row declares the
-expected RunResult (outcome, reason_code, clean), whether a new index generation was
-published, and a data assertion over the DB before/after the faulty run.
+"""Table-driven fault oracle (spec 8.3). Every row declares the expected RunResult (outcome,
+reason_code, clean), whether a new index generation was published, and a data assertion over
+the DB before/after the faulty run.
+
+Plan 2b adds the other columns of the spec table: each row is run a second time through the
+coordinator (run_writer, the path the CLI and the detached worker take) and also declares what
+becomes of the request or marker, how far consecutive_failures moves, and the observed state.
+The three "writer killed" rows need a real SIGKILL and live in tests/runtime/test_crash_matrix.py.
 """
 from __future__ import annotations
 
@@ -9,9 +13,11 @@ import shutil
 import sqlite3
 from collections.abc import Callable
 from dataclasses import dataclass
+from datetime import datetime, timezone
 from pathlib import Path
 
 import pytest
+import yaml
 
 from agent_context.config.models import (
     AppConfig,
@@ -24,6 +30,12 @@ from agent_context.config.models import (
     WakeSettings,
 )
 from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
+from agent_context.ownership.slug import canonical_path
+from agent_context.runtime.coordinator import RunRequest, run_writer
+from agent_context.runtime.observe import observe
+from agent_context.runtime.pending import new_marker, write_marker
+from agent_context.runtime.statefiles import StateLayout
+from agent_context.runtime.status import read_status
 from agent_context.store import schema, sync
 from agent_context.store.dump import canonical_dump
 
@@ -84,6 +96,10 @@ class _Prepared:
     config: AppConfig
     act: Callable[[], sync.RunResult]
     check: Callable[[_Snapshot | None, _Snapshot | None], None]
+    request: RunRequest | None = None
+    """The same fault, run through the coordinator."""
+    markers: tuple[Path, ...] = ()
+    """Paths a hook would have left markers for before the coordinator run (manual index)."""
 
 
 @dataclass(frozen=True)
@@ -96,6 +112,17 @@ class _Fault:
     published: bool
     """True iff the run must leave a NEW index generation visible to readers: for an
     existing DB, meta.index_generation grew; for a first build, the DB file now exists."""
+    request: str
+    """What is left of the manual request after the coordinator run: `deleted`, `pending`
+    (put back, same operation) or `absent` (the row has no request, e.g. manual index)."""
+    full_failures: int
+    incremental_failures: int
+    observed: tuple[str, str | None]
+    """(observed state, reason) of spec 6.7 after the run."""
+    writer: tuple[str, str | None] | None = None
+    """(outcome, reason_code) of the coordinator when it differs from the sync-level RunResult."""
+    marker: str = "none"
+    """`restored` when a marker must be back in dirty/ after the run."""
 
 
 def _approved_root(tmp_path, source_root_id="approved-memory", dirname="approved", required=True):
@@ -132,7 +159,7 @@ def _prepare_root_enumeration_failure(tmp_path, gitutil, monkeypatch):
         assert ("second", "s.md") in paths  # the failed root's old data is kept
         assert ("approved-memory", "b.md") in paths  # the healthy root still updates
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_single_document_parse_failure(tmp_path, gitutil, monkeypatch):
@@ -145,7 +172,7 @@ def _prepare_single_document_parse_failure(tmp_path, gitutil, monkeypatch):
         assert after.dump["documents"] == []  # the stale good version is removed
         assert [e["relative_path"] for e in after.dump["ingest_errors"]] == ["a.md"]
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_reconcile_write_transaction_failure(tmp_path, gitutil, monkeypatch):
@@ -162,7 +189,7 @@ def _prepare_reconcile_write_transaction_failure(tmp_path, gitutil, monkeypatch)
     def check(before, after):
         assert after.dump == before.dump  # rolled back: the old version is untouched
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_rebuild_existing_db_not_clean(tmp_path, gitutil, monkeypatch):
@@ -175,7 +202,7 @@ def _prepare_rebuild_existing_db_not_clean(tmp_path, gitutil, monkeypatch):
         assert after.dump == before.dump
         assert after.meta == before.meta
 
-    return _Prepared(config, lambda: sync.rebuild(config), check)
+    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))
 
 
 def _prepare_first_build_required_root_failure(tmp_path, gitutil, monkeypatch):
@@ -186,7 +213,7 @@ def _prepare_first_build_required_root_failure(tmp_path, gitutil, monkeypatch):
         leftovers = [p.name for p in config.local.state_dir.iterdir() if ".build-" in p.name] if config.local.state_dir.exists() else []
         assert leftovers == []
 
-    return _Prepared(config, lambda: sync.rebuild(config), check)
+    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))
 
 
 def _prepare_first_build_single_document_error(tmp_path, gitutil, monkeypatch):
@@ -199,7 +226,7 @@ def _prepare_first_build_single_document_error(tmp_path, gitutil, monkeypatch):
         assert after.meta["last_clean_generation"] == after.meta["index_generation"]
         assert len(after.dump["ingest_errors"]) == 1
 
-    return _Prepared(config, lambda: sync.rebuild(config), check)
+    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))
 
 
 def _prepare_index_paths_transaction_failure(tmp_path, gitutil, monkeypatch):
@@ -216,7 +243,10 @@ def _prepare_index_paths_transaction_failure(tmp_path, gitutil, monkeypatch):
     def check(before, after):
         assert after.dump == before.dump
 
-    return _Prepared(config, lambda: sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path), check)
+    return _Prepared(
+        config, lambda: sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path), check,
+        RunRequest("manual_index"), (canonical_path(tmp_path / "approved" / "a.md", strict=False),),
+    )
 
 
 def _prepare_repo_becomes_git_error(tmp_path, gitutil, monkeypatch):
@@ -229,7 +259,7 @@ def _prepare_repo_becomes_git_error(tmp_path, gitutil, monkeypatch):
         assert {r["source_root_id"] for r in before.dump["source_roots"]} <= {r["source_root_id"] for r in after.dump["source_roots"]}
         assert {r["repo_identity"] for r in before.dump["repos"]} <= {r["repo_identity"] for r in after.dump["repos"]}
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_repo_vanishes_with_incomplete_discovery(tmp_path, gitutil, monkeypatch):
@@ -249,7 +279,7 @@ def _prepare_repo_vanishes_with_incomplete_discovery(tmp_path, gitutil, monkeypa
         assert all(row in after.dump["source_roots"] for row in before.dump["source_roots"])
         assert after.dump["repos"] == before.dump["repos"]
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_repo_vanishes_cleanly(tmp_path, gitutil, monkeypatch):
@@ -263,7 +293,7 @@ def _prepare_repo_vanishes_cleanly(tmp_path, gitutil, monkeypatch):
         assert after.dump["source_roots"] == []
         assert after.dump["repos"] == []
 
-    return _Prepared(config, lambda: sync.reconcile(config), check)
+    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))
 
 
 def _prepare_older_schema_recovers_through_rebuild(tmp_path, gitutil, monkeypatch):
@@ -277,7 +307,7 @@ def _prepare_older_schema_recovers_through_rebuild(tmp_path, gitutil, monkeypatc
         assert after.meta["schema_version"] == schema.SCHEMA_VERSION
         assert [d["relative_path"] for d in after.dump["documents"]] == ["a.md"]
 
-    return _Prepared(config, lambda: sync.rebuild(config), check)
+    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))
 
 
 def _prepare_newer_schema_fails_closed(tmp_path, gitutil, monkeypatch):
@@ -295,22 +325,36 @@ def _prepare_newer_schema_fails_closed(tmp_path, gitutil, monkeypatch):
         finally:
             raw.close()
 
-    return _Prepared(config, lambda: sync.rebuild(config), check)
+    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))
 
 
 _FAULTS = (
-    _Fault("root_enumeration_failure_reconcile", _prepare_root_enumeration_failure, "partial", None, False, True),
-    _Fault("single_document_parse_failure", _prepare_single_document_parse_failure, "completed_with_errors", None, True, True),
-    _Fault("reconcile_write_transaction_failure", _prepare_reconcile_write_transaction_failure, "failed", "transaction_failed", False, False),
-    _Fault("rebuild_existing_db_not_clean", _prepare_rebuild_existing_db_not_clean, "failed", "incomplete_run", False, False),
-    _Fault("first_build_required_root_failure", _prepare_first_build_required_root_failure, "failed", "incomplete_run", False, False),
-    _Fault("first_build_single_document_error", _prepare_first_build_single_document_error, "completed_with_errors", None, True, True),
-    _Fault("index_paths_transaction_failure", _prepare_index_paths_transaction_failure, "failed", "transaction_failed", False, False),
-    _Fault("repo_becomes_git_error", _prepare_repo_becomes_git_error, "partial", None, False, False),
-    _Fault("repo_vanishes_with_incomplete_discovery", _prepare_repo_vanishes_with_incomplete_discovery, "partial", None, False, False),
-    _Fault("repo_vanishes_cleanly", _prepare_repo_vanishes_cleanly, "succeeded", None, True, True),
-    _Fault("older_schema_recovers_through_rebuild", _prepare_older_schema_recovers_through_rebuild, "succeeded", None, True, True),
-    _Fault("newer_schema_fails_closed", _prepare_newer_schema_fails_closed, "failed", "schema_newer", False, False),
+    _Fault("root_enumeration_failure_reconcile", _prepare_root_enumeration_failure, "partial", None, False, True,
+           "pending", 1, 0, ("failed", "full_sync_failed")),
+    _Fault("single_document_parse_failure", _prepare_single_document_parse_failure, "completed_with_errors", None, True, True,
+           "deleted", 0, 0, ("clean", None)),
+    _Fault("reconcile_write_transaction_failure", _prepare_reconcile_write_transaction_failure, "failed", "transaction_failed", False, False,
+           "pending", 1, 0, ("failed", "full_sync_failed")),
+    _Fault("rebuild_existing_db_not_clean", _prepare_rebuild_existing_db_not_clean, "failed", "incomplete_run", False, False,
+           "pending", 1, 0, ("failed", "full_sync_failed")),
+    _Fault("first_build_required_root_failure", _prepare_first_build_required_root_failure, "failed", "incomplete_run", False, False,
+           "pending", 1, 0, ("unavailable", "no_index")),
+    _Fault("first_build_single_document_error", _prepare_first_build_single_document_error, "completed_with_errors", None, True, True,
+           "deleted", 0, 0, ("clean", None)),
+    _Fault("index_paths_transaction_failure", _prepare_index_paths_transaction_failure, "failed", "transaction_failed", False, False,
+           "absent", 0, 1, ("failed", "incremental_failed"), marker="restored"),
+    _Fault("repo_becomes_git_error", _prepare_repo_becomes_git_error, "partial", None, False, False,
+           "pending", 1, 0, ("failed", "full_sync_failed")),
+    _Fault("repo_vanishes_with_incomplete_discovery", _prepare_repo_vanishes_with_incomplete_discovery, "partial", None, False, False,
+           "pending", 1, 0, ("failed", "full_sync_failed")),
+    _Fault("repo_vanishes_cleanly", _prepare_repo_vanishes_cleanly, "succeeded", None, True, True,
+           "deleted", 0, 0, ("clean", None)),
+    _Fault("older_schema_recovers_through_rebuild", _prepare_older_schema_recovers_through_rebuild, "succeeded", None, True, True,
+           "deleted", 0, 0, ("clean", None)),
+    # The coordinator never runs the core on a newer index (C22): the request stays untouched and
+    # the attempt is charged to full_sync once; the outcome is the same failed/schema_newer (C16 R4).
+    _Fault("newer_schema_fails_closed", _prepare_newer_schema_fails_closed, "failed", "schema_newer", False, False,
+           "pending", 1, 0, ("unavailable", "schema_newer")),
 )
 
 
@@ -330,3 +374,46 @@ def test_fault_oracle(fault, tmp_path, gitutil, monkeypatch):
     elif after is not None and after.meta["schema_version"] == before.meta["schema_version"]:
         assert (after.meta["index_generation"] > before.meta["index_generation"]) is fault.published
     prepared.check(before, after)
+
+
+class _Clock:
+    def now(self) -> datetime:
+        return datetime(2026, 10, 8, tzinfo=timezone.utc)
+
+
+def _pending_requests(layout: StateLayout) -> list[dict]:
+    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(layout.requests_pending_dir.iterdir())]
+
+
+@pytest.mark.parametrize("fault", _FAULTS, ids=lambda fault: fault.name)
+def test_fault_oracle_through_the_coordinator(fault, tmp_path, gitutil, monkeypatch):
+    prepared = fault.prepare(tmp_path, gitutil, monkeypatch)
+    config, clock, spawned = prepared.config, _Clock(), []
+    layout = StateLayout.for_config(config)
+    layout.ensure_dirs()
+    for path in prepared.markers:
+        write_marker(layout, new_marker(path, reason="test", tool=None, clock=clock))
+    before = _snapshot(config.local.db_path)
+
+    result = run_writer(config, prepared.request, spawner=spawned.append, clock=clock)
+    after = _snapshot(config.local.db_path)
+
+    assert (result.outcome, result.reason_code) == (fault.writer or (fault.outcome, fault.reason_code))
+    status = read_status(layout)
+    assert status.full_sync.consecutive_failures == fault.full_failures
+    assert status.incremental.consecutive_failures == fault.incremental_failures
+    requests = _pending_requests(layout)
+    if fault.request == "pending":
+        assert [request["operation"] for request in requests] == ["rebuild" if prepared.request.kind == "manual_rebuild" else "reconcile"]
+    else:
+        assert requests == []
+    assert [path.name for path in layout.dirty_dir.iterdir()] != [] if fault.marker == "restored" else not any(layout.dirty_dir.iterdir())
+    assert list(layout.processing_dir.iterdir()) == []
+    observation = observe(config, layout, clock=clock)
+    assert (observation.state, observation.reason) == fault.observed
+    if before is None:
+        assert (after is not None) is fault.published
+    elif after is not None and after.meta["schema_version"] == before.meta["schema_version"]:
+        assert (after.meta["index_generation"] > before.meta["index_generation"]) is fault.published
+    prepared.check(before, after)
+    assert spawned == []
```

建立 `tests/runtime/test_crash_matrix.py`：

```python
"""Real SIGKILLs at the durable boundaries of a launcher and of a writer (C18), then the
recovery path: a wake-up and a worker run must leave nothing pending and an index equal to a
fresh rebuild, with a bounded number of workers started. Kill points are injected by wrapping a
function INSIDE the child; src/ contains no kill hook."""
from dataclasses import replace

import pytest

from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import read_status
from agent_context.runtime.wake import read_token
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

LAUNCH_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
point = sys.argv[3]
from agent_context.runtime import launch, trigger, wake

if point == "after_marker":
    kill_after(launch, "write_marker")
elif point == "after_request":
    kill_after(trigger, "create_request")
elif point == "after_token":
    kill_after(wake, "atomic_write_json")
launch.launch_post_tool_use(
    config, [Path(sys.argv[4])], cwd=Path(sys.argv[5]), tool="Edit", spawner=FileSpawner(sys.argv[6]), clock=FixedClock(),
)
"""

WRITER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
point = sys.argv[3]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer

if point == "after_claim":
    kill_after(coordinator, "claim")
elif point == "after_running_status":
    kill_after(coordinator, "write_status", when=lambda layout, status: status.state == "running")
elif point == "after_core":
    kill_after(coordinator, "reconcile_locked")
elif point == "after_final_status":
    kill_after(coordinator, "write_status", when=lambda layout, status: status.state == "idle")
elif point == "after_dispositions":
    kill_after(coordinator, "apply_dispositions")
run_writer(config, RunRequest("worker"), spawner=lambda token_id: None, clock=FixedClock())
"""


def _dump(db_path):
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _reference_dump(project, tmp_path):
    config = project.load()
    reference = replace(config, local=replace(config.local, state_dir=tmp_path / "reference", db_path=tmp_path / "reference" / "index.db"))
    assert sync.rebuild(reference).outcome == "succeeded"
    return _dump(reference.local.db_path)


def _state_files(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _assert_nothing_pending(project):
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _state_files(project) == {"dirty": [], "requests": [], "processing": []}


# --- launcher ---------------------------------------------------------------------------------------

LAUNCHER_POINTS = [
    ("missing", "after_marker"), ("missing", "after_request"), ("missing", "after_token"),
    ("ok", "after_marker"), ("ok", "after_token"),
]


@pytest.mark.parametrize(("db", "point"), LAUNCHER_POINTS)
def test_a_launcher_killed_between_two_durable_steps_never_leaves_work_without_an_owner(
    project, spawner, clock, start_child, finish_child, tmp_path, db, point,
):
    project.write_doc("a.md")
    if db == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
        project.write_doc("a.md", "Edited.\n")
    project.layout.ensure_dirs()
    spawn_log = tmp_path / "child-spawns.log"

    proc = start_child(LAUNCH_CHILD, project.config_dir, project.local_config, point, project.approved / "a.md", project.root, spawn_log)
    finish_child(proc, killed=True)

    files = _state_files(project)
    assert len(files["dirty"]) == 1
    assert len(files["requests"]) == (1 if db == "missing" and point != "after_marker" else 0)
    assert (read_token(project.layout) is not None) == (point == "after_token")
    assert not spawn_log.exists()

    config = project.load()
    launched = wake_if_pending(config, spawner=spawner, clock=clock)
    if point == "after_token":
        # The dead launcher's token still says "a worker is coming": bounded by wake.stale_seconds.
        assert launched == "already_pending" and spawner.calls == []
        clock.advance(config.local.wake.stale_seconds + 1)
        launched = wake_if_pending(config, spawner=spawner, clock=clock)
    assert launched == "spawned" and len(spawner.calls) == 1

    result = run_writer(config, RunRequest("worker", token_id=spawner.calls[0]), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    _assert_nothing_pending(project)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert len(spawner.calls) == 1 and read_token(project.layout) is None


# --- writer: the three 8.3 rows and the two boundaries around them --------------------------------------

WRITER_POINTS = {
    # point: (status.state right after the kill, files left in processing/, observed at once, observed once the heartbeat is stale)
    "after_claim": (None, 2, ("requested", "reconcile_request"), ("requested", "reconcile_request")),
    "after_running_status": ("running", 2, ("running", None), ("failed", "stale_worker")),
    "after_core": ("running", 2, ("running", None), ("failed", "stale_worker")),
    "after_final_status": ("idle", 2, ("requested", "reconcile_request"), ("requested", "reconcile_request")),
    "after_dispositions": ("idle", 0, ("clean", None), ("clean", None)),
}


@pytest.mark.parametrize("point", list(WRITER_POINTS))
def test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one(
    project, spawner, clock, put_marker, start_child, finish_child, dir_snapshot, tmp_path, point,
):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))
    state, processing, observed_now, observed_stale = WRITER_POINTS[point]

    proc = start_child(WRITER_CHILD, project.config_dir, project.local_config, point)
    finish_child(proc, killed=True)

    config = project.load()
    assert len(_state_files(project)["processing"]) == processing
    status = read_status(project.layout)
    assert (status.state if status else None) == state
    if point == "after_final_status":
        # Row 11 of spec 8.3: the result is already in the final status, no running/stale_worker is left.
        assert (status.full_sync.last_result, status.full_sync.consecutive_failures) == ("succeeded", 0)
        assert (status.incremental.last_result, status.incremental.consecutive_failures) == ("succeeded", 0)
    if point == "after_core":
        assert "b.md" in [doc["relative_path"] for doc in _dump(project.db_path)["documents"]]

    def protocol_files():
        return {key: value for key, value in dir_snapshot(project.state_dir).items() if not key.startswith("index.db")}

    before = protocol_files()
    observation = observe(config, project.layout, clock=clock)
    assert (observation.state, observation.reason) == observed_now
    clock.advance(120)
    stale = observe(config, project.layout, clock=clock)
    assert (stale.state, stale.reason) == observed_stale
    assert protocol_files() == before, "a reader must not change any state file"

    launched = wake_if_pending(config, spawner=spawner, clock=clock)
    expect_wake = point != "after_dispositions"
    assert launched == ("spawned" if expect_wake else None)
    token = spawner.calls[0] if expect_wake else None

    result = run_writer(config, RunRequest("worker", token_id=token), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    _assert_nothing_pending(project)
    final = read_status(project.layout)
    assert (final.state, final.full_sync.consecutive_failures, final.incremental.consecutive_failures) == ("idle", 0, 0)
    assert observe(config, project.layout, clock=clock).state == "clean"
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert len(spawner.calls) <= 1
```

建立 `tests/runtime/test_concurrency.py`：

```python
"""Spec 8.2 concurrency rows for the marker / request / wake / track protocol. Real
subprocesses; every ordering is fixed by ready-files and go-files, never by sleeping. Children
use a fixed clock, so what counts as a live token or a fresh heartbeat is decided by the test."""
import json
from dataclasses import replace

import yaml

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request, new_marker, pending_summary, write_marker
from agent_context.runtime.status import TrackState, read_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

HOOK_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, name, spawn_log, entry = sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
from agent_context.runtime import launch

rendezvous(directory, name)
spawner = FileSpawner(spawn_log)
if entry == "post_tool_use":
    outcome = launch.launch_post_tool_use(
        config, [Path(sys.argv[7])], cwd=Path(sys.argv[8]), tool="Edit", spawner=spawner, clock=FixedClock(),
    )
elif entry == "session_start":
    outcome = launch.launch_session_start(config, spawner=spawner, clock=FixedClock())
else:
    outcome = launch.wake_if_pending(config, spawner=spawner, clock=FixedClock())
print(outcome)
"""

CLAIM_CHILD = """
from agent_context.runtime.pending import claim, new_run_id
from agent_context.runtime.statefiles import StateLayout

layout = StateLayout(Path(sys.argv[1]))
rendezvous(sys.argv[2], sys.argv[3])
claimed = claim(
    layout, new_run_id(FixedClock()), claim_requests=False, full_scope=True, sources=None, allow_rebuild=False,
    claim_markers=True, unknown=(),
)
print(json.dumps(sorted(item.key for item in claimed.markers)))
"""

BLOCKED_WRITER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, spawn_log, stage = sys.argv[3], sys.argv[4], sys.argv[5]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer

real_reconcile, real_markers = coordinator.reconcile_locked, coordinator.index_marker_paths_locked

def hold(label, real):
    def wrapper(*args, **kwargs):
        touch(Path(directory) / ("entered-" + label))
        wait_for(Path(directory) / "release")
        return real(*args, **kwargs)
    return wrapper

coordinator.reconcile_locked = hold("reconcile", real_reconcile)
coordinator.index_marker_paths_locked = hold("markers", real_markers)
result = run_writer(config, RunRequest("worker"), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "launch": result.launch}))
"""

TIMED_OUT_WORKER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, spawn_log, token_id = sys.argv[3], sys.argv[4], sys.argv[5]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.store.lock import WriterLockBusy

class LockWaitThatTimesOutWhenTold:
    # Stands in for WriterLock(wait_seconds=...) running out of time: the wait "ends" exactly
    # when the parent says so, which is what lets the test place it after the writer's re-check.
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        touch(Path(directory) / "x-waiting")
        wait_for(Path(directory) / "x-proceed")
        raise WriterLockBusy("simulated: the wait for the writer lock ran out")

coordinator.WriterLock = LockWaitThatTimesOutWhenTold
result = run_writer(config, RunRequest("worker", wait_seconds=5, token_id=token_id), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "reason": result.reason_code, "launch": result.launch}))
"""

MANUAL_INDEX_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, name, spawn_log, target = sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import record_paths
from agent_context.runtime.statefiles import StateLayout

layout = StateLayout.for_config(config)
rendezvous(directory, name)
record_paths(config, layout, [Path(target)], cwd=Path(sys.argv[7]), reason="manual_index", tool=None, clock=FixedClock())
result = run_writer(config, RunRequest("manual_index", wait_seconds=60), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "documents": sorted(item[1] for item in (result.incremental.processed if result.incremental else ()))}))
"""

# A launcher that loses the race for wake.lock gives up after guard_wait_ms and reports
# guard_busy. On a loaded machine 50 ms is not a safe margin for a test that counts outcomes.
RACING_LAUNCHERS = {"guard_wait_ms": 10_000}


def _dump(db_path):
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _reference_dump(project, tmp_path):
    config = project.load()
    reference = replace(config, local=replace(config.local, state_dir=tmp_path / "reference", db_path=tmp_path / "reference" / "index.db"))
    assert sync.rebuild(reference).outcome == "succeeded"
    return _dump(reference.local.db_path)


def _lines(path):
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _requests(project):
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(project.layout.requests_pending_dir.iterdir())]


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir())


def _build(project, *names):
    for name in names or ("a.md",):
        project.write_doc(name)
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _release_together(directory, wait_for_file, names):
    for name in names:
        wait_for_file(directory / f"ready-{name}")
    (directory / "go").write_text("1")


# --- hooks racing ----------------------------------------------------------------------------------

def test_two_hooks_firing_together_leave_both_markers_and_start_exactly_one_worker(
    make_project, start_child, finish_child, wait_for_file, tmp_path,
):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project, "a.md", "b.md")
    project.write_doc("a.md", "Edited a.\n")
    project.write_doc("b.md", "Edited b.\n")
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, "post_tool_use", project.approved / name, project.root)
        for name in ("a.md", "b.md")
    ]
    _release_together(directory, wait_for_file, ("a.md", "b.md"))

    outcomes = sorted(finish_child(child).strip() for child in children)

    assert outcomes == ["already_pending", "spawned"]
    assert len(_markers(project)) == 2
    assert _lines(spawn_log) == [read_token(project.layout).token_id]


def test_two_hooks_for_the_same_file_leave_one_marker(make_project, start_child, finish_child, wait_for_file, tmp_path):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, f"p{i}", spawn_log, "post_tool_use", project.approved / "a.md", project.root)
        for i in range(2)
    ]
    _release_together(directory, wait_for_file, ("p0", "p1"))

    for child in children:
        finish_child(child)

    assert len(_markers(project)) == 1 and len(_lines(spawn_log)) == 1


def test_two_session_starts_together_leave_a_covering_request_and_start_one_worker(make_project, start_child, finish_child, wait_for_file, tmp_path):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, f"s{i}", spawn_log, "session_start")
        for i in range(2)
    ]
    _release_together(directory, wait_for_file, ("s0", "s1"))

    outcomes = sorted(finish_child(child).strip() for child in children)

    assert outcomes == ["already_pending", "spawned"]
    # Both may pass the coverage check before either creates; a duplicate is harmless (merged by the writer).
    assert len(_requests(project)) in (1, 2) and len(_lines(spawn_log)) == 1


def test_many_different_triggers_at_once_start_a_single_worker(make_project, start_child, finish_child, wait_for_file, tmp_path, put_marker):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project, "a.md", "b.md")
    project.write_doc("a.md", "Edited a.\n")
    put_marker(project.layout, project.canonical("a.md"))
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    plan = [("hook-a", "post_tool_use", "a.md"), ("hook-b", "post_tool_use", "b.md"), ("start-1", "session_start", None),
            ("start-2", "session_start", None), ("prompt-1", "wake_if_pending", None), ("prompt-2", "wake_if_pending", None)]
    children = []
    for name, entry, target in plan:
        extra = (project.approved / target, project.root) if target else ()
        children.append(start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, entry, *extra))
    _release_together(directory, wait_for_file, [name for name, _, _ in plan])

    outcomes = [finish_child(child).strip() for child in children]

    assert outcomes.count("spawned") == 1
    assert set(outcomes) <= {"spawned", "already_pending"}
    assert _lines(spawn_log) == [read_token(project.layout).token_id]


def test_two_markers_claimed_by_two_processes_at_once_are_claimed_exactly_once(project, start_child, finish_child, wait_for_file, tmp_path, clock):
    project.layout.ensure_dirs()
    keys = []
    for index in range(40):
        marker = new_marker(project.approved / f"doc-{index:02d}.md", reason="test", tool=None, clock=clock)
        write_marker(project.layout, marker)
        keys.append(marker.key)
    directory = tmp_path / "rendezvous"
    directory.mkdir()
    children = [start_child(CLAIM_CHILD, project.state_dir, directory, f"c{i}") for i in range(2)]
    _release_together(directory, wait_for_file, ("c0", "c1"))

    claimed = [json.loads(finish_child(child)) for child in children]

    assert sorted(claimed[0] + claimed[1]) == sorted(keys)
    assert set(claimed[0]).isdisjoint(claimed[1])
    assert _markers(project) == []
    assert len(list(project.layout.processing_dir.iterdir())) == 40


def test_two_manual_index_runs_at_once_both_succeed_and_nothing_is_left(project, start_child, finish_child, wait_for_file, tmp_path):
    _build(project, "a.md")
    project.write_doc("b.md")
    project.write_doc("c.md")
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(MANUAL_INDEX_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, project.approved / name, project.root)
        for name in ("b.md", "c.md")
    ]
    _release_together(directory, wait_for_file, ("b.md", "c.md"))

    results = [json.loads(finish_child(child)) for child in children]

    assert [result["outcome"] for result in results] == ["succeeded", "succeeded"]
    assert sorted(item["relative_path"] for item in _dump(project.db_path)["documents"]) == ["a.md", "b.md", "c.md"]
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert len(_lines(spawn_log)) <= 1


# --- a writer running while the world changes ---------------------------------------------------------

def test_work_that_appears_while_a_writer_runs_survives_and_is_woken_for_after_the_release(
    project, start_child, finish_child, wait_for_file, tmp_path, clock, put_marker, spawner,
):
    _build(project)
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    writer = start_child(BLOCKED_WRITER_CHILD, project.config_dir, project.local_config, directory, spawn_log, "reconcile")
    wait_for_file(directory / "entered-reconcile")

    late_request = create_request(
        project.layout, operation="reconcile", scope="all", sources=(), reasons=("late",), clock=clock,
    )
    put_marker(project.layout, project.canonical("b.md"))
    (directory / "release").write_text("1")
    report = json.loads(finish_child(writer))

    assert report == {"outcome": "succeeded", "launch": "spawned"}
    assert [request["reasons"] for request in _requests(project)] == [["late"]]
    assert _markers(project) != []
    assert _lines(spawn_log) == [read_token(project.layout).token_id]

    result = run_writer(project.load(), RunRequest("worker", token_id=_lines(spawn_log)[0]), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert late_request.request_id not in "".join(path.name for path in project.layout.requests_pending_dir.iterdir())


def test_a_writer_that_released_just_before_a_waiting_worker_gives_up_still_leaves_someone_responsible(
    project, start_child, finish_child, wait_for_file, tmp_path, clock, put_marker, spawner,
):
    """C12 / focus 3(b): the writer's re-check sees the waiting worker's token and starts nobody;
    the worker then gives up. The worker's own re-check after removing its token must pick the
    pending work up."""
    _build(project)
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    put_marker(project.layout, project.canonical("a.md"))
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    old_token = spawner.calls[0]
    directory = tmp_path / "rendezvous"
    directory.mkdir()
    writer_log, worker_log = tmp_path / "writer-spawns.log", tmp_path / "worker-spawns.log"

    writer = start_child(BLOCKED_WRITER_CHILD, project.config_dir, project.local_config, directory, writer_log, "markers")
    wait_for_file(directory / "entered-markers")
    put_marker(project.layout, project.canonical("b.md"))
    waiting = start_child(TIMED_OUT_WORKER_CHILD, project.config_dir, project.local_config, directory, worker_log, old_token)
    wait_for_file(directory / "x-waiting")

    (directory / "release").write_text("1")
    writer_report = json.loads(finish_child(writer))

    assert writer_report == {"outcome": "succeeded", "launch": "already_pending"}
    assert _lines(writer_log) == [] and read_token(project.layout).token_id == old_token

    (directory / "x-proceed").write_text("1")
    worker_report = json.loads(finish_child(waiting))

    assert worker_report == {"outcome": "deferred", "reason": "lock_busy", "launch": "spawned"}
    new_token = read_token(project.layout).token_id
    assert new_token != old_token and _lines(worker_log) == [new_token]

    result = run_writer(project.load(), RunRequest("worker", token_id=new_token), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)


# --- request merging (in process, real cores) ------------------------------------------------------------

class CoreCalls:
    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        real_rebuild, real_reconcile = coordinator.rebuild_locked, coordinator.reconcile_locked

        def rebuild(config, lease, **kwargs):
            self.calls.append("rebuild")
            return real_rebuild(config, lease, **kwargs)

        def reconcile(config, lease, **kwargs):
            self.calls.append("reconcile")
            return real_reconcile(config, lease, **kwargs)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)


def test_a_rebuild_request_wins_over_a_reconcile_request_and_both_are_consumed(project, spawner, clock, monkeypatch):
    _build(project)
    core = CoreCalls(monkeypatch)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and core.calls == ["rebuild"]
    assert _requests(project) == []


def test_without_an_index_any_request_means_the_first_build(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    core = CoreCalls(monkeypatch)
    create_request(project.layout, operation="reconcile", scope="sources", sources=("approved-memory",), reasons=("manual",), clock=clock)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and core.calls == ["rebuild"]
    assert project.db_path.exists() and _requests(project) == []


def test_a_failed_rebuild_is_retried_as_a_rebuild_never_as_a_reconcile(project, spawner, clock, monkeypatch):
    _build(project)
    core = CoreCalls(monkeypatch)
    project.write_doc("a.md", "Edited.\n")
    hidden = project.root / "approved-hidden"
    project.approved.rename(hidden)

    failed = run_writer(project.load(), RunRequest("manual_rebuild"), spawner=spawner, clock=clock)

    assert failed.outcome == "failed" and core.calls == ["rebuild"]
    [request] = _requests(project)
    assert request["operation"] == "rebuild"
    assert read_status(project.layout).full_sync.consecutive_failures == 1

    hidden.rename(project.approved)
    clock.advance(31)
    retried = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert retried.outcome == "succeeded" and core.calls == ["rebuild", "rebuild"]
    assert _requests(project) == []
    assert read_status(project.layout).full_sync == TrackState("succeeded", 0, None, None, None, ())


def test_a_run_limited_to_some_sources_does_not_consume_a_request_for_everything(project, spawner, clock):
    _build(project)
    everything = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)

    result = run_writer(project.load(), RunRequest("manual_reconcile", sources=("approved-memory",)), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    assert [path.name for path in project.layout.requests_pending_dir.iterdir()] == [f"{everything.request_id}.yaml"]
    assert result.launch == "spawned"


def test_a_rebuild_request_is_not_consumed_by_a_manual_reconcile(project, spawner, clock):
    _build(project)
    rebuild = create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    run_writer(project.load(), RunRequest("manual_reconcile"), spawner=spawner, clock=clock)

    assert [path.name for path in project.layout.requests_pending_dir.iterdir()] == [f"{rebuild.request_id}.yaml"]
```

- [ ] **Step 2：執行（預期直接通過）**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py tests/store/test_sync_fault_oracle.py -q -W error
```

預期：`47 passed`（`test_concurrency.py` 13 個、`test_crash_matrix.py` 10 個、fault oracle 由 12 個增為 24 個）。

- [ ] **Step 3：變異檢查（證明這組測試會失敗）**

逐一把下列一行改動套進 `src/`、跑指定的測試、確認失敗，再還原：

| 植入的錯誤 | 檔案 | 失敗的測試 |
|---|---|---|
| 把 `recover_orphans` 換成「什麼都不放回」 | `runtime/coordinator.py` | `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[after_claim]`, `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[after_running_status]`, `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[after_core]` 等 4 個 |
| 先套用處置、再寫 final status | `runtime/coordinator.py` | `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[after_final_status]`, `test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one[after_dispositions]` |
| 逾時的 worker 刪掉 token 後不重新檢查 | `runtime/coordinator.py` | `test_a_writer_that_released_just_before_a_waiting_worker_gives_up_still_leaves_someone_responsible` |
| writer 釋放後不重新檢查 | `runtime/coordinator.py` | `test_work_that_appears_while_a_writer_runs_survives_and_is_woken_for_after_the_release`, `test_a_writer_that_released_just_before_a_waiting_worker_gives_up_still_leaves_someone_responsible`, `test_a_run_limited_to_some_sources_does_not_consume_a_request_for_everything` |
| launcher 不建立 `missing`／`older` 的 request | `runtime/launch.py` | `test_a_launcher_killed_between_two_durable_steps_never_leaves_work_without_an_owner[missing-after_request]`, `test_a_launcher_killed_between_two_durable_steps_never_leaves_work_without_an_owner[missing-after_token]` |
| fatal DB 不記帳 | `runtime/coordinator.py` | `test_fault_oracle_through_the_coordinator[newer_schema_fails_closed]` |
| 手動 `reconcile` 可以認領 `rebuild` request | `runtime/coordinator.py` | `test_a_rebuild_request_is_not_consumed_by_a_manual_reconcile` |
| `rebuild` 優先權被拿掉（只剩 DB 不存在才走 rebuild） | `runtime/coordinator.py` | `test_a_rebuild_request_wins_over_a_reconcile_request_and_both_are_consumed`, `test_a_failed_rebuild_is_retried_as_a_rebuild_never_as_a_reconcile` |
| source 範圍的執行也能認領 `scope: all` 的 request | `runtime/pending.py` | `test_a_run_limited_to_some_sources_does_not_consume_a_request_for_everything` |

- [ ] **Step 4：重複執行與全套測試**

並行／crash／detached 測試各在兩個 Python 重複執行三次，確認沒有 flaky：

```bash
for i in 1 2 3; do PYTHONPATH=src .venv/bin/pytest tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py tests/runtime/test_worker_detached.py tests/runtime/test_heartbeat.py -q -W error; done
for i in 1 2 3; do PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py tests/runtime/test_worker_detached.py tests/runtime/test_heartbeat.py -q -W error; done
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：六次重複都是 `28 passed`；全套兩個環境都是 `1562 passed`（Part A 結束時的 1131 個加上 Part B 累計新增的 431 個）。

- [ ] **Step 5：Part B 驗收**

```bash
git status --short
git diff --stat dd245a0 -- src
git diff dd245a0 --name-only -- src
```

預期：`git status --short` 在 commit 前只列出本 Task 的測試檔；`src` 的變更限於：`adapters/discovery.py`、`pipeline.py`、`store/sync.py`、`cli.py`，以及 `runtime/` 底下的 `status.py`、`wake.py`、`pending.py`、`observe.py`（除了 `status.py` 的 `_clean` 與 `pending.py` 的 libyaml 載入器，都只加不改）和新的 `coordinator.py`、`worker.py`、`launch.py`、`worklog.py`、`trigger.py`。除了 `cli.py` 的行為改線（見「展開說明」偏離第 2 條），Plan 2a 與 Part A 既有程式碼的行為沒有被改動。

- [ ] **Step 6：commit**

```bash
git add tests/runtime/conftest.py tests/store/test_sync_fault_oracle.py tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py
git commit -m "Add the fault-oracle columns and the concurrency and crash matrix tests" -m "Every fault row is also run through run_writer and checked for request, consecutive_failures and observed state. Real SIGKILLs hit a launcher between its durable steps and a writer at five boundaries; each is followed by a wake-up and a worker run and must end with nothing pending and an index equal to a fresh rebuild. Orderings are fixed with ready/go files, never sleeps."
```

---

## Part C（PR 3）

### Part C 展開說明（Task 11）

Part C 的 Task 11 已展開成逐步的 TDD 計畫（Task 12 與 Task 10 的展開說明接在本節之後）。展開方式與 Part B 相同：在隔離的 git worktree（detached 於 `c7c1b7c`，即 PR #8 合併後的 main）依步驟順序重放，每個階段先套用測試、確認失敗、再套用實作、確認轉綠，最後在 Python 3.14（repo 的 `.venv`）與 3.13（`~/.cache/agent-context-py313-venv`）各跑過全套 `pytest -q -W error`；計畫中的程式碼區塊與重放用的檔案逐字相同（從本文件抽出區塊重建 worktree，再與開發時的 worktree 以 `diff -r` 比對）。閱讀方式（新檔案給完整內容、既有檔案給 unified diff、`git apply`）同 Part B 的「閱讀方式」。

Task 11 的契約來自 codex-reviewer 對 Part B 程式碼審查缺口的裁決（mailroom msg 1138，已寫成 C24）：缺口 1（損壞的 `status.json`）與缺口 2（`state_io_failed` 等狀態無法被記錄時的節流）合在同一個 Task，因為兩項都動到 `status_generation` 與失敗記帳的契約，而且修復寫入失敗本身就是 cooldown 的觸發條件之一，拆成兩張票反而要在中間放一個不完整的狀態。Task 內分成兩個階段（各自先紅後綠），可以分開審查。

**各階段的新增測試（pytest 項目數，含參數化）**

| 階段 | 新增測試 | 其中 | 全套（Part B 結束時為 1562 個） |
|---|---|---|---|
| 缺口 1：修復 | 29 | `test_status_rebuilt` 8、`test_coordinator_status_repair` 12、`test_trigger_status_repair` 9；改寫 `test_coordinator_damaged` 的 1 個斷言 | 1591 |
| 缺口 2：cooldown | 41 | `test_wake_cooldown` 21、`test_worker_cooldown` 20 | 1632 |

另以變異檢查確認關鍵斷言有效：對 22 處核心邏輯各植入一個錯誤（seed 改用 epoch 秒、重建後從 1 重新開始、`wake_if_due` 忽略解析失敗、`wake_if_due` 把讀取失敗當成損壞、fatal DB 仍為損壞的 status 喚醒、`try_launch` 把 cooldown 回成 `already_pending`、`install_cooldown` 不取代 worker 自己的 token、覆蓋別人的有效 token、不寫 `cooldown` 欄位、token 存活判定的等號邊界改成嚴格小於、worker 不安裝 cooldown、cooldown 沿用原 `token_id`、`state_not_recorded` 少一個條件（三種各一）、coordinator 不做修復、修復寫入失敗後仍繼續執行、coordinator 把讀取失敗當成損壞而重建、重建用 `StatusFile.initial()`、重建完成的 log 不含「無法保留」、「已重建」的 log 在寫入之前就出現、讀取失敗的 status 一律不喚醒），全部被測試抓到。

**相對骨架補上的細節（不改變任何契約）**
- 沒有新檔案：Task 11 只修改 `status.py`、`coordinator.py`、`trigger.py`、`wake.py`、`worker.py`，沒有新模組、沒有 sidecar 檔。
- `StatusFile.rebuilt(now)` 放在 `status.py` 的資料型別上，而不是 coordinator 裡的私有函式：seed 的演算法是 status 契約的一部分，單元測試可以不經過 coordinator 直接驗證；時間以 `(now - epoch) // timedelta(microseconds=1)` 做整數除法，不經浮點數，避免捨入。
- `_load_status` 現在回傳 `StatusFile | None`（`None` = 讀得到但無法解析），由 `_run_locked` 負責寫入修復並決定失敗時的回報；原本 log 文字的「status.json is corrupt」保留在新訊息開頭，既有測試的字串斷言不變。
- 修復後的 run 若沒有任何工作，outcome 是 `succeeded`，沒有新的 reason code；修復只記在 worker log。
- cooldown 的時長就是 `wake.stale_seconds`（預設 60 秒），沒有新增設定：裁決要求到期邊界沿用 token 規則，這是最直接的實作。
- `install_cooldown` 的 guard 等待沿用 `guard_wait_ms`（launcher 的限制），不像 worker 清理自己的 token 那樣無限重試：cooldown 只是節流，裝不上只記 log。
- `LaunchOutcome` 的新值 `"cooldown"` 也會出現在 CLI JSON 的 `launch` 欄位（手動指令遇到 lock 忙碌時，對釋放後的重新檢查可能回報它）；欄位本來就是字串，沒有 schema 變動。
- `read_status_lenient` 保留給 lock 忙碌路徑；`wake_if_due` 改直接呼叫 `read_status`，因為它需要分辨兩種例外。

**偏離骨架／裁決之處（逐條，含理由）**
1. **cooldown 取代 worker 自己的原 token**（裁決寫「已有另一個未過期的 token 時不覆蓋」，沒有談自己的 token）：`run_writer` 在取得 writer lock 之後才釋放 worker 的 token，所以建立目錄或 request、開啟 writer lock 失敗這幾條 `state_io_failed` 路徑結束時，自己的 token 還在；按字面規則 cooldown 永遠裝不上，`writer-lock` 的測試會失敗。解法是 `install_cooldown(own_token_id=...)`：自己的 token 視為可取代，其他任何未過期的 token（worker 或 cooldown）一律不動。這個細節已寫進 C24 與 spec 6.4。
2. **改寫一個既有測試**：`test_coordinator_damaged.py::test_a_corrupt_status_file_is_rebuilt_from_the_initial_state_and_logged` 原本斷言重建後的 `status_generation == 2`，這正是 G1（從頭開始）的行為；改成 `seed + 2`，其餘斷言不變。除此之外 Part A／B 的既有測試都不需要改。
3. **阻擋項段落留在 Task 10 底下**：骨架把兩項驗收阻擋項寫在 Task 10 的標題下面；Task 11 完成它們，但按指示保留 Task 10 的骨架文字，只在其 Interfaces 加一行 `doctor` 要分開顯示 worker token 與 cooldown。Task 10 展開時已改寫（見「Part C 展開說明（Task 12、Task 10）」的偏離第 8 點）。

**未驗證項目與剩餘風險（明列）**
- 真實檔案系統故障（EIO、磁碟已滿、唯讀掛載）只以 monkeypatch 注入，沒有在真實故障的檔案系統上驗證。`wake.token` 自己也寫不進去時，cooldown 與 launcher 的 spawn 都會失敗（launcher 要先寫 token 才 spawn），所以不會有喚醒迴圈，但也沒有 cooldown 紀錄可供 `doctor` 顯示。
- worker 在取得 `CoordinatorResult` 之後、cooldown 寫入之前被終止（`SIGKILL`）時沒有 cooldown：下一個 hook 會再啟動一個 worker，之後由它自己的結果決定。這個窗口很短，沒有加 crash 測試。
- seed 取決於重建當下的系統時鐘：時鐘大幅回撥後再次損壞並重建，新的 seed 可能小於先前世代的值。契約只保證同一份有效 status 內單調，且重建不從小的一般世代值重新開始（seed 極可能與舊值不同，但不保證唯一）；沒有為了這個情況加額外機制。
- 損壞的 status 在 DB 為 fatal 時不會被自動修復（沒有 worker 被喚醒）；它會留到有手動 writer 取得 lock，或 DB 修復後的第一個 hook。這是裁決的明文結果。

### Part C 展開說明（Task 12、Task 10）

Part C 的順序是 Task 11 → Task 12 → Task 10。Task 12（狀態檔特殊檔案防護）是審查 Task 10 時拆出的前置 Task：它改的是 Part A／B 的 launcher、worker、coordinator 與 observed state 共用的讀取點，影響範圍與「新增 `doctor`」不同，所以有自己的 Files／Interfaces、先紅後綠、全套測試與 commit（回退時可以只退其中一個）。Task 10 `doctor` 接在 Task 12 之後展開（Task 10 的段落已取代骨架）。展開方式與 Task 11 相同：在隔離的 git worktree（detached 於 `faf79ca`，即 Task 11 與其文件同步之後）依步驟順序重放，每個階段各自先紅後綠，每個 Task 結束時與最後都在 Python 3.14（repo 的 `.venv`）與 3.13（`~/.cache/agent-context-py313-venv`）各跑過全套 `pytest -q -W error`；計畫中的程式碼區塊與重放用的檔案逐字相同（從本文件抽出區塊重建 worktree，再與開發時的 worktree 以 `diff -r` 比對）。

**各階段的新增測試（pytest 項目數，含參數化）**

| Task／階段 | 新增測試 | 其中 | 全套（Task 11 結束時為 1632 個） |
|---|---|---|---|
| Task 12：特殊檔案防護 | 32 | `test_special_files` 32；改動 3 個既有測試檔的 status 讀取注入點（斷言不變） | 1664 |
| Task 10 Step 0：共用修正（Git 拒絕的 repo 使 discovery 不完整） | 4 | `test_pipeline` 2、`test_sync_git_error` 2；改動 `pipeline.py`（Part B 的同步行為） | 1668 |
| Task 10 階段 1：報告內容與唯讀 | 163 | `test_doctor_states` 31、`test_doctor_wake_and_log` 79、`test_doctor_discovery` 36、`test_doctor_readonly` 17 | 1831 |
| Task 10 階段 2：CLI 與特殊檔案 | 22 | `test_doctor_cli` 12、`test_doctor_special_files` 10 | 1853 |

另以變異檢查確認關鍵斷言有效：對 `doctor.py` 的 43 處核心邏輯各植入一個錯誤，全部被測試抓到。涵蓋：exit code（失敗、`unavailable` 各一、identity invariant 不回 3、JSON 的 `exit_code` 寫死）；wake token（worker 與 cooldown 對調、存活的等號邊界、剩餘時間不用距離、過期後剩餘時間不為 0、`stat` 失敗與路徑不在目錄內的分類）；discovery（baseline 永遠成立或只看 manifest、無 baseline 仍報新增、scan root 讀不到仍判定消失、不報消失、歸屬改變忽略相對路徑或忽略 scan root 或把 `ambiguous` 算進去、`ambiguous` 受 baseline 限制）；log（尾端窗口不丟被截斷的第一行、不限筆數、取最舊的、新到舊、不截長行、整檔讀取、缺檔就拋、`repair` 或 `spawn` 分類遺失）；status（讀不到當成損壞、不存在當成有檔案、舊的 `status_corrupt` 建議、`stale_worker` 建議缺字）；pending 的 `OSError` 不攔截、設定有但 index 沒有的 root 被漏掉、時間差正負相反或未來時間被夾成 0；cooldown 建議漏掉或套到一般 token；唯讀（取得 writer lock、建立 `logs/`、建立 `state_dir`、對非 `ok` 的 DB 再開 reader）。第一輪有 3 個存活（只差 `scan_root_id` 的歸屬改變、未來時間戳、`wake.token` 的 `stat` 失敗），補了對應測試後全部被抓到。codex-reviewer 的審查之後另對新增的部分做 9 處：log 窗口一律丟第一行或從不丟、`read_regular_file` 以阻塞方式開檔或不檢查 `fstat`、`open_capped_log` 阻塞開檔或不檢查 `fstat`（含已有讀端的 FIFO）、DB 路徑是 FIFO 仍當成檔案、`read_token`／`read_status` 改回直接讀取，全部被抓到。裁決 A2 之後另對 `worker_log_error` 做 15 處：永遠 `null`、永遠有值、檔案不存在時有值、`stat` 失敗時有值、訊息少了「automatic」或分號變逗號、不解析符號連結、只認 FIFO、不認目錄、文字輸出少了那一行或加了字首、報告不帶這個欄位、欄位會改變 exit code、會改變 observed state、會讓 `log_events` 變成非空，全部被抓到。實作之後的程式碼審查（Opus，b1b1286..e632bee）與 codex-reviewer 裁決（msg 1253）的修正輪另做 20 處：`no_worker` 只呼叫 spawner 工廠或連 spawner 一起呼叫各一（原本的 fixture 對前者不會失敗）、事件上限先於分類套用、不列出 index 記得但設定不再列舉的 root、discovery 建議只看 `new` 或漏掉 `vanished` 或漏掉 `ownership_changed`、文字輸出少了 `failed_sources` 那一行、log 解碼 `errors="replace"` 改成 `"ignore"`、文字或 JSON 其中一種輸出少了 surrogate 替換、`wake_token_error` 改用 `os.stat` 或改成「不是一般檔案」或文字輸出少了那一行、型別檢查接受任何型別或漏掉 `last_enum_at` 或 `common_dir` 的檢查、heartbeat 或列舉時間仍加 `ago` 或 `_since` 一律加 `ago`，全部被抓到。codex-reviewer 的程式碼審查（msg 1264）之後對 discovery 的 Git 拒絕處理另做 9 處：`git_error` 重新進入 `new`、`vanished` 改用舊的 `discovery_complete`、`git_errors` 永遠為空、`complete` 忽略 `git_errors`、manifest 的 `git_error` 列算 vanished、只有 `git_errors` 也建議 reconcile、文字輸出少了 `git error:` 的列或少了 vanished 無法判定的那一句、少了 Git 拒絕的建議，全部被抓到；re-review 2 之後再加 2 處：scan root 的註記改回依 `complete` 判斷、`git_errors` 的篩選改成「不是 `ok`」，各被新增的斷言抓到。codex 重審（msg 1279）之後的共用修正另做 2 處：還原 `pipeline.py` 的修改、只檢查有 source 使用的 `git_error`，各被 `test_pipeline` 與 `test_sync_git_error` 抓到。

**相對骨架補上的細節（不改變任何契約）**
- Task 10 新增 `runtime/doctor.py`、修改 `cli.py`；Task 12 修改共用讀取點（`statefiles.read_regular_file`、`status.py`、`wake.py`、`worklog.py`、`observe.py`，見下方偏離第 9 點）。兩者都沒有 sidecar 檔、沒有新設定。`doctor.py` 在頂層 import `pipeline`（為了 discovery），所以不在 `test_runtime_import_layering.py` 的清單內；`cli.py` 只在 `_run_doctor_command` 內 import 它，`test_importing_the_cli_does_not_load_doctor_or_the_sync_core` 固定這一點。
- 報告是一組凍結的 dataclass；JSON 就是 `dataclasses.asdict` 加上 `exit_code`，時間戳以 `format_utc` 輸出，沒有第二套手寫的 schema。骨架的「建議指令」在這裡是句子（指令放在反引號內），不是結構化物件。
- discovery 呼叫 `plan_run`，也就是 reconcile 用的同一份 discovery，不另寫一份；因此 scan root 讀不到、`ambiguous`、`git_error` 的處理與 reconcile 一致。代價是 `doctor` 也付 slug index 的成本；spec 3.3 與任務說明都接受 `doctor` 比較慢，不做快取。
- 骨架列出的 `stale_worker` 與 `status_corrupt` 建議已改寫（見 Task 10 的設計要點）；`status_corrupt` 另外分成「無法解析」與「讀不到」兩種建議。
- `wake` 區段把 `none`／`worker`／`cooldown`／`worker_expired`／`cooldown_expired`／`unusable` 分開；`COOLDOWN_ADVICE` 是 codex msg 1138 要求的三件事（目前沒有 worker 在處理、檢查 `state_dir` 的權限／檔案系統／I/O、期滿後再重試）。

**偏離骨架／裁決之處（逐條，含理由）**
1. **多了一個只出現在 `doctor` 的 reason：`state_unreadable`。** `observe()` 的 pending census 沒有攔截 `OSError`（`dirty/` 被換成檔案、沒有讀取權限），`doctor` 照規定不能拋出，只好報告 `failed`／`state_unreadable`（exit 1）。spec 6.7 的判定表沒有這一列。處理方式：`observe` 不動（它是 Plan 3／4 的 reader 共用，是否要在那裡處理應由那邊決定），把這個 reason 寫在 spec 6.1 並標明只出現在 `doctor`。若 codex-reviewer 寧可把它加進 6.7 的表，改動在 `observe.py` 與 `doctor.py` 各一處。
2. **identity invariant 不是例外而是報告的一部分。** 骨架寫 exit 3，沒有說報告是否輸出。這裡讓 `collect` 回傳完整報告並在 `discovery.identity_error` 帶出原因，exit code 為 3；理由是「JSON 與文字輸出都明列 observed state」對 exit 3 也應成立（腳本只要讀取 state 欄位仍然能用）。設定檔錯誤（exit 2）發生在載入設定時，沒有報告可輸出，維持 stderr 一行。
3. **scan root 讀不到時不判定 `vanished`。** spec 3.3 對「消失」的要求是完整且沒有錯誤的 discovery；`doctor` 照辦，只列出讀不到的 scan root，並在文字輸出說明無法判定。`new`、`ownership_changed`、`ambiguous` 不受影響（它們是實際觀察到的）。
4. **baseline 的定義。** spec 只說「第一次盤點建立 baseline」。這裡定義：manifest 有任何一列，或 `meta.last_clean_generation` 已設定，才算有 baseline。理由：完整且乾淨的同步（rebuild 也是）一定寫下整份 manifest，所以那之後的空 manifest 是真的「沒有 repo」，之後出現的 repo 要報新增；而還沒有完成過任何一次時，空的 manifest 只代表「沒有紀錄」，不能把所有 repo 報成新增。
5. **`ambiguous` 不依賴 baseline。** 單一 repo 沒有唯一的主要 checkout 本身就是異常，與是否有 manifest 無關；「不把所有 repo 都報成異常」指的是 `new`，不是 `ambiguous`。
6. **`git_error` 不在 `doctor` 的四類內，但會讓 discovery 不完整，並列在 `git_errors`。** spec 3.3 要求回報新增、消失、歸屬改變與 `ambiguous`；有 source 使用該 scan root 時，`git_error` 的 repo 的 source 已經是失敗的 source，出現在 `full_sync.failed_sources`；沒有 source 使用時 `failed_sources` 是空的（那個 repo 沒有 `source_root_id`），原因只顯示在 `doctor` 的 `discovery.git_errors`。原本的實作沒有處理它在比對中的副作用：合成的 `git-error:…` identity 被報成 `new`，被它取代的健康 repo 被報成 `vanished`，`complete` 仍為真，還建議 `reconcile` 套用，違反 spec 3.3「只有完整、無錯誤的 discovery 才能認定來源消失」與 reconcile 在 Git 拒絕時保留舊資料的實際行為（codex-reviewer 在 Task 10 程式碼審查以 `.git/HEAD` 無效的真實 repo 重現，msg 1264，Important）。修正見設計要點的 discovery 比對一節與偏離第 15 點。
7. **文字輸出用英文。** 骨架對 cooldown 建議的描述是中文，但 CLI 其他使用者可見的訊息與 log 都是英文（`_fatal_message`、worker log）；契約是語意而不是字面，測試固定語意詞。
8. **阻擋項段落與過時的建議文字已改寫**（Task 11 保留骨架文字的指示到此為止）：Task 10 的開頭改成「已由 Task 11 完成」，`status_corrupt`／`stale_worker` 的建議改成現況。

9. **共用的讀取點也改了，且獨立成 Task 12**（codex-reviewer 審查，Medium；再審查要求拆 Task）。`doctor` 讀 `wake.token`／`worker.log`／DB 時若路徑是 FIFO 會永遠等下去；調查發現同樣的讀取點被 hook launcher、worker 與 coordinator 共用，修在共用處（一個非阻塞的 regular-file 讀取 helper，加上 `open_capped_log` 與 DB 路徑判定各一處），而不是只在 `doctor` 內另寫一份。這改變了 Part A／B 程式碼的行為：FIFO、裝置、目錄在這些路徑上一律視為「讀不到」（`status.json` → `StatusUnreadableError`，不覆寫；`wake.token` → 視為沒有 token，由下一個 launcher 取代；`worker.log` → 不寫 log；DB → `unrecognized`）；一般檔案與指向一般檔案的符號連結不受影響。三個既有測試檔的 `Path.read_bytes` 注入點因此改到 `status.read_regular_file`，斷言不變。`pending.py` 的各個讀取本來就先檢查 `is_file()`，沒有改。保證的前提是路徑的類型沒有被同時換掉（見下方殘餘風險）。

10. **`logs/worker.log` 不是一般檔案時，報告多一個結構化欄位 `worker_log_error`**（codex-reviewer 對 Task 12 審查的 Minor 1，裁決 A2）。Task 12 之後 `open_capped_log` 拒絕非一般檔案（FIFO、裝置、目錄、指向 `/dev/null` 的符號連結），`spawn_detached` 失敗，`try_launch` 回 `spawn_failed` 並清掉自己的 token，pending work 留著，每個 hook 再試一次，卻沒有任何 log 可寫；`doctor` 原本只顯示「沒有紀錄」，操作者看不出哪裡不對。現在這種情況下 `worker_log_error` 是固定的一句 `worker.log is not a regular file; automatic detached workers cannot start`（JSON 的欄位與文字輸出的獨立一行同一句），其餘情況為 `null`。分類：用 `os.stat` 判斷（解析符號連結，與 `open_capped_log` 的 `open` 看到同一個目標）；一般檔案與不存在（含指向不存在目標的符號連結：`O_CREAT` 會建立目標，測試以真實的 `spawn_detached` 確認）為 `null`；存在但不是一般檔案（指向 FIFO、目錄或 `/dev/null` 的符號連結也算）為該句；`stat` 本身失敗（EACCES、ELOOP、EIO）也是 `null`，因為這時只知道查不到、不知道它是什麼，而那句話的前半是事實陳述，不能憑猜測說出口。文字說「automatic detached workers」而不是「workers」，因為手動 `reconcile`／`rebuild` 不經過 `spawn_detached`，不受影響。observed state、exit code（`requested` 仍是 0）與 `log_events`（維持空 list）都不變，問題只透過這個欄位顯示。
11. **`wake.token` 本身是目錄時，報告多一個結構化欄位 `wake_token_error`**（Task 10 程式碼審查的 Minor 1，codex-reviewer 裁決 M1，msg 1253）。`try_launch` 以 `os.replace` 安裝 token，檔案不能放到目錄上，`IsADirectoryError` 在 guard lock 內拋出，spawner 不會被呼叫，每個 hook 都以同一個方式失敗，自動啟動的 detached worker 永遠起不來；`doctor` 原本卻報告 `wake` 為 `unusable`、文字說「the next launcher replaces it」、observed state `requested`、exit 0，建議與事實相反（與 A2 同一類：路徑類型讓自動 worker 無聲停擺）。現在 `wake_token_error` 是固定的一句 `wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start`（JSON 欄位與文字輸出的獨立一行同一句），其餘為 `null`。判斷用 `os.lstat` 加 `S_ISDIR`，只認直接是目錄：FIFO、裝置，以及指向目錄的符號連結都會被 `os.replace` 取代並成功 spawn（codex 與測試都以真實的 `try_launch` 與 `spawn_detached` 確認），`os.stat` 或 `is_dir()` 會把可恢復的符號連結誤報成問題。`wake` 狀態（仍是 `unusable`）、observed state 與 exit code 依裁決不變。**文字一致性**（controller 追加裁決）：裁決只固定 wake 狀態與 exit code，沒有固定那一句話；`wake_token_error` 有值時，文字輸出的 `wake` 那一行改為 `wake token: present but unusable (see below)`，不再宣稱下一個 launcher 會取代它，其他 `unusable` 的情況維持原句。只改文字輸出，JSON 欄位與 wake 狀態（`unusable`）不變。

12. **輸出邊界把 lone surrogate 換成 U+FFFD**（Minor 3，裁決 M3）。可解析的 `status.json` 可以帶 lone surrogate（`last_message` 的 JSON 跳脫 `\ud800`；本工具自己的寫入會先換成 U+FFFD，只有手動編輯或外來寫入者會產生），原本 `doctor` 在嚴格 UTF-8 的 stdout 以 `UnicodeEncodeError` 中斷，兩種格式都是。`render_text` 與 `render_json` 對最終字串把 U+D800 到 U+DFFF 換成 U+FFFD，其他 Unicode 原樣保留；沒有改用 `ensure_ascii=True` 或 `errors="backslashreplace"`，因為前者讓非 ASCII 的路徑與訊息變得難讀，後者要改 CLI 的 stdout 設定而且只救一個出口。Linux 上不是 UTF-8 的目錄名稱是否也會走到這條路徑沒有驗證（macOS 的 APFS 拒絕這種名稱）。

13. **index 欄位型別在讀取時檢查**（Minor 4，裁決 M4；原本是殘餘風險，裁決改為修正）。手動改過的 index 仍會被分類為 `ok`，其中 `source_roots` 或 `repos` 的欄位若是 BLOB，會在排序（`source_root_id`）或 JSON 序列化（`last_enum_status`）才以 `TypeError` 中斷。`_read_index` 現在在轉成報告值時逐欄檢查（9 個欄位），不符就收斂成 `index_error`，baseline 為 `unavailable`，兩種輸出照常完整。行為改變：`last_enum_at` 是 BLOB 時原本顯示 `never enumerated`，現在是 `index_error`；文字內容無法解析的時間戳照舊顯示 `never enumerated`（`last_enum_at` 與 `age_seconds` 為 `null`）。

14. **其餘修正輪的測試調整**（Minor 5、6、7，裁決 M5–M7）。`test_doctor_cli.py` 的 `no_worker` fixture 原本是 `lambda config_args, layout: calls.append`，回傳綁定方法卻不呼叫，`no_worker == []` 不可能失敗；現在記錄工廠與 spawner 兩種呼叫，並以變異確認（只呼叫工廠、連 spawner 一起呼叫都會失敗）。變異檢查找到的 6 個存活者中，5 個補了測試（事件上限在分類之後、不再設定的 root 仍列出、`vanished` 與 `ownership_changed` 的 discovery 建議、`failed_sources` 文字行、非 UTF-8 的 log 位元組變成 U+FFFD）；第 6 個 `sort_keys` 依裁決不補。未來的 heartbeat 與列舉時間原本寫成「in the future ago」，現在寫成 `Ns in the future`，測試比對整行；未來的時間跨度仍不換算成分、時、日（純外觀，沒有裁決要求）。

15. **Git 拒絕 repo 時 discovery 視為不完整**（codex-reviewer msg 1264，controller 裁決）。`DiscoveryReport.git_errors` 是被 Git 拒絕的 repo（`RepoEntry`，依 `repo_identity` 排序）；`complete` 取自 `plan_run` 的 `discovery_complete`（Step 0 之後它在 Git 拒絕任何 repo 時為 `False`），`vanished` 只在 `complete` 時計算；`git_error` 的 repo 不進 `new`；manifest 中狀態為 `git_error` 的列不算 vanished。建議多一句（只在有 `git_errors` 時）：`Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to enumerate, and nothing indexed for it is removed until Git accepts it again.` 第一版寫成「reconcile 把它記為失敗的 source，Git 接受之前不移除任何東西」，被審查指出兩處不實（re-review 2 的 m1、m2）：一是 scan root 沒有任何 source 使用時，git_error 的 repo 不會成為失敗的 source，`reconcile` 是乾淨的成功並取代 manifest；二是「任何東西」被讀成整次執行不刪除，但其他健康 repo 的逐檔刪除不受影響。現在的句子只說該 repo 的事，並以真實的 reconcile 在兩種情況（scan root 有 source 使用：`partial`、失敗的 source 是 `git-error:…`、文件不變；設定不再有 source 使用：Step 0 之後同樣是 `partial`、文件不變）驗證。第一個版本在沒有 source 使用時的 reconcile 是乾淨的成功並取代 manifest，與 spec 3.3 的第二個子句不合，codex 的重審（msg 1279，Important）要求在共用處修正，即 Step 0。「Git 的錯誤訊息」不在報告裡，因為 `RepoRecord` 沒有保留它。

**未驗證項目與剩餘風險（明列）**
- **DB 路徑的 `stat` 與 sqlite 開檔之間的替換窗口**：`classify_db` 確認是 regular file 之後，`schema.open_reader` 才以路徑開檔；兩步之間被換成 FIFO 仍會卡住（codex-reviewer 以替換探針重現）。這一輪不加有時間上限的 sqlite 開檔，Task 12 的保證與所有相關文字都限定為「路徑類型穩定時」。
- `doctor` 在真實來源上的耗時沒有量測（discovery 與 reconcile 的 planning 同量級；一次真實 reconcile 的 planning 曾量到數十秒）；測試只用 `tmp_path` 內的小型 git repo。
- 各個區段是獨立的唯讀快照：writer 在 `observe` 與後面的讀取之間完成一次執行時，報告的各區段可能分屬前後兩個時間點（例如 observed state 是 `requested`，pending 區段已是 0）。沒有為它加鎖（C19 禁止）。
- `is_file()` 檢查與 `pending.py` 讀取之間被換成 FIFO 的競爭窗口沒有處理（需要有人在毫秒內替換 pending 檔案，且最壞結果是該次讀取等待）；`wake.lock`／`writer.lock` 是 FIFO 時 `open` 以 `OSError` 失敗而不是等待，沒有另外處理。
- 真實檔案系統的 EIO／EACCES 只以 monkeypatch 或換掉目錄來注入（`status.json` 讀取失敗、`dirty/` 變成檔案），沒有在真實故障的檔案系統上驗證。
- `observe()` 本身仍會讓 pending census 的 `OSError` 往外拋；Plan 3／4 的 reader（hook、MCP、search CLI）若直接呼叫它，需要自己處理（偏離第 1 點）。
- `logs/worker.log` 是一般檔案卻沒有寫入權限，或 `stat` 失敗（EACCES、ELOOP、EIO，以及 `logs/` 本身不是目錄的 ENOTDIR：此時 `open_capped_log` 的 `mkdir` 以 `FileExistsError` 失敗，審查者以 `logs/` 是 FIFO 重現）時，`spawn_detached` 同樣會失敗，但 `worker_log_error` 是 `null`：前者需要預測 `open` 會不會成功（`os.access` 與實際的 `open` 可能不一致），後者不知道它是什麼。這兩種情況仍然只看得到 hook 一直沒有啟動 worker，沒有被這個欄位點名。
- **pending 普查在 `collect` 路徑上做兩次**（`observe` 與 `_read_pending` 各一次；brief 要求兩者是獨立的快照），而且每個 marker 都完整讀取（既有的 `pending.py` 行為）。審查者量到 20,000 個 marker 加一個 50 MB 的 marker 約 29 秒、160 MB RSS；那次量測與 3.13 的全套測試同時執行，數字有雜訊，只能當量級參考。這不是正確性問題，這一輪也不動 Plan 3／4 共用的 `observe` 路徑；列為後續效能工作（例如 `doctor` 重用 `observe` 的普查結果，或 marker 只讀取判定所需的部分），需要時另開票。
- `RepoEntry` 的 `previous_*` 欄位在 `new`／`vanished`／`ambiguous` 的 JSON 裡是 `null`；只有 `ownership_changed` 會填。腳本不應依賴它們的存在與否區分類別。

### Task 11：損壞 status 修復與 state I/O cooldown

這個 Task 完成下方 Task 10 的兩項「Part C 驗收阻擋項」（契約見 C24）。它排在 `doctor` 之前，因為兩項都動到 `status_generation` 與失敗記帳的契約，必須在 Plan 4 接上 hook 之前完成；`doctor` 之後要顯示的 `status_corrupt` 修復狀態與 cooldown 也依賴這裡的行為。

**Files:**
- Modify: `src/agent_context/runtime/status.py`（`StatusFile.rebuilt`）
- Modify: `src/agent_context/runtime/coordinator.py`（取得 lease 後修復損壞的 status、`state_not_recorded`）
- Modify: `src/agent_context/runtime/trigger.py`（`wake_if_due` 分辨解析失敗與讀取失敗）
- Modify: `src/agent_context/runtime/wake.py`（token 的 `cooldown` 欄位、`LaunchOutcome` 新增 `"cooldown"`、`install_cooldown`）
- Modify: `src/agent_context/runtime/worker.py`（worker 在結果無法被記錄時留下 cooldown）
- Modify: `tests/runtime/test_coordinator_damaged.py`（一個斷言：重建後的 `status_generation`）
- Create: `tests/runtime/test_status_rebuilt.py`、`tests/runtime/test_coordinator_status_repair.py`、`tests/runtime/test_trigger_status_repair.py`、`tests/runtime/test_wake_cooldown.py`、`tests/runtime/test_worker_cooldown.py`
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（6.4、6.6、6.7、6.8 與修訂紀錄）

**Interfaces:**
- Produces:
  - `StatusFile.rebuilt(now: datetime) -> StatusFile`：初始狀態，`status_generation` 為 `now` 的 UTC Unix epoch 微秒數（naive 的 `now` 拒絕）。
  - `coordinator.state_not_recorded(result: CoordinatorResult) -> bool`：`reason_code == "state_io_failed"`、`status_write_failed is not None`（`"initial"` 或 `"final"`）、`disposition_failed` 任一成立。
  - `wake.install_cooldown(layout, wake, *, clock, own_token_id=None, log=None) -> bool`：在 guard lock 內寫入帶 `cooldown: true`、新 `token_id` 的 token；回傳是否安裝；永遠不拋例外。
  - `WakeToken.cooldown: bool = False`；`LaunchOutcome` 新增 `"cooldown"`。
- Consumes: `read_status`／`StatusCorruptError`／`StatusUnreadableError`（Part B）、`WriterLock`、`release_own_token`、`atomic_write_json`、`_guard`、`log_event`。
- 行為變更：(1) 取得 lease 後讀到無法解析的 `status.json`，由寫入重建的 status 取代 Part B 的「只在記憶體重建、下一次寫入才落盤」；(2) `wake_if_due` 對無法解析的 status 在沒有 pending work 時也喚醒；(3) `try_launch` 對 cooldown token 回 `"cooldown"`。

**設計要點：**
- **修復的位置**：`_run_locked` 在釋放 worker 自己的 token 之後、`recover_orphans` 之前讀 status。三種結果：不存在 → 初始狀態（不寫）；讀得到但無法解析 → `StatusFile.rebuilt(clock.now())` 立刻 `write_status`，其後整個 run 使用這份 status；讀取失敗 → 沿用 R3 的 `state_io_failed`，不重建、不寫、不動任何 pending 或 `processing/` 檔案（Part B 審查項目 2）。修復發生在 A／B／C 分支之前，所以 fatal DB 的手動 writer、沒有任何工作的 worker、`manual_index` 都會修復它。
- **修復不是失敗記帳**：重建的兩條 track 是 `TrackState.initial()`，`consecutive_failures` 為 0；之後的 run 照一般規則 +1。`status_generation` 的 seed 見 C24：epoch 微秒、不是秒、不從 1 開始。測試固定兩件事：重建後的 `status_generation` 不是從小的一般世代值重新開始，而且在該測試的情境中，重建後的 `notice_key` 與重建前的不同；不宣稱 seed 在所有情況下都唯一。
- **修復寫入失敗**：走 R1 的既有路徑（`_initial_write_failure`），不呼叫核心、不做釋放後喚醒，pending／`processing/` 檔案的內容與 mtime 都不變；這也使它成為 cooldown 的觸發條件之一。
- **`wake_if_due`**：`StatusUnreadableError`（`StatusCorruptError` 的子類別，要先捕捉）→ 與 Part B 相同，當作沒有可用的退避資訊；其他 `StatusCorruptError` → `corrupt`。`corrupt` 且 DB 不是 fatal、也沒有 fresh 的 running writer（損壞的 status 不可能是 running）時，跳過 pending census 直接做 wake election。DB `missing` 不是 fatal，所以也會修復。修復後 status 可解析，條件消失。
- **cooldown 的觸發與位置**：`worker._work` 在 `run_writer` 回傳之後、`worker_main` 的 `finally` 釋放原 token 之前呼叫 `install_cooldown`。`run_writer` 丟例外時沒有 `CoordinatorResult`，不安裝（`worker_main` 照舊只寫 log）。`state_not_recorded` 的三個條件互相獨立；`lock_busy`、`internal_error`、fatal DB 的 `deferred` 等其他結果都不觸發。
- **`install_cooldown`**：整個讀寫都在 `_guard` 內。已有另一個未過期的 token（`token_id != own_token_id` 且 `_is_live`）→ 不寫、回 `False`；沒有 token、token 已過期、或就是 worker 自己的 token → 寫入新 `token_id` 的 cooldown token。`_GuardBusy` 與任何寫入例外只寫 log、回 `False`，沒有備用檔案，也不會觸發另一個 worker。
- **`try_launch`**：既有的 `_is_live` 判定不變（`abs(now - created_at) <= stale_seconds`，等號仍有效）；活著的 token 若帶 `cooldown` 回 `"cooldown"`，否則 `"already_pending"`。過期的 cooldown 被一般 token 取代並 spawn，取代後的 token 不帶 `cooldown` 欄位。`read_token` 的 `cooldown` 欄位可省略；不是布林值視為損壞（回 `None`，與其他欄位的嚴格度一致）。
- **不寫 track**：`install_cooldown` 只碰 `wake.token`（與 `wake.lock`）；測試比對 `status.json` 的位元組前後不變。

**測試對照（裁決 → 測試）：**
- 損壞的 status、沒有 pending work、DB 正常：恰好一個 repair worker；修復後不再喚醒 → `test_a_corrupt_status_starts_exactly_one_repair_worker_even_with_nothing_pending`、`test_after_the_repair_no_hook_wakes_another_worker`、`test_a_corrupt_status_is_repaired_even_when_there_is_nothing_to_do`、`test_a_corrupt_status_with_no_index_yet_is_still_repaired`。
- 修復的順序（在 `recover_orphans`／`classify_db`／`pending_summary`／`claim` 之前已落盤）→ `test_the_repair_is_on_disk_before_any_other_step_of_the_run[4 個步驟]`。
- DB fatal：不自動喚醒；手動 writer 取得 lease 仍修復 → `test_a_fatal_index_never_wakes_a_worker_for_a_corrupt_status`、`test_a_corrupt_status_is_repaired_by_a_manual_writer_on_a_fatal_index_without_charging_anyone`、`test_a_manual_reconcile_on_a_fatal_index_repairs_first_and_then_charges_its_own_failure`。
- 讀取失敗（EIO、EACCES）不覆蓋；本身不是修復工作，沒有其他到期工作時不喚醒；另有到期的 pending work 時走一般的喚醒路徑（不被當成 `status_corrupt` 的修復：照常做 pending census）→ `test_a_status_that_cannot_be_read_is_never_overwritten[EIO|EACCES]`、`test_a_status_that_cannot_be_read_does_not_wake_a_worker_when_nothing_is_pending[EIO|EACCES]`、`test_a_status_that_cannot_be_read_still_wakes_a_worker_for_other_due_pending_work[EIO|EACCES]`、`test_a_status_that_was_never_written_is_not_a_reason_to_wake`。
- 修復寫入失敗：不執行核心、pending 與 `processing/` 不動 → `test_when_the_repair_cannot_be_written_nothing_runs_and_nothing_pending_moves`。
- 修復不增加任何 track 的 `consecutive_failures`；之後從新 seed 繼續 +1；重建不從小的一般世代值重新開始，且該情境中的 `notice_key` 與重建前不同 → `test_the_repair_charges_neither_track_and_later_transitions_count_up_from_the_new_seed`、`test_a_rebuild_does_not_restart_from_a_small_generation_and_gives_a_different_notice_key`、`test_status_rebuilt.py` 全部（seed 為微秒、時區、naive 拒絕、安全整數上限、write／read 往返）。
- cooldown 的五種觸發（修復初始寫入失敗、writer-lock、status 讀取、claim、處置 rename 失敗）：cooldown 期間內連續 hook 不 spawn；邊界剛好 `stale_seconds` 仍是 cooldown，多 1 微秒就取代並 spawn；成功的 worker 最後沒有 token → `test_consecutive_hooks_within_the_cooldown_do_not_spawn_and_the_cooldown_expires_like_a_token[5 個故障]`、`test_a_worker_that_recorded_its_outcome_leaves_no_token_and_no_cooldown`。
- 已有另一個有效 token 時不覆蓋；原 worker 的清理不會刪到 cooldown → `test_a_cooldown_does_not_overwrite_a_valid_token_another_hook_installed_meanwhile`、`test_the_original_workers_cleanup_does_not_delete_the_cooldown`，單元層：`test_a_cooldown_never_overwrites_another_live_token`、`test_a_cooldown_does_not_overwrite_a_live_cooldown_either`、`test_releasing_the_original_token_afterwards_leaves_the_cooldown_alone`、`test_the_callers_own_token_is_replaced_even_while_it_is_live`。
- 到期邊界與 token 格式 → `test_wake_cooldown.py`（欄位可省略、非布林視為損壞、`[0|59|60]` 秒仍是 cooldown、60.001 秒取代、未來時間戳）。
- 安裝失敗只寫 log → `test_a_cooldown_that_cannot_be_written_is_only_logged`、`test_a_guard_that_stays_busy_means_no_cooldown_and_no_exception`、`test_a_token_that_cannot_be_written_means_no_cooldown_and_no_exception`。
- 不寫 track；只有 detached worker 安裝；觸發條件表 → `test_a_cooldown_changes_no_track`、`test_installing_a_cooldown_touches_no_other_state_file`、`test_a_manual_command_reports_its_failure_and_installs_no_cooldown`、`test_the_cooldown_is_for_runs_whose_state_could_not_be_recorded_and_nothing_else[9 列]`。
- 階段一的 characterization：`test_trigger_status_repair.py` 與 `test_coordinator_status_repair.py` 中，讀取失敗不覆蓋、讀取失敗但另有到期工作照常喚醒、fatal 不喚醒、從未寫過的 status 不喚醒，在 Part B 的程式碼上本來就成立；它們固定既有行為，Step 2 的輸出會列出哪幾個在實作前就是綠的。

- [ ] **Step 1：寫修復的測試（缺口 1）**

建立 `tests/runtime/test_status_rebuilt.py`：

```python
"""StatusFile.rebuilt: the state a writer writes over a status.json it could read but not
parse (spec 6.7)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status

T = datetime(2026, 10, 8, 0, 0, 0, 123456, tzinfo=timezone.utc)
SAFE_INTEGER = 2**53 - 1


def test_the_generation_is_seeded_with_the_utc_epoch_in_microseconds():
    assert StatusFile.rebuilt(T).status_generation == 1_791_417_600_123_456


def test_the_seed_is_microseconds_not_seconds_and_not_one():
    seed = StatusFile.rebuilt(T).status_generation
    assert seed > 10**15
    assert seed != int(T.timestamp())
    assert seed not in (0, 1)


def test_an_aware_time_in_another_zone_names_the_same_instant():
    taipei = T.astimezone(timezone(timedelta(hours=8)))
    assert StatusFile.rebuilt(taipei) == StatusFile.rebuilt(T)


def test_a_naive_time_is_refused_instead_of_being_read_as_local_time():
    with pytest.raises(ValueError):
        StatusFile.rebuilt(T.replace(tzinfo=None))


def test_two_rebuilds_a_microsecond_apart_get_different_seeds():
    later = T + timedelta(microseconds=1)
    assert StatusFile.rebuilt(later).status_generation == StatusFile.rebuilt(T).status_generation + 1


def test_the_seed_stays_below_the_json_safe_integer_limit_for_two_centuries():
    far_future = datetime(2254, 12, 31, tzinfo=timezone.utc)
    assert StatusFile.rebuilt(far_future).status_generation < SAFE_INTEGER


def test_both_tracks_start_over_and_nothing_else_is_filled_in():
    rebuilt = StatusFile.rebuilt(T)
    initial = StatusFile.initial()
    assert rebuilt.full_sync == TrackState.initial() and rebuilt.incremental == TrackState.initial()
    assert (rebuilt.run_id, rebuilt.state, rebuilt.operation, rebuilt.started_at, rebuilt.heartbeat_at) == (
        initial.run_id, initial.state, initial.operation, initial.started_at, initial.heartbeat_at,
    )


def test_the_rebuilt_status_survives_a_write_and_a_read_as_a_plain_json_integer(layout):
    write_status(layout, StatusFile.rebuilt(T))

    assert read_status(layout) == StatusFile.rebuilt(T)
    assert json.loads(layout.status.read_bytes())["status_generation"] == 1_791_417_600_123_456
```

建立 `tests/runtime/test_coordinator_status_repair.py`：

```python
"""A status.json that was read but cannot be parsed is repaired by the next writer, before
anything else and without charging a track; one that cannot be read at all is never touched
(spec 6.7, C24)."""
import errno
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import notice_key, observe
from agent_context.runtime.pending import claim, create_request, new_run_id
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _corrupt(project):
    project.layout.status.write_text("{not json", encoding="utf-8")


def _log(project):
    return (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def _fail_status_reads(monkeypatch, code):
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the sync core must not run")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


def test_a_corrupt_status_is_repaired_even_when_there_is_nothing_to_do(project, spawner, clock):
    _build(project)
    _corrupt(project)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.launch is None and spawner.calls == []
    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())
    log = _log(project)
    assert "attempting to rebuild" in log
    assert "cannot parse" in log and "JSONDecodeError" in log
    assert "was rebuilt from the initial state; its previous backoff information could not be kept" in log


@pytest.mark.parametrize("step", ["recover_orphans", "classify_db", "pending_summary", "claim"])
def test_the_repair_is_on_disk_before_any_other_step_of_the_run(project, spawner, clock, monkeypatch, step):
    _build(project)
    _corrupt(project)
    seen = []
    real = getattr(coordinator, step)

    def spy(*args, **kwargs):
        seen.append(read_status(project.layout))
        return real(*args, **kwargs)

    monkeypatch.setattr(coordinator, step, spy)

    _run(project, spawner, clock)

    assert seen and seen[0] == StatusFile.rebuilt(clock.now())


def test_the_repair_charges_neither_track_and_later_transitions_count_up_from_the_new_seed(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _corrupt(project)
    seed = StatusFile.rebuilt(clock.now()).status_generation
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *a, **k: run_result("failed", "transaction_failed"))

    first = _run(project, spawner, clock)

    assert first.outcome == "failed"
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1
    assert status.incremental == TrackState.initial()
    assert status.status_generation == seed + 2

    clock.advance(31)
    second = _run(project, spawner, clock)

    assert second.outcome == "failed"
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 2
    assert status.status_generation == seed + 4


def test_a_rebuild_does_not_restart_from_a_small_generation_and_gives_a_different_notice_key(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    config = project.load()
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *a, **k: run_result("failed", "transaction_failed"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _run(project, spawner, clock)
    before = notice_key(observe(config, project.layout, clock=clock))
    assert before == (2, "failed", "full_sync_failed")

    _corrupt(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _run(project, spawner, clock)
    after = notice_key(observe(config, project.layout, clock=clock))

    assert after[1:] == before[1:]
    assert after[0] == StatusFile.rebuilt(clock.now()).status_generation + 2
    assert after[0] > 10**15
    assert after != before


def test_a_corrupt_status_is_repaired_by_a_manual_writer_on_a_fatal_index_without_charging_anyone(
    project, spawner, clock, make_db,
):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _corrupt(project)

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "schema_newer")
    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())


def test_a_manual_reconcile_on_a_fatal_index_repairs_first_and_then_charges_its_own_failure(
    project, spawner, clock, make_db,
):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _corrupt(project)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("failed", "schema_newer")
    status = read_status(project.layout)
    assert status.status_generation == StatusFile.rebuilt(clock.now()).status_generation + 2
    assert status.full_sync.consecutive_failures == 1 and status.incremental == TrackState.initial()


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_is_never_overwritten(project, spawner, clock, monkeypatch, code, forbid_cores):
    _build(project)
    failure = TrackState("failed", 4, clock.now() + timedelta(seconds=400), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failure))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    before = project.layout.status.read_bytes()
    writes = []
    real_write = coordinator.write_status
    monkeypatch.setattr(coordinator, "write_status", lambda layout, status: (writes.append(status), real_write(layout, status)))

    with monkeypatch.context() as patch:
        _fail_status_reads(patch, code)
        result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert writes == []
    assert project.layout.status.read_bytes() == before


def test_when_the_repair_cannot_be_written_nothing_runs_and_nothing_pending_moves(
    project, spawner, clock, put_marker, monkeypatch, dir_snapshot, forbid_cores,
):
    _build(project)
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("y",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))
    _corrupt(project)
    before = {
        name: dir_snapshot(directory)
        for name, directory in (
            ("dirty", project.layout.dirty_dir), ("requests", project.layout.requests_pending_dir),
            ("processing", project.layout.processing_dir),
        )
    }

    def no_space(layout, status):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(coordinator, "write_status", no_space)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert result.launch is None and spawner.calls == []
    assert project.layout.status.read_text(encoding="utf-8") == "{not json"
    log = _log(project)
    assert "status.json is corrupt, attempting to rebuild" in log and "cannot write the repaired status" in log
    assert "was rebuilt" not in log and "could not be kept" not in log
    assert before == {
        "dirty": dir_snapshot(project.layout.dirty_dir), "requests": dir_snapshot(project.layout.requests_pending_dir),
        "processing": dir_snapshot(project.layout.processing_dir),
    }
    assert len(before["processing"]) == 2 and len(before["dirty"]) == 1 and len(before["requests"]) == 1

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    assert read_status(project.layout).status_generation > StatusFile.rebuilt(clock.now()).status_generation
```

建立 `tests/runtime/test_trigger_status_repair.py`：

```python
"""wake_if_due and a status.json that cannot be parsed (spec 6.7): one repair worker is
started even with nothing pending; a fatal index never wakes; a status that cannot even be
read is not repair work: it never wakes by itself, but other due pending work still does."""
import errno
from pathlib import Path

import pytest

from agent_context.runtime import trigger
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, read_status
from agent_context.runtime.trigger import wake_if_due
from agent_context.runtime.wake import read_token
from agent_context.runtime.worker import worker_main
from agent_context.store import sync


@pytest.fixture
def config(project):
    return project.load()


def _build_index(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _corrupt(project):
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")


def test_a_corrupt_status_starts_exactly_one_repair_worker_even_with_nothing_pending(config, project, spawner, clock):
    _build_index(project)
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "already_pending"
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "already_pending"

    assert spawner.calls == [read_token(project.layout).token_id]


def test_after_the_repair_no_hook_wakes_another_worker(config, project, spawner, clock):
    _build_index(project)
    _corrupt(project)
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
    token_id = spawner.calls[-1]

    worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)

    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())
    assert read_token(project.layout) is None
    for _ in range(3):
        assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == [token_id]


def test_a_corrupt_status_with_no_index_yet_is_still_repaired(config, project, spawner, clock):
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_fatal_index_never_wakes_a_worker_for_a_corrupt_status(config, project, spawner, clock, make_db):
    make_db(project.db_path, schema_version=999)
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []
    assert project.layout.status.read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_does_not_wake_a_worker_when_nothing_is_pending(
    config, project, spawner, clock, monkeypatch, code,
):
    _build_index(project)
    project.layout.status.write_text("{}", encoding="utf-8")
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_status_that_was_never_written_is_not_a_reason_to_wake(config, project, spawner, clock):
    _build_index(project)

    assert not project.layout.status.exists()
    assert wake_if_due(config, project.layout, spawner, clock=clock) is None


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_still_wakes_a_worker_for_other_due_pending_work(
    config, project, spawner, clock, monkeypatch, code,
):
    _build_index(project)
    project.layout.status.write_text("{}", encoding="utf-8")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    real = Path.read_bytes
    censuses = []
    real_summary = trigger.pending_summary

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    def counting_summary(layout):
        censuses.append(layout)
        return real_summary(layout)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(trigger, "pending_summary", counting_summary)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"

    assert len(censuses) == 1
    assert spawner.calls == [read_token(project.layout).token_id]
```

`tests/runtime/test_coordinator_damaged.py` 的一個斷言（G1 的「從頭開始」改為 seed）：

```diff
diff --git a/tests/runtime/test_coordinator_damaged.py b/tests/runtime/test_coordinator_damaged.py
--- a/tests/runtime/test_coordinator_damaged.py
+++ b/tests/runtime/test_coordinator_damaged.py
@@ -96,7 +96,8 @@ def test_a_corrupt_status_file_is_rebuilt_from_the_initial_state_and_logged(proj
 
     assert result.outcome == "succeeded"
     status = read_status(project.layout)
-    assert (status.state, status.status_generation, status.full_sync.last_result) == ("idle", 2, "succeeded")
+    seed = StatusFile.rebuilt(clock.now()).status_generation
+    assert (status.state, status.status_generation, status.full_sync.last_result) == ("idle", seed + 2, "succeeded")
     assert "status.json is corrupt" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
 
 
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_status_rebuilt.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_coordinator_damaged.py -q -W error --tb=no
```

實際輸出（節錄，省略進度符號與時間）。8 個新測試在實作前就通過，就是上面說明的 characterization 測試；`test_coordinator_damaged.py` 其餘的測試本來就通過：

```text
=========================== short test summary info ============================
FAILED tests/runtime/test_status_rebuilt.py::test_the_generation_is_seeded_with_the_utc_epoch_in_microseconds
FAILED tests/runtime/test_status_rebuilt.py::test_the_seed_is_microseconds_not_seconds_and_not_one
FAILED tests/runtime/test_status_rebuilt.py::test_an_aware_time_in_another_zone_names_the_same_instant
FAILED tests/runtime/test_status_rebuilt.py::test_a_naive_time_is_refused_instead_of_being_read_as_local_time
FAILED tests/runtime/test_status_rebuilt.py::test_two_rebuilds_a_microsecond_apart_get_different_seeds
FAILED tests/runtime/test_status_rebuilt.py::test_the_seed_stays_below_the_json_safe_integer_limit_for_two_centuries
FAILED tests/runtime/test_status_rebuilt.py::test_both_tracks_start_over_and_nothing_else_is_filled_in
FAILED tests/runtime/test_status_rebuilt.py::test_the_rebuilt_status_survives_a_write_and_a_read_as_a_plain_json_integer
FAILED tests/runtime/test_coordinator_status_repair.py::test_a_corrupt_status_is_repaired_even_when_there_is_nothing_to_do
FAILED tests/runtime/test_coordinator_status_repair.py::test_the_repair_is_on_disk_before_any_other_step_of_the_run[recover_orphans]
FAILED tests/runtime/test_coordinator_status_repair.py::test_the_repair_is_on_disk_before_any_other_step_of_the_run[classify_db]
FAILED tests/runtime/test_coordinator_status_repair.py::test_the_repair_is_on_disk_before_any_other_step_of_the_run[pending_summary]
FAILED tests/runtime/test_coordinator_status_repair.py::test_the_repair_is_on_disk_before_any_other_step_of_the_run[claim]
FAILED tests/runtime/test_coordinator_status_repair.py::test_the_repair_charges_neither_track_and_later_transitions_count_up_from_the_new_seed
FAILED tests/runtime/test_coordinator_status_repair.py::test_a_rebuild_does_not_restart_from_a_small_generation_and_gives_a_different_notice_key
FAILED tests/runtime/test_coordinator_status_repair.py::test_a_corrupt_status_is_repaired_by_a_manual_writer_on_a_fatal_index_without_charging_anyone
FAILED tests/runtime/test_coordinator_status_repair.py::test_a_manual_reconcile_on_a_fatal_index_repairs_first_and_then_charges_its_own_failure
FAILED tests/runtime/test_coordinator_status_repair.py::test_when_the_repair_cannot_be_written_nothing_runs_and_nothing_pending_moves
FAILED tests/runtime/test_trigger_status_repair.py::test_a_corrupt_status_starts_exactly_one_repair_worker_even_with_nothing_pending
FAILED tests/runtime/test_trigger_status_repair.py::test_after_the_repair_no_hook_wakes_another_worker
FAILED tests/runtime/test_trigger_status_repair.py::test_a_corrupt_status_with_no_index_yet_is_still_repaired
FAILED tests/runtime/test_coordinator_damaged.py::test_a_corrupt_status_file_is_rebuilt_from_the_initial_state_and_logged
22 failed, 21 passed
```

- [ ] **Step 3：實作修復**

`src/agent_context/runtime/status.py`：

```diff
diff --git a/src/agent_context/runtime/status.py b/src/agent_context/runtime/status.py
--- a/src/agent_context/runtime/status.py
+++ b/src/agent_context/runtime/status.py
@@ -7,8 +7,8 @@ from __future__ import annotations
 
 import json
 import re
-from dataclasses import dataclass
-from datetime import datetime, timedelta
+from dataclasses import dataclass, replace
+from datetime import datetime, timedelta, timezone
 from typing import Literal
 
 from agent_context.runtime.statefiles import (
@@ -16,6 +16,7 @@ from agent_context.runtime.statefiles import (
     atomic_write_json,
     format_utc,
     parse_utc,
+    require_utc,
 )
 
 TrackName = Literal["full_sync", "incremental"]
@@ -30,6 +31,7 @@ HEARTBEAT_STALE_SECONDS = 60
 # nothing downstream ever does arithmetic on an absurd value.
 _MAX_FAILURE_COUNT = 1_000_000
 _RESULTS = ("succeeded", "completed_with_errors", "partial", "failed")
+_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
 
 
 @dataclass(frozen=True)
@@ -70,6 +72,18 @@ class StatusFile:
     def initial(cls) -> StatusFile:
         return cls(None, "idle", None, None, None, 0, TrackState.initial(), TrackState.initial())
 
+    @classmethod
+    def rebuilt(cls, now: datetime) -> StatusFile:
+        """What a writer writes over a status.json that was read but could not be parsed (spec 6.7).
+        Both tracks start over, and status_generation is seeded with the UTC Unix epoch in
+        microseconds instead of restarting at 0 or 1: the generation is only monotonic within one
+        valid status lineage, and a restart from a small number would reuse notice_keys that
+        readers have already shown. A microsecond seed is very likely unique per rebuild without
+        claiming to exceed the unreadable value, and stays below the JSON safe-integer limit
+        (2**53 - 1) until the year 2255."""
+        seed = (require_utc(now) - _EPOCH) // timedelta(microseconds=1)
+        return replace(cls.initial(), status_generation=seed)
+
 
 class StatusCorruptError(ValueError):
     """status.json exists but cannot be trusted (spec 6.7: observed as failed/status_corrupt)."""
```

`src/agent_context/runtime/coordinator.py`：

```diff
diff --git a/src/agent_context/runtime/coordinator.py b/src/agent_context/runtime/coordinator.py
--- a/src/agent_context/runtime/coordinator.py
+++ b/src/agent_context/runtime/coordinator.py
@@ -3,9 +3,9 @@ two tracks and releases (spec 5.5, 6.3, 6.4, 6.6-6.8). Every other entry point -
 CLI commands and the detached worker -- is a thin caller of run_writer().
 
 One run is: (manual commands) check sources, publish own request -> lock -> release own wake
-token -> read status -> recover leftovers -> classify the DB, census pending work -> one of three
-exclusive branches (A manual index on an unusable DB, B fatal DB accounting, C the normal
-run) -> unlock -> re-check and maybe wake a worker.
+token -> read status (a corrupt one is repaired first) -> recover leftovers -> classify the DB,
+census pending work -> one of three exclusive branches (A manual index on an unusable DB,
+B fatal DB accounting, C the normal run) -> unlock -> re-check and maybe wake a worker.
 """
 from __future__ import annotations
 
@@ -399,11 +399,29 @@ def _run_locked(
     try:
         # The status comes first: when it cannot be read, putting leftovers back into pending
         # would already be a change made on top of state we do not understand.
-        status = _load_status(layout, log)
+        status = _load_status(layout)
+    except (StatusUnreadableError, OSError) as exc:
+        log(f"cannot read the state directory, nothing was run: {exc!r}")
+        return _Locked(_io_failure(str(exc)), recheck=False)
+    if isinstance(status, StatusCorruptError):
+        # Read, but not parseable: repair it before anything else, so that the damage is gone
+        # whatever the rest of this run does, and without charging either track.
+        log(f"status.json is corrupt, attempting to rebuild it from the initial state: {status}")
+        status = StatusFile.rebuilt(clock.now())
+        try:
+            write_status(layout, status)
+        except Exception as exc:
+            log(f"cannot write the repaired status, nothing was run: {exc!r}")
+            return _Locked(_initial_write_failure(str(exc)), recheck=False)
+        log(
+            "status.json was rebuilt from the initial state; its previous backoff information could "
+            f"not be kept; status_generation restarts at {status.status_generation}"
+        )
+    try:
         recovery = recover_orphans(layout, current_run_id=run_id)
         db_state = classify_db(config.local.db_path)
         summary = pending_summary(layout)
-    except (StatusUnreadableError, OSError) as exc:
+    except OSError as exc:
         log(f"cannot read the state directory, nothing was run: {exc!r}")
         return _Locked(_io_failure(str(exc)), recheck=False)
     now = clock.now()
@@ -415,17 +433,16 @@ def _run_locked(
     return _branch_c(config, layout, lease, request, run_id, recovery.unknown, status, db_state, summary, now, clock, log)
 
 
-def _load_status(layout: StateLayout, log: Log) -> StatusFile:
-    """Only a file that was read and could not be parsed is rebuilt from the initial state.
-    A read error (StatusUnreadableError) propagates: replacing a status we merely failed to
-    read would erase every backoff."""
+def _load_status(layout: StateLayout) -> StatusFile | StatusCorruptError:
+    """The error means "read, but could not be parsed": the caller repairs it. A file that was never
+    written is the initial state. A read error (StatusUnreadableError) propagates: replacing a
+    status we merely failed to read would erase every backoff."""
     try:
         status = read_status(layout)
     except StatusUnreadableError:
         raise
     except StatusCorruptError as exc:
-        log(f"status.json is corrupt, rebuilding it from the initial state: {exc}")
-        return StatusFile.initial()
+        return exc
     return status if status is not None else StatusFile.initial()
 
 
```

`src/agent_context/runtime/trigger.py`：

```diff
diff --git a/src/agent_context/runtime/trigger.py b/src/agent_context/runtime/trigger.py
--- a/src/agent_context/runtime/trigger.py
+++ b/src/agent_context/runtime/trigger.py
@@ -11,7 +11,7 @@ from typing import TYPE_CHECKING
 from agent_context.runtime.observe import DbState, classify_db, due_tracks, is_fatal, writer_is_running
 from agent_context.runtime.pending import create_request, pending_request_covers, pending_summary
 from agent_context.runtime.statefiles import Clock, StateLayout
-from agent_context.runtime.status import read_status_lenient
+from agent_context.runtime.status import StatusCorruptError, StatusUnreadableError, read_status
 from agent_context.runtime.wake import LaunchOutcome, Spawner, try_launch
 
 if TYPE_CHECKING:
@@ -23,20 +23,30 @@ def wake_if_due(
 ) -> LaunchOutcome | None:
     """None when nothing is due. An unreadable state directory is reported to `log` and also
     means "nothing to do now", and so does a wake lock or token that cannot be used: the next
-    trigger looks again, and a caller that has already finished a run keeps that run's outcome."""
+    trigger looks again, and a caller that has already finished a run keeps that run's outcome.
+
+    A status.json that was read but cannot be parsed is itself due work (spec 6.7): one worker
+    is started to repair it even with nothing pending, unless the index is fatal. A status.json
+    that cannot be read at all is not: its content is unknown, and only a parse failure may be
+    rebuilt."""
     try:
-        status = read_status_lenient(layout)
+        try:
+            status, corrupt = read_status(layout), False
+        except StatusUnreadableError:
+            status, corrupt = None, False
+        except StatusCorruptError:
+            status, corrupt = None, True
         db_state = classify_db(config.local.db_path)
         now = clock.now()
-        # The census parses every pending request, so the two answers that need no census come first.
+        # The census parses every pending request, so the answers that need none come first.
         if is_fatal(db_state) or writer_is_running(status, now):
             return None
-        due = due_tracks(pending_summary(layout), status, db_state, now=now)
+        due = frozenset() if corrupt else due_tracks(pending_summary(layout), status, db_state, now=now)
     except OSError as exc:
         if log is not None:
             log(f"cannot inspect pending work: {exc!r}")
         return None
-    if not due:
+    if not (corrupt or due):
         return None
     try:
         return try_launch(layout, config.local.wake, spawner, clock=clock, log=log)
```

- [ ] **Step 4：執行並確認通過**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_status_rebuilt.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_coordinator_damaged.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests -q -W error
```

預期：第一行 `43 passed`；全套 `1591 passed`（Part B 結束時 1562 個，本階段新增 29 個）。

- [ ] **Step 5：寫 cooldown 的測試（缺口 2）**

建立 `tests/runtime/test_wake_cooldown.py`：

```python
"""The cooldown token (spec 6.4): an ordinary token with `cooldown: true`, installed by a
worker that could not record its outcome, honoured by try_launch with its own outcome."""
import fcntl
import json
import os
from datetime import timedelta

import pytest

from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.wake import install_cooldown, read_token, release_own_token, try_launch

WAKE = WakeSettings()


def _write_token(layout, clock, *, token_id="t-1", extra=None, age=0):
    payload = {"token_id": token_id, "owner_pid": 1234, "created_at": format_utc(clock.now() - timedelta(seconds=age))}
    layout.wake_token.write_text(json.dumps({**payload, **(extra or {})}), encoding="utf-8")


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, False), ({"cooldown": False}, False), ({"cooldown": True}, True), ({"cooldown": "yes"}, None), ({"cooldown": 1}, None)],
)
def test_the_cooldown_field_is_optional_and_only_a_boolean_counts(layout, clock, extra, expected):
    _write_token(layout, clock, extra=extra)

    token = read_token(layout)

    assert (token.cooldown if token is not None else None) == expected


def test_a_live_cooldown_is_reported_as_a_cooldown_and_spawns_nothing(layout, clock, spawner):
    _write_token(layout, clock, extra={"cooldown": True})
    before = layout.wake_token.read_bytes()

    assert try_launch(layout, WAKE, spawner, clock=clock) == "cooldown"

    assert spawner.calls == [] and layout.wake_token.read_bytes() == before


def test_a_live_worker_token_is_still_already_pending(layout, clock, spawner):
    _write_token(layout, clock)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "already_pending"


@pytest.mark.parametrize("age", [0, 59, 60])
def test_a_cooldown_is_still_valid_up_to_and_including_stale_seconds(layout, clock, spawner, age):
    _write_token(layout, clock, extra={"cooldown": True})
    clock.advance(age)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "cooldown"
    assert spawner.calls == []


def test_a_cooldown_older_than_stale_seconds_is_replaced_by_a_worker_token_and_a_worker_is_spawned(layout, clock, spawner):
    _write_token(layout, clock, token_id="old", extra={"cooldown": True})
    clock.advance(60.001)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"

    token = read_token(layout)
    assert token.token_id == spawner.calls[0] != "old"
    assert token.cooldown is False
    assert "cooldown" not in json.loads(layout.wake_token.read_bytes())


def test_a_cooldown_stamped_in_the_future_beyond_stale_seconds_is_not_trusted(layout, clock, spawner):
    _write_token(layout, clock, extra={"cooldown": True}, age=-61)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"


def test_installing_a_cooldown_writes_a_fresh_flagged_token(layout, clock):
    assert install_cooldown(layout, WAKE, clock=clock) is True

    token = read_token(layout)
    assert token.cooldown is True
    assert token.created_at == clock.now() and token.owner_pid == os.getpid()
    assert len(token.token_id) == 32
    assert sorted(path.name for path in layout.root.iterdir() if path.is_file()) == ["wake.lock", "wake.token"]


def test_a_cooldown_never_overwrites_another_live_token(layout, clock):
    _write_token(layout, clock, token_id="other", age=10)
    before = layout.wake_token.read_bytes()
    lines = []

    assert install_cooldown(layout, WAKE, clock=clock, own_token_id="mine", log=lines.append) is False

    assert layout.wake_token.read_bytes() == before
    assert len(lines) == 1 and "token other is still live" in lines[0]


def test_a_cooldown_does_not_overwrite_a_live_cooldown_either(layout, clock):
    _write_token(layout, clock, token_id="first", extra={"cooldown": True}, age=10)
    before = layout.wake_token.read_bytes()

    assert install_cooldown(layout, WAKE, clock=clock) is False
    assert layout.wake_token.read_bytes() == before


def test_a_stale_token_is_replaced(layout, clock):
    _write_token(layout, clock, token_id="old", age=61)

    assert install_cooldown(layout, WAKE, clock=clock) is True
    assert read_token(layout).token_id != "old" and read_token(layout).cooldown is True


def test_the_callers_own_token_is_replaced_even_while_it_is_live(layout, clock):
    _write_token(layout, clock, token_id="mine", age=1)

    assert install_cooldown(layout, WAKE, clock=clock, own_token_id="mine") is True

    token = read_token(layout)
    assert token.token_id != "mine" and token.cooldown is True


def test_releasing_the_original_token_afterwards_leaves_the_cooldown_alone(layout, clock):
    _write_token(layout, clock, token_id="mine", age=1)
    install_cooldown(layout, WAKE, clock=clock, own_token_id="mine")
    cooldown = layout.wake_token.read_bytes()

    release_own_token(layout, "mine")

    assert layout.wake_token.read_bytes() == cooldown


def test_a_guard_that_stays_busy_means_no_cooldown_and_no_exception(layout, clock):
    lines = []
    with open(layout.wake_lock, "a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        assert install_cooldown(layout, WAKE, clock=clock, log=lines.append) is False

    assert not layout.wake_token.exists()
    assert lines == ["cannot install a cooldown: the wake guard stayed busy"]


def test_a_token_that_cannot_be_written_means_no_cooldown_and_no_exception(layout, clock):
    layout.wake_token.mkdir()
    lines = []

    assert install_cooldown(layout, WAKE, clock=clock, log=lines.append) is False

    assert len(lines) == 1 and lines[0].startswith("cannot install a cooldown: ")


def test_installing_a_cooldown_touches_no_other_state_file(layout, clock):
    layout.status.write_text('{"keep": "me"}', encoding="utf-8")

    install_cooldown(layout, WAKE, clock=clock)

    assert layout.status.read_text(encoding="utf-8") == '{"keep": "me"}'
    assert sorted(path.name for path in layout.root.iterdir() if path.is_file()) == [
        "status.json", "wake.lock", "wake.token",
    ]
```

建立 `tests/runtime/test_worker_cooldown.py`：

```python
"""T1 (spec 6.4, 6.6): a detached worker whose outcome could not be recorded durably leaves a
wake cooldown, so consecutive hooks do not spawn a worker per hook against a state directory
that keeps failing. Only the detached worker does this; no track is touched."""
import errno
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import CoordinatorResult, RunRequest, run_writer, state_not_recorded
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import worker_main
from agent_context.store import sync


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _io_error(*args, **kwargs):
    raise OSError(errno.EIO, "I/O error")


def _arrange(project, clock):
    """An index, and a reconcile request waiting: every hook has a reason to wake a worker."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)


def _start(project, spawner, clock):
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def _work(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


# --- the four ways a run can fail to leave its outcome behind -------------------------------------

def _fault_repair_write(monkeypatch, project):
    project.layout.status.write_text("{broken", encoding="utf-8")

    def no_space(layout, status):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(coordinator, "write_status", no_space)


def _fault_writer_lock(monkeypatch, project):
    class BrokenLock:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise OSError(errno.EIO, "I/O error")

        def __exit__(self, *exc_info):
            return None

    monkeypatch.setattr(coordinator, "WriterLock", BrokenLock)


def _fault_status_read(monkeypatch, project):
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(errno.EIO, "I/O error")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def _fault_claim(monkeypatch, project):
    monkeypatch.setattr(coordinator, "claim", _io_error)


def _fault_disposition(monkeypatch, project):
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if "--request--" in self.name:
            raise PermissionError(errno.EACCES, "Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)


FAULTS = [
    pytest.param(_fault_repair_write, id="repair-write"),
    pytest.param(_fault_writer_lock, id="writer-lock"),
    pytest.param(_fault_status_read, id="status-read"),
    pytest.param(_fault_claim, id="claim"),
    pytest.param(_fault_disposition, id="disposition-rename"),
]


@pytest.mark.parametrize("fault", FAULTS)
def test_consecutive_hooks_within_the_cooldown_do_not_spawn_and_the_cooldown_expires_like_a_token(
    project, spawner, clock, monkeypatch, fault,
):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    fault(monkeypatch, project)

    assert _work(project, original, spawner, clock) == 0

    cooldown = read_token(project.layout)
    assert cooldown is not None and cooldown.cooldown is True and cooldown.token_id != original
    log = _log(project)
    assert "attempting a wake cooldown of 60s" in log and "wake cooldown of 60s installed" in log
    config = project.load()
    for _ in range(3):
        assert wake_if_pending(config, spawner=spawner, clock=clock) == "cooldown"
        clock.advance(10)
    assert spawner.calls == [original]

    clock.set(cooldown.created_at + timedelta(seconds=60))
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "cooldown"
    assert spawner.calls == [original]

    clock.set(cooldown.created_at + timedelta(seconds=60, microseconds=1))
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
    replacement = read_token(project.layout)
    assert replacement.cooldown is False and replacement.token_id == spawner.calls[-1] != cooldown.token_id

    monkeypatch.undo()
    assert _work(project, replacement.token_id, spawner, clock) == 0

    assert read_token(project.layout) is None
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert read_status(project.layout).state == "idle"


def test_the_original_workers_cleanup_does_not_delete_the_cooldown(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    _fault_writer_lock(monkeypatch, project)
    assert read_token(project.layout).token_id == original

    _work(project, original, spawner, clock)

    token = read_token(project.layout)
    assert token.cooldown is True and token.token_id != original


def test_a_cooldown_does_not_overwrite_a_valid_token_another_hook_installed_meanwhile(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    wake = project.load().local.wake
    others = []

    def another_hook_then_fail(layout, *, current_run_id):
        # The worker has given up its own token by now, so a hook is free to start another worker.
        assert try_launch(layout, wake, others.append, clock=clock) == "spawned"
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(coordinator, "recover_orphans", another_hook_then_fail)

    _work(project, original, spawner, clock)

    token = read_token(project.layout)
    assert token.token_id == others[0] and token.cooldown is False
    log = _log(project)
    assert "is still live" in log and "attempting a wake cooldown" in log and "installed" not in log


def test_a_cooldown_changes_no_track(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    failure = TrackState("failed", 3, clock.now() + timedelta(seconds=100), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), status_generation=7, full_sync=failure))
    before = project.layout.status.read_bytes()
    original = _start(project, spawner, clock)
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    _work(project, original, spawner, clock)

    assert read_token(project.layout).cooldown is True
    assert project.layout.status.read_bytes() == before


def test_a_cooldown_that_cannot_be_written_is_only_logged(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    project.layout.wake_token.mkdir()
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    assert _work(project, "no-such-token", spawner, clock) == 0

    log = _log(project)
    assert "attempting a wake cooldown" in log and "cannot install a cooldown" in log and "installed" not in log
    assert spawner.calls == [] and project.layout.wake_token.is_dir()


def test_a_manual_command_reports_its_failure_and_installs_no_cooldown(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    for kind in ("manual_reconcile", "manual_rebuild", "manual_index"):
        result = run_writer(project.load(), RunRequest(kind), spawner=spawner, clock=clock)
        assert (result.outcome, result.reason_code) == ("failed", "state_io_failed")
        assert read_token(project.layout) is None
    assert spawner.calls == []


def test_a_worker_that_recorded_its_outcome_leaves_no_token_and_no_cooldown(project, spawner, clock):
    _arrange(project, clock)
    original = _start(project, spawner, clock)

    _work(project, original, spawner, clock)

    assert read_token(project.layout) is None
    assert "cooldown" not in _log(project)


@pytest.mark.parametrize(
    ("reason", "status_write_failed", "disposition_failed", "expected"),
    [
        ("state_io_failed", None, False, True),
        ("state_write_failed", "initial", False, True),
        (None, "final", False, True),
        (None, None, True, True),
        ("lock_busy", None, False, False),
        ("internal_error", None, False, False),
        ("schema_newer", None, False, False),
        ("backoff", None, False, False),
        (None, None, False, False),
    ],
)
def test_the_cooldown_is_for_runs_whose_state_could_not_be_recorded_and_nothing_else(
    reason, status_write_failed, disposition_failed, expected,
):
    result = CoordinatorResult("failed", reason, None, None, None, None, status_write_failed, disposition_failed)

    assert state_not_recorded(result) is expected
```

- [ ] **Step 6：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_wake_cooldown.py tests/runtime/test_worker_cooldown.py -q -W error --tb=no
```

實際輸出（節錄；兩個檔案都因為匯入 `install_cooldown`／`state_not_recorded` 失敗而在收集階段中斷）：

```text
=========================== short test summary info ============================
ERROR tests/runtime/test_wake_cooldown.py
ERROR tests/runtime/test_worker_cooldown.py
!!!!!!!!!!!!!!!!!!! Interrupted: 2 errors during collection !!!!!!!!!!!!!!!!!!!!
2 errors
```

- [ ] **Step 7：實作 cooldown**

`src/agent_context/runtime/wake.py`：

```diff
diff --git a/src/agent_context/runtime/wake.py b/src/agent_context/runtime/wake.py
--- a/src/agent_context/runtime/wake.py
+++ b/src/agent_context/runtime/wake.py
@@ -2,9 +2,12 @@
 per burst of pending work, and a worker only ever removes its own token.
 
 Every create / replace / delete of wake.token happens inside the guard lock (wake.lock),
-which is held for microseconds. A launcher gives up after guard_wait_ms and leaves the
-work pending, and its spawn-failure cleanup is bounded the same way; a worker cleaning up
-its own token must not give up (release_own_token).
+which is held for microseconds. A token may also be a cooldown (spec 6.4): written by a worker
+that could not record its outcome durably, it keeps launchers from spawning another worker
+until it ages out like any token, and nobody owns it, so no worker ever deletes it.
+A launcher gives up after guard_wait_ms and leaves the work pending, and its spawn-failure
+cleanup is bounded the same way; a worker cleaning up its own token must not give up
+(release_own_token).
 """
 from __future__ import annotations
 
@@ -25,7 +28,7 @@ from agent_context.runtime.statefiles import Clock, StateLayout, atomic_write_js
 if TYPE_CHECKING:
     from agent_context.config.models import WakeSettings
 
-LaunchOutcome = Literal["spawned", "already_pending", "guard_busy", "spawn_failed"]
+LaunchOutcome = Literal["spawned", "already_pending", "cooldown", "guard_busy", "spawn_failed"]
 
 _GUARD_POLL_SECONDS = 0.002
 
@@ -35,6 +38,7 @@ class WakeToken:
     token_id: str
     owner_pid: int
     created_at: datetime
+    cooldown: bool = False
 
 
 class Spawner(Protocol):
@@ -70,13 +74,17 @@ def _guard(layout: StateLayout, *, wait_seconds: float, poll_seconds: float = _G
 
 def read_token(layout: StateLayout) -> WakeToken | None:
     """Unlocked read. A token that is missing, unparseable, incomplete or carries a naive
-    timestamp is None: all of them mean "no worker is responsible"."""
+    timestamp is None: all of them mean "no worker is responsible". `cooldown` is optional:
+    absent or false is an ordinary worker token, and anything but a boolean is damage."""
     try:
         data = json.loads(layout.wake_token.read_bytes())
         token_id, owner_pid = data["token_id"], data["owner_pid"]
         if not isinstance(token_id, str) or not token_id or isinstance(owner_pid, bool) or not isinstance(owner_pid, int):
             return None
-        return WakeToken(token_id, owner_pid, parse_utc(data["created_at"]))
+        cooldown = data.get("cooldown", False)
+        if not isinstance(cooldown, bool):
+            return None
+        return WakeToken(token_id, owner_pid, parse_utc(data["created_at"]), cooldown)
     except (OSError, ValueError, KeyError, TypeError, RecursionError):
         return None
 
@@ -91,13 +99,15 @@ def try_launch(
     layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clock: Clock, log: Callable[[str], None] | None = None,
 ) -> LaunchOutcome:
     """`log`, when given, receives one line for a failed spawn and one for a failed token
-    cleanup; neither changes the returned outcome."""
+    cleanup; neither changes the returned outcome. A live cooldown token is reported as
+    "cooldown", not "already_pending": no worker is on its way, the state directory is
+    known to be failing."""
     now = clock.now()
     try:
         with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
             existing = read_token(layout)
             if existing is not None and _is_live(existing, now, wake.stale_seconds):
-                return "already_pending"
+                return "cooldown" if existing.cooldown else "already_pending"
             token = WakeToken(secrets.token_hex(16), os.getpid(), now)
             atomic_write_json(
                 layout.wake_token,
@@ -122,6 +132,43 @@ def try_launch(
     return "spawned"
 
 
+def install_cooldown(
+    layout: StateLayout, wake: WakeSettings, *, clock: Clock, own_token_id: str | None = None,
+    log: Callable[[str], None] | None = None,
+) -> bool:
+    """A worker whose outcome could not be recorded durably (spec 6.4) leaves a cooldown token:
+    a new token_id, so the cleanup of the worker's own token can never delete it, aging out
+    after stale_seconds exactly like a worker token. Everything happens inside the guard lock.
+    A live token that is not the caller's own is left alone (that worker or cooldown already
+    holds the line); the caller's own token, which a run that failed before reaching the writer
+    lease has not released yet, is replaced. Returns whether a cooldown was installed. It never
+    raises: a guard or write failure is logged and means no cooldown, and there is no fallback."""
+    now = clock.now()
+    try:
+        with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
+            existing = read_token(layout)
+            if existing is not None and existing.token_id != own_token_id and _is_live(existing, now, wake.stale_seconds):
+                if log is not None:
+                    log(f"not installing a cooldown: token {existing.token_id} is still live")
+                return False
+            atomic_write_json(
+                layout.wake_token,
+                {
+                    "token_id": secrets.token_hex(16), "owner_pid": os.getpid(), "created_at": format_utc(now),
+                    "cooldown": True,
+                },
+            )
+    except _GuardBusy:
+        if log is not None:
+            log("cannot install a cooldown: the wake guard stayed busy")
+        return False
+    except Exception as exc:
+        if log is not None:
+            log(f"cannot install a cooldown: {exc!r}")
+        return False
+    return True
+
+
 def _delete_token_if_owned(layout: StateLayout, token_id: str) -> None:
     """Caller holds the guard lock."""
     current = read_token(layout)
```

`src/agent_context/runtime/coordinator.py`：

```diff
diff --git a/src/agent_context/runtime/coordinator.py b/src/agent_context/runtime/coordinator.py
--- a/src/agent_context/runtime/coordinator.py
+++ b/src/agent_context/runtime/coordinator.py
@@ -337,6 +337,15 @@ def _refuse_unknown_sources(config: AppConfig, sources: tuple[str, ...]) -> Coor
     return None
 
 
+def state_not_recorded(result: CoordinatorResult) -> bool:
+    """C24: a run that could not leave its outcome in the state directory -- a state I/O failure,
+    a status write that failed, or dispositions that could not all be applied -- will fail the
+    same way on the next trigger, so a detached worker follows it with a wake cooldown."""
+    return (
+        result.reason_code == "state_io_failed" or result.status_write_failed is not None or result.disposition_failed
+    )
+
+
 def _release_token(layout: StateLayout, token_id: str, log: Log) -> None:
     try:
         release_own_token(layout, token_id)
```

`src/agent_context/runtime/worker.py`：

```diff
diff --git a/src/agent_context/runtime/worker.py b/src/agent_context/runtime/worker.py
--- a/src/agent_context/runtime/worker.py
+++ b/src/agent_context/runtime/worker.py
@@ -9,10 +9,11 @@ import subprocess
 import sys
 import traceback
 from collections.abc import Sequence
+from functools import partial
 from pathlib import Path
 
 from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
-from agent_context.runtime.wake import Spawner, read_token, release_own_token
+from agent_context.runtime.wake import Spawner, install_cooldown, read_token, release_own_token
 from agent_context.runtime.worklog import log_event, open_capped_log
 
 
@@ -82,12 +83,25 @@ def _work(
                 f"worker start took {elapsed:.1f}s, over wake.spawn_timeout_seconds={config.local.wake.spawn_timeout_seconds}",
             )
 
-    from agent_context.runtime.coordinator import RunRequest, run_writer
+    from agent_context.runtime.coordinator import RunRequest, run_writer, state_not_recorded
 
     if spawner is None:
         spawner = spawn_detached(("--config-dir", str(config_dir), "--local-config", str(local_config)), layout)
-    run_writer(
+    result = run_writer(
         config,
         RunRequest("worker", wait_seconds=config.local.wake.lock_wait_seconds, token_id=token_id),
         spawner=spawner, clock=clock,
     )
+    if state_not_recorded(result):
+        # The cooldown carries a new token_id, so worker_main's cleanup of this worker's own
+        # token (which runs next) cannot delete it.
+        log_event(
+            layout, clock,
+            f"the outcome could not be recorded (reason={result.reason_code} "
+            f"status_write_failed={result.status_write_failed} disposition_failed={result.disposition_failed}), "
+            f"attempting a wake cooldown of {config.local.wake.stale_seconds}s",
+        )
+        if install_cooldown(
+            layout, config.local.wake, clock=clock, own_token_id=token_id, log=partial(log_event, layout, clock),
+        ):
+            log_event(layout, clock, f"wake cooldown of {config.local.wake.stale_seconds}s installed")
```

- [ ] **Step 8：執行並確認通過**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_wake_cooldown.py tests/runtime/test_worker_cooldown.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests/runtime -q -W error
```

預期：第一行 `41 passed`；第二行 `760 passed`。

- [ ] **Step 9：全套測試與重複執行**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1632 passed`。

並行與時序相關的測試各重複 3 次（兩個環境都要）：

```bash
for i in 1 2 3; do
  PYTHONPATH=src .venv/bin/pytest tests/runtime/test_wake.py tests/runtime/test_wake_multiprocess.py tests/runtime/test_wake_cooldown.py tests/runtime/test_worker.py tests/runtime/test_worker_detached.py tests/runtime/test_worker_cooldown.py tests/runtime/test_coordinator.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py -q -W error
  PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest tests/runtime/test_wake.py tests/runtime/test_wake_multiprocess.py tests/runtime/test_wake_cooldown.py tests/runtime/test_worker.py tests/runtime/test_worker_detached.py tests/runtime/test_worker_cooldown.py tests/runtime/test_coordinator.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_concurrency.py tests/runtime/test_crash_matrix.py -q -W error
done
```

預期：六次執行（每個環境各三次）每次都是 `172 passed`。

另外確認變更範圍：

```bash
git status --short
git diff --stat -- src
```

預期：`src` 的變更只有 `runtime/` 底下的 `status.py`、`coordinator.py`、`trigger.py`、`wake.py`、`worker.py`；測試只有上述 5 個新檔與 `test_coordinator_damaged.py` 的一個斷言。

- [ ] **Step 10：更新 spec v3.7（對應 C24）**

行為寫法，不寫實作名稱：6.4 補冷卻 token（觸發條件、`cooldown` 欄位、新的 token_id、不覆蓋有效 token、失敗只寫 log、launcher 回報「冷卻中」、只有 detached worker 寫入）與釋放後重新檢查要把「無法解析的 status」算進去；6.6 補修復寫入失敗的歸類，並指出哪些失敗會留下冷卻；6.7 補修復流程、seed、讀取失敗不是損壞、自動喚醒的條件；6.8 補冷卻不是退避；修訂紀錄補一行。

```diff
diff --git a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
--- a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
+++ b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
@@ -690,26 +690,31 @@ track 歸屬：可解析的 request、損壞的 request、損壞的 marker、檔
 
 1. Writer 完成工作後先釋放 lock。
 2. 釋放後重新列出 `dirty/`、`requests/pending/` 與遺留的 `processing/*`。
-3. 依 6.3 的到期判定：DB 不是 fatal，且有對應 track 已過退避期限（6.8）的 pending work 時，依下方的 wake token 規則啟動 detached worker。最後的 status 寫入失敗或套用處置失敗（6.6）時，本次不做這項喚醒，等下一次外部觸發。
+3. 依 6.3 的到期判定：DB 不是 fatal，且有對應 track 已過退避期限（6.8）的 pending work，或 `status.json` 無法解析（6.7）時，依下方的 wake token 規則啟動 detached worker。最後的 status 寫入失敗或套用處置失敗（6.6）時，本次不做這項喚醒，等下一次外部觸發。
 
-任何在步驟 2 之前出現的 marker 或 request 會被這次檢查看到；在步驟 2 之後出現的，其 launcher 在寫完檔案後才做喚醒判斷，此時 writer 已釋放 lock，launcher 依下方的 wake token 規則自行啟動 worker，或發現已有未過期的 token，由該 worker 負責：該 worker 取得 lock 後會處理它，等待逾時時會重新列出 pending work（見下方「Worker」）。退避期限內的工作除外，留待期限過後的下一次觸發（6.8）。因此 pending work 不會在沒有任何程序負責的情況下留下。
+任何在步驟 2 之前出現的 marker 或 request 會被這次檢查看到；在步驟 2 之後出現的，其 launcher 在寫完檔案後才做喚醒判斷，此時 writer 已釋放 lock，launcher 依下方的 wake token 規則自行啟動 worker，或發現已有未過期的 token，由該 worker 負責：該 worker 取得 lock 後會處理它，等待逾時時會重新列出 pending work（見下方「Worker」）。退避期限內的工作除外，留待期限過後的下一次觸發（6.8）；喚醒冷卻（見下方）期間內也一樣，沒有 worker 在處理，pending work 刻意留到冷卻期滿後的下一次觸發。除這兩種有明確期限的等待之外，pending work 不會在沒有任何程序負責的情況下留下。
 
 **Wake token 避免重複啟動**
 
-`state/wake.token` 表示「已有 worker 負責處理 pending work」。為了避免舊 worker 刪到新 worker 的 token，token 具有所有權，所有建立、過期取代與刪除動作都必須在 guard lock 內完成：
+`state/wake.token` 表示「已有 worker 負責處理 pending work」；冷卻 token（見下方）例外，它表示沒有 worker 在處理，只是在冷卻期間內暫不啟動新的 worker。為了避免舊 worker 刪到新 worker 的 token，token 具有所有權，所有建立、過期取代與刪除動作都必須在 guard lock 內完成：
 
-- Token 內容：`token_id`（隨機值）、`owner_pid`、`created_at`。
+- Token 內容：`token_id`（隨機值）、`owner_pid`、`created_at`；冷卻 token（見下方）另帶 `cooldown: true`，欄位不存在或為 false 就是一般的 worker token。
 - Token 寫入在 guard lock 內以「寫入暫存檔再 rename 成 `wake.token`」完成，確保讀者只會看到完整內容。若程序中途結束留下無法解析、欄位不完整，或 `created_at` 沒有 UTC offset 的 token，下一個 launcher 在 guard lock 內視其為失效並直接取代。
 - Guard lock：`state/wake.lock`，與 writer lock 分開，只在讀取並修改 `wake.token` 的極短期間持有。依用途有不同的等待規則：
   - **Launcher 的啟動嘗試**（hook、writer 釋放後重新檢查）：最多等 `guard_wait_ms`（預設 50 ms），取不到就放棄這次啟動，pending work 保留，由下一次觸發處理。
   - **持有 token 的 worker 清理自己的 token**：這是必要清理，不得在 50 ms 後放棄。worker 以短間隔重試取得 guard lock，直到刪除自己的 token，或確認 `wake.token` 已被其他 `token_id` 取代（或已不存在）為止。否則留下未過期的舊 token，會讓後續 launcher 誤以為已有 worker 待命而不啟動。
 - **啟動 worker**：在 guard lock 內讀取 `wake.token`。
   - 不存在：寫入新 token（新的 `token_id`），釋放 guard lock 後啟動 detached worker，並以參數把 `token_id` 傳給 worker。
-  - 存在且未過期：不啟動。
+  - 存在且未過期：不啟動；未過期的是冷卻 token 時，回報原因為「冷卻中」，與「已有 worker 負責」（未過期的一般 token）區分。
   - 存在且已過期（`created_at` 超過 `stale_seconds`）：以新 token 取代，再啟動 worker。
 - **刪除 token**：一律在 guard lock 內讀取 `wake.token`，只有 `token_id` 等於自己持有的值時才刪除；不相等表示 token 已被取代，不做任何動作。
 - **Worker**：以設有上限的方式等待 writer lock（`lock_wait_seconds`）。取得 lock 後依上述規則刪除自己的 token，再處理 pending work，最後依上方流程釋放並重新檢查。等待逾時時：先依上述規則刪除自己的 token，再重新列出 pending work；DB 不是 fatal 且有對應 track 已過退避期限的工作時，再做一次完整的 wake token 規則（同樣受 `guard_wait_ms` 限制），然後結束，pending work 保留。這一步避免「釋放 lock 的 writer 看到舊 token 而不啟動，緊接著等待中的 worker 逾時並刪除 token」造成 pending work 無人負責。
 - **啟動失敗**：launcher 啟動 detached worker 失敗時，只能依上述規則刪除自己剛建立的 token。
+- **喚醒冷卻**：狀態目錄持續不可用時，worker 無法把結果持久記錄下來（沒有 `next_retry_after` 可以擋住下一次觸發），每次 hook 都會再啟動一個 worker 重試。因此 detached worker 在執行結束時，若符合下列任一項（6.6），就在 guard lock 內留下一個冷卻 token：狀態目錄 I/O 失敗（`state_io_failed`）、開始時或最後的 status 寫入失敗，或套用處置中途失敗。
+  - 冷卻 token 使用新的 `token_id`，並在 worker 清理自己原本的 token 之前寫入，所以原 worker 的清理不會刪掉它；存活規則與一般 token 相同（`created_at` 與現在相差剛好 `stale_seconds` 仍有效，超過才失效，失效後可被取代並啟動 worker）。
+  - 已有另一個未過期的 token 時不覆蓋；worker 自己的原 token（執行在取得 writer lock 之前就失敗時還沒被釋放）則由冷卻 token 取代。
+  - 寫入或 guard lock 失敗只寫 log，不改變這次執行的結果，也不啟動另一個 worker，沒有備用檔案。
+  - 只有 detached worker 會寫入冷卻；手動指令直接回報實際的失敗。冷卻不寫入任何 track，不改變 `consecutive_failures` 或 `next_retry_after`，與 6.8 的退避各自獨立；期滿後下一次觸發照常判斷是否啟動 worker。
 - 被暫停後恢復的舊 worker，即使 token 已被取代，仍可能取得 writer lock 並處理 pending work；writer lock 保證同一時間只有一個 writer，因此不影響正確性。
 
 設定值：
@@ -784,9 +789,12 @@ incremental 的結果只依本次認領的目標路徑判定；與目標無關
 
 - 開始時寫入 `running` status 失敗：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_write_failed`，回報中標明是開始時的 status 寫入失敗，本次結束後不做 6.4 的喚醒。
 - 最後的 status 寫入失敗，或套用處置中途失敗：outcome 仍依下方的合併規則由同步核心的結果決定（不把已 commit 的 DB 變更改報成失敗），但本次結束後不做喚醒，等下一次外部觸發復原；已套用的處置不回退，其餘檔案留在 `processing/`，並寫入 log。
+- 修復損壞 `status.json` 的寫入失敗（6.7）：視為開始時的 status 寫入失敗，同樣不執行任何同步核心，也不移動任何 pending 或 `processing/` 檔案。
 - 其他狀態目錄的 I/O 失敗（建立目錄或 request、開啟 lock、讀取 `status.json`、列舉 pending、放回遺留檔案、認領）：不執行任何同步核心，outcome 為 `failed`、`reason_code: state_io_failed`，回報中不標示 status 寫入失敗（沒有任何 status 寫入失敗），本次結束後不做喚醒。`status.json` 讀取失敗（讀不到，而不是解析失敗）時，必須在動任何 pending 或 `processing/` 檔案之前結束，包括不放回上一個 writer 遺留的 `processing/` 檔案。
 - 同步核心丟出它沒有轉成結果的未預期例外（例如 `db_path` 的上層目錄不存在或不可寫）：該階段視為已執行且 `failed`，`reason_code: internal_error`。依 6.8 對該階段所屬的 track 記一次失敗並設定退避，認領的工作放回 pending，status 回到 `idle`（不停在 `running`），完整的錯誤堆疊寫入 log。指令以 `failed`（exit 1）結束並印出 JSON，不輸出錯誤堆疊。結束後的重新檢查照一般規則：該 track 已在退避期限內，不會立刻再喚醒 worker。
 
+上述的狀態目錄 I/O 失敗、任何一次 status 寫入失敗，以及處置套用失敗，都表示這次執行無法把結果持久記錄在狀態目錄，下一次觸發很可能以同樣方式失敗；detached worker 因此依 6.4 留下喚醒冷卻。
+
 **合併 outcome**：一次執行可能包含 full-sync 與 marker 兩個階段，每個階段的狀態為「已執行」（帶有上方的結果分類）、`skipped_backoff`（仍在退避期限內）、`skipped_unavailable`（因 DB 狀態而不能執行，原因為 `no_index`、`schema_mismatch` 或 `schema_newer`），或 `not_needed`（沒有工作）。「主要階段」：手動 `reconcile`／`rebuild` 為 full-sync 階段，手動 `index --paths` 為 marker 階段，detached worker 沒有主要階段。對外 outcome 依序套用第一條成立的規則：
 
 | 順序 | 條件 | outcome | reason_code |
@@ -817,7 +825,7 @@ incremental 的結果只依本次認領的目標路徑判定；與目標無關
 
 Writer 以原子方式更新 `state/status.json`，內容包含：`run_id`、`state`（`idle`／`running`）、`operation`、`started_at`、`heartbeat_at`、`status_generation`，以及 `full_sync`、`incremental` 兩條 track 各自的 `last_result`、`consecutive_failures`、`next_retry_after`、失敗原因（`full_sync` 另有 `failed_sources`）。不能只靠 PID 判斷 worker 是否存活。
 
-`status_generation` 只在 writer 寫入狀態轉換時遞增（開始執行、結束並寫入結果）；heartbeat 更新**不**遞增。
+`status_generation` 只在 writer 寫入狀態轉換時遞增（開始執行、結束並寫入結果）；heartbeat 更新**不**遞增。它只在同一份有效的 status 內單調遞增；損壞後重建會開啟新的世代（見下方）。
 
 兩條 track 的 `last_result` 只由各自的工作更新，規則見 6.6。
 
@@ -843,7 +851,13 @@ Writer 以原子方式更新 `state/status.json`，內容包含：`run_id`、`st
 
 Reader（hook、MCP、search CLI）只能讀 status、request 與 marker，**不能**嘗試取得 flock，也不能改寫任何狀態檔；若用 flock 檢查是否有 writer，reader 短暫持有 lock 的瞬間會讓真正的 writer 因取不到 lock 而延後。`stale_worker` 只是唯讀判斷，下一個真正取得 writer lock 的程序負責復原 `processing/*`、更新正式狀態並執行重試。Heartbeat 逾時門檻必須高於正常更新間隔，並在實際的睡眠與喚醒情境中測試。
 
-`status.json` 無法解析時，reader 回報 `failed`／`status_corrupt`，不改動任何檔案；只有取得 writer lock 的程序能以初始狀態重建它並寫入 log。`doctor` 在這個狀態下 exit 1。
+`status.json` 無法解析（讀得到內容，但解析失敗）時，reader 回報 `failed`／`status_corrupt`，不改動任何檔案；`doctor` 在這個狀態下 exit 1。只有取得 writer lock 的程序能修復它：
+
+- 修復發生在取得 lock 之後、放回遺留的 `processing/` 檔案、盤點 pending work 與任何階段之前，不論這次執行有沒有工作：以原子寫入的方式寫出重建的 status，兩條 track 都回到初始狀態，並在 log 說明原有的退避資訊因檔案損壞而無法保留。修復不算 `full_sync` 也不算 `incremental` 的失敗，兩條 track 的 `consecutive_failures` 都不增加。
+- 重建後的 `status_generation` 以重建當下的 UTC Unix epoch 微秒數作為 seed（不是秒，也不從 1 重新開始），之後每次狀態轉換照常加 1。重建開啟新的世代，seed 極可能與先前的值不同，但不保證大於損壞前無法讀取的舊值。不從 1 重新開始，是因為這會重複使用 reader 已經通知過的 `notice_key`。seed 低於 JSON 的安全整數上限（2^53 − 1）。
+- 修復的寫入失敗，視為開始時的 status 寫入失敗（6.6）：不執行任何同步核心，pending 與 `processing/` 的檔案都不動。
+- 讀不到內容（EIO、EACCES 等讀取失敗）不是損壞：內容未知，不得重建或覆寫（否則會忘記所有退避），依 6.6 的 `state_io_failed` 處理。讀取失敗本身不是需要修復的工作，不會單獨喚醒 worker；若另有已到期的 pending work，仍會依一般的到期判定喚醒；此時沒有可用的退避資訊，兩條 track 都視為已到期。
+- 自動喚醒（6.4）：`status.json` 無法解析、而且 DB 不是 fatal 時，即使沒有 pending work，也依一般的 wake token 與冷卻規則啟動一個 worker 來修復。DB 為 fatal 時不自動喚醒，但手動指令取得 writer lock 時仍會修復。修復之後這個條件消失，不會再喚醒。
 
 **唯讀探測的檔案副作用**：reader 與 launcher 判定 DB 狀態時，採用兩階段判定：先以 immutable 連線只確認主檔是否帶有本工具的 `meta`，再以 `mode=ro` 連線讀取 schema version 與 journal mode。保證如下：
 
@@ -872,6 +886,7 @@ delay = min(base_delay * 2^(consecutive_failures - 1), max_delay)
 - 手動 `index --paths` 取得 lock 時，若 `incremental` 仍在退避期限內，只留下 marker，不處理，回報 `deferred`／`backoff`。
 - 系統沒有計時器：退避期限到了之後，要等下一次 PostToolUse、`UserPromptSubmit` 或 SessionStart 觸發才會啟動 worker。
 - 自動事件不能帶 `--ignore-backoff`。
+- 喚醒冷卻（6.4）不是退避：它不改變任何 track 的 `consecutive_failures` 或 `next_retry_after`，與退避期限各自獨立判斷；冷卻期間內的自動觸發不啟動 worker。
 - 手動執行 `agent-context reconcile --ignore-backoff` 或 `agent-context rebuild --ignore-backoff` 可以略過等待；在同一次持有 lock 的期間，`full_sync` 與後續 marker 階段的 `incremental` 兩條 track 都略過退避。`index --paths` 沒有這個旗標。
 - 時鐘不一致：`next_retry_after` 比現在晚超過 `max_delay`（時鐘回撥或損壞的未來時間戳）時視為已到期；剛好等於 `max_delay` 仍未到期。未來的時間戳本身不增加失敗次數。
 
@@ -1249,6 +1264,7 @@ eval/
   - Plan 2b 最終審查後的補充：6.6 新增 `internal_error`（同步核心丟出未預期的例外）：該階段記一次 `failed` 並設定退避、認領的工作放回、status 回到 `idle`、錯誤堆疊寫入 log，指令以 `failed`（exit 1）結束；status 寫入發生任何錯誤（不只 I/O 錯誤）都依 `state_write_failed` 處理。
   - Plan 2b Part B 程式碼審查後的補充（codex-reviewer）：6.9 第 1 步由「建立 request」改為「確保有一筆 pending request 涵蓋這次需求」，已有涵蓋的 pending request 時不重複建立，`processing/` 內的 request 不算涵蓋，使 fatal DB 或持續部分失敗時連續的 SessionStart 不會讓 request 無限累積。
   - Plan 2b Part B 文件同步後的補充：6.7 規定寫入 `status.json` 的每個自由文字欄位，其中的 lone surrogate code point 在序列化時一律替換為 U+FFFD，其他 Unicode 原樣保留；原本只在 `internal_error` 的訊息上處理，現在涵蓋所有自由文字欄位。
+  - Plan 2b Part C 審查後的補充（codex-reviewer）：6.7 規定無法解析的 `status.json` 由下一次取得 writer lock 的執行在做任何其他事之前修復，不論有沒有工作；兩條 track 回到初始狀態且不算失敗，重建後的 `status_generation` 以 UTC Unix epoch 微秒數作為 seed 而不是從 1 重新開始；讀不到內容不是損壞，不得重建，也不會單獨喚醒 worker；無法解析且 DB 不是 fatal 時，沒有 pending work 也會啟動一個 worker 修復。6.4、6.6、6.8 新增喚醒冷卻：detached worker 的執行因狀態目錄 I/O 失敗、status 寫入失敗或處置套用失敗而無法持久記錄結果時，留下帶 `cooldown` 標記的 token，期間內 launcher 不啟動 worker，不改變任何 track；冷卻期間沒有 worker 在處理 pending work，6.4 因此把冷卻與退避並列為 pending work 可以有期限地等待的兩種情況。
 
 - v3.6（2026-10-08）：依真實資料量測結果修正（使用者決定）。
   - 3.7：ownership resolver 指紋的拓撲部分，從「整個 slug index」縮小為「該文件自己的 `claude_slug` 對應的 slug」。每列納入 canonical 目錄字串；pre-read slug 與 `parse()` 的 hint 共用同一個 adapter 方法，每個 adapter 都要明確實作（codex-reviewer msg 993）。v3.5 的做法在真實資料上，每次執行都要對約 20,000 個目錄執行 git（約 505 秒）；這只涉及被引用的 slug，正確性不變。
```

```bash
spec=docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
grep -nE 'install_cooldown|StatusFile|LaunchOutcome|try_launch|state_not_recorded|coordinator|lease' $spec
zhtw-mcp lint $spec | tail -4
```

預期：`grep` 沒有輸出（spec 只寫行為，不寫實作名稱）；`zhtw-mcp lint` 的 issue 數與修改前相同（88，皆為既有的用詞慣例與提示）。

- [ ] **Step 11：commit**

```bash
git add src/agent_context/runtime tests/runtime docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
git commit -m "Repair a corrupt status.json and cool down wakes when state cannot be recorded" -m "The writer that takes the lease rebuilds an unparseable status.json first, without charging either track and with status_generation seeded from the epoch in microseconds. A detached worker whose outcome could not be recorded leaves a cooldown token so consecutive hooks stop spawning workers."
```

---

### Task 12：狀態檔特殊檔案防護（`doctor` 的前置）

Part C 的順序是 Task 11 → Task 12 → Task 10。這個 Task 讓所有讀取狀態檔的共用程式碼在路徑的類型穩定（沒有被同時換掉）時，不再被 FIFO、裝置這類特殊檔案卡住；`doctor`（Task 10）依賴它，但它改的是 Part A／B 的 launcher、worker、coordinator 與 observed state 共用的讀取點，行為影響的範圍與「新增 `doctor`」不同，所以獨立成一個 Task：各自的 commit、完整測試與回退邊界（codex-reviewer 對 Task 10 的審查意見）。

**Files:**
- Modify: `src/agent_context/runtime/statefiles.py`（`read_regular_file`）、`src/agent_context/runtime/status.py`、`src/agent_context/runtime/wake.py`、`src/agent_context/runtime/worklog.py`、`src/agent_context/runtime/observe.py`
- Create: `tests/runtime/test_special_files.py`
- Modify: `tests/runtime/test_coordinator_status_repair.py`、`tests/runtime/test_trigger_status_repair.py`、`tests/runtime/test_worker_cooldown.py`（只改 status 讀取失敗的注入點，斷言不變）

**Interfaces:**
- Produces（共用，`agent_context.runtime.statefiles`）：`read_regular_file(path) -> bytes`：以 `O_NONBLOCK` 開檔、對**同一個** descriptor `fstat`、不是 regular file 就 `OSError`（`EINVAL`），之後才讀；遺失的檔案仍是 `FileNotFoundError`。
- 其他變更（簽名不變）：`status.read_status` 與 `wake.read_token` 改經 `read_regular_file` 讀取；`worklog.open_capped_log` 以 `O_NONBLOCK` 開檔並對同一個 descriptor `fstat`；`observe` 的 DB 路徑判定對不是 regular file 的路徑回 `unreadable`（即 `unrecognized`）。
- Consumes：`os.open`／`os.fstat`／`stat.S_ISREG`；沒有新的相依。

**設計要點：**
- **特殊檔案（FIFO、裝置）不能讓讀取者卡住（路徑類型穩定時）**（codex-reviewer 對 Task 10 的審查）：以 `open(path, O_RDONLY)` 讀 FIFO 會一直等到有人開寫端，`doctor`、hook launcher、worker 與 coordinator 都不能因此停住（前提是路徑的類型沒有被同時換掉，見下方殘餘風險）。調查（每個路徑放一個 FIFO，子程序加 timeout，修正前）：
  - **會卡住**：`wake.token`（`read_token` → `try_launch`、`install_cooldown`、`wake_if_due`、所有 launcher；卡住時還握著 guard lock，worker 清理自己 token 的 `release_own_token` 也在其中，之後的 launcher 只會因 guard 忙碌而放棄啟動）、`status.json`（`read_status` → `observe`、coordinator、`wake_if_due`、launcher）、`logs/worker.log`（`open_capped_log` 以 `O_WRONLY` 開 FIFO，沒有讀端就等；任何要寫 log 的路徑與 `spawn_detached`）、DB 路徑（sqlite 開 FIFO）。
  - **本來就不會卡住**：`dirty/`、`requests/pending/`、`processing/` 的項目（census、`claim`、`recover_orphans`、`pending_request_covers` 都先檢查 `is_file()`；只剩 `is_file()` 與讀取之間被換成 FIFO 的競爭窗口，沒有處理）；`wake.lock`、`writer.lock`（`open(..., "a+")` 對 FIFO 以 `io.UnsupportedOperation`（`OSError`）失敗，不會等）。
  - **修法（共用的讀取點，小而集中）**：`read_regular_file` 供 `read_status` 與 `read_token` 使用（讀不到一律是 `OSError`：`read_status` 本來就把 `OSError` 轉成 `StatusUnreadableError`，`read_token` 本來就把它當成沒有 token）；`open_capped_log` 加 `O_NONBLOCK` 並對同一個 descriptor `fstat`；`observe._path_state` 對不是 regular file 的 DB 路徑回 `unreadable`（即 `unrecognized`，不開啟）。符號連結照舊會被追蹤到它指向的檔案，判斷的是被指向的東西。Task 10 的 `doctor` 經由 `read_token` 得到 `unusable`，它自己的 `_read_log_tail` 用同樣的 `O_NONBLOCK`＋`fstat`。
  - 既有測試以 monkeypatch `Path.read_bytes` 注入 `status.json` 讀取失敗，`read_status` 不再經過它；三個測試檔的注入改到 `status.read_regular_file`（Step 4），斷言不變。

**測試對照（裁決 → 測試）：**
- 共用讀取點：`read_token`、`try_launch`、`install_cooldown`、`release_own_token`、`wake_if_due`、`read_status`、`observe`、`run_writer`、`log_event`、`open_capped_log`（含已有讀端的 FIFO 也必須拒絕，不寫入）、`classify_db`、`observe` 的 DB 路徑，FIFO 與指向 FIFO 的符號連結各一，以子程序加 10 秒 timeout 跑 → `test_special_files.py`（26 組）；`read_regular_file` 的單元行為（regular、符號連結到 regular、不存在、目錄、`/dev/null`、FIFO，共 6 個）。
- 既有的 status 讀取失敗注入（EIO、EACCES）仍然驗證同樣的行為 → `test_coordinator_status_repair.py`、`test_trigger_status_repair.py`、`test_worker_cooldown.py`。

**殘餘風險（明列）：**
- **DB 路徑的檢查與開啟之間**：`classify_db` 先以 `os.stat` 確認是 regular file，`schema.open_reader` 之後才以路徑開 sqlite；兩步之間若有人把 regular file 換成 FIFO，sqlite 的開檔仍會等下去（codex-reviewer 以替換探針重現）。這一輪**不**加有時間上限的 sqlite 開檔；防護的保證是「路徑類型穩定（沒有被同時換掉）時，不會卡住」。
- `pending.py` 的讀取先檢查 `is_file()` 再讀取，同樣有檢查與讀取之間被換成 FIFO 的窗口，沒有處理。
- `wake.lock`、`writer.lock` 是 FIFO 時 `open` 以 `OSError` 失敗而不是等待，沒有另外處理。
- 這些窗口都需要有人在檢查與開啟之間的瞬間替換路徑；沒有量測過它在實際環境中發生的可能性。

- [ ] **Step 1：寫特殊檔案的測試**

建立 `tests/runtime/test_special_files.py`：

```python
"""A FIFO (or a symlink to one) at a state-file path must not make a reader, a launcher, a
worker or the coordinator wait forever: opening a FIFO for reading or writing blocks until
somebody opens the other end. The guarantee holds while the path's type is stable; a path that
is swapped for a FIFO between a check and the open that follows it is not covered (the checks
that run before an open by path, such as the index path's, leave that window). Every scenario
runs in a child process with a timeout, so a regression fails this test instead of hanging the
suite."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TIMEOUT_SECONDS = 10

PRELUDE = """
import os, stat, sys
from datetime import datetime, timezone
from pathlib import Path

from agent_context.config.loader import load_config
from agent_context.runtime.statefiles import StateLayout


class Clock:
    def now(self):
        return datetime(2026, 10, 8, tzinfo=timezone.utc)


clock = Clock()
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
layout = StateLayout.for_config(config)
"""

STATUS_UNREADABLE = """
from agent_context.runtime.status import StatusUnreadableError, read_status
try:
    read_status(layout)
except StatusUnreadableError:
    print("unreadable")
"""

# (id, path under the state dir, child code, expected stdout)
SCENARIOS = [
    ("read_token", "wake.token", "from agent_context.runtime.wake import read_token\nprint(read_token(layout))", "None"),
    (
        "try_launch", "wake.token",
        "from agent_context.runtime.wake import try_launch\n"
        "print(try_launch(layout, config.local.wake, lambda token_id: None, clock=clock))",
        "spawned",
    ),
    (
        "install_cooldown", "wake.token",
        "from agent_context.runtime.wake import install_cooldown\n"
        "print(install_cooldown(layout, config.local.wake, clock=clock))",
        "True",
    ),
    (
        "release_own_token", "wake.token",
        "from agent_context.runtime.wake import release_own_token\nrelease_own_token(layout, 'x')\nprint('released')",
        "released",
    ),
    (
        "wake_if_due", "wake.token",
        "from agent_context.runtime.pending import create_request\n"
        "from agent_context.runtime.trigger import wake_if_due\n"
        "create_request(layout, operation='reconcile', scope='all', sources=(), reasons=('x',), clock=clock)\n"
        "print(wake_if_due(config, layout, lambda token_id: None, clock=clock))",
        "spawned",
    ),
    ("read_status", "status.json", STATUS_UNREADABLE, "unreadable"),
    (
        "observe", "status.json",
        "from agent_context.runtime.observe import observe\nobservation = observe(config, layout, clock=clock)\n"
        "print(observation.state, observation.reason)",
        "failed status_corrupt",
    ),
    (
        "wake_if_due_without_work", "status.json",
        "from agent_context.runtime.trigger import wake_if_due\n"
        "print(wake_if_due(config, layout, lambda token_id: None, clock=clock))",
        "None",
    ),
    (
        "run_writer", "status.json",
        "from agent_context.runtime.coordinator import RunRequest, run_writer\n"
        "result = run_writer(config, RunRequest('worker'), spawner=lambda token_id: None, clock=clock)\n"
        "print(result.outcome, result.reason_code)",
        "failed state_io_failed",
    ),
    (
        "log_event", "logs/worker.log",
        "from agent_context.runtime.worklog import log_event\nlog_event(layout, clock, 'hello')\n"
        "print(stat.S_ISREG(os.stat(layout.logs_dir / 'worker.log').st_mode))",
        "False",
    ),
    (
        "open_capped_log", "logs/worker.log",
        "from agent_context.runtime.worklog import open_capped_log\n"
        "reader = os.open(layout.logs_dir / 'worker.log', os.O_RDONLY | os.O_NONBLOCK)\n"
        "try:\n    open_capped_log(layout)\nexcept OSError:\n    print('refused')",
        "refused",
    ),
    (
        "classify_db", "index.db",
        "from agent_context.runtime.observe import classify_db\nprint(classify_db(config.local.db_path))",
        "unrecognized",
    ),
    (
        "observe_db", "index.db",
        "from agent_context.runtime.observe import observe\nobservation = observe(config, layout, clock=clock)\n"
        "print(observation.state, observation.reason)",
        "unavailable schema_mismatch",
    ),
]


def _make_special(project, tmp_path, relative, kind):
    target = project.state_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(target)
    else:
        fifo = tmp_path / "elsewhere.fifo"
        os.mkfifo(fifo)
        target.symlink_to(fifo)


def _run_child(project, child_env, code):
    try:
        completed = subprocess.run(
            [sys.executable, "-c", PRELUDE + code, str(project.config_dir), str(project.local_config)],
            env=child_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"blocked for more than {TIMEOUT_SECONDS}s on a special file")
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_fifo"])
@pytest.mark.parametrize(("name", "relative", "code", "expected"), SCENARIOS, ids=[item[0] for item in SCENARIOS])
def test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on(
    project, child_env, tmp_path, make_db, name, relative, code, expected, kind,
):
    project.layout.ensure_dirs()
    if relative != "index.db":
        make_db(project.db_path, last_clean_generation=1)
    _make_special(project, tmp_path, relative, kind)

    assert _run_child(project, child_env, code) == expected


# The unit tests import the helper inside the test, so the scenarios above run (and, before the fix, block)
# even where the helper does not exist yet.
def test_read_regular_file_returns_the_bytes_of_a_regular_file(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    path = tmp_path / "state.json"
    path.write_bytes(b'{"a": 1}')

    assert read_regular_file(path) == b'{"a": 1}'


def test_read_regular_file_follows_a_symlink_to_a_regular_file(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    (tmp_path / "real").write_bytes(b"data")
    (tmp_path / "link").symlink_to(tmp_path / "real")

    assert read_regular_file(tmp_path / "link") == b"data"


def test_read_regular_file_reports_a_missing_file_as_file_not_found(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    with pytest.raises(FileNotFoundError):
        read_regular_file(tmp_path / "missing")


@pytest.mark.parametrize("target", ["a directory", "/dev/null"])
def test_read_regular_file_refuses_what_is_not_a_regular_file(tmp_path, target):
    from agent_context.runtime.statefiles import read_regular_file

    path = tmp_path if target == "a directory" else Path(target)

    with pytest.raises(OSError, match="not a regular file") as raised:
        read_regular_file(path)
    assert not isinstance(raised.value, FileNotFoundError)


def test_read_regular_file_refuses_a_fifo_without_waiting(tmp_path, child_env):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    code = (
        "import sys\nfrom pathlib import Path\nfrom agent_context.runtime.statefiles import read_regular_file\n"
        "try:\n    read_regular_file(Path(sys.argv[1]))\nexcept OSError as exc:\n    print('refused', exc.errno)\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", code, str(fifo)], env=child_env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("read_regular_file blocked on a FIFO")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split()[0] == "refused"
```

- [ ] **Step 2：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_special_files.py -q -W error --tb=no
```

實際輸出（節錄）。被特殊檔案卡住的情境都撐到 10 秒的 timeout 才失敗（整組約 4 分鐘）：`wake.token`／`status.json` 的讀取、`worker.log` 的寫入開檔（沒有讀端時 `O_WRONLY` 開 FIFO 會一直等）、以及 DB 路徑的 sqlite 開檔；`read_regular_file` 還不存在，它的單元測試以 `ImportError` 失敗：

```text
=========================== short test summary info ============================
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[read_token-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[read_token-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[try_launch-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[try_launch-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[install_cooldown-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[install_cooldown-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[release_own_token-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[release_own_token-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[wake_if_due-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[wake_if_due-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[read_status-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[read_status-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[observe-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[observe-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[wake_if_due_without_work-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[wake_if_due_without_work-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[run_writer-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[run_writer-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[log_event-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[log_event-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[open_capped_log-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[open_capped_log-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[classify_db-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[classify_db-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[observe_db-fifo]
FAILED tests/runtime/test_special_files.py::test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on[observe_db-symlink_to_fifo]
FAILED tests/runtime/test_special_files.py::test_read_regular_file_returns_the_bytes_of_a_regular_file
FAILED tests/runtime/test_special_files.py::test_read_regular_file_follows_a_symlink_to_a_regular_file
FAILED tests/runtime/test_special_files.py::test_read_regular_file_reports_a_missing_file_as_file_not_found
FAILED tests/runtime/test_special_files.py::test_read_regular_file_refuses_what_is_not_a_regular_file[a directory]
FAILED tests/runtime/test_special_files.py::test_read_regular_file_refuses_what_is_not_a_regular_file[/dev/null]
FAILED tests/runtime/test_special_files.py::test_read_regular_file_refuses_a_fifo_without_waiting
32 failed
```

- [ ] **Step 3：修共用的讀取與開檔**

`read_regular_file` 放在 `statefiles.py`，三個會被特殊檔案卡住的共用讀取點改用它或同樣的做法：`status.py` 的 `read_status`、`wake.py` 的 `read_token`、`worklog.py` 的 `open_capped_log`，以及 `observe.py` 的 DB 路徑判定。`pending.py` 的讀取本來就先檢查 `is_file()`，不用改（見上方調查結果）。

```diff
diff --git a/src/agent_context/runtime/statefiles.py b/src/agent_context/runtime/statefiles.py
--- a/src/agent_context/runtime/statefiles.py
+++ b/src/agent_context/runtime/statefiles.py
@@ -6,9 +6,11 @@ crash leaves at most a `.tmp-*` leftover, which list_entries() never reports.
 """
 from __future__ import annotations
 
+import errno
 import json
 import os
 import secrets
+import stat
 from collections.abc import Iterator
 from contextlib import contextmanager
 from dataclasses import dataclass
@@ -106,6 +108,22 @@ class StateLayout:
             directory.mkdir(parents=True, exist_ok=True)
 
 
+def read_regular_file(path: Path) -> bytes:
+    """Read a state file without ever blocking on a special file. Opening a FIFO for reading
+    waits for a writer, so the file is opened non-blocking, the SAME descriptor is checked to be
+    a regular file (a symlink to a FIFO or a device is judged by what it points to), and only
+    then read. A file that is not regular is an OSError, exactly like one that cannot be read."""
+    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
+    try:
+        if not stat.S_ISREG(os.fstat(fd).st_mode):
+            raise OSError(errno.EINVAL, "not a regular file", str(path))
+    except BaseException:
+        os.close(fd)
+        raise
+    with os.fdopen(fd, "rb") as handle:
+        return handle.read()
+
+
 def fsync_dir(directory: Path) -> None:
     fd = os.open(directory, os.O_RDONLY)
     try:
```

```diff
diff --git a/src/agent_context/runtime/status.py b/src/agent_context/runtime/status.py
--- a/src/agent_context/runtime/status.py
+++ b/src/agent_context/runtime/status.py
@@ -16,6 +16,7 @@ from agent_context.runtime.statefiles import (
     atomic_write_json,
     format_utc,
     parse_utc,
+    read_regular_file,
     require_utc,
 )
 
@@ -230,7 +231,7 @@ def _status_from_dict(data: object) -> StatusFile:
 
 def read_status(layout: StateLayout) -> StatusFile | None:
     try:
-        raw = layout.status.read_bytes()
+        raw = read_regular_file(layout.status)
     except FileNotFoundError:
         return None
     except OSError as exc:
```

```diff
diff --git a/src/agent_context/runtime/wake.py b/src/agent_context/runtime/wake.py
--- a/src/agent_context/runtime/wake.py
+++ b/src/agent_context/runtime/wake.py
@@ -23,7 +23,15 @@ from dataclasses import dataclass
 from datetime import datetime, timedelta
 from typing import TYPE_CHECKING, Literal, Protocol
 
-from agent_context.runtime.statefiles import Clock, StateLayout, atomic_write_json, format_utc, parse_utc, synced_dirs
+from agent_context.runtime.statefiles import (
+    Clock,
+    StateLayout,
+    atomic_write_json,
+    format_utc,
+    parse_utc,
+    read_regular_file,
+    synced_dirs,
+)
 
 if TYPE_CHECKING:
     from agent_context.config.models import WakeSettings
@@ -77,7 +85,7 @@ def read_token(layout: StateLayout) -> WakeToken | None:
     timestamp is None: all of them mean "no worker is responsible". `cooldown` is optional:
     absent or false is an ordinary worker token, and anything but a boolean is damage."""
     try:
-        data = json.loads(layout.wake_token.read_bytes())
+        data = json.loads(read_regular_file(layout.wake_token))
         token_id, owner_pid = data["token_id"], data["owner_pid"]
         if not isinstance(token_id, str) or not token_id or isinstance(owner_pid, bool) or not isinstance(owner_pid, int):
             return None
```

```diff
diff --git a/src/agent_context/runtime/worklog.py b/src/agent_context/runtime/worklog.py
--- a/src/agent_context/runtime/worklog.py
+++ b/src/agent_context/runtime/worklog.py
@@ -3,7 +3,9 @@
 log_event swallows every error."""
 from __future__ import annotations
 
+import errno
 import os
+import stat
 
 from agent_context.runtime.statefiles import Clock, StateLayout, format_utc
 
@@ -23,10 +25,20 @@ def _rotate_if_needed(layout: StateLayout) -> None:
 
 def open_capped_log(layout: StateLayout) -> int:
     """A descriptor for appending to worker.log. A log above the cap is first moved to
-    worker.log.1 (replacing the previous backup), so at most two files of about the cap exist."""
+    worker.log.1 (replacing the previous backup), so at most two files of about the cap exist.
+    A worker.log that is not a regular file (a FIFO would block the open until a reader shows up)
+    is an OSError: the open is non-blocking and the same descriptor is checked."""
     layout.logs_dir.mkdir(parents=True, exist_ok=True)
     _rotate_if_needed(layout)
-    return os.open(layout.logs_dir / LOG_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
+    path = layout.logs_dir / LOG_NAME
+    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK, 0o600)
+    try:
+        if not stat.S_ISREG(os.fstat(fd).st_mode):
+            raise OSError(errno.EINVAL, "not a regular file", str(path))
+    except BaseException:
+        os.close(fd)
+        raise
+    return fd
 
 
 def log_event(layout: StateLayout, clock: Clock, message: str) -> None:
```

```diff
diff --git a/src/agent_context/runtime/observe.py b/src/agent_context/runtime/observe.py
--- a/src/agent_context/runtime/observe.py
+++ b/src/agent_context/runtime/observe.py
@@ -12,6 +12,7 @@ from __future__ import annotations
 
 import os
 import sqlite3
+import stat
 from dataclasses import dataclass
 from datetime import datetime, timedelta
 from pathlib import Path
@@ -60,12 +61,15 @@ def _path_state(db_path: Path) -> Literal["missing", "present", "unreadable"]:
     # os.stat rather than Path.exists(): exists() swallows PermissionError on 3.14 but raises
     # it on 3.13, and an unreadable path must never be mistaken for "no index yet".
     try:
-        os.stat(db_path)
+        mode = os.stat(db_path).st_mode
     except (FileNotFoundError, NotADirectoryError):
         return "missing"
     except OSError:
         return "unreadable"
-    return "present"
+    # Opening a FIFO with sqlite would wait for a writer; anything that is not a regular file
+    # cannot be our index and must not be opened. The check and the later open by path are two
+    # steps: a regular file swapped for a FIFO in between still blocks (documented residual risk).
+    return "present" if stat.S_ISREG(mode) else "unreadable"
 
 
 def _probe_db(db_path: Path) -> tuple[DbState, int | None]:
```

- [ ] **Step 4：把既有測試的 status 讀取失敗注入改到新的讀取點**

三個既有測試檔用 monkeypatch `Path.read_bytes`（只對 `status.json`）來注入 EIO／EACCES；`read_status` 現在不經過 `Path.read_bytes`，注入改成替換 `status.read_regular_file`。斷言與測試名稱都不變。

```diff
diff --git a/tests/runtime/test_coordinator_status_repair.py b/tests/runtime/test_coordinator_status_repair.py
--- a/tests/runtime/test_coordinator_status_repair.py
+++ b/tests/runtime/test_coordinator_status_repair.py
@@ -4,11 +4,11 @@ anything else and without charging a track; one that cannot be read at all is ne
 import errno
 from dataclasses import replace
 from datetime import timedelta
-from pathlib import Path
 
 import pytest
 
 from agent_context.runtime import coordinator
+from agent_context.runtime import status as status_module
 from agent_context.runtime.coordinator import RunRequest, run_writer
 from agent_context.runtime.observe import notice_key, observe
 from agent_context.runtime.pending import claim, create_request, new_run_id
@@ -35,14 +35,10 @@ def _log(project):
 
 
 def _fail_status_reads(monkeypatch, code):
-    real = Path.read_bytes
+    def read(path):
+        raise OSError(code, "injected")
 
-    def read_bytes(self):
-        if self.name == "status.json":
-            raise OSError(code, "injected")
-        return real(self)
-
-    monkeypatch.setattr(Path, "read_bytes", read_bytes)
+    monkeypatch.setattr(status_module, "read_regular_file", read)
 
 
 @pytest.fixture
```

```diff
diff --git a/tests/runtime/test_trigger_status_repair.py b/tests/runtime/test_trigger_status_repair.py
--- a/tests/runtime/test_trigger_status_repair.py
+++ b/tests/runtime/test_trigger_status_repair.py
@@ -2,10 +2,10 @@
 started even with nothing pending; a fatal index never wakes; a status that cannot even be
 read is not repair work: it never wakes by itself, but other due pending work still does."""
 import errno
-from pathlib import Path
 
 import pytest
 
+from agent_context.runtime import status as status_module
 from agent_context.runtime import trigger
 from agent_context.runtime.launch import wake_if_pending
 from agent_context.runtime.pending import create_request
@@ -16,6 +16,13 @@ from agent_context.runtime.worker import worker_main
 from agent_context.store import sync
 
 
+def _fail_status_reads(monkeypatch, code):
+    def read(path):
+        raise OSError(code, "injected")
+
+    monkeypatch.setattr(status_module, "read_regular_file", read)
+
+
 @pytest.fixture
 def config(project):
     return project.load()
@@ -80,14 +87,7 @@ def test_a_status_that_cannot_be_read_does_not_wake_a_worker_when_nothing_is_pen
 ):
     _build_index(project)
     project.layout.status.write_text("{}", encoding="utf-8")
-    real = Path.read_bytes
-
-    def read_bytes(self):
-        if self.name == "status.json":
-            raise OSError(code, "injected")
-        return real(self)
-
-    monkeypatch.setattr(Path, "read_bytes", read_bytes)
+    _fail_status_reads(monkeypatch, code)
 
     assert wake_if_due(config, project.layout, spawner, clock=clock) is None
     assert spawner.calls == []
@@ -107,20 +107,14 @@ def test_a_status_that_cannot_be_read_still_wakes_a_worker_for_other_due_pending
     _build_index(project)
     project.layout.status.write_text("{}", encoding="utf-8")
     create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
-    real = Path.read_bytes
     censuses = []
     real_summary = trigger.pending_summary
 
-    def read_bytes(self):
-        if self.name == "status.json":
-            raise OSError(code, "injected")
-        return real(self)
-
     def counting_summary(layout):
         censuses.append(layout)
         return real_summary(layout)
 
-    monkeypatch.setattr(Path, "read_bytes", read_bytes)
+    _fail_status_reads(monkeypatch, code)
     monkeypatch.setattr(trigger, "pending_summary", counting_summary)
 
     assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
```

```diff
diff --git a/tests/runtime/test_worker_cooldown.py b/tests/runtime/test_worker_cooldown.py
--- a/tests/runtime/test_worker_cooldown.py
+++ b/tests/runtime/test_worker_cooldown.py
@@ -9,6 +9,7 @@ from pathlib import Path
 import pytest
 
 from agent_context.runtime import coordinator
+from agent_context.runtime import status as status_module
 from agent_context.runtime.coordinator import CoordinatorResult, RunRequest, run_writer, state_not_recorded
 from agent_context.runtime.launch import wake_if_pending
 from agent_context.runtime.pending import create_request, pending_summary
@@ -70,14 +71,10 @@ def _fault_writer_lock(monkeypatch, project):
 
 
 def _fault_status_read(monkeypatch, project):
-    real = Path.read_bytes
-
-    def read_bytes(self):
-        if self.name == "status.json":
-            raise OSError(errno.EIO, "I/O error")
-        return real(self)
+    def read(path):
+        raise OSError(errno.EIO, "I/O error")
 
-    monkeypatch.setattr(Path, "read_bytes", read_bytes)
+    monkeypatch.setattr(status_module, "read_regular_file", read)
 
 
 def _fault_claim(monkeypatch, project):
```

- [ ] **Step 5：執行並確認通過**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_special_files.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_worker_cooldown.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests -q -W error
```

預期：第一行 `73 passed`；全套 `1664 passed`（Task 11 結束時 1632 個，本階段新增 32 個，既有測試沒有增減）。

- [ ] **Step 6：全套測試與重複執行**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1664 passed`。

特殊檔案與受影響的既有測試在每個環境各重複 3 次：

```bash
for i in 1 2 3; do
  PYTHONPATH=src .venv/bin/pytest tests/runtime/test_special_files.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_worker_cooldown.py -q -W error
  PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest tests/runtime/test_special_files.py tests/runtime/test_coordinator_status_repair.py tests/runtime/test_trigger_status_repair.py tests/runtime/test_worker_cooldown.py -q -W error
done
```

預期：六次執行每次都是 `73 passed`。

另外確認變更範圍：

```bash
git status --short
git diff --stat -- src tests
```

預期：`src` 的變更只有 `runtime/` 底下的 `statefiles.py`、`status.py`、`wake.py`、`worklog.py`、`observe.py`；測試是新檔 `test_special_files.py`，加上 3 個既有測試檔的 status 讀取注入（沒有改動任何斷言）。

- [ ] **Step 7：commit**

```bash
git add src/agent_context/runtime tests/runtime
git commit -m "Stop state-file readers from blocking on special files" -m "A FIFO at status.json, wake.token, worker.log or the index path used to make the reader, launcher, worker or coordinator wait for a writer that never comes. State files are now opened non-blocking and checked with fstat on the same descriptor, so anything that is not a regular file is treated as unreadable. The check and a later open by path are still two steps, so a path swapped concurrently is not covered."
```

### Task 10：`doctor`

`doctor` 把前面各 Task 留下的狀態一次呈現出來：observed state 與原因、兩條 track、pending work、wake token（worker token 與 cooldown 分開）、worker log 的近期紀錄（以及 `worker.log` 不是一般檔案、`wake.token` 本身是目錄這兩種讓自動啟動的 detached worker 無法啟動的問題）、各 source root 的列舉時間，以及 discovery 與 DB repo manifest 的差異。它是 reader（spec 6.7）：唯讀、不取得任何 lock、不修復任何東西。展開時的依據是 spec 6.1、6.4、6.7、6.10、3.3 與 C14、C19、C24；Part C 的細節與偏離見上方「Part C 展開說明（Task 10）」。

**前置：** 本 Task 依賴 Task 12（`read_token`、`read_status`、`open_capped_log`、`classify_db` 在路徑類型穩定時已不會被 FIFO 等特殊檔案卡住）；`test_doctor_special_files.py` 在沒有 Task 12 的樹上會逾時失敗。

**Part C 驗收阻擋項已由 Task 11 完成**（契約見 C24）：損壞的 `status.json` 由下一個取得 writer lock 的程序修復（DB 不是 fatal 時，下一個 hook 會自動喚醒 repair worker），持續發生的 `state_io_failed` 由 wake cooldown 節流。骨架在這裡原本把兩項寫成未完成的阻擋項，並把 `status_corrupt` 的建議寫成「下一次 writer 會重建」；兩者都已過時。`doctor` 只負責把這些狀態與修復路徑顯示出來。

**Files:**
- Create: `src/agent_context/runtime/doctor.py`
- Modify: `src/agent_context/cli.py`（`doctor [--json]`）
- Modify（共用修正，Step 0）: `src/agent_context/pipeline.py`、`tests/test_pipeline.py`；Create: `tests/store/test_sync_git_error.py`
- Create: `tests/runtime/test_doctor_states.py`、`tests/runtime/test_doctor_wake_and_log.py`、`tests/runtime/test_doctor_discovery.py`、`tests/runtime/test_doctor_readonly.py`、`tests/runtime/test_doctor_cli.py`、`tests/runtime/test_doctor_special_files.py`
- Modify: `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（6.1、6.10 與修訂紀錄）

**Interfaces:**
- Produces（`agent_context.runtime.doctor`）：
  - `DoctorReport`（`@dataclass(frozen=True)`，欄位都是凍結的資料型別或 tuple）：`generated_at`、`state`、`reason`、`status_generation`、`state_dir`、`db_path`、`db_state`（`missing`／`ok`／`older`／`newer`／`unrecognized`）、`index_error`（index 打不開，或 `source_roots`／`repos` 的欄位值不是 schema 規定的文字，例如被手動改成 BLOB；此時報告照常完整輸出，discovery 的 baseline 是 `unavailable`）、`status`（`file` 為 `ok`／`absent`／`corrupt`／`unreadable`，另有 `state`／`operation`／`run_id`／`heartbeat_age_seconds`）、`full_sync`／`incremental`（`last_result`／`consecutive_failures`／`next_retry_after`／`reason`／`message`／`failed_sources`；`status.json` 讀不到時為 `None`）、`pending`（`full_sync_work`／`incremental_work`／`corrupt`／`processing`／`requests`／`oldest_created_at`；目錄無法列舉時為 `None`，原因在 `pending_error`）、`wake`（`state` 為 `none`／`worker`／`cooldown`／`worker_expired`／`cooldown_expired`／`unusable`，另有 `created_at`／`owner_pid`／`age_seconds`／`stale_seconds`／`remaining_seconds`）、`wake_token_error`（`str | None`：`wake.token` 本身是目錄（以 `os.lstat` 判斷，不解析符號連結）時是 `WAKE_TOKEN_IS_DIRECTORY` 那一句，其餘為 `null`）、`log_events`（`category` 為 `spawn`／`cooldown`／`repair`，加上 `line`）、`worker_log_error`（`str | None`：`logs/worker.log` 存在但不是一般檔案時是 `WORKER_LOG_NOT_REGULAR` 那一句，其餘為 `null`）、`source_roots`（`source_root_id`／`kind`／`last_enum_status`／`last_enum_at`／`age_seconds`）、`discovery`（`baseline` 為 `present`／`none`／`unavailable`，`complete`、`observed_repos`、`new`／`vanished`／`ownership_changed`／`ambiguous`、`scan_root_errors`、`git_errors`（被 Git 拒絕的 repo，形狀同 `new` 的 entry，依 `repo_identity` 排序；非空時 `complete` 為 `false`）、`identity_error`、`error`）、`suggestions`（句子，指令放在反引號內）。
  - `collect(config, *, clock) -> DoctorReport`；`exit_code(report) -> int`（C14）；`to_dict(report)`（欄位原樣加上 `exit_code`）；`render_json(report) -> str`（排序鍵、縮排、UTF-8、時間戳為 UTC ISO）；`render_text(report) -> str`；兩者都在輸出邊界把 lone surrogate code point 換成 U+FFFD，其他 Unicode 原樣保留。
  - 常數 `LOG_TAIL_BYTES`（256 KiB）、`LOG_EVENT_LIMIT`（10）、`COOLDOWN_ADVICE`（cooldown 的固定建議文字）、`STATE_UNREADABLE`、`WORKER_LOG_NOT_REGULAR`（`"worker.log is not a regular file; automatic detached workers cannot start"`）、`WAKE_TOKEN_IS_DIRECTORY`（`"wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start"`）。
  - CLI：`agent-context doctor [--config-dir D] [--local-config P] [--json]`。
- Consumes：`observe`／`classify_db`（observed state 與 DB 狀態，原樣採用，不重新判定）、`read_status`、`pending_summary`、`read_token`／`_is_live`（與 launcher 同一個 token 存活規則）、`worklog.LOG_NAME`、`pipeline.plan_run`（與 reconcile 同一份 discovery；`discovery_complete` 在任何 repo 被 Git 拒絕時為 `False`，是 Step 0 的共用修正）、`schema.open_reader`／`read_meta`。
- 輸出的 observed state 欄位在 JSON 是 `state`／`reason`（spec 6.1：腳本讀 `state` 欄位），文字輸出的第一行是 `state: <state> (<reason>)`，第二行是 `exit code: N`。

**設計要點：**
- **一次 `collect` 的讀取順序與一致性**：先 `observe`（observed state 的唯一來源），再各自讀 `status.json`、DB 狀態、pending、token、log、index 內容，最後做 discovery。各項是獨立的唯讀快照，不保證彼此之間的一致性（writer 可能在中間完成一次執行）；這是 reader 的既有性質（spec 6.7），`doctor` 不為它加鎖。
- **observed state 完全沿用 `observe`**；唯一的例外是 `observe` 因為 pending census 的 `OSError`（例如 `dirty/` 不是目錄、沒有讀取權限）而拋出時，`doctor` 報告 `failed`／`state_unreadable`（exit 1），並在 `pending_error` 與建議中寫出原因。這一列不在 spec 6.7 的判定表裡，只出現在 `doctor`（見「偏離」第 1 點）。
- **`status.json` 三種異常分開顯示**：`absent`（從未寫過，兩條 track 以初始狀態顯示）、`corrupt`（讀得到但無法解析）、`unreadable`（讀不到：EIO、EACCES）。後兩種在 `observe` 都是 `failed`／`status_corrupt`（`StatusUnreadableError` 是 `StatusCorruptError` 的子類別），但建議不同：損壞時說明 repair worker 會自動啟動、`agent-context reconcile` 可以立刻修復、舊的退避資訊無法保留；讀不到時說明 writer 不會覆寫它（Task 11：只有讀得到但無法解析的檔案會被重建），要檢查權限與檔案系統。兩種情況的 `full_sync`／`incremental` 都是 `None`（內容未知，不編造）。
- **wake token 六種狀態**：`none`；`worker`／`cooldown`（未過期，存活判定是 `wake._is_live`，與 `try_launch` 同一個函式：`abs(now - created_at) <= stale_seconds`，等號仍有效，未來時間戳以距離計算）；`worker_expired`／`cooldown_expired`（下一次觸發會取代並啟動 worker）；`unusable`（檔案存在但讀不出：損壞、欄位不全、沒有 UTC offset、`cooldown` 不是布林、路徑不是一般檔案或 `stat` 失敗；除了路徑本身是目錄這一種（見下方 `wake_token_error`），launcher 會視為失效並取代）。`state_dir` 本身是檔案時，token 路徑不可能存在，視為 `none`（與 `observe` 對 DB 路徑的處理一致）。`remaining_seconds` 是 `stale_seconds` 減去年齡的距離，期滿或過期為 0。文字輸出把兩種身分寫成不同的句子：`a worker is responsible for the pending work` 與 `NO worker is handling the work`。cooldown 未過期時，建議固定加上 `COOLDOWN_ADVICE`（目前沒有 worker 在處理、請檢查 `state_dir` 的權限、檔案系統與 I/O、cooldown 期滿後再重試）；過期的 cooldown 與一般 token 都不加。
- **worker log 只做有上限的尾端讀取**：以 `O_NONBLOCK` 開啟 `logs/worker.log`（唯讀、不建立）、對同一個 descriptor `fstat` 確認是 regular file，僅讀取最後 `LOG_TAIL_BYTES` 個位元組；只有窗口從行中間開始時才丟掉第一行（窗口前一個位元組不是換行才算；剛好從行首開始的第一行是完整的事件，要保留）；以 `errors="replace"` 解碼；每行截到 300 字元；只保留最近 `LOG_EVENT_LIMIT` 筆分類為 `repair`（`status.json is corrupt`、`status.json was rebuilt`、`repaired status`）、`cooldown`（含 `cooldown`）、`spawn`（`worker start took`、`spawning the worker`）的行，依時間先後排列。檔案不存在、是目錄、FIFO 或裝置、讀取失敗都是「沒有紀錄」，不拋例外、不建立 `logs/`；輪替出去的 `worker.log.1` 不讀。分類字串與寫 log 的程式碼分開維護，所以測試用真正的 `worker_main`／`run_writer` 產生三類各一筆（`test_a_slow_worker_start_...`、`test_a_repair_is_reported_...`、`test_a_cooldown_is_reported_...`），log 措辭改了會在這裡失敗。
- **`worker.log` 不是一般檔案**（裁決 A2，見偏離第 10 點）：Task 12 之後這種 `worker.log` 讓 `spawn_detached` 失敗，每個 hook 都再試一次卻沒有 log 可寫。`worker_log_error` 是結構化欄位，不只是 `render_text` 多印一行：`logs/worker.log` 解析符號連結之後存在、卻不是一般檔案時（FIFO、裝置、目錄，以及指向它們的符號連結，例如 `/dev/null`）是 `WORKER_LOG_NOT_REGULAR`，其餘是 `null`；文字輸出把同一句單獨印成一行（不加字首），放在 wake token 之後、近期紀錄之前。分類：(1) 以 `os.stat` 判斷，與 `open_capped_log` 開檔時解析符號連結一致；(2) 指向不存在目標的符號連結等同不存在（開檔會建立目標）→ `null`；(3) `stat` 失敗（EACCES、ELOOP、EIO）→ `null`：只知道查不到，不知道它是什麼，不下結論（殘餘風險見上方）；(4) 一般檔案但 `doctor` 讀不到（mode `0o200`）→ `null`，launcher 只需要附加寫入，這影響的是 `log_events`，不是 spawn。它不改變 observed state、`exit_code` 與 `log_events`（維持空 list）；測試把加上問題前後的整份報告逐欄比對，只有這個欄位不同。
- **`wake.token` 本身是目錄**（裁決 M1，codex-reviewer msg 1253；偏離第 11 點）：`try_launch` 以 `os.replace` 安裝 token，檔案不能取代目錄，`IsADirectoryError` 在 guard lock 內拋出，spawner 不會被呼叫，每個 hook 都以同一個方式失敗；而 `read_token` 讀不出目錄，所以 `wake` 區段是 `unusable`，原本文字說「the next launcher replaces it」，與實際相反。`wake_token_error` 是結構化欄位：`wake.token` 以 `os.lstat` 判斷（不解析符號連結）是目錄時是 `WAKE_TOKEN_IS_DIRECTORY` 那一句，其餘為 `null`；文字輸出把同一句單獨印成一行（不加字首），緊接在 wake 區段之後、`worker.log` 那一行之前。只認「直接是目錄」：FIFO、裝置，以及指向目錄的符號連結都會被 `os.replace` 取代，launcher 照常 spawn（測試以真實的 `try_launch` 與 `spawn_detached` 確認），用 `os.stat` 或 `is_dir()` 會把可恢復的符號連結誤報成問題。`lstat` 失敗（EACCES、ELOOP、EIO）為 `null`，與 `worker_log_error` 同樣不在無法判斷時下結論。`wake` 的狀態（仍是 `unusable`）、JSON 欄位、observed state 與 exit code 都不變，手動 `reconcile`／`rebuild` 不受影響。只有文字輸出的 `wake` 那一行在這個情況下是 `wake token: present but unusable (see below)`，不再說 launcher 會取代它；其他 `unusable` 的情況（損壞或不完整的內容、FIFO、裝置、符號連結、`stat` 失敗）維持原句，因為 launcher 真的會取代它們。
- **輸出邊界的 lone surrogate**（裁決 M3）：一個可解析的 `status.json` 可以帶 lone surrogate（手動編輯或外來寫入者；本工具自己的寫入會先換成 U+FFFD），`print` 到嚴格 UTF-8 的 stdout 會以 `UnicodeEncodeError` 中斷整個指令，違反「問題寫進報告、指令不中斷」。`render_text` 與 `render_json` 在產生最終字串之後，把 U+D800 到 U+DFFF 的每個 code point 換成 U+FFFD，其他 Unicode（變音符號、CJK、補充平面字元）原樣保留；`ensure_ascii` 仍是 `False`。測試經由真實 CLI 的子程序（`PYTHONIOENCODING=utf-8:strict`），因為 `capsys` 或 `StringIO` 不會重現這個錯誤。
- **index 內容的欄位型別**（裁決 M4）：`_read_index` 把 `source_roots` 與 `repos` 的列轉成報告值時，逐一檢查它們必須是文字（可空欄位也可以是 `NULL`）；不是的（手動改成 BLOB 的 index 仍會被分類為 `ok`）就以 `TypeError("<table.column> holds bytes, not text")` 離開，由既有的 `except` 收斂成 `index_error`，baseline 為 `unavailable`，文字與 JSON 照常完整輸出。原本 BLOB 的 `source_root_id` 會在排序時以 `TypeError` 中斷整個 `collect`，BLOB 的 `last_enum_status` 會讓 `render_json` 以 `cannot serialize bytes` 中斷。涵蓋 9 個欄位（`source_roots` 的 4 個、`repos` 的 5 個），包括 `last_enum_at`：它原本在 BLOB 時被顯示成 `never enumerated`（解析失敗時 `last_enum_at` 與 `age_seconds` 為 `null`），現在與其他欄位一致，是 `index_error`；文字內容無法解析的時間戳照舊顯示 `never enumerated`。
- **各 source root 距離上次列舉的時間**：讀 `source_roots.last_enum_at`；解析不了的時間戳不是錯誤，`last_enum_at` 與 `age_seconds` 為 `null`，文字輸出寫成 `never enumerated`（與從未列舉過的 root 相同）；時間戳比時鐘晚（heartbeat 或列舉時間）時寫成 `Ns in the future`，不加 `ago`（裁決 M7）；目前設定會列舉、但 index 還沒有紀錄的 source（例如剛出現的 repo）列為「尚未列舉」，不是 0 秒。
- **discovery 用 `plan_run`**：和 reconcile 是同一份 discovery（`observe_repos`／`classify_repo_evidence`，含 scan root 讀不到的處理），沒有另寫一份。每次 `collect` 都重新執行，不快取；成本與一次 reconcile 的 planning 相同，在真實來源上可能要幾十秒，這對手動指令可以接受。`plan_run` 同時給出各 source 的 id，用來列出尚未列舉的 root。
- **discovery 與 manifest 的比對**（`repos` 表）：
  - **baseline**：manifest 有任何一列，或 `meta.last_clean_generation` 已設定（一次完整且乾淨的同步，rebuild 也算，會寫下整份 manifest，所以空的 manifest 是真的「沒有 repo」）→ `present`；否則 `none`（尚無 baseline）；DB 不可用或 index 內容讀不出來 → `unavailable`（無法比對）。只有 `present` 才會產生 `new`／`vanished`／`ownership_changed`；`none` 與 `unavailable` 只列觀察到的 repo 數與 `ambiguous`，**不把任何 repo 報成新增**。
  - `new`：目前觀察到、manifest 沒有的 `repo_identity`。`ownership_changed`：兩邊都是 `ok`，但 `scan_root_id` 或 `main_checkout_relative` 不同（entry 帶 `previous_*`）。`ambiguous`：目前狀態為 `ambiguous` 的 repo，與 baseline 無關，永遠列出；它可以同時出現在 `new`。
  - `vanished`：manifest 有、目前沒觀察到，**而且** `discovery_complete`（沒有任何 scan root 讀不到）；有 scan root 讀不到時一律不判定（spec 3.3：只有完整、無錯誤的 discovery 才能認定來源消失），改列出讀不到的 scan root 與原因；有 repo 被 Git 拒絕時同樣不判定（見下一條）。
  - `git_error` 的 repo（Git 拒絕該目錄）不在這四類內，但會讓 discovery 不完整（裁決：Task 10 程式碼審查，codex msg 1264）：Git 拒絕時 `plan_run` 給它一個新的合成 identity（`git-error:…`），原本健康的 repo 在比對中看起來是「消失」，而 `discovery_complete` 只反映 scan root 是否讀得到，仍為真。因此 `git_error` 的 repo 永遠不進 `new`（有無 baseline 都一樣；`ownership_changed` 需要兩邊都是 `ok`、`ambiguous` 只看 `ambiguous` 狀態，本來就不會收到它），改列在 `git_errors`（與 `new` 同形狀的 entry，依 `repo_identity` 排序；選 entry 而不是 `scan_root_errors` 那種（key, message）配對，是因為 `RepoRecord` 沒有保留 Git 的錯誤訊息，配對的第二欄只會是固定字串，而 entry 帶有操作者要修的 `common_dir` 與 `scan_root_id`），並且 `complete` 就是 `plan_run` 的 `discovery_complete`（Step 0：Git 拒絕任何 repo 都使它為 `False`，與 reconcile、rebuild 同一個定義，`doctor` 沒有第二套判斷）。`vanished` 只在 `complete` 時計算，所以只要有 repo 被 Git 拒絕，就不會有任何 repo 被判定消失；manifest 裡先前因 Git 拒絕而記錄的列（reconcile 會 upsert 觀察到的 repo，包括 `git_error` 的）不是 repo，永遠不算消失，Git 恢復後也不會被報成 `vanished`。observed state 與 exit code 不變。文字輸出把每個被拒絕的 repo 列成 `git error: …`，並寫 `vanished repos cannot be determined while git rejects a repo`（scan root 讀不到時原有的那一句不變）；JSON 的 `git_errors` 一律存在（沒有時為空 list）。
  - identity invariant（`RepoIdentityCollisionError`、`DuplicateSourceRootIdError`）不丟出 `collect`：寫進 `discovery.identity_error`，報告照常輸出，`exit_code` 回 3（C14）。其他 `OSError` 寫進 `discovery.error`，不影響 exit code（沒有 observed state 以外的失敗來源）。設定檔錯誤在 `collect` 之前（`load_config`）就由 CLI 以 stderr 一行與 exit 2 結束。
- **建議文字依狀態而定**（`_suggestions`）：
  - `unavailable`／`no_index` → `agent-context rebuild`；`schema_mismatch` 且 DB 為 `older` → `agent-context rebuild`；`schema_mismatch` 其他（外來或損壞，`unrecognized`）→ 不會自動刪除，人工確認後移除檔案再 `rebuild`；`schema_newer` → 不降版，改用較新的版本，或確認可以丟棄後人工移除再 `rebuild`。
  - `failed`：`full_sync_failed`／`incremental_failed` → 檢視原因後 `agent-context reconcile --ignore-backoff`；`stale_worker` → 下一個 writer 會復原，要立刻復原就執行 `agent-context reconcile`；`status_corrupt` → 見上（**取代**骨架的「下一次 writer 會重建」，Task 11 之後 repair worker 會自動啟動）；`state_unreadable` → 檢查 `state_dir` 的權限與檔案系統。
  - `requested` → `agent-context reconcile` 立即處理，或等下一個 hook；`never_reconciled` → `agent-context reconcile`。`running` → 不需要處理。`clean` → 沒有建議。
  - 另外：cooldown 未過期 → `COOLDOWN_ADVICE`；discovery 有新增／消失／歸屬改變 → `agent-context reconcile` 會套用；有 `ambiguous` → 說明沒有唯一的主要 checkout，在解決之前會持續出現在失敗的 source 中；有 `git_errors` → 固定的一句 `Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to enumerate, and nothing indexed for it is removed until Git accepts it again.`：只陳述一定成立的事，不談 reconcile 的整體結果，也不談 manifest（有 source 使用該 scan root 時，被拒絕的 repo 的 source 會帶著 planned error 而 enumerate 失敗、執行不乾淨、已索引的文件不刪；沒有 source 使用時，Step 0 之後 `discovery_complete` 為 `False`，reconcile 同樣是 `partial`，不刪除不在本次計畫中的舊 source 與其文件，也不取代 manifest（其他成功列舉的 source 照常更新）；但「記為失敗的 source」在沒有 source 使用時不成立，所以句子不提它）。只有 `git_errors` 時不會出現「reconcile 會套用」那一句。
- **唯讀**（C19）：`doctor.py` 不 import `WriterLock`、`coordinator`、`log_event`，不呼叫 `ensure_dirs`；token 以 `os.stat`＋`read_token` 無鎖讀取（不進 guard lock）；DB 只經 `classify_db`／`schema.open_reader`（`ok` 之外的狀態不再開第二次）。測試把 `fcntl.flock` 換成一個一呼叫就失敗的函式，並在另一個程序真的持有 `writer.lock` 與 `wake.lock` 時執行 `collect`。
- **文字輸出的語言**：報告、建議與 `COOLDOWN_ADVICE` 用英文，沿用 CLI 其他使用者可見訊息與 log 的語言（`_fatal_message`、log 行）；骨架對 cooldown 建議的要求是語意（沒有 worker 在處理、檢查權限／檔案系統／I/O、期滿後重試），測試固定的是這些語意詞。若要改成中文，只改 `doctor.py` 的字串與測試中的 `needle`。
- **CLI**：`doctor` 的 `--config-dir`／`--local-config` 與其他子指令相同，`--json` 輸出縮排的 JSON，否則輸出文字；沒有 `--wait`。`_run_doctor_command` 在函式內才 import `doctor`（它會載入 `pipeline`，不能讓 `import agent_context.cli` 付這個代價；`test_importing_the_cli_does_not_load_doctor_or_the_sync_core` 固定），沿用既有的 `ConfigError`→2 處理。

**測試對照（裁決 → 測試）：**
- 每種 observed state 一個 JSON 快照加 exit code：`clean`、`running`、`requested`（`reconcile_request`、`dirty_markers`、`never_reconciled`）、`failed`（`full_sync_failed`、`incremental_failed[failed|partial]`、`stale_worker`、`status_corrupt` 的損壞與讀不到兩種、`state_unreadable`）、`unavailable`（`no_index`、older、newer、外來／損壞／非 WAL 三種）→ `test_doctor_states.py` 中各狀態的測試與 `test_json_and_text_both_state_the_observed_state_and_agree_on_the_exit_code[6 種]`；損壞的 pending 檔案計入 `corrupt`、`requests` → `test_damaged_pending_files_are_counted_as_corrupt`；`unavailable` 仍顯示 `status_generation` 與 track → `test_an_unavailable_index_still_reports_the_status_generation_and_tracks`；index 內容讀不出來不拋例外 → `test_an_index_whose_tables_cannot_be_read_is_reported_not_raised`；`state_dir` 本身是檔案 → `test_a_state_dir_that_is_a_file_is_reported_without_raising`。
- exit code 與 identity invariant → 上述各快照內的 `exit_code`、`test_a_discovery_identity_violation_is_exit_3_whatever_the_state`、`test_an_identity_invariant_violation_exits_3_but_still_prints_the_report`、`test_a_configuration_error_exits_2_with_one_line_on_stderr_and_nothing_on_stdout`。
- worker token 與 cooldown 分開顯示、年齡與剩餘時間、建議文字 → `test_a_live_worker_token_says_a_worker_is_responsible_...`、`test_a_live_cooldown_says_no_worker_is_handling_the_work_and_what_to_check`；cooldown 的存活／邊界／過期（live、剛好 60 秒、60.001 秒、1 小時，兩種身分各一，並與 `try_launch` 對同一個 token 的結果比對）→ `test_the_expiry_boundary_is_the_launchers[12 組]`、`test_an_expired_token_says_the_next_trigger_replaces_it`、未來時間戳、無法使用的 token（4 種內容、路徑不是檔案、`stat` 本身失敗 → `test_a_token_that_cannot_even_be_examined_is_unusable_not_absent`；`state_dir` 是檔案時沒有 token）。
- worker log：缺檔、是目錄、分類與順序、上限（最新的 10 筆）、尾端讀取、窗口從行中間開始（第一行丟掉）與剛好從行首（含從換行字元本身）開始（第一行保留）→ `test_the_first_line_of_the_window_is_dropped_only_when_the_window_starts_inside_it[3 種]`、長行與非文字位元組、不讀備份、真實 `worker_main`／`run_writer` 產生的三類 → `test_doctor_wake_and_log.py` 後半。
- `worker.log` 不是一般檔案（裁決 A2）：JSON 欄位、文字輸出的那一行（逐字比對整行）與 `log_events` 為空（目錄、FIFO、指向 `/dev/null`、FIFO、目錄的符號連結，5 種）→ `test_a_worker_log_that_is_not_a_regular_file_is_reported_in_json_and_in_text[5 種]`；一般檔案（空、有事件）、沒有 `logs/`、沒有檔案、指向一般檔案的符號連結、懸空的符號連結都是 `null` 且文字沒有那句 → `test_a_worker_log_the_launcher_can_append_to_is_not_a_problem[6 種]`；mode `0o200` 的一般檔案是 `null` → `test_a_regular_worker_log_that_doctor_cannot_read_is_not_a_problem`；`stat` 失敗（EACCES、ELOOP、EIO）是 `null` → `test_a_worker_log_that_cannot_be_examined_is_not_claimed_to_be_a_non_regular_file[3 種]`；observed state 為 `requested`、exit 0 不變，且整份報告只有這個欄位不同 → `test_the_log_problem_changes_neither_the_observed_state_nor_the_exit_code`；正常情況下欄位為 `null` 另由 `test_doctor_states.py` 的每個 JSON 快照固定。
- 真實的 `try_launch` 加 `spawn_detached`（只把 `subprocess.Popen` 換成記錄器，用來確認有沒有被呼叫），`worker.log` 在上述 5 種非一般檔案時：回 `spawn_failed`、`Popen` 沒被呼叫、wake token 被清掉、pending marker 與 `worker.log`（含符號連結的目標）原封不動、`doctor` 報告該欄位 → `test_a_launch_with_a_non_regular_worker_log_fails_to_spawn_and_doctor_says_why[5 種]`；反向，上述 6 種可附加的 `worker.log` 都回 `spawned`、`Popen` 被呼叫一次、`doctor` 的欄位為 `null`（懸空的符號連結的目標被建立）→ `test_a_launch_with_an_appendable_worker_log_spawns_and_doctor_reports_no_problem[6 種]`。兩邊一起固定「`doctor` 報告問題」與「launcher 真的起不來」是同一個條件。
- discovery：Git 拒絕 repo（真實的 git repo 與真實的 `plan_run`，`.git/HEAD` 改成無效內容，不 monkeypatch discovery）：該 repo 不是 new、vanished、ownership_changed 或 ambiguous，`complete` 為 `false`，`git_errors` 列出它，沒有「reconcile 會套用」的建議（JSON 與文字兩種輸出）→ `test_a_repo_git_starts_rejecting_is_a_git_error_not_a_new_or_a_vanished_repo`；建議文字逐字比對 → `test_the_advice_for_a_git_error_claims_only_what_holds_with_and_without_a_source_for_the_repo`；真實 reconcile 在 scan root 有 source 使用與設定不再有 source 使用時，都是 `partial` 且已索引的文件不變（`before` 取自有文件的真實 index），後者建議不含「failed source」或「manifest」 → `test_a_real_reconcile_keeps_what_is_indexed_for_a_rejected_repo_whether_or_not_a_source_uses_its_scan_root`；只有 Git 拒絕時文字輸出沒有「scan root is unreadable」那一句、ambiguous 的 repo 不是 git error 且 discovery 仍完整（加進原有的測試）；沒有 baseline 時也不算新增 → `test_a_git_error_without_a_baseline_is_not_new_either`；與無關的新 repo 同時存在時新 repo 仍是 new → `test_a_git_error_does_not_hide_an_unrelated_new_repo`；真實 reconcile 在 Git 拒絕時記下 `git_error` 的列並保留原本的列，Git 恢復後 doctor 不把那一列報成 vanished → `test_a_git_error_the_index_recorded_is_not_a_vanished_repo_once_git_accepts_it_again`；新增、消失、scan root 讀不到不判消失、空 manifest 加乾淨基準後出現的第一批 repo 算新增、無 baseline（不報新增）、無可用 index、ambiguous（有／無 baseline、主要 checkout 被排除後轉為 ambiguous 且不算新增）、歸屬改變（真實的兩個 scan root，以及直接改 manifest 的 `scan_root_id`／`main_checkout_relative` 各一）、identity 與 `OSError`、不快取、各 root 的列舉時間、無法解析的時間戳與未來的時間戳 → `test_doctor_discovery.py`。
- 唯讀（C19）：DB 在 `state_dir` 之外／之內 × 三種狀態目錄內容（閒置、全部損壞、忙碌）、沒有建立 lock 檔與 log、缺少的 `state_dir` 與 DB 目錄不被建立、外來／截斷／損壞／非 WAL 的 DB 完全不留痕跡、discovery 不寫 DB、writer lock 與 guard lock 被持有（同程序，且 `fcntl.flock` 被停用；另一個程序）、不干擾之後的 launcher 與 writer → `test_doctor_readonly.py`。
- 真實的 `try_launch` 加 `spawn_detached`（只把 `Popen` 換成記錄器），`wake.token` 的三種路徑（裁決 M1）：目錄 → 以 `IsADirectoryError` 失敗、`Popen` 沒被呼叫、目錄與 pending marker 原封不動，`wake_token_error` 是那一句（JSON 欄位、文字整行逐字比對），`wake` 狀態仍是 `unusable`、observed state 與 exit code 不變 → `test_a_wake_token_that_is_a_directory_stops_every_launch_and_doctor_says_so`；FIFO 與指向目錄的符號連結 → `spawned`、`Popen` 一次、欄位為 `null`、符號連結的目標目錄不動、token 變成一般檔案 → `test_a_wake_token_the_launcher_replaces_is_not_a_problem_and_the_launch_spawns[2 種]`；`lstat` 失敗（EACCES、ELOOP、EIO）為 `null` → `test_a_wake_token_that_cannot_be_examined_is_not_claimed_to_be_a_directory[3 種]`；`wake` 那一行只有目錄是 `wake token: present but unusable (see below)`，FIFO、指向目錄的符號連結與損壞的檔案維持原句（整行逐字比對）→ `test_the_wake_line_claims_a_replacement_only_when_the_launcher_can_replace_the_token[4 種]`；正常情況下為 `null` 另由每個 JSON 快照與 `test_doctor_special_files.py` 的 `wake.token` 兩組固定。
- index 內容的欄位型別（裁決 M4）：9 個文字或可空欄位各放一個 BLOB，都是 `index_error`（訊息點名 `<table>.<column>`）、baseline `unavailable`、JSON 與文字照常輸出、observed state 與 exit code 不變 → `test_a_non_text_value_in_an_index_that_otherwise_works_is_an_index_error_in_both_formats[9 種]`。
- 未來的時間戳（裁決 M7）：heartbeat 與列舉時間都寫成 `Ns in the future`，整行逐字比對，且輸出裡沒有 `in the future ago` → `test_a_heartbeat_stamped_in_the_future_is_shown_as_such_without_ago`、`test_a_timestamp_in_the_future_is_shown_as_such_not_as_zero`。
- 變異檢查發現的缺口（裁決 M6）：事件上限在分類之後才套用（最後 10 行以上不是事件的 log）→ `test_the_limit_counts_events_not_lines`；不是 UTF-8 的位元組變成 U+FFFD 而不是被丟掉 → `test_bytes_that_are_not_utf8_become_the_replacement_character_and_are_not_dropped`；index 記得、設定不再列舉的 root 仍列出 → `test_a_source_root_the_index_knows_but_the_configuration_no_longer_plans_is_still_listed`；`vanished` 與 `ownership_changed` 也產生 discovery 建議（加進原有的兩個測試）；文字輸出保留 `failed_sources` 那一行 → `test_the_text_report_lists_the_failed_sources_of_a_track`。
- CLI：`--json`、文字、exit 0／1／2／3、不啟動 worker、不改狀態、不在 import `cli` 時載入 `doctor`，以及指向 `/dev/null` 的 `worker.log` 在兩種格式都帶出問題且 exit 仍是 0 → `test_doctor_cli.py`。`no_worker` fixture 記錄 spawner 工廠與 spawner 兩種呼叫（原本的 `lambda` 只回傳 `calls.append` 而不呼叫，`no_worker == []` 不可能失敗），`test_doctor_starts_no_worker_and_leaves_the_state_alone` 因此真的可能失敗；`status.json` 的訊息含高位與低位 lone surrogate 各一（`\ud800`、`\udc80`）時，經由真實 CLI 子程序（`PYTHONIOENCODING=utf-8:strict`）兩種格式都沒有 traceback、以 U+FFFD 輸出、其他 Unicode 保留、exit code 與輸出一致 → `test_a_lone_surrogate_in_a_parseable_status_json_is_printed_as_the_replacement_character[2 種]`（裁決 M3）。
- 特殊檔案：FIFO 與指向 FIFO 的符號連結，各放在 `wake.token`、`worker.log`、`status.json`、DB 路徑、`dirty/` 的 marker，端到端執行 `python -m agent_context.cli doctor --json`（timeout 10 秒），報告必須是 `unusable`／沒有事件／`unreadable`／`unrecognized`／被忽略 → `test_doctor_special_files.py`（10 組）。共用讀取點本身的行為與測試在 Task 12。


- [ ] **Step 0：共用修正——Git 拒絕的 repo 使 discovery 不完整**（codex-reviewer msg 1279，Important；先於 Step 1，因為 Step 3 的 `doctor` 測試依賴它）

問題：Git 拒絕一個 repo 時，`plan_run` 給它新的 `git-error:…` identity，原本健康的 repo 在比對中看起來是「消失」。若目前設定沒有任何 source 使用它所在的 scan root（合法的設定轉換），沒有 source 帶著 `planned_error`，`discovery_complete` 又只反映 scan root 是否讀得到，所以 `reconcile` 是乾淨的成功：刪掉舊的 source 與文件，manifest 只剩 `git-error:…` 那一列。這違反 spec 3.3「reconciliation 不得因為 `git_error` 刪除先前已索引的資料，只有在 Git 恢復正常、而且完成一次完整且沒有錯誤的 discovery 之後才取代」。裁決：`PlannedRun.discovery_complete` 在任何 repo 是 `git_error` 時為 `False`，不論有沒有 source 使用；這是 `doctor` 與同步核心共用的「discovery 完整」定義，沒有第二套邏輯。

**這一步改變 Part B（Task 5／8）的同步行為**，不只是 `doctor`。影響範圍（對 `discovery_complete` 的每個使用者逐一檢查）：
- `rebuild`（`_is_clean`）：有 repo 被 Git 拒絕時一律回 `failed`／`incomplete_run`，保留既有的 DB（有 source 使用時本來就會因為 planned error 失敗；現在沒有 source 使用時也一樣）。
- `reconcile`（`_run_incomplete`）：結果是 `partial`、`clean=False`，不刪除消失的 source（連同其文件）、不以 `complete=True` 取代 manifest、不設定 `last_clean_generation`；成功列舉的 source 仍照常更新，包含刪除其中已消失的文件（`discovery_complete` 只擋整個 source 與 manifest 的移除）；觀察到的 repo 仍以 `complete=False` upsert（manifest 會多一列 `git_error`，原本的列保留）。來源範圍的 request 帶著不在計畫內的 source id 時，改為 `unresolved`（`partial`）而不是 `skipped`：那個 id 可能正是被 Git 拒絕的 repo 底下的 source，和 scan root 讀不到時同一個保守判斷。
- marker 路徑分類（C2，`index_marker_paths_locked`）：只用 `scan_root_errors` 與 `blocked_repo_paths`，不用 `discovery_complete`，所以沒有改變；同一個 scan root 內不相關的路徑仍然是 completed（既有的 `test_a_path_under_a_bad_repo_is_unresolved_but_a_neighbour_in_the_same_scan_root_is_completed` 固定）。`index --paths` 的路徑也不受影響。
- `runtime/`（coordinator、wake、worker、observe）：不讀 `discovery_complete`，只看 `RunResult.outcome`。持續存在、且沒有 source 使用的 Git 拒絕會讓 full_sync 這條 track 每次都是 `partial`（`failed_sources` 為空，與 `ownership_complete` 為 `False` 時相同），observed state 為 `failed`／`full_sync_failed`，並受退避限制；這和沒有 source 使用的壞 scan root 同一個語意，沒有與 C1–C24 衝突。
- 既有測試：全套沒有任何既有測試的期望因此改變。唯一需要調整的是前一輪才加入的 `test_doctor_discovery.py` 的 reconcile 驗證測試：它在 `rebuild(unused)` 之後才記下 `before`，只驗證了空集合維持空集合；現在改成從有文件的真實 index 記下 `before`，再以不再使用該 scan root 的設定 reconcile，斷言 `partial` 且文件不變（由 codex 指出）。

修改 `tests/test_pipeline.py`（新增 `plan_run` 的測試）：

```diff
diff --git a/tests/test_pipeline.py b/tests/test_pipeline.py
--- a/tests/test_pipeline.py
+++ b/tests/test_pipeline.py
@@ -453,3 +453,30 @@ def test_run_inventory_reads_each_document_snapshot_exactly_once(tmp_path, write

     assert report.sources[0].parsed_file_count == 1
     assert calls["count"] == 1
+
+
+def _broken_repo_config(tmp_path, gitutil, *, referenced):
+    repo = tmp_path / "scan" / "repo-a"
+    gitutil.init_repo(repo)
+    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
+    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")] if referenced else []
+    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
+    assert plan_run(config).discovery_complete is True, "a healthy repo is a complete discovery"
+    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
+    return config
+
+
+@pytest.mark.parametrize("referenced", [True, False])
+def test_plan_run_discovery_complete_is_false_for_a_repo_git_rejects_whether_or_not_a_source_references_it(
+    tmp_path, gitutil, referenced,
+):
+    # Spec 3.3: a repo Git rejects gets a new git-error identity, so the repo it replaces looks gone while
+    # nothing about it is known. That is never a complete discovery, even when no source uses the scan root
+    # (an unreferenced broken scan root is incomplete the same way).
+    config = _broken_repo_config(tmp_path, gitutil, referenced=referenced)
+
+    run = plan_run(config)
+
+    assert [repo.status for repo in run.repos] == ["git_error"]
+    assert run.scan_root_errors == {} and run.discovery_complete is False
+    assert len(run.sources) == (1 if referenced else 0)
```

建立 `tests/store/test_sync_git_error.py`：

```python
"""A repo Git rejects makes discovery incomplete (spec 3.3), also when the current configuration no longer has a
source that references its scan root: reconcile keeps the sources it cannot enumerate or that the plan no longer
has, with their documents and the manifest (other sources that enumerate are updated as usual), and rebuild refuses,
until Git recovers and a discovery completes without errors."""
import shutil

import pytest

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

PLAN = "docs/superpowers/plans/p.md"


def _config(tmp_path, *, referenced):
    policy = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=(PLAN,), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = (DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),) if referenced else ()
    local = LocalConfig(
        roots=(), scan_roots=(scan_root,), discovered_sources=discovered, wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"superpowers_docs": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _dump(config):
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _make_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plan = repo / PLAN
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    return repo / ".git" / "HEAD"


def test_a_repo_git_rejects_blocks_every_removal_and_rebuild_until_git_recovers_even_when_no_source_uses_its_scan_root(
    tmp_path, gitutil,
):
    head = _make_repo(tmp_path, gitutil)
    original = head.read_text(encoding="utf-8")
    referenced, unreferenced = _config(tmp_path, referenced=True), _config(tmp_path, referenced=False)
    assert sync.rebuild(referenced).outcome == "succeeded"
    healthy = _dump(referenced)
    [ok_row] = healthy["repos"]
    assert ok_row["status"] == "ok" and len(healthy["documents"]) == 1 and len(healthy["source_roots"]) == 1

    # Git fails, and the configuration no longer has a source for that scan root.
    head.write_text("garbage\n", encoding="utf-8")
    reconciled = sync.reconcile(unreferenced)

    assert (reconciled.outcome, reconciled.clean) == ("partial", False)
    after = _dump(referenced)
    assert after["documents"] == healthy["documents"] and after["source_roots"] == healthy["source_roots"]
    assert ok_row in after["repos"], "the healthy manifest row stays; a git_error row may be added"
    assert {row["status"] for row in after["repos"]} <= {"ok", "git_error"}

    refused = sync.rebuild(unreferenced)

    assert (refused.outcome, refused.reason_code) == ("failed", "incomplete_run")
    assert _dump(referenced) == after, "rebuild refuses the incomplete input and keeps the existing DB"

    # Git recovers: a clean run now applies the current configuration.
    head.write_text(original, encoding="utf-8")
    recovered = sync.reconcile(unreferenced)

    assert (recovered.outcome, recovered.clean) == ("succeeded", True)
    final = _dump(referenced)
    assert final["documents"] == [] and final["source_roots"] == []
    assert final["repos"] == [ok_row], "the manifest is fully replaced"


def test_a_repo_git_rejects_also_blocks_removal_when_a_source_uses_its_scan_root(tmp_path, gitutil):
    head = _make_repo(tmp_path, gitutil)
    config = _config(tmp_path, referenced=True)
    assert sync.rebuild(config).outcome == "succeeded"
    healthy = _dump(config)
    head.write_text("garbage\n", encoding="utf-8")

    result = sync.reconcile(config)

    assert (result.outcome, result.clean) == ("partial", False) and len(result.failed_sources) == 1
    after = _dump(config)
    assert after["documents"] == healthy["documents"] and healthy["repos"][0] in after["repos"]
    assert sync.rebuild(config).reason_code == "incomplete_run"
```

```bash
PYTHONPATH=src .venv/bin/pytest tests/test_pipeline.py tests/store/test_sync_git_error.py -q -W error --tb=no
```

實際輸出（節錄）。`discovery_complete` 在 Git 拒絕 repo 時仍是 `True`（有、無 source 使用都一樣），所以兩個 `plan_run` 測試失敗；完整轉換的測試在 `reconcile` 的 `outcome` 上失敗（實際是 `succeeded`，舊 source 與文件已被刪除）；另一個測試（有 source 使用，本來就是 `partial`）在修正前就通過：

```text
=========================== short test summary info ============================
FAILED tests/test_pipeline.py::test_plan_run_discovery_complete_is_false_for_a_repo_git_rejects_whether_or_not_a_source_references_it[True]
FAILED tests/test_pipeline.py::test_plan_run_discovery_complete_is_false_for_a_repo_git_rejects_whether_or_not_a_source_references_it[False]
FAILED tests/store/test_sync_git_error.py::test_a_repo_git_rejects_blocks_every_removal_and_rebuild_until_git_recovers_even_when_no_source_uses_its_scan_root
3 failed, 22 passed in 7.77s
```

修改 `src/agent_context/pipeline.py`：

```diff
diff --git a/src/agent_context/pipeline.py b/src/agent_context/pipeline.py
--- a/src/agent_context/pipeline.py
+++ b/src/agent_context/pipeline.py
@@ -89,9 +89,12 @@ class PlannedRun:
     the observed repo path). A marker path under one of them cannot be proven to belong to no
     source (C2); an unrelated path in the same scan root is unaffected."""
     discovery_complete: bool
-    """True iff EVERY config.local.scan_root completed observe_repos with no error --
-    independent of whether any discovered_sources entry references it, so an unreferenced
-    broken scan root still makes this False (never a vacuous success)."""
+    """True iff EVERY config.local.scan_root completed observe_repos with no error AND Git
+    accepted every repo it found -- independent of whether any discovered_sources entry
+    references them, so an unreferenced broken scan root or an unreferenced git_error repo
+    still makes this False (never a vacuous success). A repo Git rejects gets a new
+    git-error identity, so the repo it replaces looks gone while nothing about it is known
+    (spec 3.3)."""
     ownership_complete: bool
     project_resolver: ProjectResolver
     policy_resolver: PolicyResolver
@@ -208,7 +211,8 @@ def plan_run(config: AppConfig) -> PlannedRun:
         sources=tuple(sources), repos=tuple(global_repos), slug_index_errors=slug_index.errors,
         scan_root_errors=dict(repo_cache_errors), scan_root_paths=scan_root_paths,
         blocked_repo_paths=blocked_repo_paths(all_evidence, global_repos),
-        discovery_complete=not repo_cache_errors, ownership_complete=not slug_index.errors,
+        discovery_complete=not repo_cache_errors and all(repo.status != "git_error" for repo in global_repos),
+        ownership_complete=not slug_index.errors,
         project_resolver=project_resolver, policy_resolver=policy_resolver,
     )

```

```bash
PYTHONPATH=src .venv/bin/pytest tests/test_pipeline.py tests/store/test_sync_git_error.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests -q -W error
```

預期：第一行 `25 passed`；全套 `1668 passed`（Task 12 結束時 1664 個，本步新增 4 個，既有測試的期望都沒有改變）。

- [ ] **Step 1：寫狀態快照與 exit code 的測試**

建立 `tests/runtime/test_doctor_states.py`：

```python
"""doctor's report per observed state (spec 6.1, 6.7, C14): one JSON snapshot and one exit
code for every state, including the odd ones (a damaged or unreadable status.json, a state
directory that cannot be listed, a missing, older, newer or foreign index)."""
import copy
import errno
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import status as status_module
from agent_context.runtime.doctor import collect, exit_code, render_json, render_text
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.store import schema, sync

ENUM_AGE = 90
NO_TRACK = {
    "last_result": None, "consecutive_failures": 0, "next_retry_after": None, "reason": None, "message": None,
    "failed_sources": [],
}


def _build(project, clock):
    """A clean index whose only source root was enumerated ENUM_AGE seconds before the clock."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    conn = sqlite3.connect(project.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ?", (format_utc(clock.now() - timedelta(seconds=ENUM_AGE)),))
    conn.commit()
    conn.close()


def _merge(base, changes):
    merged = copy.deepcopy(base)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _expected(project, clock, **changes):
    """The report of a clean index with nothing going on; every scenario states only what differs."""
    base = {
        "state": "clean", "reason": None, "exit_code": 0, "status_generation": None,
        "generated_at": format_utc(clock.now()), "state_dir": str(project.state_dir), "db_path": str(project.db_path),
        "db_state": "ok", "index_error": None,
        "status": {"file": "absent", "state": None, "operation": None, "run_id": None, "heartbeat_age_seconds": None},
        "full_sync": dict(NO_TRACK), "incremental": dict(NO_TRACK),
        "pending": {
            "full_sync_work": 0, "incremental_work": 0, "corrupt": 0, "processing": 0, "requests": 0,
            "oldest_created_at": None,
        },
        "pending_error": None,
        "wake": {
            "state": "none", "created_at": None, "owner_pid": None, "age_seconds": None, "stale_seconds": 60,
            "remaining_seconds": None,
        },
        "wake_token_error": None,
        "log_events": [],
        "worker_log_error": None,
        "source_roots": [{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": "ok",
            "last_enum_at": format_utc(clock.now() - timedelta(seconds=ENUM_AGE)), "age_seconds": float(ENUM_AGE),
        }],
        "discovery": {
            "baseline": "present", "complete": True, "observed_repos": 0, "new": [], "vanished": [],
            "ownership_changed": [], "ambiguous": [], "scan_root_errors": [], "git_errors": [], "identity_error": None,
            "error": None,
        },
    }
    return _merge(base, changes)


def _snapshot(project, clock):
    """(report as JSON without its suggestions, suggestions, exit code)."""
    report = collect(project.load(), clock=clock)
    data = json.loads(render_json(report))
    suggestions = data.pop("suggestions")
    assert data["exit_code"] == exit_code(report)
    return data, suggestions, exit_code(report)


def _idle(**fields):
    return replace(StatusFile.initial(), **fields)


def _running(clock, *, heartbeat_age, generation=7):
    return _idle(
        run_id="r1", state="running", operation="reconcile", started_at=clock.now() - timedelta(seconds=120),
        heartbeat_at=clock.now() - timedelta(seconds=heartbeat_age), status_generation=generation,
    )


def _failed_track(clock, *, result="failed", failures=2):
    return TrackState(
        result, failures, clock.now() + timedelta(seconds=30), "transaction_failed", "boom", ("src-a", "src-b"),
    )


def _track_json(clock, *, result="failed", failures=2):
    return {
        "last_result": result, "consecutive_failures": failures,
        "next_retry_after": format_utc(clock.now() + timedelta(seconds=30)), "reason": "transaction_failed",
        "message": "boom", "failed_sources": ["src-a", "src-b"],
    }


def _status_json(*, state="idle", operation=None, run_id=None, heartbeat_age=None):
    return {
        "file": "ok", "state": state, "operation": operation, "run_id": run_id, "heartbeat_age_seconds": heartbeat_age,
    }


# --- an index that works ----------------------------------------------------------------------------

def test_a_clean_index_is_reported_clean_with_nothing_to_suggest(project, clock):
    _build(project, clock)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(project, clock)
    assert suggestions == [] and code == 0


def test_a_running_writer_with_a_fresh_heartbeat_is_running(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=10))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="running", status_generation=7,
        status=_status_json(state="running", operation="reconcile", run_id="r1", heartbeat_age=10.0),
    )
    assert code == 0 and len(suggestions) == 1 and "no action is needed" in suggestions[0]


def test_a_pending_request_is_requested_and_counted(project, clock):
    _build(project, clock)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="reconcile_request",
        pending={"full_sync_work": 1, "requests": 1, "oldest_created_at": format_utc(clock.now())},
    )
    assert code == 0 and any("`agent-context reconcile`" in text for text in suggestions)


def test_a_dirty_marker_is_requested_as_dirty_markers(project, clock, put_marker):
    _build(project, clock)
    put_marker(project.layout, project.canonical("a.md"))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="dirty_markers",
        pending={"incremental_work": 1, "oldest_created_at": format_utc(clock.now())},
    )
    assert code == 0 and any("`agent-context reconcile`" in text for text in suggestions)


def test_an_index_that_never_completed_a_reconcile_is_requested_as_never_reconciled(project, clock, make_db):
    make_db(project.db_path, last_clean_generation=None)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="never_reconciled",
        source_roots=[{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
            "last_enum_at": None, "age_seconds": None,
        }],
        discovery={"baseline": "none"},
    )
    assert code == 0 and any("No reconcile has completed yet" in text for text in suggestions)


def test_damaged_pending_files_are_counted_as_corrupt(project, clock):
    _build(project, clock)
    (project.layout.dirty_dir / f"{'a' * 64}.json").write_text("{", encoding="utf-8")
    (project.layout.requests_pending_dir / "20261008T000000000000Z-0123456789abcdef.yaml").write_text(": [", encoding="utf-8")

    data, _, code = _snapshot(project, clock)

    assert data["state"] == "requested" and data["reason"] == "reconcile_request" and code == 0
    assert {key: data["pending"][key] for key in ("full_sync_work", "incremental_work", "corrupt", "requests")} == {
        "full_sync_work": 2, "incremental_work": 0, "corrupt": 2, "requests": 1,
    }
    assert data["pending"]["oldest_created_at"] is not None


# --- an index with a problem -------------------------------------------------------------------------

def test_a_failed_full_sync_is_failed_with_its_backoff_and_sources(project, clock):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=4, full_sync=_failed_track(clock)))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="full_sync_failed", exit_code=1, status_generation=4,
        status=_status_json(), full_sync=_track_json(clock),
    )
    assert code == 1 and any("reconcile --ignore-backoff" in text for text in suggestions)


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_a_failed_or_partial_incremental_track_is_incremental_failed(project, clock, result):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=5, incremental=_failed_track(clock, result=result, failures=1)))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="incremental_failed", exit_code=1, status_generation=5,
        status=_status_json(), incremental=_track_json(clock, result=result, failures=1),
    )
    assert code == 1 and any("reconcile --ignore-backoff" in text for text in suggestions)


def test_a_heartbeat_stamped_in_the_future_is_shown_as_such_without_ago(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=-30))

    report = collect(project.load(), clock=clock)

    assert report.status.heartbeat_age_seconds == -30.0
    lines = render_text(report).splitlines()
    assert "status.json: ok state=running operation=reconcile heartbeat 30s in the future" in lines
    assert "in the future ago" not in render_text(report)


def test_a_writer_without_a_heartbeat_is_a_stale_worker_and_the_next_writer_recovers_it(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=61))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="stale_worker", exit_code=1, status_generation=7,
        status=_status_json(state="running", operation="reconcile", run_id="r1", heartbeat_age=61.0),
    )
    assert code == 1
    assert len(suggestions) == 1
    assert "The next writer recovers its leftover work" in suggestions[0] and "`agent-context reconcile`" in suggestions[0]


def test_a_status_that_cannot_be_parsed_is_corrupt_and_a_writer_repairs_it(project, clock):
    _build(project, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="status_corrupt", exit_code=1,
        status={"file": "corrupt"}, full_sync=None, incremental=None,
    )
    assert code == 1
    assert len(suggestions) == 1
    assert "repair worker" in suggestions[0] and "`agent-context reconcile` repairs it now" in suggestions[0]
    assert "next writer will rebuild" not in suggestions[0]


def test_a_status_that_cannot_be_read_is_not_repaired_and_the_advice_says_so(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=4))

    def read(path):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(status_module, "read_regular_file", read)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="status_corrupt", exit_code=1,
        status={"file": "unreadable"}, full_sync=None, incremental=None,
    )
    assert code == 1
    assert len(suggestions) == 1
    assert "cannot be read" in suggestions[0] and "no writer will overwrite it" in suggestions[0]
    assert str(project.state_dir) in suggestions[0]


def test_a_state_directory_that_cannot_be_listed_is_reported_instead_of_raised(project, clock):
    _build(project, clock)
    shutil.rmtree(project.layout.dirty_dir)
    project.layout.dirty_dir.write_text("not a directory", encoding="utf-8")

    data, suggestions, code = _snapshot(project, clock)

    error = data["pending_error"]
    assert error is not None and "Not a directory" in error
    assert data == _expected(
        project, clock, state="failed", reason="state_unreadable", exit_code=1, pending=None, pending_error=error,
    )
    assert code == 1 and len(suggestions) == 1 and "cannot be read" in suggestions[0]


def test_a_state_dir_that_is_a_file_is_reported_without_raising(project, clock, make_db, tmp_path):
    base = project.load()
    db_path = make_db(tmp_path / "db" / "index.db", last_clean_generation=1)
    config = replace(base, local=replace(base.local, db_path=db_path))
    project.state_dir.write_text("not a directory", encoding="utf-8")

    report = collect(config, clock=clock)

    assert (report.state, report.reason, exit_code(report)) == ("failed", "status_corrupt", 1)
    assert report.status.file == "unreadable" and report.full_sync is None and report.incremental is None
    assert report.pending is None and "Not a directory" in report.pending_error
    assert report.wake.state == "none" and report.log_events == ()
    assert project.state_dir.read_text(encoding="utf-8") == "not a directory"


# --- an index that cannot be used --------------------------------------------------------------------

def _unavailable(project, clock, *, reason, db_state, **changes):
    return _expected(
        project, clock, state="unavailable", reason=reason, exit_code=1, db_state=db_state,
        source_roots=[{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
            "last_enum_at": None, "age_seconds": None,
        }],
        discovery={"baseline": "unavailable"}, **changes,
    )


def test_a_missing_index_asks_for_a_rebuild_and_creates_nothing(project, clock):
    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="no_index", db_state="missing")
    assert code == 1
    assert suggestions == ["There is no index yet: build it with `agent-context rebuild`."]
    assert not project.state_dir.exists()


def test_an_older_index_asks_for_a_rebuild(project, clock, make_db):
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_mismatch", db_state="older")
    assert code == 1
    assert suggestions == ["The index was written by an older schema: `agent-context rebuild` recreates it."]


def test_a_newer_index_is_never_downgraded(project, clock, make_db):
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_newer", db_state="newer")
    assert code == 1 and len(suggestions) == 1
    assert "never downgraded" in suggestions[0] and "remove it by hand" in suggestions[0]


@pytest.mark.parametrize("kind", ["garbage", "foreign_sqlite", "non_wal"])
def test_a_file_that_may_not_be_our_index_is_left_for_a_human(project, clock, make_db, kind):
    project.db_path.parent.mkdir(parents=True)
    if kind == "garbage":
        project.db_path.write_bytes(b"this is not an sqlite database" * 20)
    elif kind == "foreign_sqlite":
        conn = sqlite3.connect(str(project.db_path))
        conn.execute("CREATE TABLE unrelated (x INTEGER)")
        conn.commit()
        conn.close()
    else:
        make_db(project.db_path, journal_mode="DELETE")

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_mismatch", db_state="unrecognized")
    assert code == 1 and len(suggestions) == 1
    assert "Nothing is deleted automatically" in suggestions[0] and "remove it by hand" in suggestions[0]
    assert str(project.db_path) in suggestions[0]


def test_an_unavailable_index_still_reports_the_status_generation_and_tracks(project, clock):
    project.layout.ensure_dirs()
    write_status(project.layout, _idle(status_generation=9, full_sync=_failed_track(clock)))

    data, _, code = _snapshot(project, clock)

    assert data["state"] == "unavailable" and data["reason"] == "no_index" and code == 1
    assert data["status_generation"] == 9 and data["full_sync"] == _track_json(clock)


def test_an_index_whose_tables_cannot_be_read_is_reported_not_raised(project, clock):
    _build(project, clock)
    conn = sqlite3.connect(project.db_path)
    conn.execute("DROP TABLE source_roots")
    conn.commit()
    conn.close()

    data, _, code = _snapshot(project, clock)

    assert "no such table" in data["index_error"]
    assert data["state"] == "clean" and code == 0 and data["db_state"] == "ok"
    assert data["source_roots"] == [{
        "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
        "last_enum_at": None, "age_seconds": None,
    }]
    assert data["discovery"]["baseline"] == "unavailable"


# --- the same facts in every shape ---------------------------------------------------------------------

def _arrange_clean(project, clock, monkeypatch):
    _build(project, clock)


def _arrange_running(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=1))


def _arrange_requested(project, clock, monkeypatch):
    _build(project, clock)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)


def _arrange_failed(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _idle(full_sync=_failed_track(clock)))


def _arrange_corrupt(project, clock, monkeypatch):
    _build(project, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")


def _arrange_unavailable(project, clock, monkeypatch):
    pass


SCENARIOS = [
    (_arrange_clean, "clean", None, 0),
    (_arrange_running, "running", None, 0),
    (_arrange_requested, "requested", "reconcile_request", 0),
    (_arrange_failed, "failed", "full_sync_failed", 1),
    (_arrange_corrupt, "failed", "status_corrupt", 1),
    (_arrange_unavailable, "unavailable", "no_index", 1),
]


@pytest.mark.parametrize(("arrange", "state", "reason", "code"), SCENARIOS)
def test_json_and_text_both_state_the_observed_state_and_agree_on_the_exit_code(
    project, clock, monkeypatch, arrange, state, reason, code,
):
    arrange(project, clock, monkeypatch)

    report = collect(project.load(), clock=clock)
    as_json = json.loads(render_json(report))
    as_text = render_text(report)

    assert (as_json["state"], as_json["reason"], as_json["exit_code"], exit_code(report)) == (state, reason, code, code)
    expected_line = f"state: {state}" + (f" ({reason})" if reason else "")
    assert as_text.splitlines()[0] == expected_line
    assert as_text.splitlines()[1] == f"exit code: {code}"
    assert not as_text.endswith("\n") and not render_json(report).endswith("\n")


def test_a_discovery_identity_violation_is_exit_3_whatever_the_state(project, clock):
    _build(project, clock)
    report = collect(project.load(), clock=clock)
    assert exit_code(report) == 0

    violated = replace(report, discovery=replace(report.discovery, identity_error="two locations hash alike"))

    assert exit_code(violated) == 3
    assert json.loads(render_json(violated))["exit_code"] == 3
    assert "identity invariant violated: two locations hash alike" in render_text(violated)
    assert render_text(violated).splitlines()[0] == "state: clean"


def test_the_text_report_lists_the_failed_sources_of_a_track(project, clock):
    _build(project, clock)
    write_status(project.layout, _idle(full_sync=_failed_track(clock)))

    text = render_text(collect(project.load(), clock=clock))

    assert "  reason: transaction_failed (boom)" in text.splitlines()
    assert "  failed_sources: src-a, src-b" in text.splitlines()
```

- [ ] **Step 2：寫 wake token 與 worker log 的測試**

建立 `tests/runtime/test_doctor_wake_and_log.py`：

```python
"""doctor's wake token and worker log sections (spec 6.4, C24): a worker token means somebody
is responsible, a cooldown token means nobody is, and the log lines come from the capped
worker.log with a bounded read."""
import errno
import json
import os
import stat
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.doctor import (
    COOLDOWN_ADVICE, LOG_EVENT_LIMIT, LOG_TAIL_BYTES, WORKER_LOG_NOT_REGULAR, collect, exit_code, render_json,
    render_text, to_dict,
)
from agent_context.runtime.pending import pending_summary
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import spawn_detached, worker_main
from agent_context.runtime.worklog import LOG_NAME


def _write_token(project, clock, *, age, cooldown=None, token_id="t-1"):
    payload = {"token_id": token_id, "owner_pid": 1234, "created_at": format_utc(clock.now() - timedelta(seconds=age))}
    if cooldown is not None:
        payload["cooldown"] = cooldown
    project.state_dir.mkdir(parents=True, exist_ok=True)
    (project.state_dir / "wake.token").write_text(json.dumps(payload), encoding="utf-8")


def _wake(project, clock):
    return collect(project.load(), clock=clock).wake


# --- the two kinds of token ----------------------------------------------------------------------------

def test_no_token_means_no_worker_is_on_its_way(project, clock):
    wake = _wake(project, clock)

    assert wake.state == "none" and wake.created_at is None and wake.remaining_seconds is None
    assert "wake token: none" in render_text(collect(project.load(), clock=clock))


def test_a_live_worker_token_says_a_worker_is_responsible_and_shows_age_and_remaining_time(project, clock):
    _write_token(project, clock, age=10)

    report = collect(project.load(), clock=clock)

    assert (report.wake.state, report.wake.age_seconds, report.wake.remaining_seconds) == ("worker", 10.0, 50.0)
    assert report.wake.owner_pid == 1234 and report.wake.stale_seconds == 60
    text = render_text(report)
    assert "a worker is responsible for the pending work" in text
    assert "age=10s" in text and "remaining 50s of 60s" in text
    assert "NO worker" not in text
    assert not any("cooldown" in suggestion for suggestion in report.suggestions)


def test_a_live_cooldown_says_no_worker_is_handling_the_work_and_what_to_check(project, clock):
    _write_token(project, clock, age=10, cooldown=True)

    report = collect(project.load(), clock=clock)

    assert (report.wake.state, report.wake.age_seconds, report.wake.remaining_seconds) == ("cooldown", 10.0, 50.0)
    text = render_text(report)
    assert "NO worker is handling the work" in text
    assert "age=10s" in text and "remaining 50s of 60s" in text
    assert "a worker is responsible" not in text
    advice = COOLDOWN_ADVICE.format(state_dir=project.state_dir)
    assert advice in report.suggestions
    for needle in ("No worker is handling the pending work", "permissions", "filesystem", "I/O", "retry after the cooldown expires"):
        assert needle in advice
    assert str(project.state_dir) in advice


@pytest.mark.parametrize("cooldown", [None, False])
def test_a_token_without_the_cooldown_flag_or_with_it_false_is_a_worker_token(project, clock, cooldown):
    _write_token(project, clock, age=1, cooldown=cooldown)

    assert _wake(project, clock).state == "worker"


@pytest.mark.parametrize("cooldown", [False, True])
@pytest.mark.parametrize(
    ("age", "live", "remaining"),
    [(0, True, 60.0), (59, True, 1.0), (60, True, 0.0), (60.001, False, 0.0), (61, False, 0.0), (3600, False, 0.0)],
)
def test_the_expiry_boundary_is_the_launchers(project, clock, spawner, cooldown, age, live, remaining):
    _write_token(project, clock, age=age, cooldown=cooldown)

    wake = _wake(project, clock)
    launched = try_launch(project.layout, project.load().local.wake, spawner, clock=clock)

    kind = "cooldown" if cooldown else "worker"
    assert wake.state == (kind if live else f"{kind}_expired")
    assert wake.remaining_seconds == remaining
    # What the launcher does with the same token is the definition of "live".
    assert launched == (("cooldown" if cooldown else "already_pending") if live else "spawned")


def test_an_expired_token_says_the_next_trigger_replaces_it(project, clock):
    _write_token(project, clock, age=75, cooldown=True)

    report = collect(project.load(), clock=clock)

    text = render_text(report)
    assert "expired cooldown" in text and "the next trigger replaces it and starts a worker" in text
    assert "NO worker" not in text
    assert COOLDOWN_ADVICE.format(state_dir=project.state_dir) not in report.suggestions


def test_a_token_stamped_in_the_future_is_live_by_distance_like_the_launcher_judges_it(project, clock):
    _write_token(project, clock, age=-30)

    wake = _wake(project, clock)

    assert wake.state == "worker" and wake.age_seconds == -30.0 and wake.remaining_seconds == 30.0


def test_a_token_stamped_far_in_the_future_is_expired(project, clock):
    _write_token(project, clock, age=-61)

    assert _wake(project, clock).state == "worker_expired"


@pytest.mark.parametrize(
    "content",
    [
        "{broken",
        json.dumps({"token_id": "t", "owner_pid": 1}),
        json.dumps({"token_id": "t", "owner_pid": 1, "created_at": "2026-10-08T00:00:00"}),
        json.dumps({"token_id": "t", "owner_pid": 1, "created_at": "2026-10-08T00:00:00+00:00", "cooldown": "yes"}),
    ],
)
def test_a_token_a_launcher_would_replace_is_unusable(project, clock, content):
    project.state_dir.mkdir(parents=True)
    (project.state_dir / "wake.token").write_text(content, encoding="utf-8")

    report = collect(project.load(), clock=clock)

    assert report.wake.state == "unusable" and report.wake.created_at is None
    assert "the next launcher replaces it" in render_text(report)


def test_a_token_that_is_not_a_file_is_unusable_not_an_error(project, clock):
    (project.state_dir / "wake.token").mkdir(parents=True)

    assert _wake(project, clock).state == "unusable"


def test_a_token_that_cannot_even_be_examined_is_unusable_not_absent(project, clock, monkeypatch):
    project.state_dir.mkdir(parents=True)
    real = os.stat

    def stat(path, *args, **kwargs):
        if Path(path).name == "wake.token":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)

    assert _wake(project, clock).state == "unusable"


# --- worker.log ------------------------------------------------------------------------------------------

def _write_log(project, text, *, raw=None):
    project.layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (project.layout.logs_dir / LOG_NAME).write_bytes(raw if raw is not None else text.encode("utf-8"))


def _events(project, clock):
    return [(event.category, event.line) for event in collect(project.load(), clock=clock).log_events]


def test_a_missing_log_is_no_events_and_creates_no_directory(project, clock):
    assert _events(project, clock) == []
    assert not project.layout.logs_dir.exists()


def test_a_log_that_cannot_be_opened_as_a_file_is_no_events(project, clock):
    (project.layout.logs_dir / LOG_NAME).mkdir(parents=True)

    assert _events(project, clock) == []


def test_only_spawn_cooldown_and_repair_lines_are_reported_in_order(project, clock):
    _write_log(
        project,
        "t pid=1 worker started token=a sid=2\n"
        "t pid=1 worker start took 6.0s, over wake.spawn_timeout_seconds=5\n"
        "t pid=1 heartbeat write failed: OSError()\n"
        "t pid=2 status.json is corrupt, attempting to rebuild it from the initial state: x\n"
        "t pid=2 wake cooldown of 60s installed\n"
        "t pid=3 spawning the worker for token b failed: OSError()\n"
        "t pid=3 status.json was rebuilt from the initial state; its previous backoff information could not be kept\n"
        "t pid=3 cannot write the repaired status, nothing was run: OSError()\n",
    )

    assert [category for category, _ in _events(project, clock)] == [
        "spawn", "repair", "cooldown", "spawn", "repair", "repair",
    ]


def test_the_newest_lines_win_when_there_are_more_than_the_limit(project, clock):
    _write_log(project, "".join(f"t pid=1 wake cooldown of 60s installed #{n}\n" for n in range(LOG_EVENT_LIMIT + 5)))

    events = _events(project, clock)

    assert len(events) == LOG_EVENT_LIMIT
    assert events[0][1].endswith("#5") and events[-1][1].endswith(f"#{LOG_EVENT_LIMIT + 4}")


def test_the_limit_counts_events_not_lines(project, clock):
    events = "".join(f"t pid=1 wake cooldown of 60s installed #{n}\n" for n in range(3))
    other = "".join(f"t pid=1 worker started token=a sid={n}\n" for n in range(LOG_EVENT_LIMIT + 5))
    _write_log(project, events + other)

    assert [line[-2:] for _, line in _events(project, clock)] == ["#0", "#1", "#2"]


def test_only_the_tail_of_a_large_log_is_read_and_a_cut_first_line_is_dropped(project, clock):
    filler = "x" * 200 + "\n"
    head = "t pid=1 wake cooldown of 60s installed #old\n"
    tail = "t pid=1 wake cooldown of 60s installed #new\n"
    _write_log(project, head + filler * (LOG_TAIL_BYTES // len(filler) + 50) + tail)

    assert _events(project, clock) == [("cooldown", tail.rstrip("\n"))]


def test_a_first_line_cut_by_the_tail_window_is_dropped_even_when_its_rest_looks_like_an_event(project, clock):
    phrase = " wake cooldown of 60s installed\n"
    first = "p" * 500 + phrase
    second = "q" * (LOG_TAIL_BYTES - 99) + "\n"
    _write_log(project, first + second)
    window_start = len(first) + len(second) - LOG_TAIL_BYTES
    assert 0 < window_start < 500, "the window must begin inside the first line, before the phrase"

    assert _events(project, clock) == []


@pytest.mark.parametrize(
    ("offset", "kept"), [(-1, True), (0, True), (1, False)],
    ids=["window_starts_on_the_newline", "window_starts_exactly_at_a_line_start", "window_starts_one_byte_into_the_line"],
)
def test_the_first_line_of_the_window_is_dropped_only_when_the_window_starts_inside_it(project, clock, offset, kept):
    event = "t pid=1 wake cooldown of 60s installed #edge\n"
    before = "x" * 50 + "\n"
    filler = "y" * (LOG_TAIL_BYTES + offset - len(event) - 1) + "\n"
    _write_log(project, before + event + filler)
    size = (project.layout.logs_dir / LOG_NAME).stat().st_size
    assert size - LOG_TAIL_BYTES == len(before) + offset

    assert _events(project, clock) == ([("cooldown", event.rstrip("\n"))] if kept else [])


def test_a_long_line_is_shortened_and_bytes_that_are_not_text_do_not_matter(project, clock):
    _write_log(
        project, "", raw=b"\xff\xfe t pid=1 wake cooldown " + b"c" * 1000 + b"\n\x00\x01 repaired status \xc3\n",
    )

    events = _events(project, clock)

    assert [category for category, _ in events] == ["cooldown", "repair"]
    assert len(events[0][1]) == 300


def test_bytes_that_are_not_utf8_become_the_replacement_character_and_are_not_dropped(project, clock):
    _write_log(project, "", raw=b"t pid=1 wake cooldown \xff\xfe of 60s installed\n")

    assert _events(project, clock) == [("cooldown", "t pid=1 wake cooldown \ufffd\ufffd of 60s installed")]


def test_the_rotated_backup_is_not_read(project, clock):
    _write_log(project, "")
    (project.layout.logs_dir / "worker.log.1").write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")

    assert _events(project, clock) == []


# --- the lines the real code writes (so a reworded log line breaks a test here) ---------------------------

def _worker(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


def _launch(project, spawner, clock):
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def test_a_slow_worker_start_is_reported_as_a_spawn_line(project, clock, spawner):
    token_id = _launch(project, spawner, clock)
    clock.advance(6)

    _worker(project, token_id, spawner, clock)

    events = _events(project, clock)
    assert [category for category, _ in events if category == "spawn"] == ["spawn"]
    assert any("over wake.spawn_timeout_seconds=5" in line for _, line in events)


def test_a_repair_is_reported_as_repair_lines(project, clock, spawner):
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")

    run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    events = _events(project, clock)
    assert [category for category, _ in events] == ["repair", "repair"]
    assert "attempting to rebuild" in events[0][1] and "was rebuilt" in events[1][1]


def test_a_cooldown_is_reported_as_cooldown_lines_and_as_a_live_cooldown_token(project, clock, spawner, monkeypatch):
    class BrokenLock:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise OSError(errno.EIO, "I/O error")

        def __exit__(self, *exc_info):
            return None

    monkeypatch.setattr(coordinator, "WriterLock", BrokenLock)
    token_id = _launch(project, spawner, clock)

    _worker(project, token_id, spawner, clock)

    report = collect(project.load(), clock=clock)
    assert [event.category for event in report.log_events] == ["cooldown", "cooldown"]
    assert "attempting a wake cooldown" in report.log_events[0].line and "installed" in report.log_events[1].line
    assert report.wake.state == "cooldown" and report.wake.remaining_seconds == 60.0
    assert COOLDOWN_ADVICE.format(state_dir=project.state_dir) in report.suggestions


# --- a worker.log the launcher cannot append to (open_capped_log refuses it, so no worker starts) ----------

PROBLEM = "worker.log is not a regular file; automatic detached workers cannot start"

NOT_REGULAR = ["directory", "fifo", "symlink_to_devnull", "symlink_to_fifo", "symlink_to_directory"]
APPENDABLE = ["no_logs_dir", "no_log_file", "empty_file", "file_with_events", "symlink_to_file", "dangling_symlink"]


def _put_log(project, tmp_path, kind):
    """Builds logs/worker.log as `kind` and returns its path."""
    logs = project.layout.logs_dir
    path = logs / LOG_NAME
    if kind == "no_logs_dir":
        return path
    logs.mkdir(parents=True, exist_ok=True)
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "symlink_to_devnull":
        path.symlink_to(os.devnull)
    elif kind == "symlink_to_fifo":
        os.mkfifo(tmp_path / "elsewhere.fifo")
        path.symlink_to(tmp_path / "elsewhere.fifo")
    elif kind == "symlink_to_directory":
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")
    elif kind == "empty_file":
        path.write_bytes(b"")
    elif kind == "file_with_events":
        path.write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")
    elif kind == "symlink_to_file":
        (tmp_path / "elsewhere.log").write_bytes(b"")
        path.symlink_to(tmp_path / "elsewhere.log")
    elif kind == "dangling_symlink":
        path.symlink_to(tmp_path / "nowhere.log")
    else:
        assert kind == "no_log_file", kind
    return path


@pytest.mark.parametrize("kind", NOT_REGULAR)
def test_a_worker_log_that_is_not_a_regular_file_is_reported_in_json_and_in_text(project, clock, tmp_path, kind):
    _put_log(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    data = json.loads(render_json(report))
    assert data["worker_log_error"] == PROBLEM
    assert data["log_events"] == []
    assert PROBLEM in render_text(report).splitlines()


@pytest.mark.parametrize("kind", APPENDABLE)
def test_a_worker_log_the_launcher_can_append_to_is_not_a_problem(project, clock, tmp_path, kind):
    _put_log(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    assert json.loads(render_json(report))["worker_log_error"] is None
    assert "not a regular file" not in render_text(report)


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_a_regular_worker_log_that_doctor_cannot_read_is_not_a_problem(project, clock):
    # The launcher only appends, and the mode 0o200 allows that; the log merely has no events to show.
    project.layout.logs_dir.mkdir(parents=True)
    path = project.layout.logs_dir / LOG_NAME
    path.write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")
    path.chmod(0o200)
    try:
        report = collect(project.load(), clock=clock)
    finally:
        path.chmod(0o600)

    assert report.worker_log_error is None and report.log_events == ()


@pytest.mark.parametrize("code", [errno.EACCES, errno.ELOOP, errno.EIO])
def test_a_worker_log_that_cannot_be_examined_is_not_claimed_to_be_a_non_regular_file(project, clock, code, monkeypatch):
    (project.layout.logs_dir / LOG_NAME).mkdir(parents=True)
    real = os.stat

    def stat_(path, *args, **kwargs):
        if Path(path).name == LOG_NAME:
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat_)

    report = collect(project.load(), clock=clock)

    assert report.worker_log_error is None and report.log_events == ()


def test_the_log_problem_changes_neither_the_observed_state_nor_the_exit_code(project, clock, tmp_path, put_marker, make_db):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    before = collect(project.load(), clock=clock)
    _put_log(project, tmp_path, "symlink_to_devnull")

    after = collect(project.load(), clock=clock)

    assert (after.state, after.reason, exit_code(after)) == ("requested", "dirty_markers", 0)
    assert before.worker_log_error is None and after.worker_log_error == PROBLEM
    assert {**to_dict(after), "worker_log_error": None} == to_dict(before)


# --- the real launcher and the real spawner agree with the report ------------------------------------------

@pytest.fixture
def popen_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: calls.append(argv))
    return calls


def _launch_for_real(project, clock, put_marker, make_db):
    """Pending work, then try_launch with the real spawn_detached (only Popen is replaced, to
    see whether it is reached). Returns the outcome and the lines the launcher logged."""
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    lines = []
    spawner = spawn_detached(("--config-dir", str(project.config_dir), "--local-config", str(project.local_config)), project.layout)
    outcome = try_launch(project.layout, project.load().local.wake, spawner, clock=clock, log=lines.append)
    return outcome, lines


@pytest.mark.parametrize("kind", NOT_REGULAR)
def test_a_launch_with_a_non_regular_worker_log_fails_to_spawn_and_doctor_says_why(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    path = _put_log(project, tmp_path, kind)
    before = (path.is_symlink(), os.readlink(path) if path.is_symlink() else None, stat.S_IFMT(path.lstat().st_mode))

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawn_failed" and popen_calls == []
    assert len(lines) == 1 and "spawning the worker" in lines[0]
    assert read_token(project.layout) is None and not project.layout.wake_token.exists()
    assert (pending_summary(project.layout).incremental_work, len(list(project.layout.dirty_dir.iterdir()))) == (1, 1)
    assert (path.is_symlink(), os.readlink(path) if path.is_symlink() else None, stat.S_IFMT(path.lstat().st_mode)) == before
    report = collect(project.load(), clock=clock)
    assert report.worker_log_error == PROBLEM
    assert (report.state, report.reason, report.wake.state) == ("requested", "dirty_markers", "none")


@pytest.mark.parametrize("kind", APPENDABLE)
def test_a_launch_with_an_appendable_worker_log_spawns_and_doctor_reports_no_problem(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    _put_log(project, tmp_path, kind)

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawned" and len(popen_calls) == 1 and lines == []
    assert (project.layout.logs_dir / LOG_NAME).exists()
    report = collect(project.load(), clock=clock)
    assert report.worker_log_error is None and report.wake.state == "worker"


# --- a wake.token the launcher cannot install over (os.replace onto a directory fails) --------------------

TOKEN_PROBLEM = "wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start"


def _put_token_path(project, tmp_path, kind):
    project.state_dir.mkdir(parents=True, exist_ok=True)
    path = project.layout.wake_token
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        assert kind == "symlink_to_directory", kind
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")


def test_a_wake_token_that_is_a_directory_stops_every_launch_and_doctor_says_so(
    project, clock, tmp_path, put_marker, make_db, popen_calls,
):
    _put_token_path(project, tmp_path, "directory")

    with pytest.raises(IsADirectoryError):
        _launch_for_real(project, clock, put_marker, make_db)

    assert popen_calls == [] and project.layout.wake_token.is_dir() and not project.layout.wake_token.is_symlink()
    assert pending_summary(project.layout).incremental_work == 1
    report = collect(project.load(), clock=clock)
    assert report.wake_token_error == TOKEN_PROBLEM
    assert json.loads(render_json(report))["wake_token_error"] == TOKEN_PROBLEM
    assert TOKEN_PROBLEM in render_text(report).splitlines()
    # The wake state, the observed state and the exit code are what they were before the field existed.
    assert (report.wake.state, report.state, report.reason, exit_code(report)) == ("unusable", "requested", "dirty_markers", 0)
    assert report.worker_log_error is None


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_directory"])
def test_a_wake_token_the_launcher_replaces_is_not_a_problem_and_the_launch_spawns(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    _put_token_path(project, tmp_path, kind)
    before = collect(project.load(), clock=clock)
    assert before.wake.state == "unusable" and before.wake_token_error is None

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawned" and len(popen_calls) == 1 and lines == []
    assert not project.layout.wake_token.is_symlink() and project.layout.wake_token.is_file()
    assert (tmp_path / "elsewhere").is_dir() or kind == "fifo"
    after = collect(project.load(), clock=clock)
    assert after.wake.state == "worker" and after.wake_token_error is None
    assert json.loads(render_json(after))["wake_token_error"] is None
    assert "launchers cannot install a token" not in render_text(after)


@pytest.mark.parametrize("code", [errno.EACCES, errno.ELOOP, errno.EIO])
def test_a_wake_token_that_cannot_be_examined_is_not_claimed_to_be_a_directory(project, clock, code, monkeypatch):
    project.state_dir.mkdir(parents=True)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if Path(path).name == "wake.token":
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)

    assert collect(project.load(), clock=clock).wake_token_error is None


UNUSABLE_LINE = "wake token: present but unusable (unreadable, incomplete or no UTC offset); the next launcher replaces it"


@pytest.mark.parametrize(("kind", "line"), [
    ("directory", "wake token: present but unusable (see below)"),
    ("fifo", UNUSABLE_LINE),
    ("symlink_to_directory", UNUSABLE_LINE),
    ("garbage_file", UNUSABLE_LINE),
])
def test_the_wake_line_claims_a_replacement_only_when_the_launcher_can_replace_the_token(
    project, clock, tmp_path, make_db, kind, line,
):
    make_db(project.db_path, last_clean_generation=1)
    if kind == "garbage_file":
        project.layout.wake_token.write_text("{broken", encoding="utf-8")
    else:
        _put_token_path(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    text = render_text(report).splitlines()
    assert report.wake.state == "unusable"
    assert line in text
    assert (TOKEN_PROBLEM in text) == (kind == "directory")
    assert (json.loads(render_json(report))["wake"]["state"], exit_code(report)) == ("unusable", 0)
    if kind == "directory":
        assert not any("replaces it" in entry for entry in text)
```

- [ ] **Step 3：寫 discovery 的測試**

建立 `tests/runtime/test_doctor_discovery.py`：

```python
"""doctor's discovery section (spec 3.3, 6.10): what discovery finds now, compared with the repo
manifest the index recorded. The first inventory is a baseline, not an alarm."""
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError
from agent_context.runtime import doctor
from agent_context.runtime.doctor import collect, exit_code, render_json, render_text
from agent_context.runtime.statefiles import format_utc
from agent_context.store import sync

SUPERPOWERS = SourceKindPolicy(
    source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
    default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
    include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000,
    chunked=False,
)


def _scan_config(project, tmp_path, *scan_roots, discovered=("scan",)):
    base = project.load()
    return replace(
        base,
        policies={**base.policies, "superpowers_docs": SUPERPOWERS},
        local=replace(
            base.local, scan_roots=tuple(scan_roots),
            discovered_sources=tuple(DiscoveredSource(kind="superpowers_docs", scan_root_id=item) for item in discovered),
        ),
    )


def _scan(tmp_path, scan_root_id="scan", sub="scan"):
    return ScanRoot(scan_root_id=scan_root_id, path=tmp_path / sub, max_depth=5, exclude_dirs=(), follow_symlinks=False)


def _repo(gitutil, tmp_path, name, sub="scan"):
    repo = tmp_path / sub / name
    gitutil.init_repo(repo)
    plan = repo / "docs" / "superpowers" / "plans" / "p.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    return repo


def _built(project, config):
    project.write_doc("a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    project.layout.ensure_dirs()


def _discovery(config, clock):
    return collect(config, clock=clock).discovery


def _ids(entries):
    return [entry.main_checkout_relative for entry in entries]


@pytest.fixture
def world(project, gitutil, tmp_path):
    """An index built over the approved-memory root and one repo, `repo-a`, under the scan root `scan`."""
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, config)
    return config


# --- nothing changed ---------------------------------------------------------------------------------------

def test_a_discovery_that_matches_the_manifest_reports_nothing(world, clock):
    discovery = _discovery(world, clock)

    assert discovery.baseline == "present" and discovery.complete is True and discovery.observed_repos == 1
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    assert discovery.scan_root_errors == () and discovery.identity_error is None and discovery.error is None
    assert "discovery: 1 repos observed (complete)" in render_text(collect(world, clock=clock))


# --- new, vanished -----------------------------------------------------------------------------------------

def test_a_repo_that_appeared_after_the_baseline_is_new_and_its_source_was_never_enumerated(world, gitutil, tmp_path, clock):
    _repo(gitutil, tmp_path, "repo-b")

    report = collect(world, clock=clock)

    [entry] = report.discovery.new
    assert entry.main_checkout_relative == "repo-b" and entry.scan_root_id == "scan" and entry.status == "ok"
    assert entry.repo_identity.startswith("repo-local:") and entry.common_dir.endswith("repo-b/.git")
    assert (report.discovery.vanished, report.discovery.ownership_changed) == ((), ())
    [never] = [root for root in report.source_roots if root.source_root_id.endswith(entry.repo_identity)]
    assert never.last_enum_at is None and never.age_seconds is None
    assert json.loads(render_json(report))["discovery"]["new"] == [{
        "repo_identity": entry.repo_identity, "common_dir": entry.common_dir, "scan_root_id": "scan",
        "main_checkout_relative": "repo-b", "status": "ok", "previous_scan_root_id": None,
        "previous_main_checkout_relative": None,
    }]
    assert any(f"new: {entry.repo_identity}" in line for line in render_text(report).splitlines())
    assert any("`agent-context reconcile`" in suggestion for suggestion in report.suggestions)


def test_a_repo_that_disappeared_from_a_complete_discovery_is_vanished_with_the_manifest_values(world, tmp_path, clock):
    shutil.rmtree(tmp_path / "scan" / "repo-a")

    discovery = _discovery(world, clock)

    [entry] = discovery.vanished
    assert entry.main_checkout_relative == "repo-a" and entry.scan_root_id == "scan"
    assert discovery.complete is True and discovery.observed_repos == 0
    assert (discovery.new, discovery.ownership_changed) == ((), ())
    assert any("`agent-context reconcile`" in suggestion for suggestion in collect(world, clock=clock).suggestions)


def test_a_repo_that_cannot_be_seen_because_its_scan_root_is_unreadable_is_not_called_vanished(world, tmp_path, clock):
    (tmp_path / "scan").rename(tmp_path / "scan-away")

    report = collect(world, clock=clock)

    discovery = report.discovery
    assert discovery.complete is False and discovery.vanished == ()
    [(scan_root_id, message)] = discovery.scan_root_errors
    assert scan_root_id == "scan" and message
    text = render_text(report)
    assert "INCOMPLETE" in text and "vanished repos cannot be determined while a scan root is unreadable" in text
    assert f"scan root scan unreadable: {message}" in text
    assert json.loads(render_json(report))["discovery"]["scan_root_errors"] == [["scan", message]]


def test_the_first_repos_after_a_baseline_without_any_are_new(project, gitutil, tmp_path, clock):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    (tmp_path / "scan").mkdir()
    _built(project, config)
    _repo(gitutil, tmp_path, "repo-a")

    discovery = _discovery(config, clock)

    assert discovery.baseline == "present" and _ids(discovery.new) == ["repo-a"]


# --- the baseline -----------------------------------------------------------------------------------------

def test_an_index_with_no_manifest_yet_is_a_baseline_and_reports_nothing_as_new(project, gitutil, tmp_path, clock, make_db):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _repo(gitutil, tmp_path, "repo-b")
    make_db(project.db_path, last_clean_generation=None)

    report = collect(config, clock=clock)

    discovery = report.discovery
    assert discovery.baseline == "none" and discovery.observed_repos == 2
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    text = render_text(report)
    assert "no baseline yet" in text and "nothing is reported as new" in text
    assert not any("Discovery found changes" in suggestion for suggestion in report.suggestions)
    assert exit_code(report) == 0


def test_without_a_usable_index_there_is_nothing_to_compare_with(project, gitutil, tmp_path, clock):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")

    report = collect(config, clock=clock)

    assert report.discovery.baseline == "unavailable" and report.discovery.observed_repos == 1
    assert (report.discovery.new, report.discovery.vanished) == ((), ())
    assert "no baseline available: the index cannot be read" in render_text(report)


# --- ambiguous --------------------------------------------------------------------------------------------

def test_a_repo_seen_only_through_a_worktree_is_ambiguous_with_or_without_a_baseline(project, gitutil, tmp_path, clock, make_db):
    outside = tmp_path / "outside" / "main-repo"
    gitutil.init_repo(outside)
    gitutil.add_worktree(outside, tmp_path / "scan" / "wt", "wt-branch")
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    make_db(project.db_path, last_clean_generation=None)

    without_baseline = _discovery(config, clock)

    assert without_baseline.baseline == "none" and without_baseline.new == ()
    [entry] = without_baseline.ambiguous
    assert entry.status == "ambiguous" and entry.main_checkout_relative is None

    plain = replace(config, local=replace(config.local, scan_roots=(), discovered_sources=()))
    _built(project, plain)
    report = collect(config, clock=clock)

    assert report.discovery.baseline == "present"
    assert [item.repo_identity for item in report.discovery.ambiguous] == [entry.repo_identity]
    assert [item.repo_identity for item in report.discovery.new] == [entry.repo_identity]
    assert report.discovery.git_errors == () and report.discovery.complete is True
    assert any(f"ambiguous: {entry.repo_identity}" in line for line in render_text(report).splitlines())
    assert any("no unique main checkout" in suggestion for suggestion in report.suggestions)


def test_a_repo_whose_main_checkout_is_no_longer_seen_turns_ambiguous_and_is_not_called_new(world, gitutil, tmp_path, clock):
    gitutil.add_worktree(tmp_path / "scan" / "repo-a", tmp_path / "scan" / "wt-a", "wt-branch")
    [hidden] = [replace(root, exclude_dirs=("repo-a",)) for root in world.local.scan_roots]
    hiding = replace(world, local=replace(world.local, scan_roots=(hidden,)))

    discovery = _discovery(hiding, clock)

    [entry] = discovery.ambiguous
    assert entry.status == "ambiguous" and entry.main_checkout_relative is None
    assert (discovery.new, discovery.vanished, discovery.ownership_changed) == ((), (), ())
    assert discovery.git_errors == () and discovery.complete is True


# --- a repo git rejects (spec 3.3: never a reason to delete or to announce changes) -----------------------

GIT_REJECTS = "garbage\n"
VANISHED_UNKNOWN = "vanished repos cannot be determined while git rejects a repo"


def _reject(tmp_path, name):
    """Invalid .git/HEAD: git then rejects the repo and discovery gives it a git-error identity."""
    head = tmp_path / "scan" / name / ".git" / "HEAD"
    original = head.read_text(encoding="utf-8")
    head.write_text(GIT_REJECTS, encoding="utf-8")
    return original


def test_a_repo_git_starts_rejecting_is_a_git_error_not_a_new_or_a_vanished_repo(world, tmp_path, clock):
    _reject(tmp_path, "repo-a")

    report = collect(world, clock=clock)

    discovery = report.discovery
    assert (discovery.new, discovery.vanished, discovery.ownership_changed, discovery.ambiguous) == ((), (), (), ())
    assert discovery.complete is False and discovery.scan_root_errors == () and discovery.baseline == "present"
    [entry] = discovery.git_errors
    assert entry.repo_identity.startswith("git-error:") and entry.status == "git_error"
    assert entry.common_dir.endswith("repo-a") and entry.scan_root_id == "scan"
    assert discovery.observed_repos == 1
    assert not any("Discovery found changes" in suggestion for suggestion in report.suggestions)
    assert exit_code(report) == 0
    as_json = json.loads(render_json(report))["discovery"]
    assert (as_json["new"], as_json["vanished"], as_json["ownership_changed"], as_json["ambiguous"]) == ([], [], [], [])
    assert as_json["complete"] is False and [item["repo_identity"] for item in as_json["git_errors"]] == [entry.repo_identity]
    lines = render_text(report).splitlines()
    assert "discovery: 1 repos observed (INCOMPLETE)" in lines
    assert f"  git error: {doctor._entry_text(entry)}" in lines
    assert f"  {VANISHED_UNKNOWN}" in lines
    assert not any("scan root" in line for line in lines), "no scan root is unreadable"
    assert not any(line.startswith(("  new:", "  vanished:", "  ownership changed:", "  ambiguous:")) for line in lines)


def test_the_advice_for_a_git_error_claims_only_what_holds_with_and_without_a_source_for_the_repo(
    world, project, gitutil, tmp_path, clock,
):
    _reject(tmp_path, "repo-a")

    [advice] = collect(world, clock=clock).suggestions

    assert advice == (
        "Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to "
        "enumerate, and nothing indexed for it is removed until Git accepts it again."
    )


def test_a_real_reconcile_keeps_what_is_indexed_for_a_rejected_repo_whether_or_not_a_source_uses_its_scan_root(
    project, gitutil, tmp_path, clock,
):
    def documents(config):
        conn = sqlite3.connect(config.local.db_path)
        try:
            return conn.execute("SELECT source_root_id, relative_path FROM documents ORDER BY 1, 2").fetchall()
        finally:
            conn.close()

    # A scan root that a source uses: the rejected repo's source fails to enumerate and keeps its documents.
    used = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, used)
    before = documents(used)
    assert any("repo" in source_root_id for source_root_id, _ in before)
    _reject(tmp_path, "repo-a")
    result = sync.reconcile(used)
    assert result.outcome == "partial" and len(result.failed_sources) == 1 and "git-error" in result.failed_sources[0]
    assert documents(used) == before

    # The configuration no longer has a source for that scan root: Git still rejects the repo, so the run is not
    # clean (spec 3.3) and what was indexed from it is kept.
    unused = _scan_config(project, tmp_path, _scan(tmp_path), discovered=())
    result = sync.reconcile(unused)
    assert result.outcome == "partial" and result.clean is False and documents(unused) == before
    [advice] = collect(unused, clock=clock).suggestions
    assert "failed source" not in advice and "manifest" not in advice


def test_a_git_error_without_a_baseline_is_not_new_either(project, gitutil, tmp_path, clock, make_db):
    config = _scan_config(project, tmp_path, _scan(tmp_path))
    _repo(gitutil, tmp_path, "repo-a")
    _reject(tmp_path, "repo-a")
    make_db(project.db_path, last_clean_generation=None)

    discovery = collect(config, clock=clock).discovery

    assert discovery.baseline == "none" and discovery.new == () and len(discovery.git_errors) == 1


def test_a_git_error_does_not_hide_an_unrelated_new_repo(world, gitutil, tmp_path, clock):
    _reject(tmp_path, "repo-a")
    _repo(gitutil, tmp_path, "repo-b")

    report = collect(world, clock=clock)

    assert _ids(report.discovery.new) == ["repo-b"] and report.discovery.vanished == ()
    assert len(report.discovery.git_errors) == 1 and report.discovery.complete is False
    assert any("Discovery found changes" in suggestion for suggestion in report.suggestions)


def test_a_git_error_the_index_recorded_is_not_a_vanished_repo_once_git_accepts_it_again(world, tmp_path, clock):
    original = _reject(tmp_path, "repo-a")
    assert sync.reconcile(world).outcome == "partial"
    conn = sqlite3.connect(world.local.db_path)
    recorded = conn.execute("SELECT status FROM repos ORDER BY repo_identity").fetchall()
    conn.close()
    assert recorded == [("git_error",), ("ok",)], "reconcile records the rejected repo and keeps the old row"
    (tmp_path / "scan" / "repo-a" / ".git" / "HEAD").write_text(original, encoding="utf-8")

    discovery = _discovery(world, clock)

    assert discovery.complete is True and discovery.git_errors == ()
    assert (discovery.new, discovery.vanished, discovery.ownership_changed) == ((), (), ())


# --- ownership changed -------------------------------------------------------------------------------------

def test_a_repo_now_observed_through_another_scan_root_is_ownership_changed_with_its_previous_owner(
    project, gitutil, tmp_path, clock,
):
    config = _scan_config(project, tmp_path, _scan(tmp_path, "z-scan", "scan"), discovered=("z-scan",))
    _repo(gitutil, tmp_path, "repo-a")
    _built(project, config)
    above = ScanRoot(scan_root_id="a-scan", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    wider = replace(config, local=replace(config.local, scan_roots=(*config.local.scan_roots, above)))

    discovery = _discovery(wider, clock)

    [entry] = discovery.ownership_changed
    assert (entry.scan_root_id, entry.main_checkout_relative) == ("a-scan", "scan/repo-a")
    assert (entry.previous_scan_root_id, entry.previous_main_checkout_relative) == ("z-scan", "repo-a")
    [as_json] = json.loads(render_json(collect(wider, clock=clock)))["discovery"]["ownership_changed"]
    assert (as_json["previous_scan_root_id"], as_json["previous_main_checkout_relative"]) == ("z-scan", "repo-a")
    assert (discovery.new, discovery.vanished) == ((), ())
    assert any("`agent-context reconcile`" in suggestion for suggestion in collect(wider, clock=clock).suggestions)


@pytest.mark.parametrize(
    ("column", "recorded"), [("main_checkout_relative", "old/place"), ("scan_root_id", "elsewhere")],
)
def test_a_manifest_row_that_differs_in_either_owner_field_is_ownership_changed(world, clock, column, recorded):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(f"UPDATE repos SET {column} = ?", (recorded,))
    conn.commit()
    conn.close()

    [entry] = _discovery(world, clock).ownership_changed

    assert (entry.scan_root_id, entry.main_checkout_relative) == ("scan", "repo-a")
    previous = {"main_checkout_relative": "repo-a", "scan_root_id": "scan", column: recorded}
    assert (entry.previous_scan_root_id, entry.previous_main_checkout_relative) == (
        previous["scan_root_id"], previous["main_checkout_relative"],
    )


def test_a_manifest_row_that_matches_is_not_ownership_changed(world, clock):
    assert _discovery(world, clock).ownership_changed == ()


# --- an index whose values are not what the schema says (hand-edited) -------------------------------------

BLOB = b"\xff\x00blob"
WRONG_TYPE = [
    ("source_roots", "source_root_id"), ("source_roots", "kind"), ("source_roots", "last_enum_status"),
    ("source_roots", "last_enum_at"), ("repos", "repo_identity"), ("repos", "common_dir"), ("repos", "scan_root_id"),
    ("repos", "main_checkout_relative"), ("repos", "status"),
]


@pytest.mark.parametrize(("table", "column"), WRONG_TYPE, ids=[f"{table}.{column}" for table, column in WRONG_TYPE])
def test_a_non_text_value_in_an_index_that_otherwise_works_is_an_index_error_in_both_formats(world, clock, table, column):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = (SELECT MIN(rowid) FROM {table})", (BLOB,))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert report.db_state == "ok" and report.index_error is not None
    assert f"{table}.{column}" in report.index_error
    assert report.discovery.baseline == "unavailable" and (report.discovery.vanished, report.discovery.new) == ((), ())
    data = json.loads(render_json(report))
    assert data["index_error"] == report.index_error and data["discovery"]["baseline"] == "unavailable"
    assert all(root["last_enum_status"] is None for root in data["source_roots"])
    assert any(line.startswith("index: ") and f"error: {report.index_error}" in line for line in render_text(report).splitlines())
    assert (report.state, exit_code(report)) == ("clean", 0)


# --- failures of discovery itself --------------------------------------------------------------------------

def test_an_identity_invariant_violation_is_reported_with_the_state_and_makes_exit_code_3(world, clock, monkeypatch):
    def collision(config):
        raise RepoIdentityCollisionError("repo-local:abc", [world.local.scan_roots[0].path / "x", world.local.scan_roots[0].path / "y"])

    monkeypatch.setattr(doctor, "plan_run", collision)

    report = collect(world, clock=clock)

    assert report.discovery.identity_error is not None and "repo-local:abc" in report.discovery.identity_error
    assert report.state == "clean" and exit_code(report) == 3
    data = json.loads(render_json(report))
    assert data["state"] == "clean" and data["exit_code"] == 3 and data["discovery"]["identity_error"]


def test_a_duplicate_source_root_id_is_also_exit_code_3(world, clock, monkeypatch):
    def duplicate(config):
        raise DuplicateSourceRootIdError(["approved-memory"])

    monkeypatch.setattr(doctor, "plan_run", duplicate)

    report = collect(world, clock=clock)

    assert "approved-memory" in report.discovery.identity_error and exit_code(report) == 3


def test_a_discovery_that_fails_with_an_os_error_is_reported_and_does_not_change_the_exit_code(world, clock, monkeypatch):
    def broken(config):
        raise PermissionError("scan root denied")

    monkeypatch.setattr(doctor, "plan_run", broken)

    report = collect(world, clock=clock)

    assert report.discovery.error == "scan root denied" and report.discovery.complete is None
    assert exit_code(report) == 0
    assert "discovery: failed: scan root denied" in render_text(report)


def test_discovery_runs_on_every_call_and_is_never_cached(world, gitutil, tmp_path, clock):
    assert _discovery(world, clock).new == ()
    _repo(gitutil, tmp_path, "repo-b")
    assert _ids(_discovery(world, clock).new) == ["repo-b"]
    shutil.rmtree(tmp_path / "scan" / "repo-b")
    assert _discovery(world, clock).new == ()


# --- time since the last enumeration (spec 6.10) -----------------------------------------------------------

def test_every_source_root_shows_the_time_since_its_last_enumeration(world, tmp_path, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ? WHERE kind = 'approved_memory'", (format_utc(clock.now() - timedelta(hours=3)),))
    conn.execute("UPDATE source_roots SET last_enum_at = ?, last_enum_status = 'error' WHERE kind = 'superpowers_docs'", (format_utc(clock.now() - timedelta(seconds=45)),))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    by_kind = {root.kind: root for root in report.source_roots}
    assert by_kind["approved_memory"].age_seconds == 10800.0 and by_kind["approved_memory"].last_enum_status == "ok"
    assert by_kind["superpowers_docs"].age_seconds == 45.0 and by_kind["superpowers_docs"].last_enum_status == "error"
    text = render_text(report)
    assert "approved-memory: 3.0h ago (ok)" in text
    assert "45s ago (error)" in text


def test_a_source_root_the_index_knows_but_the_configuration_no_longer_plans_is_still_listed(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute(
        "INSERT INTO source_roots VALUES ('retired-root', 'approved_memory', 'ok', ?)",
        (format_utc(clock.now() - timedelta(seconds=45)),),
    )
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    [retired] = [root for root in report.source_roots if root.source_root_id == "retired-root"]
    assert (retired.last_enum_status, retired.age_seconds) == ("ok", 45.0)
    assert "  retired-root: 45s ago (ok)" in render_text(report).splitlines()


def test_a_timestamp_that_cannot_be_read_is_unknown_not_an_error(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = 'yesterday-ish'")
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert all(root.last_enum_at is None and root.age_seconds is None for root in report.source_roots)
    assert "never enumerated" in render_text(report)


def test_a_timestamp_in_the_future_is_shown_as_such_not_as_zero(world, clock):
    conn = sqlite3.connect(world.local.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ?", (format_utc(clock.now() + timedelta(seconds=30)),))
    conn.commit()
    conn.close()

    report = collect(world, clock=clock)

    assert all(root.age_seconds == -30.0 for root in report.source_roots)
    assert "  approved-memory: 30s in the future (ok)" in render_text(report).splitlines()
    assert "in the future ago" not in render_text(report)
```

- [ ] **Step 4：寫唯讀的測試**

建立 `tests/runtime/test_doctor_readonly.py`：

```python
"""doctor is a reader (C19, spec 6.7): it never takes the writer lock or the wake guard, never
creates or changes a state file, and touches the database only the way every reader does.
Everything here compares directory snapshots (names, SHA-256, mtime) before and after."""
import fcntl
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.runtime.doctor import collect, render_json, render_text
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.runtime.wake import try_launch
from agent_context.store import sync
from agent_context.store.lock import WriterLock

SIDECARS = {"index.db-wal", "index.db-shm"}


def _assert_only_sidecars_differ(before, after):
    """Every earlier entry still exists and, sidecars aside, is byte- and mtime-identical; the only new
    entries are the database's own -wal/-shm (SQLite manages those, and may touch ones that exist)."""
    assert set(before) <= set(after)
    assert {name: after[name] for name in before if name not in SIDECARS} == {
        name: value for name, value in before.items() if name not in SIDECARS
    }
    assert set(after) - set(before) <= SIDECARS


def _run(config, clock):
    report = collect(config, clock=clock)
    render_text(report)
    render_json(report)
    return report


def _with_db_at(project, db_path):
    base = project.load()
    return replace(base, local=replace(base.local, db_path=db_path))


def _populate_state(project, clock, scenario):
    """Protocol files in every shape doctor reads: status, markers, requests, a token, a log."""
    layout = project.layout
    layout.ensure_dirs()
    if scenario == "idle":
        write_status(layout, replace(StatusFile.initial(), status_generation=3))
    elif scenario == "damaged":
        layout.status.write_text("{broken", encoding="utf-8")
        (layout.dirty_dir / f"{'a' * 64}.json").write_text("{", encoding="utf-8")
        (layout.requests_pending_dir / "20261008T000000000000Z-0123456789abcdef.yaml").write_text(": [", encoding="utf-8")
        layout.wake_token.write_text("{broken", encoding="utf-8")
    else:
        failing = TrackState("failed", 3, clock.now() + timedelta(seconds=90), "transaction_failed", "boom", ("src-a",))
        write_status(layout, replace(StatusFile.initial(), status_generation=9, full_sync=failing))
        write_marker(layout, new_marker(project.canonical("a.md"), reason="test", tool=None, clock=clock))
        create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
        layout.wake_token.write_text(
            '{"cooldown": true, "created_at": "%s", "owner_pid": 1, "token_id": "t"}' % format_utc(clock.now()),
            encoding="utf-8",
        )
        (layout.logs_dir / "worker.log").write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")


SCENARIOS = ["idle", "damaged", "busy"]


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_database_outside_the_state_dir_leaves_the_whole_state_dir_exactly_as_it_was(
    project, clock, make_db, dir_snapshot, tmp_path, scenario,
):
    db_path = make_db(tmp_path / "db" / "index.db", last_clean_generation=1)
    config = _with_db_at(project, db_path)
    _populate_state(project, clock, scenario)
    before_state, before_db = dir_snapshot(project.state_dir), dir_snapshot(db_path.parent)

    _run(config, clock)
    _run(config, clock)

    assert dir_snapshot(project.state_dir) == before_state
    _assert_only_sidecars_differ(before_db, dir_snapshot(db_path.parent))


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_database_inside_the_state_dir_changes_only_its_own_sidecars(
    project, clock, make_db, dir_snapshot, scenario,
):
    make_db(project.db_path, last_clean_generation=1)
    _populate_state(project, clock, scenario)
    before = dir_snapshot(project.state_dir)

    _run(project.load(), clock)
    _run(project.load(), clock)

    _assert_only_sidecars_differ(before, dir_snapshot(project.state_dir))
    assert not (project.state_dir / "writer.lock").exists() and not (project.state_dir / "wake.lock").exists()


def test_no_lock_file_is_created_and_no_log_line_is_written(project, clock, make_db, dir_snapshot):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    logs_before = dir_snapshot(project.layout.logs_dir)

    _run(project.load(), clock)

    assert dir_snapshot(project.layout.logs_dir) == logs_before == {}
    assert {path.name for path in project.state_dir.iterdir() if path.is_file()} <= {"index.db"} | SIDECARS


def test_a_missing_state_dir_is_not_created_by_any_report(project, clock, tmp_path):
    before = sorted(path.name for path in tmp_path.iterdir())

    report = _run(project.load(), clock)

    assert report.state == "unavailable" and report.reason == "no_index"
    assert not project.state_dir.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_missing_database_directory_outside_the_state_dir_is_not_created_either(project, clock, tmp_path):
    config = _with_db_at(project, tmp_path / "not-yet" / "db" / "index.db")

    report = _run(config, clock)

    assert report.db_state == "missing"
    assert not (tmp_path / "not-yet").exists() and not project.state_dir.exists()


def _foreign_sqlite(path):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.commit()
    conn.close()


@pytest.mark.parametrize("kind", ["foreign_sqlite", "garbage", "truncated", "non_wal"])
def test_a_database_that_may_not_be_ours_leaves_not_a_single_byte_or_file_behind(project, clock, make_db, dir_snapshot, kind):
    project.db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "foreign_sqlite":
        _foreign_sqlite(project.db_path)
    elif kind == "garbage":
        project.db_path.write_bytes(b"this is not an sqlite database" * 20)
    elif kind == "truncated":
        make_db(project.db_path)
        project.db_path.write_bytes(project.db_path.read_bytes()[:100])
    else:
        make_db(project.db_path, journal_mode="DELETE")
    for stray in (project.db_path.with_name("index.db-wal"), project.db_path.with_name("index.db-shm")):
        stray.unlink(missing_ok=True)
    _populate_state(project, clock, "idle")
    before = dir_snapshot(project.state_dir)

    report = _run(project.load(), clock)

    assert report.db_state == "unrecognized"
    assert dir_snapshot(project.state_dir) == before


def test_discovery_and_the_manifest_read_do_not_write_the_database(project, gitutil, clock, tmp_path, dir_snapshot):
    policy = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000,
        chunked=False,
    )
    base = project.load()
    config = replace(
        base, policies={**base.policies, "superpowers_docs": policy},
        local=replace(
            base.local, scan_roots=(ScanRoot("scan", tmp_path / "scan", 5, (), False),),
            discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),),
        ),
    )
    gitutil.init_repo(tmp_path / "scan" / "repo-a")
    project.write_doc("a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    gitutil.init_repo(tmp_path / "scan" / "repo-b")
    before = dir_snapshot(project.state_dir)

    report = _run(config, clock)

    assert len(report.discovery.new) == 1 and report.discovery.observed_repos == 2
    _assert_only_sidecars_differ(before, dir_snapshot(project.state_dir))


# --- locks ---------------------------------------------------------------------------------------------

def _forbid_flock(monkeypatch):
    def flock(*args, **kwargs):
        raise AssertionError("doctor must not take any lock")

    monkeypatch.setattr(fcntl, "flock", flock)


def test_doctor_completes_while_the_writer_lock_and_the_wake_guard_are_held_and_never_asks_for_either(
    project, clock, make_db, monkeypatch, dir_snapshot,
):
    make_db(project.db_path, last_clean_generation=1)
    _populate_state(project, clock, "idle")

    with WriterLock(project.layout.writer_lock), open(project.layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        before = dir_snapshot(project.state_dir)
        with monkeypatch.context() as patched:
            _forbid_flock(patched)
            report = _run(project.load(), clock)
        after = dir_snapshot(project.state_dir)

    assert report.state == "clean"
    _assert_only_sidecars_differ(before, after)


def test_doctor_does_not_disturb_a_launcher_or_a_writer_that_runs_around_it(project, clock, make_db, spawner):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)

    _run(project.load(), clock)

    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    with WriterLock(project.layout.writer_lock):
        pass


_HOLD = """
import fcntl
state = Path(sys.argv[1])
held = [open(state / name, "a+") for name in ("writer.lock", "wake.lock")]
for handle in held:
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
signals = Path(sys.argv[2])
touch(signals / "held")
wait_for(signals / "release")
"""


def test_doctor_completes_while_another_process_holds_the_writer_lock_and_the_wake_guard(
    project, clock, make_db, start_child, finish_child, wait_for_file, tmp_path,
):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    signals = tmp_path / "signals"
    signals.mkdir()
    child = start_child(_HOLD, project.state_dir, signals)
    try:
        wait_for_file(signals / "held")

        report = _run(project.load(), clock)

        assert report.state == "clean" and report.wake.state == "none"
    finally:
        (signals / "release").write_text("1")
        finish_child(child)
```

- [ ] **Step 5：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_doctor_states.py tests/runtime/test_doctor_wake_and_log.py tests/runtime/test_doctor_discovery.py tests/runtime/test_doctor_readonly.py -q -W error --tb=no
```

實際輸出（節錄）。`agent_context.runtime.doctor` 還不存在，四個檔案都在收集階段就失敗，沒有任何測試被執行：

```text
=========================== short test summary info ============================
ERROR tests/runtime/test_doctor_states.py
ERROR tests/runtime/test_doctor_wake_and_log.py
ERROR tests/runtime/test_doctor_discovery.py
ERROR tests/runtime/test_doctor_readonly.py
4 errors
```

- [ ] **Step 6：實作 `doctor.py`**

建立 `src/agent_context/runtime/doctor.py`：

```python
"""doctor: the read-only health report (spec 6.1, 6.7, 6.10, 3.3).

It reads the same files a reader may read and nothing else: it never takes the writer lock or
the wake guard, never creates a directory or a state file, never writes a log line, and opens
the database only through schema.open_reader (C19). The one thing it does that no other reader
does is discovery (spec 3.3: only reconcile and doctor run it); that is slow on real sources and
is not cached.

Odd state is reported, not raised: an unreadable state directory, a damaged status.json, wake
token or request, a missing, foreign or newer database. The two exceptions are the C14 exit
codes: a configuration error never gets this far (the CLI turns it into exit 2), and an identity
invariant violation found by discovery is part of the report and makes the exit code 3.
"""
from __future__ import annotations

import errno
import json
import os
import re
import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_context.adapters.discovery import RepoRecord
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError, PlannedRun, plan_run
from agent_context.runtime.observe import DbState, Observation, classify_db, observe
from agent_context.runtime.pending import PendingSummary, pending_summary
from agent_context.runtime.statefiles import Clock, StateLayout, format_utc, parse_utc
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    TrackState,
    read_status,
)
from agent_context.runtime.wake import WakeToken, _is_live, read_token
from agent_context.runtime.worklog import LOG_NAME
from agent_context.store import schema

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

StatusFileState = Literal["ok", "absent", "corrupt", "unreadable"]
WakeState = Literal["none", "worker", "cooldown", "worker_expired", "cooldown_expired", "unusable"]
LogCategory = Literal["spawn", "cooldown", "repair"]
Baseline = Literal["present", "none", "unavailable"]

# observe() lets an OSError from the pending census escape; a doctor that cannot read the state
# directory has nothing better to say than this, and it is not a row of the spec 6.7 table.
STATE_UNREADABLE = "state_unreadable"

# Only the tail of the capped log is read, so a log at its cap costs a bounded read.
LOG_TAIL_BYTES = 256 * 1024
LOG_EVENT_LIMIT = 10
_LOG_LINE_LIMIT = 300

# worklog.open_capped_log refuses a worker.log that is not a regular file, so spawn_detached fails
# and every hook retries without a log to show for it. Manual reconcile and rebuild never spawn.
WORKER_LOG_NOT_REGULAR = "worker.log is not a regular file; automatic detached workers cannot start"

# try_launch installs the token with os.replace, which cannot put a file over a directory: it raises
# inside the guard, the spawner is never reached, and every hook fails the same way. A FIFO, a device
# and a symlink (even to a directory) at that path are simply replaced.
WAKE_TOKEN_IS_DIRECTORY = (
    "wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start"
)

COOLDOWN_ADVICE = (
    "No worker is handling the pending work right now: the wake cooldown is holding launchers back "
    "because the state directory could not record the last run. Check the permissions, the filesystem "
    "and the I/O health of {state_dir}, then retry after the cooldown expires."
)


@dataclass(frozen=True)
class StatusReport:
    file: StatusFileState
    state: str | None
    operation: str | None
    run_id: str | None
    heartbeat_age_seconds: float | None


@dataclass(frozen=True)
class TrackReport:
    last_result: str | None
    consecutive_failures: int
    next_retry_after: datetime | None
    reason: str | None
    message: str | None
    failed_sources: tuple[str, ...]


@dataclass(frozen=True)
class PendingReport:
    full_sync_work: int
    incremental_work: int
    corrupt: int
    processing: int
    requests: int
    oldest_created_at: datetime | None


@dataclass(frozen=True)
class WakeReport:
    state: WakeState
    created_at: datetime | None
    owner_pid: int | None
    age_seconds: float | None
    stale_seconds: int
    remaining_seconds: float | None


@dataclass(frozen=True)
class LogEvent:
    category: LogCategory
    line: str


@dataclass(frozen=True)
class RootEnumeration:
    source_root_id: str
    kind: str | None
    last_enum_status: str | None
    last_enum_at: datetime | None
    age_seconds: float | None


@dataclass(frozen=True)
class RepoEntry:
    repo_identity: str
    common_dir: str
    scan_root_id: str
    main_checkout_relative: str | None
    status: str
    previous_scan_root_id: str | None = None
    previous_main_checkout_relative: str | None = None


@dataclass(frozen=True)
class DiscoveryReport:
    baseline: Baseline
    complete: bool | None
    observed_repos: int
    new: tuple[RepoEntry, ...]
    vanished: tuple[RepoEntry, ...]
    ownership_changed: tuple[RepoEntry, ...]
    ambiguous: tuple[RepoEntry, ...]
    scan_root_errors: tuple[tuple[str, str], ...]
    git_errors: tuple[RepoEntry, ...]
    identity_error: str | None
    error: str | None


@dataclass(frozen=True)
class DoctorReport:
    generated_at: datetime
    state: str
    reason: str | None
    status_generation: int | None
    state_dir: str
    db_path: str
    db_state: DbState
    index_error: str | None
    status: StatusReport
    full_sync: TrackReport | None
    incremental: TrackReport | None
    pending: PendingReport | None
    pending_error: str | None
    wake: WakeReport
    wake_token_error: str | None
    log_events: tuple[LogEvent, ...]
    worker_log_error: str | None
    source_roots: tuple[RootEnumeration, ...]
    discovery: DiscoveryReport
    suggestions: tuple[str, ...]


@dataclass(frozen=True)
class _Index:
    roots: tuple[RootEnumeration, ...]
    manifest: dict[str, RepoEntry]
    has_baseline: bool


def exit_code(report: DoctorReport) -> int:
    """C14. A configuration error (2) is raised before a report exists."""
    if report.discovery.identity_error is not None:
        return 3
    return 1 if report.state in ("failed", "unavailable") else 0


def collect(config: AppConfig, *, clock: Clock) -> DoctorReport:
    layout = StateLayout.for_config(config)
    now = clock.now()
    db_path = config.local.db_path

    try:
        observation = observe(config, layout, clock=clock)
    except OSError as exc:
        observation = Observation("failed", STATE_UNREADABLE, None)
        unreadable_detail: str | None = str(exc)
    else:
        unreadable_detail = None

    status_state, status = _read_status(layout)
    db_state = classify_db(db_path)
    index, index_error = _read_index(db_path, now) if db_state == "ok" else (None, None)
    pending, pending_error = _read_pending(layout)
    wake = _wake_report(layout, config.local.wake.stale_seconds, now)
    discovery, planned_ids = _discover(config, index, now)
    roots = _source_roots(index, planned_ids, now)

    report = DoctorReport(
        generated_at=now,
        state=observation.state,
        reason=observation.reason,
        status_generation=observation.status_generation,
        state_dir=str(layout.root),
        db_path=str(db_path),
        db_state=db_state,
        index_error=index_error,
        status=_status_report(status_state, status, now),
        full_sync=_track_report(status.full_sync) if status is not None else None,
        incremental=_track_report(status.incremental) if status is not None else None,
        pending=pending,
        pending_error=pending_error or unreadable_detail,
        wake=wake,
        wake_token_error=_wake_token_error(layout),
        log_events=_log_events(layout),
        worker_log_error=_worker_log_error(layout),
        source_roots=roots,
        discovery=discovery,
        suggestions=(),
    )
    return replace(report, suggestions=tuple(_suggestions(report)))


# --- status.json, pending work, wake token --------------------------------------------------------

def _read_status(layout: StateLayout) -> tuple[StatusFileState, StatusFile | None]:
    """An absent status.json is the initial state, which is what a writer would start from."""
    try:
        status = read_status(layout)
    except StatusUnreadableError:
        return "unreadable", None
    except StatusCorruptError:
        return "corrupt", None
    if status is None:
        return "absent", StatusFile.initial()
    return "ok", status


def _status_report(state: StatusFileState, status: StatusFile | None, now: datetime) -> StatusReport:
    if state != "ok" or status is None:
        return StatusReport(state, None, None, None, None)
    heartbeat_age = (now - status.heartbeat_at).total_seconds() if status.heartbeat_at is not None else None
    return StatusReport("ok", status.state, status.operation, status.run_id, _rounded(heartbeat_age))


def _track_report(track: TrackState) -> TrackReport:
    return TrackReport(
        track.last_result, track.consecutive_failures, track.next_retry_after, track.last_reason_code,
        track.last_message, track.failed_sources,
    )


def _read_pending(layout: StateLayout) -> tuple[PendingReport | None, str | None]:
    try:
        summary: PendingSummary = pending_summary(layout)
    except OSError as exc:
        return None, str(exc)
    return PendingReport(
        summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing, summary.requests,
        summary.oldest_created_at,
    ), None


def _wake_report(layout: StateLayout, stale_seconds: int, now: datetime) -> WakeReport:
    """The token as an unlocked reader sees it. A live worker token means a worker is
    responsible; a live cooldown token means nobody is."""
    try:
        os.stat(layout.wake_token)
    except (FileNotFoundError, NotADirectoryError):
        return WakeReport("none", None, None, None, stale_seconds, None)
    except OSError:
        return WakeReport("unusable", None, None, None, stale_seconds, None)
    token: WakeToken | None = read_token(layout)
    if token is None:
        return WakeReport("unusable", None, None, None, stale_seconds, None)
    age = (now - token.created_at).total_seconds()
    if _is_live(token, now, stale_seconds):
        state: WakeState = "cooldown" if token.cooldown else "worker"
        remaining: float | None = max(0.0, stale_seconds - abs(age))
    else:
        state = "cooldown_expired" if token.cooldown else "worker_expired"
        remaining = 0.0
    return WakeReport(state, token.created_at, token.owner_pid, _rounded(age), stale_seconds, _rounded(remaining))


def _wake_token_error(layout: StateLayout) -> str | None:
    """WAKE_TOKEN_IS_DIRECTORY when wake.token itself is a directory. lstat, so a symlink to a
    directory (which os.replace replaces) is not one; a path that cannot be examined is None."""
    try:
        mode = os.lstat(layout.wake_token).st_mode
    except OSError:
        return None
    return WAKE_TOKEN_IS_DIRECTORY if stat.S_ISDIR(mode) else None


# --- worker.log -----------------------------------------------------------------------------------

def _log_category(line: str) -> LogCategory | None:
    if "status.json is corrupt" in line or "status.json was rebuilt" in line or "repaired status" in line:
        return "repair"
    if "cooldown" in line:
        return "cooldown"
    if "worker start took" in line or "spawning the worker" in line:
        return "spawn"
    return None


def _read_log_tail(path: Path) -> tuple[bytes, bool]:
    """(the last LOG_TAIL_BYTES of the log, whether that window starts in the middle of a line).
    The file is opened non-blocking and the same descriptor is checked to be a regular file, so a
    FIFO or a device at this path is simply no log."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - LOG_TAIL_BYTES)
        if start == 0:
            handle.seek(0)
            return handle.read(LOG_TAIL_BYTES), False
        # One byte before the window tells whether the window begins on a line start.
        handle.seek(start - 1)
        raw = handle.read(LOG_TAIL_BYTES + 1)
        return raw[1:], raw[:1] != b"\n"


def _log_events(layout: StateLayout) -> tuple[LogEvent, ...]:
    """The newest spawn-timeout, cooldown and repair lines of the capped worker log. A bounded
    read of its tail; a log that is missing, unreadable, not a regular file or not text is simply
    no lines."""
    try:
        raw, cut = _read_log_tail(layout.logs_dir / LOG_NAME)
    except OSError:
        return ()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if cut:
        lines = lines[1:]
    events = [
        LogEvent(category, line[:_LOG_LINE_LIMIT]) for line in lines if (category := _log_category(line)) is not None
    ]
    return tuple(events[-LOG_EVENT_LIMIT:])


def _worker_log_error(layout: StateLayout) -> str | None:
    """WORKER_LOG_NOT_REGULAR when logs/worker.log exists but, symlinks followed (as
    open_capped_log follows them), is not a regular file: a FIFO, a device, a directory, a
    symlink to /dev/null. Anything else is None: a regular file, a missing or dangling path (the
    log would be created), and a path that cannot even be examined (EACCES, ELOOP, EIO), where
    nothing can be said about the log."""
    try:
        mode = os.stat(layout.logs_dir / LOG_NAME).st_mode
    except OSError:
        return None
    return None if stat.S_ISREG(mode) else WORKER_LOG_NOT_REGULAR


# --- the index: manifest and per-root enumeration times -------------------------------------------

def _read_index(db_path: Path, now: datetime) -> tuple[_Index | None, str | None]:
    try:
        conn = schema.open_reader(db_path)
    except (schema.SchemaMismatchError, schema.JournalModeError, sqlite3.Error, OSError) as exc:
        return None, str(exc)
    try:
        meta = schema.read_meta(conn)
        root_rows = conn.execute(
            "SELECT source_root_id, kind, last_enum_status, last_enum_at FROM source_roots ORDER BY source_root_id"
        ).fetchall()
        repo_rows = conn.execute(
            "SELECT repo_identity, common_dir, scan_root_id, main_checkout_relative, status FROM repos "
            "ORDER BY repo_identity"
        ).fetchall()
        # A hand-edited index can hold a BLOB where the schema says text. It is caught while the rows
        # become report values, so it ends up in index_error and not later in a sort or a render.
        manifest = {entry.repo_identity: entry for entry in map(_repo_entry, repo_rows)}
        roots = tuple(_root(row, now) for row in root_rows)
    except (sqlite3.Error, TypeError, KeyError) as exc:
        return None, str(exc)
    finally:
        conn.close()
    # A clean full sync (rebuild included) writes the whole manifest, so an empty manifest after
    # one is a real "no repos" baseline; before the first one it is "nothing recorded yet".
    has_baseline = bool(manifest) or meta["last_clean_generation"] is not None
    return _Index(roots, manifest, has_baseline), None


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{where} holds {type(value).__name__}, not text")
    return value


def _text_or_none(value: object, where: str) -> str | None:
    return None if value is None else _text(value, where)


def _repo_entry(row: Sequence[object]) -> RepoEntry:
    return RepoEntry(
        _text(row[0], "repos.repo_identity"), _text(row[1], "repos.common_dir"), _text(row[2], "repos.scan_root_id"),
        _text_or_none(row[3], "repos.main_checkout_relative"), _text(row[4], "repos.status"),
    )


def _root(row: Sequence[object], now: datetime) -> RootEnumeration:
    enumerated_at = _text_or_none(row[3], "source_roots.last_enum_at")
    return RootEnumeration(
        _text(row[0], "source_roots.source_root_id"), _text(row[1], "source_roots.kind"),
        _text_or_none(row[2], "source_roots.last_enum_status"), _parse_time(enumerated_at), _age(enumerated_at, now),
    )


def _parse_time(value: object) -> datetime | None:
    try:
        return parse_utc(value)
    except ValueError:
        return None


def _age(value: object, now: datetime) -> float | None:
    parsed = _parse_time(value)
    return None if parsed is None else _rounded((now - parsed).total_seconds())


def _source_roots(
    index: _Index | None, planned: dict[str, str], now: datetime,
) -> tuple[RootEnumeration, ...]:
    """Every source root the index knows, plus every one the current configuration would
    enumerate that the index has never seen (spec 6.10)."""
    known = {root.source_root_id: root for root in index.roots} if index is not None else {}
    missing = [
        RootEnumeration(source_root_id, kind, None, None, None)
        for source_root_id, kind in sorted(planned.items()) if source_root_id not in known
    ]
    return tuple(sorted([*known.values(), *missing], key=lambda root: root.source_root_id))


# --- discovery (spec 3.3) -------------------------------------------------------------------------

def _entry(repo: RepoRecord) -> RepoEntry:
    return RepoEntry(repo.repo_identity, str(repo.common_dir), repo.scan_root_id, repo.main_checkout_relative, repo.status)


def _discover(config: AppConfig, index: _Index | None, now: datetime) -> tuple[DiscoveryReport, dict[str, str]]:
    """What reconcile would see right now, compared with the manifest the index recorded.
    Returns the report and {source_root_id: kind} of the planned sources."""
    baseline: Baseline = "unavailable" if index is None else ("present" if index.has_baseline else "none")
    try:
        run: PlannedRun = plan_run(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _discovery_failure(baseline, identity_error=str(exc)), {}
    except OSError as exc:
        return _discovery_failure(baseline, error=str(exc)), {}

    # Git rejecting a repo gives it a synthetic git-error identity, so the repo it replaces looks gone
    # while nothing about it is known. plan_run already counts that as an incomplete discovery (spec 3.3),
    # the same definition reconcile and rebuild use; the rejected repo is neither new nor changed.
    git_errors = [_entry(repo) for repo in sorted(run.repos, key=lambda r: r.repo_identity) if repo.status == "git_error"]
    complete = run.discovery_complete
    current = {repo.repo_identity: _entry(repo) for repo in run.repos}
    manifest = index.manifest if index is not None else {}
    new: list[RepoEntry] = []
    changed: list[RepoEntry] = []
    vanished: list[RepoEntry] = []
    if baseline == "present":
        for identity, entry in sorted(current.items()):
            if entry.status == "git_error":
                continue
            previous = manifest.get(identity)
            if previous is None:
                new.append(entry)
            elif previous.status == "ok" and entry.status == "ok" and (
                previous.scan_root_id, previous.main_checkout_relative,
            ) != (entry.scan_root_id, entry.main_checkout_relative):
                changed.append(
                    RepoEntry(
                        entry.repo_identity, entry.common_dir, entry.scan_root_id, entry.main_checkout_relative,
                        entry.status, previous.scan_root_id, previous.main_checkout_relative,
                    )
                )
        # A repo that is merely not seen is only gone when every scan root could be read and Git accepted
        # every repo. A manifest row that recorded a rejected repo is not a repo, so it never vanishes.
        if complete:
            vanished = [
                entry for identity, entry in sorted(manifest.items())
                if identity not in current and entry.status != "git_error"
            ]
    ambiguous = [entry for _, entry in sorted(current.items()) if entry.status == "ambiguous"]
    report = DiscoveryReport(
        baseline=baseline, complete=complete, observed_repos=len(current), new=tuple(new), vanished=tuple(vanished),
        ownership_changed=tuple(changed), ambiguous=tuple(ambiguous),
        scan_root_errors=tuple(sorted(run.scan_root_errors.items())), git_errors=tuple(git_errors),
        identity_error=None, error=None,
    )
    return report, {plan.source_root_id: plan.kind for plan in run.sources}


def _discovery_failure(baseline: Baseline, *, identity_error: str | None = None, error: str | None = None) -> DiscoveryReport:
    return DiscoveryReport(baseline, None, 0, (), (), (), (), (), (), identity_error, error)


# --- suggestions ----------------------------------------------------------------------------------

def _suggestions(report: DoctorReport) -> list[str]:
    state, reason = report.state, report.reason
    out: list[str] = []
    if state == "unavailable":
        if reason == "no_index":
            out.append("There is no index yet: build it with `agent-context rebuild`.")
        elif reason == "schema_newer":
            out.append(
                f"{report.db_path} was written by a newer agent-context and is never downgraded: use the newer "
                "version, or once you have confirmed the file can go, remove it by hand and run "
                "`agent-context rebuild`."
            )
        elif report.db_state == "older":
            out.append("The index was written by an older schema: `agent-context rebuild` recreates it.")
        else:
            out.append(
                f"Cannot confirm that {report.db_path} is an index created by this tool (its schema version "
                "cannot be read, or it is not in WAL journal mode). Nothing is deleted automatically: once you "
                "have confirmed the file can go, remove it by hand and run `agent-context rebuild`."
            )
    elif state == "failed":
        if reason in ("full_sync_failed", "incremental_failed"):
            out.append(
                "Check the reason and the failed sources above, then run `agent-context reconcile "
                "--ignore-backoff` to retry now; otherwise the retry waits for next_retry_after and the next hook."
            )
        elif reason == "stale_worker":
            out.append(
                f"A writer stopped without finishing (no heartbeat for over {HEARTBEAT_STALE_SECONDS}s). The next "
                "writer recovers its leftover work and rewrites status.json; run `agent-context reconcile` to "
                "recover now."
            )
        elif reason == "status_corrupt" and report.status.file == "unreadable":
            out.append(
                f"status.json cannot be read (I/O error or permission), so no writer will overwrite it. Check the "
                f"permissions and the filesystem of {report.state_dir}."
            )
        elif reason == "status_corrupt":
            out.append(
                "status.json cannot be parsed. A writer repairs it: the next hook wakes a repair worker "
                "automatically, and `agent-context reconcile` repairs it now. The backoff information it held "
                "cannot be recovered."
            )
        elif reason == STATE_UNREADABLE:
            out.append(
                f"The state directory cannot be read ({report.pending_error}). Check the permissions and the "
                f"filesystem of {report.state_dir}."
            )
    elif state == "requested":
        if reason == "never_reconciled":
            out.append("No reconcile has completed yet: run `agent-context reconcile`.")
        else:
            out.append(
                "Pending work is waiting. The next hook wakes a worker for it; run `agent-context reconcile` "
                "to process it now."
            )
    elif state == "running":
        out.append(
            f"A writer is running; no action is needed. If its heartbeat stops for more than "
            f"{HEARTBEAT_STALE_SECONDS}s doctor reports stale_worker."
        )
    if report.wake.state == "cooldown":
        out.append(COOLDOWN_ADVICE.format(state_dir=report.state_dir))
    discovery = report.discovery
    if discovery.new or discovery.vanished or discovery.ownership_changed:
        out.append("Discovery found changes: `agent-context reconcile` applies them.")
    if discovery.git_errors:
        out.append(
            "Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to "
            "enumerate, and nothing indexed for it is removed until Git accepts it again."
        )
    if discovery.ambiguous:
        out.append(
            "Ambiguous repos have no unique main checkout (only worktrees were seen, or several main "
            "checkouts): reconcile keeps reporting them as failed sources until that is resolved."
        )
    return out


# --- rendering ------------------------------------------------------------------------------------

def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return format_utc(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def to_dict(report: DoctorReport) -> dict[str, object]:
    """The report's fields as plain data, plus the exit code; datetimes are left for render_json."""
    return {**asdict(report), "exit_code": exit_code(report)}


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _printable(text: str) -> str:
    """The output stream may be strict UTF-8, which cannot encode a lone surrogate (a hand-edited
    status.json can still carry one); every other character is kept."""
    return _LONE_SURROGATE.sub("\ufffd", text)


def render_json(report: DoctorReport) -> str:
    return _printable(json.dumps(to_dict(report), sort_keys=True, ensure_ascii=False, indent=2, default=_json_default))


def _span(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 0:
        return f"{-seconds:.0f}s in the future"
    if seconds < 120:
        return f"{seconds:.0f}s"
    if seconds < 7200:
        return f"{seconds / 60:.0f}min"
    if seconds < 172800:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def _since(seconds: float | None) -> str:
    """How long ago something happened; a timestamp ahead of the clock has no "ago"."""
    return _span(seconds) if seconds is not None and seconds < 0 else f"{_span(seconds)} ago"


def _track_lines(name: str, track: TrackReport | None, status_file: StatusFileState) -> list[str]:
    if track is None:
        return [f"{name}: unknown (status.json is {status_file})"]
    line = f"{name}: last_result={track.last_result or 'none'} consecutive_failures={track.consecutive_failures}"
    if track.next_retry_after is not None:
        line += f" next_retry_after={format_utc(track.next_retry_after)}"
    lines = [line]
    if track.reason is not None or track.message is not None:
        lines.append(f"  reason: {track.reason or '-'}" + (f" ({track.message})" if track.message else ""))
    if track.failed_sources:
        lines.append(f"  failed_sources: {', '.join(track.failed_sources)}")
    return lines


def _wake_lines(wake: WakeReport, *, launcher_cannot_replace: bool = False) -> list[str]:
    if wake.state == "none":
        return ["wake token: none (no worker is on its way)"]
    if wake.state == "unusable":
        if launcher_cannot_replace:
            return ["wake token: present but unusable (see below)"]
        return ["wake token: present but unusable (unreadable, incomplete or no UTC offset); the next launcher replaces it"]
    age, remaining = _span(wake.age_seconds), _span(wake.remaining_seconds)
    detail = f"pid={wake.owner_pid} age={age}"
    if wake.state == "worker":
        return [f"wake token: worker token, a worker is responsible for the pending work ({detail}, remaining {remaining} of {wake.stale_seconds}s)"]
    if wake.state == "cooldown":
        return [
            f"wake cooldown: NO worker is handling the work ({detail}, remaining {remaining} of {wake.stale_seconds}s)",
            "  the cooldown holds launchers back after a run whose outcome could not be recorded",
        ]
    kind = "cooldown" if wake.state == "cooldown_expired" else "worker token"
    return [f"wake token: expired {kind} ({detail}); the next trigger replaces it and starts a worker"]


def _entry_text(entry: RepoEntry) -> str:
    where = f"{entry.scan_root_id}:{entry.main_checkout_relative}" if entry.main_checkout_relative else entry.scan_root_id
    text = f"{entry.repo_identity} ({entry.common_dir}; {where})"
    if entry.previous_scan_root_id is not None or entry.previous_main_checkout_relative is not None:
        before = f"{entry.previous_scan_root_id}:{entry.previous_main_checkout_relative}"
        text += f" was {before}"
    return text


def _discovery_lines(discovery: DiscoveryReport) -> list[str]:
    if discovery.identity_error is not None:
        return [f"discovery: identity invariant violated: {discovery.identity_error}"]
    if discovery.error is not None:
        return [f"discovery: failed: {discovery.error}"]
    lines = [f"discovery: {discovery.observed_repos} repos observed ({'complete' if discovery.complete else 'INCOMPLETE'})"]
    if discovery.baseline == "none":
        lines.append("  no baseline yet: the index has no repo manifest, so nothing is reported as new")
    elif discovery.baseline == "unavailable":
        lines.append("  no baseline available: the index cannot be read, so changes cannot be compared")
    for label, entries in (
        ("new", discovery.new), ("vanished", discovery.vanished), ("ownership changed", discovery.ownership_changed),
        ("ambiguous", discovery.ambiguous),
    ):
        lines.extend(f"  {label}: {_entry_text(entry)}" for entry in entries)
    if discovery.scan_root_errors:
        lines.append("  vanished repos cannot be determined while a scan root is unreadable")
    lines.extend(f"  scan root {scan_root_id} unreadable: {message}" for scan_root_id, message in discovery.scan_root_errors)
    if discovery.git_errors:
        lines.append("  vanished repos cannot be determined while git rejects a repo")
    lines.extend(f"  git error: {_entry_text(entry)}" for entry in discovery.git_errors)
    return lines


def render_text(report: DoctorReport) -> str:
    lines = [f"state: {report.state}" + (f" ({report.reason})" if report.reason else "")]
    lines.append(f"exit code: {exit_code(report)}")
    lines.append(f"status_generation: {report.status_generation if report.status_generation is not None else '-'}")
    lines.append(f"state_dir: {report.state_dir}")
    lines.append(f"index: {report.db_path} ({report.db_state})" + (f" error: {report.index_error}" if report.index_error else ""))
    status = report.status
    status_line = f"status.json: {status.file}"
    if status.state is not None:
        status_line += f" state={status.state}"
        if status.state == "running":
            status_line += f" operation={status.operation} heartbeat {_since(status.heartbeat_age_seconds)}"
    lines.append(status_line)
    lines.extend(_track_lines("full_sync", report.full_sync, status.file))
    lines.extend(_track_lines("incremental", report.incremental, status.file))
    pending = report.pending
    if pending is None:
        lines.append(f"pending: unreadable ({report.pending_error})")
    else:
        lines.append(
            f"pending: full_sync_work={pending.full_sync_work} incremental_work={pending.incremental_work} "
            f"requests={pending.requests} processing={pending.processing} corrupt={pending.corrupt}"
        )
    lines.extend(_wake_lines(report.wake, launcher_cannot_replace=report.wake_token_error is not None))
    if report.wake_token_error is not None:
        lines.append(report.wake_token_error)
    if report.worker_log_error is not None:
        lines.append(report.worker_log_error)
    if report.log_events:
        lines.append("recent worker log events:")
        lines.extend(f"  [{event.category}] {event.line}" for event in report.log_events)
    if report.source_roots:
        lines.append("source roots (time since last enumeration):")
        for root in report.source_roots:
            when = "never enumerated" if root.last_enum_at is None else _since(root.age_seconds)
            lines.append(f"  {root.source_root_id}: {when} ({root.last_enum_status or '-'})")
    lines.extend(_discovery_lines(report.discovery))
    if report.suggestions:
        lines.append("suggestions:")
        lines.extend(f"  - {suggestion}" for suggestion in report.suggestions)
    else:
        lines.append("suggestions: none")
    return _printable("\n".join(lines))
```

- [ ] **Step 7：執行並確認通過**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_doctor_states.py tests/runtime/test_doctor_wake_and_log.py tests/runtime/test_doctor_discovery.py tests/runtime/test_doctor_readonly.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests -q -W error
```

預期：第一行 `163 passed`；全套 `1831 passed`（Step 0 之後 1668 個，本階段新增 163 個）。

- [ ] **Step 8：寫 CLI 的測試**

建立 `tests/runtime/test_doctor_cli.py`：

```python
"""`agent-context doctor [--json]` (spec 6.1, C14): one report on stdout, the observed state in both
formats, and the exit codes 0 / 1 / 2 / 3."""
import json
import os
import subprocess
import sys
from dataclasses import replace

import pytest

from agent_context.cli import build_parser, main
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.runtime import doctor, worker
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.store import sync


@pytest.fixture(autouse=True)
def no_worker(monkeypatch):
    """doctor never starts anything; if it ever tried, the test would see it here: one entry when
    the spawner factory is asked for, one more when the spawner it returns is called."""
    calls: list[tuple[str, ...]] = []

    def factory(config_args, layout):
        calls.append(("factory",))

        def spawn(token_id):
            calls.append(("spawn", token_id))

        return spawn

    monkeypatch.setattr(worker, "spawn_detached", factory)
    return calls


def _doctor(project, capsys, *extra):
    code = main(["doctor", "--config-dir", str(project.config_dir), "--local-config", str(project.local_config), *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def test_json_is_one_object_that_states_the_observed_state(project, capsys):
    _build(project)

    code, out, err = _doctor(project, capsys, "--json")

    assert code == 0 and err == ""
    report = json.loads(out)
    assert out.count("\n") > 1 and out.endswith("}\n"), "indented JSON, one object, one trailing newline"
    assert (report["state"], report["reason"], report["exit_code"]) == ("clean", None, 0)
    assert report["state_dir"] == str(project.state_dir)


def test_text_is_the_default_and_starts_with_the_observed_state(project, capsys):
    _build(project)

    code, out, err = _doctor(project, capsys)

    assert code == 0 and err == ""
    assert out.splitlines()[0] == "state: clean"
    assert out.splitlines()[1] == "exit code: 0"
    assert "suggestions: none" in out


def test_a_missing_index_exits_1_in_both_formats_and_names_the_command_to_run(project, capsys):
    code_json, out_json, _ = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 1
    assert json.loads(out_json)["state"] == "unavailable" and json.loads(out_json)["reason"] == "no_index"
    assert out_text.splitlines()[0] == "state: unavailable (no_index)"
    assert "`agent-context rebuild`" in out_text
    assert not project.state_dir.exists()


def test_a_corrupt_status_exits_1(project, capsys):
    _build(project)
    project.layout.status.write_text("{broken", encoding="utf-8")

    code, out, _ = _doctor(project, capsys, "--json")

    assert code == 1
    assert (json.loads(out)["state"], json.loads(out)["reason"]) == ("failed", "status_corrupt")
    assert project.layout.status.read_text(encoding="utf-8") == "{broken", "doctor repairs nothing"


def test_a_worker_log_that_is_not_a_regular_file_is_reported_in_both_formats_and_the_exit_code_stays_0(project, capsys):
    _build(project)
    (project.layout.logs_dir / "worker.log").symlink_to(os.devnull)
    problem = "worker.log is not a regular file; automatic detached workers cannot start"

    code_json, out_json, _ = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 0
    report = json.loads(out_json)
    assert (report["state"], report["exit_code"], report["worker_log_error"], report["log_events"]) == ("clean", 0, problem, [])
    assert out_text.splitlines()[:2] == ["state: clean", "exit code: 0"]
    assert problem in out_text.splitlines()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_lone_surrogate_in_a_parseable_status_json_is_printed_as_the_replacement_character(project, child_env, fmt):
    # A hand edit can leave a lone high or low surrogate that JSON accepts; a strict UTF-8 stdout must still get the report.
    _build(project)
    message = "bad HIGH byte LOW \u00e9\u96ea\U0001f600"
    write_status(
        project.layout, replace(StatusFile.initial(), full_sync=TrackState("failed", 1, None, "transaction_failed", message, ())),
    )
    raw = project.layout.status.read_text(encoding="utf-8")
    assert raw.count("HIGH") == 1 and raw.count("LOW") == 1
    project.layout.status.write_text(raw.replace("HIGH", "\\ud800").replace("LOW", "\\udc80"), encoding="utf-8")
    stored = json.loads(project.layout.status.read_text(encoding="utf-8"))["full_sync"]["last_message"]
    assert (stored[4], stored[11]) == ("\ud800", "\udc80")

    completed = subprocess.run(
        [sys.executable, "-m", "agent_context.cli", "doctor", *(["--json"] if fmt == "json" else []),
         "--config-dir", str(project.config_dir), "--local-config", str(project.local_config)],
        env={**child_env, "PYTHONIOENCODING": "utf-8:strict"}, stdin=subprocess.DEVNULL, capture_output=True, check=False,
        timeout=30,
    )

    assert completed.stderr == b"", completed.stderr.decode("utf-8", errors="replace")
    out = completed.stdout.decode("utf-8")
    assert "bad \ufffd byte \ufffd \u00e9\u96ea\U0001f600" in out
    assert not any(0xD800 <= ord(char) <= 0xDFFF for char in out)
    if fmt == "json":
        assert json.loads(out)["exit_code"] == completed.returncode
        assert json.loads(out)["full_sync"]["message"] == "bad \ufffd byte \ufffd \u00e9\u96ea\U0001f600"
    else:
        assert f"exit code: {completed.returncode}" in out.splitlines()


def test_a_configuration_error_exits_2_with_one_line_on_stderr_and_nothing_on_stdout(project, capsys):
    project.local_config.unlink()

    code, out, err = _doctor(project, capsys, "--json")

    assert code == 2 and out == ""
    assert err.startswith("agent-context: ") and err.count("\n") == 1


def test_an_identity_invariant_violation_exits_3_but_still_prints_the_report(project, capsys, monkeypatch):
    _build(project)

    def collision(config):
        raise RepoIdentityCollisionError("repo-local:abc", [project.root / "x", project.root / "y"])

    monkeypatch.setattr(doctor, "plan_run", collision)

    code_json, out_json, err = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 3 and err == ""
    report = json.loads(out_json)
    assert report["state"] == "clean" and report["exit_code"] == 3
    assert "repo-local:abc" in report["discovery"]["identity_error"]
    assert out_text.splitlines()[0] == "state: clean" and out_text.splitlines()[1] == "exit code: 3"


def test_doctor_is_a_subcommand_with_only_the_config_options_and_json():
    args = build_parser().parse_args(["doctor"])
    assert args.command == "doctor" and args.json is False
    assert build_parser().parse_args(["doctor", "--json"]).json is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["doctor", "--wait", "1"])


def test_doctor_starts_no_worker_and_leaves_the_state_alone(project, capsys, no_worker, dir_snapshot):
    _build(project)
    before = {name: value for name, value in dir_snapshot(project.state_dir).items() if not name.startswith("index.db-")}

    _doctor(project, capsys, "--json")

    after = {name: value for name, value in dir_snapshot(project.state_dir).items() if not name.startswith("index.db-")}
    assert after == before and no_worker == []


def test_importing_the_cli_does_not_load_doctor_or_the_sync_core(child_env):
    probe = (
        "import sys, agent_context.cli\n"
        "print(sorted(m for m in sys.modules if m in ('agent_context.runtime.doctor', 'agent_context.pipeline')))\n"
    )

    completed = subprocess.run([sys.executable, "-c", probe], env=child_env, capture_output=True, text=True, check=False)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"
```

建立 `tests/runtime/test_doctor_special_files.py`：

```python
"""doctor must report a FIFO (or a symlink to one) at any path it reads instead of waiting for a
writer that never comes (spec 6.1: a problem is reported, the command is not interrupted), as long
as the path's type is stable while doctor runs. Each run is a child process with a timeout, so a
regression fails the test instead of hanging it."""
import json
import os
import subprocess
import sys

import pytest

TIMEOUT_SECONDS = 10

# (id, path under the state dir, how the JSON report must look)
PLACES = [
    (
        "wake_token", "wake.token",
        lambda report: report["wake"]["state"] == "unusable" and report["state"] == "clean"
        and report["wake_token_error"] is None,
    ),
    (
        "worker_log", "logs/worker.log",
        lambda report: report["log_events"] == [] and report["state"] == "clean"
        and report["worker_log_error"] == "worker.log is not a regular file; automatic detached workers cannot start",
    ),
    (
        "status_json", "status.json",
        lambda report: report["status"]["file"] == "unreadable" and (report["state"], report["reason"]) == ("failed", "status_corrupt"),
    ),
    (
        "database", "index.db",
        lambda report: report["db_state"] == "unrecognized" and (report["state"], report["reason"]) == ("unavailable", "schema_mismatch"),
    ),
    ("pending_marker", "dirty/" + "a" * 64 + ".json", lambda report: report["pending"]["incremental_work"] == 0 and report["state"] == "clean"),
]


def _special(project, tmp_path, relative, kind):
    target = project.state_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(target)
    else:
        fifo = tmp_path / "elsewhere.fifo"
        os.mkfifo(fifo)
        target.symlink_to(fifo)


def _run(argv, child_env):
    try:
        return subprocess.run(
            argv, env=child_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"doctor blocked for more than {TIMEOUT_SECONDS}s on a special file")


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_fifo"])
@pytest.mark.parametrize(("name", "relative", "expect"), PLACES, ids=[item[0] for item in PLACES])
def test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on(
    project, child_env, tmp_path, make_db, name, relative, expect, kind,
):
    project.layout.ensure_dirs()
    if relative != "index.db":
        make_db(project.db_path, last_clean_generation=1)
    _special(project, tmp_path, relative, kind)

    completed = _run(
        [sys.executable, "-m", "agent_context.cli", "doctor", "--json", "--config-dir", str(project.config_dir),
         "--local-config", str(project.local_config)],
        child_env,
    )

    assert completed.returncode in (0, 1), completed.stderr
    report = json.loads(completed.stdout)
    assert expect(report), report
    assert report["exit_code"] == completed.returncode
```

- [ ] **Step 9：執行並確認失敗**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_special_files.py -q -W error --tb=no
```

實際輸出（節錄）。`agent-context doctor` 還不存在，argparse 以 `SystemExit` 結束；`doctor` 本身已存在，所以 `import cli` 不載入 `doctor` 的測試本來就通過，它固定的是下一步不能破壞的性質：

```text
=========================== short test summary info ============================
FAILED tests/runtime/test_doctor_cli.py::test_json_is_one_object_that_states_the_observed_state
FAILED tests/runtime/test_doctor_cli.py::test_text_is_the_default_and_starts_with_the_observed_state
FAILED tests/runtime/test_doctor_cli.py::test_a_missing_index_exits_1_in_both_formats_and_names_the_command_to_run
FAILED tests/runtime/test_doctor_cli.py::test_a_corrupt_status_exits_1
FAILED tests/runtime/test_doctor_cli.py::test_a_worker_log_that_is_not_a_regular_file_is_reported_in_both_formats_and_the_exit_code_stays_0
FAILED tests/runtime/test_doctor_cli.py::test_a_lone_surrogate_in_a_parseable_status_json_is_printed_as_the_replacement_character[json]
FAILED tests/runtime/test_doctor_cli.py::test_a_lone_surrogate_in_a_parseable_status_json_is_printed_as_the_replacement_character[text]
FAILED tests/runtime/test_doctor_cli.py::test_a_configuration_error_exits_2_with_one_line_on_stderr_and_nothing_on_stdout
FAILED tests/runtime/test_doctor_cli.py::test_an_identity_invariant_violation_exits_3_but_still_prints_the_report
FAILED tests/runtime/test_doctor_cli.py::test_doctor_is_a_subcommand_with_only_the_config_options_and_json
FAILED tests/runtime/test_doctor_cli.py::test_doctor_starts_no_worker_and_leaves_the_state_alone
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[wake_token-fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[wake_token-symlink_to_fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[worker_log-fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[worker_log-symlink_to_fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[status_json-fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[status_json-symlink_to_fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[database-fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[database-symlink_to_fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[pending_marker-fifo]
FAILED tests/runtime/test_doctor_special_files.py::test_a_special_file_at_a_path_doctor_reads_is_reported_not_waited_on[pending_marker-symlink_to_fifo]
21 failed, 1 passed
```

- [ ] **Step 10：接上 CLI**

`src/agent_context/cli.py`：

```diff
diff --git a/src/agent_context/cli.py b/src/agent_context/cli.py
--- a/src/agent_context/cli.py
+++ b/src/agent_context/cli.py
@@ -62,6 +62,11 @@ def build_parser() -> argparse.ArgumentParser:
         "(manual use only -- hooks pass their payload cwd).",
     )

+    doctor_parser = subparsers.add_parser("doctor", help="Read-only health check (spec 6.1)")
+    doctor_parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
+    doctor_parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
+    doctor_parser.add_argument("--json", action="store_true", help="Print the report as JSON instead of text")
+
     return parser


@@ -118,6 +123,17 @@ def _run_inventory_command(args: argparse.Namespace) -> int:
     return 1 if has_enumeration_error or report.slug_index_errors else 0


+def _run_doctor_command(args: argparse.Namespace) -> int:
+    from agent_context.config.loader import load_config
+    from agent_context.runtime import doctor
+    from agent_context.runtime.statefiles import SYSTEM_CLOCK
+
+    config = load_config(args.config_dir, args.local_config)
+    report = doctor.collect(config, clock=SYSTEM_CLOCK)
+    print(doctor.render_json(report) if args.json else doctor.render_text(report))
+    return doctor.exit_code(report)
+
+
 def _exit_code(outcome: str, reason_code: str | None) -> int:
     if reason_code == "identity_collision":
         return 3
@@ -203,10 +219,12 @@ def main(argv: Sequence[str] | None = None) -> int:
     parser = build_parser()
     args = parser.parse_args(arguments)

-    if args.command in ("inventory", "rebuild", "reconcile", "index"):
+    if args.command in ("inventory", "rebuild", "reconcile", "index", "doctor"):
         try:
             if args.command == "inventory":
                 return _run_inventory_command(args)
+            if args.command == "doctor":
+                return _run_doctor_command(args)
             return _run_sync_command(args)
         except ConfigError as exc:
             # M1: every config problem (missing file, bad YAML, unknown key, ...) is a
```

- [ ] **Step 11：執行並確認通過**

```bash
PYTHONPATH=src .venv/bin/pytest tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_special_files.py -q -W error
PYTHONPATH=src .venv/bin/pytest tests -q -W error
```

預期：第一行 `22 passed`；全套 `1853 passed`（本階段新增 22 個）。

- [ ] **Step 12：全套測試與重複執行**

```bash
PYTHONPATH=src .venv/bin/pytest -q -W error
PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest -q -W error
```

預期：兩個環境都是 `1853 passed`。

Task 10 的 6 個測試檔加上 Task 12 的 `test_special_files.py` 在每個環境各重複 3 次：

```bash
for i in 1 2 3; do
  PYTHONPATH=src .venv/bin/pytest tests/runtime/test_special_files.py tests/runtime/test_doctor_states.py tests/runtime/test_doctor_wake_and_log.py tests/runtime/test_doctor_discovery.py tests/runtime/test_doctor_readonly.py tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_special_files.py -q -W error
  PYTHONPATH=src ~/.cache/agent-context-py313-venv/bin/python -m pytest tests/runtime/test_special_files.py tests/runtime/test_doctor_states.py tests/runtime/test_doctor_wake_and_log.py tests/runtime/test_doctor_discovery.py tests/runtime/test_doctor_readonly.py tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_special_files.py -q -W error
done
```

預期：六次執行每次都是 `217 passed`。

另外確認變更範圍：

```bash
git status --short
git diff --stat -- src tests
```

預期：`src` 的變更只有新檔 `runtime/doctor.py`、`cli.py` 與 Step 0 的 `pipeline.py`；測試是 Task 10 的 6 個新檔（`test_doctor_states`、`test_doctor_wake_and_log`、`test_doctor_discovery`、`test_doctor_readonly`、`test_doctor_cli`、`test_doctor_special_files`）、Step 0 的新檔 `test_sync_git_error` 與 `test_pipeline.py` 新增的 2 個測試；沒有改動任何既有測試。上面重複執行的 217 個測試包含 Task 12 的 `test_special_files.py`（32 個）。

- [ ] **Step 13：更新 spec v3.7**

行為寫法，不寫實作名稱：6.1 的 `doctor` 列補上內容，並新增一段說明 `doctor` 是 reader、狀態有問題時寫進報告而不是讓指令中斷、wake token 與 cooldown 的顯示、`status.json` 損壞與讀不到的區別、`state_unreadable`、`worker.log` 不是一般檔案時的 `worker_log_error`、`wake.token` 是目錄時的 `wake_token_error`（兩者都是自動啟動的 detached worker 無法啟動，手動指令不受影響）、Git 拒絕 repo 時 discovery 不完整（不判定消失，被拒絕的 repo 不算新增）、index 欄位值不是文字時寫進報告、輸出中的 lone surrogate 換成 U+FFFD、discovery 比對的規則；6.10 改成各 source root 距離上次列舉的時間；修訂紀錄補一行。

```diff
diff --git a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
--- a/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
+++ b/docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
@@ -257,7 +257,7 @@ superpowers 文件與 `.remember/` 需要找出各個 repo，規則如下：
 - Git 只用來區分 worktree 與主要 checkout：以 canonical `git-common-dir` 分組，每組必須剛好有一個主要 checkout 才是 `ok`；只看到 worktree（主要 checkout 不在掃描範圍內）或無法唯一判定時標成 `ambiguous`，不自行選擇。同一個 common dir 被多個 scan root 觀察到時只算一個 repo。
 - repo identity 只有本機身分 `repo-local:<16 位小寫十六進位>`：取 canonical `git-common-dir` 的 SHA-256 前 16 碼，不使用原始絕對路徑。系統索引的是已在本機磁碟上的檔案，**不讀取、也不使用** git remote 或 commit 作為身分。同一個 repo 的主要 checkout 與所有 worktree 共用同一個 common dir，因此共用同一個 identity；彼此獨立的 clone 各有自己的 common dir，是不同的 repo，都可以是 `ok`，不會因為來源相同而標成 `ambiguous`。
 - identity 只在 canonical common dir 不變時穩定；搬移 repo 會得到新的 identity 與新的 source，舊的 source 只能在一次完整且沒有錯誤的 discovery 之後才移除。
-- 有 `.git` 但 Git 指令失敗的目錄標成 `git_error`，identity 為 `git-error:<canonical 路徑的 SHA-256 前 16 碼>`。它不會成為成功的 `project_id`、不設定 alias，也不與 `repo-local` 合併。reconciliation 不得因為 `git_error` 刪除先前已索引的資料；只有在 Git 恢復正常、而且完成一次完整且沒有錯誤的 discovery 之後，才以新的結果取代。
+- 有 `.git` 但 Git 指令失敗的目錄標成 `git_error`，identity 為 `git-error:<canonical 路徑的 SHA-256 前 16 碼>`。它不會成為成功的 `project_id`、不設定 alias，也不與 `repo-local` 合併。reconciliation 不得因為 `git_error` 刪除先前已索引的資料；只有在 Git 恢復正常、而且完成一次完整且沒有錯誤的 discovery 之後，才以新的結果取代。只要有任何 repo 被 Git 拒絕，這次 discovery 就不完整，不論目前的設定中有沒有 source 使用它所在的 scan root：`reconcile` 的結果為 `partial`；不移除因 Git 錯誤而無法列舉、或因 discovery 不完整而不在本次 plan 中的 source 及其既有文件，也不刪除 manifest 列。其他成功列舉的 source 仍照常更新，包含刪除其中已消失的文件；`rebuild` 拒絕執行，保留既有的 DB。
 - 兩個不同的 canonical 位置算出相同的 hash 時，discovery 直接失敗並列出兩個位置，不合併。
 - discovered source 的 `source_root_id` 使用固定的 tag 段落：`{kind}:repo:repo-local:<hash>`、`{kind}:repo:git-error:<hash>`、`{kind}:scan-root-error:<scan_root_id>`；每個 repo 剛好對應一個 source，所有 `source_root_id` 在一次盤點中必須唯一。
 - reconciliation 保存 discovery manifest，記錄 `first_seen`、`last_seen`、repo identity、common dir 與主要 checkout。
@@ -543,7 +543,7 @@ Golden test 使用正規化後的 logical identity。同一台機器上的等價
 | `reconcile [--source <id>...] [--ignore-backoff] [--wait N]` | 是 | 列舉來源並補齊差異；`--ignore-backoff` 只能手動使用 |
 | `rebuild [--ignore-backoff] [--wait N]` | 是 | 全量重建（5.5） |
 | `inventory` | 否 | metadata 盤點（2.8） |
-| `doctor` | 否 | 唯讀健康檢查：observed state 與原因、兩條 track 的狀態、下次重試時間、pending work 摘要（含損壞的 pending 檔案）、建議指令、discovery 變化；輸出明列 observed state，exit code 見下方 |
+| `doctor` | 否 | 唯讀健康檢查：observed state 與原因、兩條 track 的狀態、下次重試時間、pending work 摘要（含損壞的 pending 檔案）、建議指令、discovery 變化；另顯示 `status_generation`、wake token 與冷卻 token、worker log 的近期紀錄，以及各 source root 的列舉時間；輸出明列 observed state，exit code 見下方 |
 | `search` | 否 | 與 MCP 相同的查詢 |
 | `get` | 否 | 與 MCP 相同的取得正文 |

@@ -555,6 +555,15 @@ DB 為 fatal（6.3）時，手動 `reconcile`／`rebuild` 不執行，以 `outco

 `doctor` 的 exit code：observed state（6.7）為 `clean`、`running`、`requested` 時為 0；`failed`、`unavailable` 時為 1；設定檔錯誤為 2；identity invariant 違反為 3。JSON 與文字輸出都明列 observed state；需要「只接受 clean」的腳本應讀輸出中的 state 欄位，不能只看 exit code。

+`doctor` 是 reader（6.7）：不取得 writer lock 與 wake guard lock，不建立也不修改任何狀態檔，不寫 log，也不建立不存在的 `state_dir`；DB 只以 6.7 規定的方式探測。其他程序持有任一 lock 時 `doctor` 照常完成。狀態檔或 DB 有問題（`status.json` 損壞或讀不到、wake token 損壞、request 損壞、DB 不存在、外來或較新的 DB、被手動改到欄位值不是預期文字的 DB）時，一律寫進報告，指令不會因此中斷（檔案類型在檢查與開啟之間被同時換掉的競爭窗口除外）。報告包含：
+
+- wake token：標明年齡與剩餘時間。未過期的一般 token 表示有 worker 負責處理；未過期的冷卻 token（6.4）表示沒有 worker 在處理，剩餘時間是 `wake.stale_seconds` 減去年齡，並建議檢查 `state_dir` 的權限、檔案系統與 I/O，待冷卻期滿後再重試。已過期的 token 標為過期，下一次觸發會取代它。`wake.token` 路徑本身是目錄時（符號連結指向目錄不算，FIFO 與裝置也不算，launcher 會取代它們），launcher 無法在該處建立 token，自動啟動的 detached worker 因此都起不來，每次 hook 重試。報告以欄位 `wake_token_error`（JSON）與一行 `wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start`（文字）標明，其他情況為 null；wake token 的狀態、observed state 與 exit code 不變，手動 `reconcile`／`rebuild` 不受影響。
+- worker log：僅讀取 `logs/worker.log` 尾端有上限的一段，列出最近的 spawn 逾時、冷卻與修復紀錄。`logs/worker.log` 存在但（解析符號連結之後）不是一般檔案時（FIFO、裝置、目錄、指向 `/dev/null` 的符號連結等），launcher 無法開啟它作為 detached worker 的輸出，自動啟動的 detached worker 因此都起不來，每次 hook 重試，卻沒有任何 log 可看。報告以欄位 `worker_log_error`（JSON）與一行 `worker.log is not a regular file; automatic detached workers cannot start`（文字）標明。這個欄位在 worker.log 是一般檔案、不存在（含指向不存在目標的符號連結，開啟時會建立目標）或無法檢查時為 null，無法判斷時不下結論。它不改變 observed state 與 exit code，近期紀錄維持為空；手動 `reconcile`／`rebuild` 不啟動 detached worker，不受影響。
+- `status.json`：無法解析與讀不到內容都觀察為 `failed`／`status_corrupt`（6.7），報告另外標明是哪一種。無法解析時，建議等待自動啟動的 repair worker，或執行 `agent-context reconcile` 立即修復；讀不到時，說明 writer 不會覆寫它，應檢查權限與檔案系統。
+- 狀態目錄本身無法列舉（例如 pending 目錄不是目錄，或沒有讀取權限）時，報告 `failed`，原因為 `state_unreadable`，exit 1；這個原因只出現在 `doctor`。
+- discovery（3.3）：`doctor` 每次執行都重新做 discovery，不快取，並與 DB 的 repo manifest 比對，列出新增、消失、歸屬改變（所屬的 scan root 或相對路徑不同）與 `ambiguous` 的 repo。DB 尚未寫入過 manifest 時回報「尚無 baseline」，不把任何 repo 報成新增；manifest 非空，或已完成過一次乾淨的同步（即使沒有任何 repo）時才有 baseline；DB 不可用時回報無法比對。任何 scan root 讀不到，或 Git 拒絕任何一個 repo 時，這次 discovery 不完整，不判定消失（3.3），並列出讀不到的 scan root 與被 Git 拒絕的 repo。被 Git 拒絕的 repo 不算新增、歸屬改變或 `ambiguous`，也不改變 observed state 與 exit code；manifest 中因 Git 拒絕而記錄的列不是 repo，永遠不算消失。`ambiguous` 的 repo 不依賴 baseline，一律列出。discovery 違反 identity invariant 時報告仍然輸出，exit code 為 3。
+- 輸出編碼：文字與 JSON 輸出中的 lone surrogate code point 一律替換為 U+FFFD，其他 Unicode 原樣保留，stdout 為嚴格 UTF-8 時也能完整輸出。
+
 ### 6.2 `index --paths`（PostToolUse 路徑）

 1. 以**每種工具各自的 decoder** 從 hook payload 取得路徑，不假設所有 payload 都使用 `tool_input.file_path`。MVP matcher 為 `Write|Edit|MultiEdit|NotebookEdit`；各工具的真實 payload 存成 fixture。
@@ -906,7 +915,7 @@ Detached process 的要求：

 ### 6.10 已知限制

-Codex 這側沒有 hook，Codex 來源只會在 Claude 觸發 SessionStart 或手動執行 reconcile 時更新。`doctor` 顯示各 root 距離上次 reconcile 的時間。
+Codex 這側沒有 hook，Codex 來源只會在 Claude 觸發 SessionStart 或手動執行 reconcile 時更新。`doctor` 顯示各 source root 距離上次列舉的時間（尚未列舉過的 root 標示為尚未列舉）。

 ---

@@ -1265,6 +1274,7 @@ eval/
   - Plan 2b Part B 程式碼審查後的補充（codex-reviewer）：6.9 第 1 步由「建立 request」改為「確保有一筆 pending request 涵蓋這次需求」，已有涵蓋的 pending request 時不重複建立，`processing/` 內的 request 不算涵蓋，使 fatal DB 或持續部分失敗時連續的 SessionStart 不會讓 request 無限累積。
   - Plan 2b Part B 文件同步後的補充：6.7 規定寫入 `status.json` 的每個自由文字欄位，其中的 lone surrogate code point 在序列化時一律替換為 U+FFFD，其他 Unicode 原樣保留；原本只在 `internal_error` 的訊息上處理，現在涵蓋所有自由文字欄位。
   - Plan 2b Part C 審查後的補充（codex-reviewer）：6.7 規定無法解析的 `status.json` 由下一次取得 writer lock 的執行在做任何其他事之前修復，不論有沒有工作；兩條 track 回到初始狀態且不算失敗，重建後的 `status_generation` 以 UTC Unix epoch 微秒數作為 seed 而不是從 1 重新開始；讀不到內容不是損壞，不得重建，也不會單獨喚醒 worker；無法解析且 DB 不是 fatal 時，沒有 pending work 也會啟動一個 worker 修復。6.4、6.6、6.8 新增喚醒冷卻：detached worker 的執行因狀態目錄 I/O 失敗、status 寫入失敗或處置套用失敗而無法持久記錄結果時，留下帶 `cooldown` 標記的 token，期間內 launcher 不啟動 worker，不改變任何 track；冷卻期間沒有 worker 在處理 pending work，6.4 因此把冷卻與退避並列為 pending work 可以有期限地等待的兩種情況。
+  - Plan 2b Part C（`doctor`）的補充：6.1 明定 `doctor` 的內容（`status_generation`、wake token 與冷卻分開顯示、worker log 中最近的 spawn 逾時、冷卻與修復紀錄、各 source root 距離上次列舉的時間），以及 `doctor` 作為 reader 不取得 lock、不寫任何檔案，狀態有問題時寫進報告而不是讓指令中斷；discovery 變化的判定（新增、消失、歸屬改變、`ambiguous`；尚未寫入過 manifest 時尚無 baseline，manifest 非空或已完成過乾淨的同步（即使沒有任何 repo）時才有 baseline，scan root 讀不到或 Git 拒絕 repo 時不判定消失）；狀態目錄無法列舉時的 `state_unreadable`；`logs/worker.log` 不是一般檔案、`wake.token` 本身是目錄時，分別以 `worker_log_error`、`wake_token_error` 標明自動啟動的 detached worker 無法啟動。輸出中的 lone surrogate code point 替換為 U+FFFD。3.3 明定任何被 Git 拒絕的 repo 都使 discovery 不完整，不論有沒有 source 使用它所在的 scan root（`reconcile` 為 `partial`，不移除無法列舉或不在本次 plan 中的 source 及其文件與 manifest 列，其他成功列舉的 source 照常更新；`rebuild` 拒絕執行）。6.10 改為各 source root 距離上次列舉的時間。

 - v3.6（2026-10-08）：依真實資料量測結果修正（使用者決定）。
   - 3.7：ownership resolver 指紋的拓撲部分，從「整個 slug index」縮小為「該文件自己的 `claude_slug` 對應的 slug」。每列納入 canonical 目錄字串；pre-read slug 與 `parse()` 的 hint 共用同一個 adapter 方法，每個 adapter 都要明確實作（codex-reviewer msg 993）。v3.5 的做法在真實資料上，每次執行都要對約 20,000 個目錄執行 git（約 505 秒）；這只涉及被引用的 slug，正確性不變。
```

```bash
spec=docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
grep -nE 'plan_run|observe\(|StatusFile|_is_live|asdict|coordinator|DoctorReport|collect\(' $spec
zhtw-mcp lint $spec | tail -4
```

預期：`grep` 沒有輸出；`zhtw-mcp lint` 的 issue 數與修改前相同（88，皆為既有的用詞慣例與提示）。

- [ ] **Step 14：commit**

```bash
git add src/agent_context/runtime/doctor.py src/agent_context/cli.py src/agent_context/pipeline.py tests/runtime tests/test_pipeline.py tests/store/test_sync_git_error.py docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md
git commit -m "Add a read-only doctor report with wake cooldown, log events and discovery changes" -m "doctor reports the observed state, both tracks, pending work, the wake token (a worker token and a cooldown are shown apart), recent spawn, cooldown and repair log lines, a worker.log that is not a regular file or a wake.token that is a directory (automatic detached workers cannot start), the time since each source root was enumerated and the discovery changes against the repo manifest. It takes no lock, writes nothing and reports odd state instead of raising, including a lone surrogate in its own output and a non-text value in the index. A repo Git rejects now makes discovery incomplete for reconcile and rebuild as well, whether or not a source uses its scan root."
```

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

- r12（2026-10-11）：依 Task 10 實作後的程式碼審查（Opus，b1b1286..e632bee，沒有 Critical 或 Important，8 個 Minor）與 codex-reviewer 的裁決（msg 1253）修正 Task 10；FIX_BASE e632bee，修正 commit 為 c1479e2、b5e8464、be15a80、884d064、6ded751、de2483f、9625f0d、ec58884、c7b3185、c757315、fa4d8e9、7e05075。
  - 修正：M1 `DoctorReport.wake_token_error`（`wake.token` 本身是目錄時是固定的一句 `wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start`，JSON 欄位與文字輸出的獨立一行；`os.lstat` 加 `S_ISDIR`，FIFO 與指向目錄的符號連結不算；`wake` 狀態與 exit code 不變）；M3 兩種輸出都把 lone surrogate 換成 U+FFFD（測試走真實 CLI 的嚴格 UTF-8 stdout）；M4 `_read_index` 讀取時檢查 9 個欄位的型別，收斂成 `index_error`、baseline `unavailable`；M5 `no_worker` fixture 記錄工廠與 spawner 的呼叫；M6 補 4 個測試與 2 處斷言（變異檢查找到的缺口）；M7 未來的 heartbeat 與列舉時間不再寫成「in the future ago」。
  - 不改程式碼、列入殘餘風險：M2（`logs/` 本身不是目錄時 `worker_log_error` 為 `null`，延伸「stat 檢查不了就不下結論」）、M8（pending 普查在 `collect` 路徑上做兩次、每個 marker 完整讀取，20,000 個 marker 約 29 秒，量測有雜訊；後續效能工作）。
  - 測試：Task 10 Step 0 為 4（全套 1668），階段 1 為 163（全套 1831），階段 2 為 22（全套 1853）；Task 10（含 Step 0）加 Task 12 的新測試共 221，其中 `doctor` 相關檔案加 `test_special_files` 重複執行的是 217 個。新增 36 個，其中 Step 0 為 4：`test_doctor_states` 2、`test_doctor_wake_and_log` 12、`test_doctor_discovery` 16、`test_doctor_cli` 2；`test_doctor_special_files` 的 `wake.token` 兩組同時斷言新欄位。
  - spec 6.1：wake token 一項補上 `wake_token_error`（目錄的情況與固定的那一句）、index 欄位值不是文字時寫進報告、新增輸出編碼一項，修訂紀錄同步；zhtw-mcp 的 issue 數維持 88。
  - ec58884（codex-reviewer 程式碼審查 msg 1264，Important；controller 裁決）：Git 拒絕 repo 時（`.git/HEAD` 無效等），合成的 `git-error:…` identity 被報成 `new`、被它取代的健康 repo 被報成 `vanished`、`complete` 仍為真，還建議 reconcile 套用。現在 `DiscoveryReport.git_errors`（`RepoEntry` 的 tuple）列出被拒絕的 repo，`complete` 要求沒有 `git_errors`，`vanished` 只在 `complete` 時計算，`git_error` 的 repo 不是 `new`，manifest 中的 `git_error` 列不算 vanished；文字輸出列出 `git error:` 並說明無法判定 vanished，JSON 的 `git_errors` 一律存在；只有 `git_errors` 時沒有「reconcile 會套用」的建議，改為一句只陳述該 repo 已索引的資料不被移除的說明。spec 6.1 同步。observed state 與 exit code 不變。`test_doctor_discovery.py` 新增 5 個（全部用真實的 git repo 與 `plan_run`，也包含真實 reconcile 後 Git 恢復的情況），`test_doctor_states.py` 的 JSON 快照多一個 `git_errors` 欄位。
  - c7b3185（re-review 2 的 5 個 Minor）：Git 拒絕的建議改成只陳述一定成立的事（第一版在 scan root 沒有 source 使用時不實，且「不移除任何東西」過度概括），以真實的 reconcile 在兩種情況驗證；補兩個測試缺口（只有 Git 拒絕時不出現 scan root 的註記、ambiguous 的 repo 不是 git error）；spec 6.1 改成 manifest 中因 Git 拒絕而記錄的列「永遠不算消失」。`test_doctor_discovery.py` 淨增 1 個。
  - 保留範圍的敘述修正（codex 重審 msg 1284，Minor，只改文件與一個測試 docstring）：spec 3.3 與修訂紀錄原本寫「不移除任何 source、文件或 manifest 列」，實際契約較窄（`store/sync.py`）：不移除因 Git 錯誤而無法列舉、或因 discovery 不完整而不在本次計畫中的 source 及其既有文件，也不刪除 manifest 列；其他成功列舉的 source 仍照常更新，包含刪除其中已消失的文件（codex 以刪掉靜態 source 的一個檔案、並弄壞無 source 使用的 repo 驗證：`partial`、`clean=False`、`failed_sources=()`、`documents_deleted=1`，符合預期）。同步修正：嵌入的 spec patch、deviation 6（有 source 使用時 git_error 的 source 在 `failed_sources`，沒有時 `failed_sources` 為空、原因在 `doctor` 的 `discovery.git_errors`，也解除與 Step 0 敘述的衝突）、deviation 15、Step 0 的影響範圍、`test_sync_git_error.py` 的模組 docstring。`doctor` 的建議「nothing indexed for it is removed」限定在被拒絕的 repo，沒有改。
  - codex 對兩個待決問題的裁決（msg 1284）：(1) 接受沒有 source 使用、持續被 Git 拒絕的 repo 讓 full_sync 為 `partial`，observed state 為 `failed`／`full_sync_failed` 並受退避限制，這是 fail-closed，與沒有 source 使用的壞 scan root 一致；(2) `failed_sources=()` 維持不變，那個 repo 沒有 `source_root_id`，往後的改進方向是另開 discovery 錯誤欄位，不是塞進 `failed_sources`。
  - c757315、fa4d8e9、7e05075（codex 重審 msg 1279，Important；裁決有約束力）：沒有 source 使用所在 scan root 的 git_error repo 讓 `discovery_complete` 仍為 `True`，reconcile 是乾淨的成功並刪除舊的 source、文件與 manifest（codex 以真實探針重現）。`plan_run` 現在在任何 repo 是 `git_error` 時令 `discovery_complete` 為 `False`：reconcile 為 `partial`，不移除無法列舉或不在本次計畫中的 source 及其文件與 manifest 列（其他成功列舉的 source 照常更新，包含刪除其中已消失的文件），rebuild 拒絕並保留 DB，`doctor` 與同步核心共用同一個定義（`doctor` 的 `complete` 直接取自它）。**這改變 Part B（Task 5／8）的同步行為**，影響範圍見 Task 10 Step 0。spec 3.3 明定此規則；沒有任何既有測試的期望改變；`test_doctor_discovery.py` 的 reconcile 驗證測試改為從有文件的真實 index 記下 `before`。新增 4 個測試（`test_pipeline` 2、`test_sync_git_error` 2）。
  - 9625f0d（scoped re-review）：M3 的測試加入低位 surrogate `\udc80`，只認高位範圍的 pattern 變異現在會被抓到；`last_enum_at` 無法解析時的文字敘述更正為實際輸出 `never enumerated`（行為不變）。
  - de2483f（controller 追加裁決）：`wake_token_error` 有值時，文字輸出的 `wake` 那一行改為 `wake token: present but unusable (see below)`，不再說 launcher 會取代 token；其他 `unusable` 的情況維持原句；JSON 欄位、wake 狀態與 exit code 不變。`test_doctor_wake_and_log.py` 因此再加 4 個（目錄與三個維持原句的情況）。
- r11（2026-10-11）：依 codex-reviewer 對 Task 12 審查的 Minor 1（裁決 A2）修正 Task 10。
  - 問題：Task 12 之後 `open_capped_log` 拒絕不是一般檔案的 `logs/worker.log`（FIFO、裝置、指向 `/dev/null` 的符號連結等），`spawn_detached` 失敗、`try_launch` 回 `spawn_failed` 並清掉 token，pending work 留著、每個 hook 重試，卻沒有 log 可寫，`doctor` 只顯示沒有紀錄。
  - `DoctorReport` 新增 `worker_log_error`（`str | None`）：`worker.log` 解析符號連結之後存在但不是一般檔案時是固定的一句 `worker.log is not a regular file; automatic detached workers cannot start`（JSON 欄位與文字輸出的獨立一行同一句），一般檔案、不存在（含懸空的符號連結）、`stat` 失敗時為 `null`。observed state、exit code 與 `log_events` 不變。Task 12 的檔案與數字不動（1664）。
  - 測試：`test_doctor_wake_and_log.py` 新增 27 個（JSON 與文字 5、可附加的 `worker.log` 6、不可讀的一般檔案 1、`stat` 失敗 3、state 與 exit code 不變 1，加上真實 `try_launch` 與 `spawn_detached` 的兩個方向各 5 與 6）、`test_doctor_cli.py` 新增 1 個，`test_doctor_special_files.py` 的 `worker_log` 兩組（FIFO、指向 FIFO 的符號連結）改為同時斷言欄位。Task 10 階段 1 為 133（全套 1797），階段 2 為 20（全套 1817）；Task 10 加 Task 12 的新測試共 185。
  - spec 6.1 的 `doctor` 內容補上 worker log 一項（`worker_log_error`、自動啟動的 detached worker 無法啟動、手動 `reconcile`／`rebuild` 不受影響），修訂紀錄同步。
  - 待 codex-reviewer 確認的分類決定：`stat` 失敗與「一般檔案但沒有寫入權限」都不報告（見「Part C 展開說明（Task 12、Task 10）」偏離第 10 點與殘餘風險）。
- r10（2026-10-10）：Part C 展開 Task 12 與 Task 10 `doctor`。
  - Part C 的順序是 Task 11 → Task 12 → Task 10。Task 10 由骨架展開成逐步的 TDD 計畫（兩個階段各自先紅後綠）：新增 `runtime/doctor.py`（報告內容、worker token 與 cooldown 分開顯示、worker log 近期紀錄、各 source root 的列舉時間、discovery 與 repo manifest 比對、唯讀）與 CLI `doctor [--json]`。
  - 新增 Task 12（狀態檔特殊檔案防護，Task 10 的前置；codex-reviewer 審查 Task 10 時發現 FIFO 會讓共用讀取點卡住，再審查要求拆成獨立 Task）：`statefiles.read_regular_file`、`status.py`／`wake.py`／`worklog.py`／`observe.py` 的非阻塞讀取與開檔；保證限定在路徑類型穩定（沒有被同時換掉）時，DB 路徑的 `stat` 與 sqlite 開檔之間的替換窗口列為殘餘風險。共 157 個新測試（Task 12 為 32，Task 10 為 106 加 19；r11 之後 Task 10 為 133 加 20，合計 185）。
  - 阻擋項段落與 `status_corrupt`／`stale_worker` 的建議文字改寫為 Task 11 之後的現況；C14 補一句：identity invariant 由 `doctor` 的 discovery 發現時報告仍輸出、exit 3。
  - spec 6.1（`doctor` 的內容、reader 保證、`state_unreadable`、discovery 比對規則）、6.10 與修訂紀錄由 Task 10 Step 13 的 patch 更新。
  - 新的決定（codex-reviewer 已接受第 1–7 點）：見「Part C 展開說明（Task 12、Task 10）」的偏離。
  - codex-reviewer 審查（8ccb452、6c2814d）後修正：特殊檔案防護（偏離第 9 點）、log 尾端窗口恰好從行首開始時保留第一行、spec 修訂紀錄對 baseline 的敘述改為與規則一致、拆出 Task 12。
- r9（2026-10-10）：Part C 展開 Task 11（codex-reviewer msg 1138 的兩項裁決）。
  - 新增 C24：損壞 `status.json` 的修復（取得 lease 後、任何其他步驟之前；不算失敗；`status_generation` 以 UTC epoch 微秒數作為 seed；讀取失敗不重建，且本身不單獨喚醒（另有到期工作時照既有判定）；`wake_if_due` 對解析失敗的 status 在沒有 pending work 時也啟動一個 repair worker，fatal DB 不喚醒），以及 detached worker 在狀態無法被記錄時留下 wake cooldown（新的 `token_id`、`cooldown: true`、不覆蓋他人的有效 token、`LaunchOutcome` 新增 `cooldown`、不寫任何 track）。C7、C16 R1／R3 同步改寫引用 C24。
  - 新增 Task 11（排在 Task 10 之前，分兩個階段各自先紅後綠）；Task 10 的 Interfaces 補一行：`doctor` 要分開顯示 worker token 與 cooldown。
  - spec 6.4（冷卻 token、`cooldown` 欄位、launcher 的「冷卻中」）、6.6、6.7（修復流程與 seed）、6.8 與修訂紀錄由 Task 11 Step 10 的 patch 更新。
- r8（2026-10-10）：依 codex-reviewer 對 Part B 計畫文件一致性的裁決（P2）同步計畫與 spec。
  - 計畫內嵌的程式碼、測試與 patch 改為程式碼最終形態（commit `b9c3be3`）：`status.py` 的 `_clean`（5550ec9）、`sync.py` 的 marker 判定只用核心當下的分類（e278afb）、`coordinator.py` 對核心例外記成 `failed`／`internal_error`（d5bca3f）、`trigger.py` 吸收 `OSError` 並先判 fatal／running 再做 census（3658ad9、3df11e5）、`cli.py` 的 `worker` 派送在重型 import 之前（df966b5）、`pending.py`／`observe.py` 的 libyaml 與 `writer_is_running`，以及對應的測試檔（含新增的 `test_coordinator_internal_error.py`）。
  - 刪除「核心例外原樣往外拋、status 停在 `running`」的敘述與測試；Task 5／6／7／8 的設計要點與測試對照同步，Part A 的 `status.py`／`pending.py`／`observe.py` 清單加註 Part B 之後的差異。
  - Task 6 Step 6 的 spec patch 補 6.6 的 `internal_error` 與 6.7 的 lone surrogate 規則（spec v3.7 與其修訂紀錄同步）。
  - 各 Task 的測試數與 Step 2／4／5 的輸出依重放結果重跑；「Part B 程式碼審查後的修正與文件同步」表新增。
- r7（2026-10-10）：依 codex-reviewer 對 Part B 程式碼的審查裁決修正。
  - C2：`index_marker_paths_locked` 的逐路徑判定只用核心執行當下的分類（執行前一次取得 identity 與解析結果），核心之後不再呼叫 `_claim_raw_paths`／`_resolve_target_path`；補「symlink root 在列舉期間被改指」的迴歸測試。
  - `status.json` 的自由文字欄位在序列化邊界把 surrogate 換成 U+FFFD（一般 Unicode 原樣保留、不改用 `ensure_ascii=True`）。
  - SessionStart 去重：`launch_session_start` 先用 `pending_request_covers` 檢查，只有 `requests/pending/` 算涵蓋；spec 6.9 第 1 步與 Step 21a 同步。
  - `pending.py` 註解與測試固定「有 libyaml 時請求以 C loader 語意解析」。
  - Part C（Task 10）新增驗收阻擋項。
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
