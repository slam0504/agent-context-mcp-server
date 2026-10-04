# Plan 2 前置事項

- 日期：2026-10-04（依 spec v3.3 更新）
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

## 2. `claude_project_slug` alias 值與系統產生的 project_id 相同時的處理（待產品決定）

**現況**：spec v3.3 起 `project_aliases` 只有 `claude_project_slug`，repo 不設定 alias。slug alias 的值由使用者自訂，沒有 tag。值剛好等於系統產生的 `project_id`（`repo-local:<hash>` 或 `dir:<hash>`）時，會刻意或意外地讓 auto memory 歸入某個 repo 或目錄的範圍，打破 spec 3.4「slug alias 不改寫 repo `project_id`、兩個範圍互相獨立」的前提。

**待決定**：要禁止（設定驗證直接失敗）、只發出警告，還是維持現狀並寫進文件。

**在決定之前**：不得改變 `claude_project_slug` alias 的語意。

**驗收條件**：

- 產品決定記錄在 spec 3.4 與修訂紀錄。
- 依決定補上對應測試：禁止時，設定驗證回報有位置資訊的錯誤；警告時，警告內容可被測試檢查；維持現狀時，文件寫明合併行為。

## 3. Plan 1 留下、標記為 Plan 2 處理的事項

1. **IngestError 種類**：`read_error`、`path_changed` 已在 Plan 1 加入，Plan 2 的 `ingest_errors` schema 直接沿用，不需要再重新標記已存的資料。
   - 驗收條件：Plan 2 schema 的 `error_kind` 值域與 `IngestError.error_kind` 完全一致，並有測試確認。
2. **真實資料的首次 inventory baseline（Task 11 Step 11）**：需要寫入 `~/.config/agent-context/sources.local.yaml` 並讀取家目錄的真實資料，Plan 1 依規定跳過，**必須由使用者在執行當下明確授權**才能進行。
   - 驗收條件：取得授權後執行，產出 `eval/local/inventory-baseline.md` 與 spec 2.1 數字比對；未取得授權前不得執行。
3. **Claude slug 的真實資料驗證（Task 5 Step 21）**：確認 `claude_slug()` 與 Claude Code 實際的 slug 目錄名稱一致，同樣**需要使用者明確授權**。
   - 驗收條件：取得授權後，以三個真實專案路徑比對並記錄結果；不一致時先修正 slug 規則，再進行依賴 slug 的 Plan 2 工作。
4. **discovered 文件無法設定 override（M9）**：`documents` override 目前只能指定靜態 root，無法指定 `{kind}:repo:...` 的 discovered source。spec 3.2 的能力缺口須在 Plan 2 固定 override 語意之前決定。
   - 驗收條件：決定記錄在 spec 3.2；若開放，override 以完整的 generated `source_root_id` 指定，並有設定驗證與測試。
5. **reconciliation 的刪除條件**：只有乾淨、完整的盤點結果才能刪除文件。`enumeration_error` 不為 `None`、`ambiguous` 或 `git_error` 的 repo、在 discovery 中消失或失敗的 repo，都不能視為刪除。
   - 驗收條件：Plan 2 reconcile 有測試涵蓋上述每一種情況，確認既有文件都沒有被刪除。

## 4. 殘留風險：非 macOS 平台的 canonical 路徑效能（未量測）

**現況**：canonical 路徑（spec 3.3）在 macOS 上用一次 `open`（`O_SEARCH`）加 `F_GETPATH` 取得實際儲存的名稱；其他平台、或系統無法提供實際路徑時，改為逐段列出上層目錄來比對 `(st_dev, st_ino)`。這個列目錄的備援做法在 Linux 等平台遇到非常大的目錄時的效能**尚未量測**，目前只在 macOS 上關閉快速路徑的測試中跑過正確性。

**驗收條件**：

- 在 Linux（或其他沒有 `F_GETPATH` 的平台）上，以含大量項目的目錄（例如上萬個項目的暫存目錄）量測 slug index 建立、`session_context` 與 discovery 的耗時，並記錄結果。
- 若耗時無法接受，先提出改善方案（例如同一次執行內快取目錄列表）並經審閱後再實作；改善後的行為仍須符合 spec 3.3「無法驗證就 fail closed」的規則。
