# Request: plan4-plan5-mvp

## 目標
- 收斂 Plan 4 剩餘可自動化驗收缺口：併入 `origin/test/plan4-acceptance-tests` 的 3 個 commit（spec 7.5 v3.10 與 Plan 4 D20 對齊、+10 項 Plan 4 自動化驗收測試、D14 shadow log 遺失界限文件），確保既有與新增自動化測試在目標 Python 虛擬環境以 `-W error` 全數通過。
- 完成 Plan 5（spec 8.5 / 8.6）全部 MVP 工程交付，所有測試與規格驗證皆為可重複執行的自動化測試／腳本：
  1. **完整離線評估工具（`evalkit` + `scripts/eval.py`）**：在既有 `manual` 評估上補齊 `auto` 模式評估（`must_not_inject`、負例錯誤注入、`positive_prompt_hit_rate`、`prompt_level_clean_precision`、`rank_constraints`）與 spec 8.6 門檻自動判定，產出可重現 JSON 與 Markdown 報告。
  2. **Shadow log 分析工具**：解析 `state/shadow/shadow-YYYYMMDD.jsonl`，統計決策／候選／延遲摘要、支援負例審查匯出，並精確回報 D14 可偵測遺失（`overflow` 標記、壞行計數、未配對 `begin` 計數，含跨 UTC 午夜配對），且明示 D14 無法偵測之遺失邊界。
  3. **完整延遲與 Hook Benchmark 工具（spec 8.6）**：提供合成模式自動化 benchmark 工具（不讀取使用者真實語料），量測並輸出 p50/p95 與門檻檢查，涵蓋 hook 無 300ms deadline benchmark、production 300ms deadline 壓測（≥100 次執行統計技術性略過比例）、`search` 冷啟動 p50/p95、writer 併發期間 MCP reader 查詢延遲，並與既有 `scripts/bench_sync.py` 互補。
  4. **合成評估案例與一鍵自動化驗收腳本**：補齊 `eval/synthetic/` 合成案例（涵蓋 manual 與 auto 正負例、current/superseded 排序約束），建立一鍵自動化驗收腳本可端到端執行測試、評估、shadow 分析與 benchmark 並回傳明確 exit code。
  5. **Plan 5 交付文件**：記錄 Plan 5 架構、CLI／腳本用法、自動化驗證結果與限制，明確維持 `auto_hint.mode: "off"`。

## 非目標（Out of Scope）
- 不執行先前卡住的 G4 r7 人工現場申請流程；保留 `.remember/`、`.scratch/` 與 `agent-context-home-g4r7` 原狀，不讀取、不修改、不清理。
- 不呼叫真實付費 host CLI（`claude` / `codex`）執行 spec 8.4 現場驗證。
- 不修改使用者本機設定檔（`~/.claude/settings.json`、`~/.claude.json`、`~/.codex/config.toml`、`~/.config/agent-context/sources.local.yaml`）。
- 不將出貨預設 `auto_hint.mode` 改為 `shadow` 或 `on`；不把合成語料通過 8.6 機制檢查宣稱為真實語料已達開啟門檻。
- 不實作 spec 第 9 章非 MVP 項目（Codex hooks、向量檢索、中文字元 bigram、`.serena/memories/`、常駐 daemon）。
- 不新增核心執行期外部依賴（核心維持僅依賴 PyYAML；MCP optional extra 維持 `mcp>=2.3,<3`）。

## 邊界條件與限制
- 測試環境以 `uv` 建立 `.venv`（優先同時涵蓋 Python 3.13 與 Python 3.14；若無法取得 3.14 則至少涵蓋本機可用的 Python 3.13），全套 pytest 必須以 `-W error` 通過且零 skip／零 warning。
- 只有 `agent_context.mcp_server` 可以 import `mcp`；hook 路徑不得 import `store.sync`、`store.writer`、`pipeline`、`adapters`、`runtime.coordinator`、`inventory`（維持既有 import 邊界測試通過）。
- 所有自動化測試與合成驗證僅操作 `tmp_path` 或隔離暫存目錄，不得讀取或修改使用者真實語料與設定；repo 內提交的檔案不得包含使用者家目錄路徑或使用者名稱。
- 開發流程遵守 BDD → TDD，先補齊規格／測試再實作；中文文件使用台灣慣用語。
- 套用 `git-branch-workflow` + `teamwork-workflow`：開整合分支 `feat/plan4-plan5-mvp`，互不影響之里程碑於獨立 worktree 實作，每個里程碑完成後由 Codex 唯讀審計通過再由整合者 squash 合併並執行整合驗證；合併回 `main` 與刪除遠端分支前須詢問使用者確認。

## 可驗證驗收標準
- [ ] AC-1: 併入 `origin/test/plan4-acceptance-tests`（spec 7.5 v3.10 對齊、+10 項 Plan 4 驗收測試、D14 文件），且既有全部測試與 Plan 4 驗收測試在建立好的 Python 測試環境（3.13，及若可用之 3.14）以 `-W error` 全部通過（驗證方式：`PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error`）
- [ ] AC-2: 離線評估工具（`evalkit` + `scripts/eval.py`）完整支援 `auto` 模式案例評分（`must_not_inject`、負例錯誤注入、`positive_prompt_hit_rate`、`prompt_level_clean_precision`、`rank_constraints`）與 spec 8.6 門檻自動判定，產出可重現 JSON／Markdown 報告並維持既有 `manual` 評估相容（驗證方式：`PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error`）
- [ ] AC-3: Shadow log 分析工具能解析每日 `shadow-YYYYMMDD.jsonl`，輸出決策／候選／延遲統計與 D14 三類可偵測遺失（`overflow` 標記、壞行計數、未配對 `begin` 計數，含跨 UTC 午夜配對），且報告明確標示無法偵測之遺失邊界（驗證方式：`PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit tests/hooks/test_shadowlog.py -q -W error`）
- [ ] AC-4: 延遲與 Hook Benchmark 自動化工具（synthetic 模式）能量測並輸出 p50/p95 與 spec 8.6 門檻結果，涵蓋 hook 無 300ms deadline benchmark、production 300ms deadline 壓測（≥100 次技術性略過比例）、`search` 冷啟動 p50/p95、writer 併發期間 MCP reader 查詢延遲，並附完整自動化測試（驗證方式：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_bench_sync.py tests/evalkit -q -W error`）
- [ ] AC-5: `eval/synthetic/` 具備可驗證的合成 `manual` + `auto` 案例，且一鍵自動化驗收腳本能端到端跑完測試、合成 freeze → eval（manual/auto）→ shadow analyze → latency/sync benchmark 並以 exit 0 通過，同時確認無敏感本機路徑外洩與 `auto_hint.mode` 出貨為 `off`（驗證方式：`PYTHONPATH=src .venv/bin/python scripts/verify_mvp.py`）
- [ ] AC-6: 完成 Plan 5 交付文件與相關說明，清楚記錄新工具用法、自動化驗證方式與限制（不宣稱真實環境可開啟 `auto_hint`），且全套測試於目標 Python 環境以 `-W error` 全數通過（驗證方式：`PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error`）

## 執行環境與流程備註
- 目標路徑：`/Users/eason/playground/project/agent-context-mcp-server`
- 是否套用 git-branch-workflow：是（整合分支 `feat/plan4-plan5-mvp`，紀錄分支 `workflow-records`；合併回 `main` 前詢問使用者確認）
