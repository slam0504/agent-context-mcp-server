# Stage A 結案與 Stage B／Stage C 交接文件

> 對象：後續新開 session 的接手者（Stage B 與 Stage C）。
> 目標 repo：`agent-context-mcp-server`（三方互補雙層契約詳見 `docs/integration/three-party-contract.md`）。

## 已完成項目（M1–M7）

| 里程碑 | 交付內容 | 審計結論與關鍵提交 |
|---|---|---|
| **M1** | 將已審計的 `feat/plan4-plan5-mvp`（`254b04a`）以 `--no-ff` 合併回 `main`（`79fe5cc`），並於 `main` 完成 `scripts/verify_mvp.py` 8 步基線驗證（`2771 passed`，0 skip，0 path leak，`auto_hint_default_off` PASS） | Codex r1 通過 |
| **M2** | 安全移除 8 個過期 Plan 4/5 worktree（`integ` 與 `p1`–`p7`）與對應分支（`p1`–`p7` 因 squash-merged 經使用者明確授權以 `branch -D` 移除）；完好保留 3 個受保護目錄（`agent-context-home-g4r7`、`agent-context-handoff-g4r7`、`agent-context-mcp-server-records`），未執行 `git worktree prune` | Codex r2 通過 |
| **M3** | 凍結唯讀整合契約常數 `src/agent_context/workflow_adapter/contract.py`（純 stdlib、零內部依賴）與 `tests/query/test_workflow_contract.py`（6 passed） | Codex r1 通過（`f8012a8`） |
| **M4** | 實作四角色純函式 `src/agent_context/workflow_adapter/adapter.py`（`explorer`、`planner`、`builder`、`auditor`、fail-closed `mask_paths()`、退出碼對映）與 `tests/query/test_workflow_adapter.py`（14 passed） | Codex r12 通過（`0b2b748`） |
| **M5** | 實作 `src/agent_context/workflow_adapter/entry.py` 與 `src/agent_context/cli.py` 前置 `workflow` 分流（所有用法錯誤、`--help`、`sentinel`、參數衝突皆回 exit `64`）與 `tests/query/test_workflow_cli.py`（38 passed，含 `test_cli_query`、`test_hook_import_weight`、`test_doctor_cli`） | Codex r3 通過（`cdffa06`） |
| **M6** | 建立唯讀副作用、路徑隱私與子程序匯入邊界對抗測試 `tests/query/test_workflow_{readonly,privacy,import_weight}.py`（11 passed，含 `test_hook_import_weight`、`test_import_boundary`） | Codex r2 通過（`c4b23f9`） |
| **M7** | 撰寫三方整合契約文件 `docs/integration/three-party-contract.md` 與漂移鎖定測試 `tests/query/test_workflow_contract_doc.py`（3 passed；前一個 HEAD `842b627` 之完整 `verify_mvp.py` 獲得 `2794 passed`、261 檔 0 path leak、整體 PASS；`8c085b3` 補齊向量採用 `+3` 正例條件） | Codex r2 通過（`8c085b3`） |

### 分支與驗證基準

- 功能開發分支：`feat/stage-a-readonly-integration`（由 `main` `79fe5cc` 切出；M9 通過最終驗證與審計後合併回 `main`）。
- 完整回歸指令（需將含 `rg` 與 `>=3.13` Python venv 的路徑加入 `PATH`）：
  ```bash
  PYTHONPATH=src /Users/example/.cache/agent-context-py314-venv/bin/pytest tests -q -W error
  PYTHONPATH=src /Users/example/.cache/agent-context-py314-venv/bin/python scripts/verify_mvp.py
  ```

## Stage B 接手入口（`workflow` × `ai-harness` × `agent-context` 串接）

開新 session 後，請先閱讀 `docs/integration/three-party-contract.md`，並在各自獨立分支修改下列兩個外部 repo：

1. **`<WORKFLOW_ROOT>`（`workflow`）待修改檔案**：
   - `lib/wf-dispatch.sh`：新增 `WORKFLOW_AC_*`／`ac_*` 解析、安全護欄（exit `4`，拒絕 `-` 開頭、非絕對路徑、shell 特殊字元與 `rebuild`/`reconcile`/`index`/`worker` 字樣）及 `_wf_build_ac_guidance()`，將 `agent-context workflow <role>` 與唯讀 MCP 工具（`search_context`、`get_context`）注入 `planner`／`auditor`／`reviewer`，並與既有 `WORKFLOW_RAG_*` 並存。
   - `install.sh`、`lib/workflow-common.sh`：支援於 `roles.conf` 選配設定 `ac_root`、`ac_python`、`ac_config_dir`、`ac_local_config`。
   - `teamwork-workflow/skill/references/{roles.md,audit-checklist.md,artifacts.md}`：補上啟用 `WORKFLOW_AC_ROOT` 時五角色查詢本機記憶／規劃脈絡之指引。
   - `tests/`：新增 `test-ac-dispatch.sh` 覆蓋雙層並存、安全護欄 exit 4 與缺設降級。
2. **`<AI_HARNESS_ROOT>`（`ai-harness`）待修改檔案**：
   - `setup/rag-lib/teamwork/INTEGRATION.md`：補充與 `agent-context` 的互補雙層定位說明（嚴禁觸動 `setup/check-lib/`、`setup/query-lib/` 與受保護知識檔）。
3. **必要環境變數與設定鍵（單一來源：`contract.py`）**：
   - `WORKFLOW_AC_ROOT` (`ac_root`)：`agent-context-mcp-server` 絕對路徑。
   - `WORKFLOW_AC_PYTHON` (`ac_python`)：Python `>=3.13` venv 直譯器絕對路徑（不可與系統 `python3` 混用）。
   - `WORKFLOW_AC_CONFIG_DIR` (`ac_config_dir`)：選填，預設 `<WORKFLOW_AC_ROOT>/config`。
   - `WORKFLOW_AC_LOCAL_CONFIG` (`ac_local_config`)：選填，本機 `sources.local.yaml` 絕對路徑。
4. **Stage B 端到端驗證步驟**：
   - `<WORKFLOW_ROOT>`：`/bin/bash tests/run-all.sh`（exit `0`）。
   - `<AI_HARNESS_ROOT>`：`bash setup/rag-lib/tests/run_rag_all.sh`（exit `0`）。
   - 隔離暫存目錄同時啟用 `WORKFLOW_RAG_DB` 與 `WORKFLOW_AC_ROOT`，驗證 `invoke-planner.sh` 與 `invoke-auditor.sh` 同時注入兩層唯讀指引且不觸發任何寫入。

## Stage C 接手入口（`agent-context` 後續階段）

開新 session 回到 `agent-context-mcp-server` 時，依 spec 第 8、9 章推進：

1. **真實語料離線評估與門檻校準**：
   - 本機評估資料集一律置於 `eval/local/`（已 gitignore；目錄 `0700`、檔案 `0600`），嚴禁提交任何真實 prompt 或 memory 進版本控制。
   - 依 spec 8.6 建立真實語料 `holdout` baseline 並以 `shadow` 模式累積至少 60 筆人工確認負例（錯誤注入須為 `0`），通過全部 8.6 門檻並經使用者核定前，**必須維持** `auto_hint.mode: "off"` 與 `log_prompt_text: false`（`config/auto-hint.yaml` 維持 `h0-uncalibrated`）。
2. **後續擴充項目（待 8.6 門檻達成後）**：
   - Codex Hook Adapter（`PostToolUse`、`SessionStart`、`UserPromptSubmit`）。
   - 向量檢索 Optional Adapter（僅改善 `manual` 搜尋，須符合 holdout recall@5 提升 `>= 10` 個百分點、20 正例規模至少多命中 3 個正例且無退步）。
   - 常駐 Daemon（僅在真實語料 hook 延遲未達 p95 `<= 250 ms` 且 profiling 證明冷啟動為主因時重新評估）。
3. **嚴格禁止觸碰項目（G4 r7 凍結禁令）**：
   - 未經使用者另行明確授權前，**嚴禁讀取、移動、刪除、續跑或清理**下列項目：`agent-context-home-g4r7`、`agent-context-handoff-g4r7`、`.scratch/r7-v2-prep/`、r7 第 2／3 版 sed 雜檔、NV3 存檔與框架存檔。

## 未驗證與剩餘風險

- **尚未接入 `workflow` 與 `ai-harness`**：Stage A 嚴格只修改 `agent-context-mcp-server`，`WORKFLOW_AC_*` 尚停留在契約與本側介面層，三方端到端串接留待 Stage B 實測。
- **尚未執行真實語料評估**：`eval/synthetic/` 僅驗證評估與門檻管線機制；真實語料 `holdout` baseline 與 60 筆人工確認 shadow 負例尚未建立。
- **尚未執行嚴格 100 次延遲壓測**：`verify_mvp.py` 預設延遲步驟為 `REPORT-ONLY`（5 次）；spec 8.6 的 production 100 次壓測（`scripts/verify_mvp.py --strict-latency`）留待 Stage C。
- **Spec 8.4 真實 Host 現場驗證未執行**：Claude Code 產品 hooks 實機執行、`additionalContext`/`systemMessage` canary、互動介面與使用者 scope 註冊均尚未執行。
- **SQLite WAL Sidecar 與本機環境相依**：唯讀 reader 附掛時 SQLite 會觸碰 DB 對應 `-shm` 的 `mtime_ns`（不改動位元組內容）；執行 `verify_mvp.py` 時 `PATH` 需包含 `rg`（ripgrep）且使用 Python `>=3.13` venv。
- **暫存狀態**：工作樹保留既有未追蹤 `.agent/` 目錄與 `.scratch/stage-a/` 驗證紀錄（皆未納入版本控制）。
