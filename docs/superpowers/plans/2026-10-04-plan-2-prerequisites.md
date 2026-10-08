# Plan 2 前置事項

- 日期：2026-10-04（依 spec v3.4 更新）
- 來源：Plan 1（`feat/plan1-core-metadata`）最終複審（codex-reviewer）與 Plan 1 執行紀錄中標記為 Plan 2 處理的項目
- 用途：撰寫 Plan 2 實作計畫前必須先處理或先決定的事項；每項都附驗收條件

---

## 1. 主要 checkout 的掃描 root 必須取自實際看到它的 scan root

**現況**：Plan 1 的 `RepoRecord.scan_root_id` 取所有觀察到該 common dir 的 scan root 中最小的 `scan_root_id`，只作為參考資訊，目前沒有任何判斷使用它。若主要 checkout 只被 `z-main` 看到，worktree 只被 `a-worktree` 看到，現在會記錄成 `a-worktree`，但 `a-worktree` 底下根本沒有主要 checkout。

**為什麼要先處理**：spec 5.2 的 discovery manifest 用「掃描 root id 加相對路徑」表示主要 checkout 的 logical identity。如果沿用目前的取法，logical identity 會指向錯誤的 scan root，換機器或調整 scan root 時就會算錯。

**做法**：在建立 manifest 與 logical identity 之前，保存並選用實際觀察到主要 checkout 的 scan root（有多個時再用固定規則挑選，例如取其中最小的 id），不得取所有觀察者中最小的 `scan_root_id`。

**驗收條件**：

- 測試：主要 checkout 只被 `z-main` 看到、worktree 只被 `a-worktree` 看到時，結果的 `scan_root_id` 為 `z-main`。
- 同一組 evidence 調換輸入順序或互換 scan root 名稱時，選出的 scan root 仍然一致，而且一定是觀察到主要 checkout 的那一個。

## 2. `claude_project_slug` alias 值與系統產生的 project_id 相同時的處理 —— 已決定（PR #2，codex-reviewer mailroom msg 925）

**現況**：spec v3.3 起 `project_aliases` 只有 `claude_project_slug`，repo 不設定 alias。slug alias 的值由使用者自訂，沒有 tag。值剛好等於系統產生的 `project_id`（`repo-local:<hash>` 或 `dir:<hash>`）時，會刻意或意外地讓 auto memory 歸入某個 repo 或目錄的範圍，打破 spec 3.4「slug alias 不改寫 repo `project_id`、兩個範圍互相獨立」的前提。

**決定**：允許值等於系統產生的 `project_id`——PR #2（`chore/slug-aliases-moved-projects`）已實際使用這種寫法，刻意把搬移後專案的舊 slug 指向目前的 `repo-local:<hash>`，用來合併新舊範圍（見 spec 3.4 alias 契約第 2 點）。同時補上值格式的設定驗證：必須是非空字串；使用保留 tag（`repo-local:`／`dir:`／`git-error:`）時必須是該 tag 的 canonical 形式，`git-error:` 一律拒絕；未使用保留 tag 的自訂名稱（例如 `asurada`）維持允許。完整規則見 spec 3.4。

**驗收條件**（已完成）：

- 決定與驗證規則記錄在 spec 3.4（alias 契約）與修訂紀錄 v3.4。
- 設定驗證已實作並有測試：`tests/config/test_loader.py::test_claude_project_slug_alias_value_rejects_invalid_forms`（空字串、`repo-local:bad`、大寫 hex、`git-error:<hash>`、`dir:`）與 `::test_claude_project_slug_alias_value_accepts_valid_forms`（canonical `repo-local:`／`dir:`、自訂名稱）。

## 3. Plan 1 留下、標記為 Plan 2 處理的事項

1. **IngestError 種類**：`read_error`、`path_changed` 已在 Plan 1 加入，Plan 2 的 `ingest_errors` schema 直接沿用，不需要再重新標記已存的資料。
   - 驗收條件：Plan 2 schema 的 `error_kind` 值域與 `IngestError.error_kind` 完全一致，並有測試確認。
2. **真實資料的首次 inventory baseline（Task 11 Step 11）—— 已完成（2026-10-04）**：需要寫入 `~/.config/agent-context/sources.local.yaml` 並讀取家目錄的真實資料，Plan 1 依規定跳過，**必須由使用者在執行當下明確授權**才能進行。
   - 已取得授權並執行，產出 `eval/local/inventory-baseline.md`（＋ `inventory-baseline.json`）。數字：131 個 source、63 個 repo（全部 `ok`）、842 個 enumerated 檔案、0 個 enumeration error、0 個 slug-index error。各 kind 的檔案數：approved 8、review 3、claude_auto_memory 220、codex rollout 150、raw 1、superpowers_docs 118、remember_notes 342。claude_auto_memory 的 220 筆在 PR #2（alias 搬移專案）後全數已解析：auto-hint 219、manual-only 1。
   - 這些產出物位於 gitignored 的 `eval/local/`，不隨本次 commit 進 repo。
   - 驗收條件（已達成）：`eval/local/inventory-baseline.md` 的數字與上述一致；已與 spec 2.1 的盤點數字比對。
3. **Claude slug 的真實資料驗證（Task 5 Step 21）—— 已結案（2026-10-04）**：確認 `claude_slug()` 與 Claude Code 實際的 slug 目錄名稱一致，同樣**需要使用者明確授權**。
   - 已取得授權，以 4 個真實專案路徑比對，結果見 `eval/local/slug-verification.md`，全部 MATCH（透過 `claude_slug_forward_match`）：

     | canonical project path | claude_slug(path) | 實際 Claude project 目錄 | resolver claims／project_id | 結果 |
     |---|---|---|---|---|
     | /Users/eason_tseng/playground | `-Users-eason-tseng-playground` | `-Users-eason-tseng-playground` | claude_slug_forward_match → resolved dir:9c2d2e9460467e86 | MATCH |
     | /Users/eason_tseng/playground/project/game-management-platform | `-Users-eason-tseng-playground-project-game-management-platform` | `-Users-eason-tseng-playground-project-game-management-platform` | claude_slug_forward_match → resolved repo-local:182be06604baf27c | MATCH |
     | /Users/eason_tseng/playground/mcp-server/agent-mailroom | `-Users-eason-tseng-playground-mcp-server-agent-mailroom` | `-Users-eason-tseng-playground-mcp-server-agent-mailroom` | claude_slug_forward_match → resolved repo-local:b932883dd5accdda | MATCH |
     | /Users/eason_tseng/playground/project/asurada | `-Users-eason-tseng-playground-project-asurada` | `-Users-eason-tseng-playground-project-asurada` | claude_slug_forward_match → resolved repo-local:9c6db004dac04c9f | MATCH |
   - 驗收條件（已達成）：全數 MATCH，不一致時才需要先修正 slug 規則——本次沒有不一致，可直接進行依賴 slug 的 Plan 2 工作。
4. **discovered 文件無法設定 override（M9）—— 已決定**：`documents` override 目前只能指定靜態 root，無法指定 `{kind}:repo:...` 的 discovered source。
   - **決定**：Plan 2（MVP）不支援，列為 backlog（非永久排除）；詳見 spec 3.2。
   - 驗收條件（已達成）：決定記錄在 spec 3.2 與修訂紀錄 v3.4；`tests/config/test_loader.py::test_documents_override_rejects_generated_discovered_source_root_id` 確認這種 override 已被現有「unknown source_root_id」設定驗證拒絕，不需要額外程式碼。
5. **reconciliation 的刪除條件**：只有乾淨、完整的盤點結果才能刪除文件。`enumeration_error` 不為 `None`、`ambiguous` 或 `git_error` 的 repo、在 discovery 中消失或失敗的 repo，都不能視為刪除。
   - 驗收條件：Plan 2 reconcile 有測試涵蓋上述每一種情況，確認既有文件都沒有被刪除。

## 4. 殘留風險：非 macOS 平台的 canonical 路徑效能（未量測）

**現況**：canonical 路徑（spec 3.3）在 macOS 上用一次 `open`（`O_SEARCH`）加 `F_GETPATH` 取得實際儲存的名稱；其他平台、或系統無法提供實際路徑時，改為逐段列出上層目錄來比對 `(st_dev, st_ino)`。這個列目錄的備援做法在 Linux 等平台遇到非常大的目錄時的效能**尚未量測**，目前只在 macOS 上關閉快速路徑的測試中跑過正確性。

**驗收條件**：

- 在 Linux（或其他沒有 `F_GETPATH` 的平台）上，以含大量項目的目錄（例如上萬個項目的暫存目錄）量測 slug index 建立、`session_context` 與 discovery 的耗時，並記錄結果。
- 若耗時無法接受，先提出改善方案（例如同一次執行內快取目錄列表）並經審閱後再實作；改善後的行為仍須符合 spec 3.3「無法驗證就 fail closed」的規則。

## 5. 效能基準與門檻

**現況（單次量測，2026-10-04，cProfile，見 `eval/local/inventory-perf.md`）**：

- command：`run_inventory(load_config('config', '~/.config/agent-context/sources.local.yaml'))`，在 cProfile 下執行。
- 環境：Python 3.14.5、git 2.55.0、macOS 15.7.9 x86_64。
- 規模：131 個 source、63 個 repo、842 個檔案。
- wall time（含 cProfile 開銷）：75.1 秒。
- 累計耗時最高的幾個函式：`build_slug_index` 42.2 秒（cumulative）；`canonical_path` 22,726 次呼叫、24.9 秒；`git_info` 472 次呼叫、17.7 秒；`resolve_hints` 842 次呼叫、14.9 秒。
- **這只是單次量測**：沒有重複跑、沒有排除 cProfile 本身的開銷、也沒有分離冷／熱快取或首次建置／增量情境，不能直接當成 Plan 2 的效能基準或用來判斷門檻是否通過。

### 已決定的契約

1. `index --paths` 的效能量測方法：分「有內容變更」與「無內容變更」兩種情境，各跑至少 100 次，記錄 p50／p95（spec 8.6）。spec 目前**沒有**為 `index --paths` 訂定時間門檻或 deadline；300 ms 預算只屬於 spec 7.6 的 `UserPromptSubmit` 注入流程。若要替 `index --paths` 訂門檻（例如 p95 ≤ 250 ms 或逾時即 `deferred`），必須先取得 owner 明確決定，並同步更新 spec 6.2 與修訂紀錄。
2. `reconcile` 的效能驗收方法：分「無變更」、「小變更」、「首次建置」三種情境先量出 baseline，再依 baseline 訂回歸預算（regression budget）；不先訂死一個數字。
3. 任何快取（若最終採用）只能是 invocation-local（同一次呼叫內有效，呼叫結束即丟棄），不得是持久化（跨程序／跨執行）快取；且必須保留 canonical identity 的正確性、fail-closed 行為（spec 3.3：無法驗證就不產生受信任身分）與路徑改變偵測這三項不變式，並補上等價性（快取結果與未快取結果一致）與失效（路徑或內容改變後快取正確失效）的測試。

### 決定：`index --paths` 不訂時間門檻（使用者，2026-10-08）

- 依據：PR #6（spec v3.6，ownership 指紋拓撲縮小到文件自己的 slug）後，以真實設定在隔離 DB 上單次量測：`rebuild` 449 秒 → 19.6 秒、`reconcile` 495 秒 → 14.9 秒、`index_paths` 455 秒 → 10.9 秒（量測腳本 `eval/local/probe_timing.py`、`probe_profile.py`，結果未進版控）。剩餘主要成本是 `build_slug_index` 的目錄走訪（約 14 秒）。
- 決定：`index --paths` 不設時間上限或逾時 `deferred`；hook 取不到 lock 時只留下 marker 並交給 Plan 2b 的背景 worker 執行。worker 執行期間（包含 `plan_run`）必須持續更新 heartbeat，讓 reader 觀察到 `running`，不得因執行時間長而被判成 `stale_worker`（spec 6.7）。
- 後續：若日後要加速，先處理 `build_slug_index` 的目錄走訪，並依本節「已決定的契約」第 3 點只採 invocation-local 快取。

### 待量測假設

- 上述第 1 點 `index --paths` 有／無變更各 100 次以上的 p50／p95——尚未量測；依上方決定不據此訂門檻，量測結果只作為回歸參考。
- 上述第 2 點「`reconcile` 三種情境的 baseline」——尚未量測，目前完全沒有數字。
- 2026-10-04 的單次 cProfile 量測顯示 `canonical_path`／`git_info`／`build_slug_index` 累計耗時較高，但那是混合了「首次建置、131 個 source」的整體情境，還不能確認這幾個函式是否就是 `index --paths` 或 `reconcile`（各自、分情境）實際的瓶頸；要等上面兩項基準建立後才能判斷。

### 量測未達門檻後才採用的最佳化

- 只有在「待量測假設」的基準建立、且 `index --paths` 或 `reconcile` 實際未達門檻／超出回歸預算，**並經 profiling 確認**瓶頸是重複的 `git_info`／`canonical_path` 呼叫時，才能為那個路徑實作 invocation-local 快取；不得在量測之前預先加入。
- 實作時必須滿足「已決定的契約」第 3 點的三項不變式與測試要求，不能為了效能放寬 canonical identity 或 fail-closed 的保證。
