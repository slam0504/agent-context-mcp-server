# 交接紀錄：plan4-plan5-mvp-p2-autoeval-gates

- **目前狀態**：待審查（分支：`feat/plan4-plan5-mvp-p2-autoeval-gates`，最新 SHA：`2a6d600e52248910a00f644a4e90b1f58c39e011`，已推送至 `origin/feat/plan4-plan5-mvp-p2-autoeval-gates`）
- **基準起點**：`plan4-plan5-mvp-base-v2`（`3c515260fc119f20c06bc49fc28531894d36b2a8`）
- **相關連結**：規劃書 `plan4-plan5-mvp-plan-v1`（`milestones.md` C1–C3、M2） ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 待 Codex M2 審查

## 1. 已做的決定與設計摘要

- **Spec 8.5 `expected_any_of` 與 `expected_content_groups` 對照結論**：
  - `cases.py` 與 `eval/schema/cases.schema.md` 已將 spec 8.5 的 `expected_any_of`（任一命中即算 hit）語意統一收斂至 `expected_paths`（草稿）與 `expected_content_groups`（凍結），`run.py::_score` 亦以 `any(g in top5 for g in expected)` 判定命中。
  - 因此 M2 不新增重複的 `expected_any_of` 欄位；auto 模式正例為 `mode == "auto"` 且 `expected_content_groups` 非空、負例為 `expected_content_groups` 為空，允許清單為 `set(expected_content_groups) - set(must_not_inject)`。
- **凍結與案例（`cases.py`、`freeze.py`）**：
  - `cases.py` 新增 `must_not_inject_paths`（與 `expected_paths` / `must_not_return_paths` 對齊）；`freeze.py::_to_groups` 同時支援將 `must_not_inject_paths` 與 `must_not_inject` 中的路徑或既有 `content_group_id` 依索引快照轉換並驗證存在性。
  - `CONFIG_FILES` 納入 `"auto-hint.yaml"`（共 5 檔），並在 `freeze_dataset` 呼叫 `load_hint_config(repo_config_dir)` 先行驗證設定合法性，由 `manifest.files` 與 `_verify_frozen_files` 鎖定雜湊。
- **C1 Spec 8.6 評分類門檻（`evalkit/gates.py`）**：
  - 統一輸出 `{"name", "threshold", "observed", "status", "detail"}`，共 5 項門檻：`manual_recall_drop`（`drop <= 0.05`，以 `1e-9` 容差避免如 `0.80 - 0.75` 的 IEEE 754 浮點誤判；非 holdout 或無 baseline 時為 `n/a` 並註明「第一版只建立 baseline」）、`negative_false_injection`（`== 0`）、`positive_prompt_hit_rate`（`>= 0.80`）、`prompt_level_clean_precision`（`== 1.0`）、`superseded_rank_order`（`== 1.0`，彙總已評分 manual 與 auto 案例的 `rank_constraints`）。缺少前置樣本時回傳 `n/a` 並附 `detail`。
  - `constraint_holds` 置於 `gates.py` 並由 `run.py` re-export，避免 `run.py` 與 `autoeval.py` 循環依賴。
- **C2 Auto 評估與向後相容（`evalkit/autoeval.py`、`evalkit/run.py`）**：
  - `run_eval` 維持 `modes=("manual",)` 預設與既有 `not_evaluated` 契約；`RunReport` 新增 `auto: dict | None = None` 與 `gates: list[dict] = field(default_factory=list)`。
  - `modes` 含 `"auto"` 時，僅讀取凍結資料集內的 `dataset/config/auto-hint.yaml` 與 `ranker.yaml`，套用與 `hooks/prompt.py` 相同的 `_prompt_skip_reason`（短 prompt 與 slash command 略過）→ `run_search(..., mode="auto", limit=hint_cfg.search_limit)` → `eligible_hints` → `_choose_hints`（`max_hints`、`max_total_chars` via `context_length` 並維持 `continue` 跳過超長候選之規則、新 session 無去重）。
  - Markdown 報告新增 Auto 模式評估與 Gate 表格，並確保全份 Markdown 不輸出原始 Python `True`／`False`／`None` 字串（沿用既有 `test_run.py` 契約）。
- **C3 CLI 擴充（`scripts/eval.py`）**：
  - `run` 子命令新增 `--modes manual|auto|all`（預設 `manual`）、`--baseline PATH`、`--gates`；exit code `0` = 成功、`1` = 執行或輸入錯誤、`2` = 評分成功且帶 `--gates` 時任一 gate 為 `fail`。
- **邊界嚴守**：未修改 `src/agent_context/hooks/*`、`src/agent_context/query/*`、`config/*`、`scripts/bench_sync.py`、`pyproject.toml`；以 `sys.addaudithook` 測試鎖定 `modes=("manual", "auto")` 不碰觸資料集與 `workdir` 以外路徑。

## 2. 修改／新增檔案清單

- `src/agent_context/evalkit/cases.py`（修改）
- `src/agent_context/evalkit/freeze.py`（修改）
- `src/agent_context/evalkit/run.py`（修改）
- `src/agent_context/evalkit/autoeval.py`（新增）
- `src/agent_context/evalkit/gates.py`（新增）
- `scripts/eval.py`（修改）
- `eval/schema/cases.schema.md`（修改）
- `tests/evalkit/test_cases.py`（修改）
- `tests/evalkit/test_freeze.py`（修改）
- `tests/evalkit/test_run.py`（修改）
- `tests/evalkit/test_autoeval.py`（新增）
- `tests/evalkit/test_gates.py`（新增）

## 3. 環境準備時間與已驗證／未驗證

- **環境準備時間**：`.venv` 已預先建立（Python 3.13.15、ripgrep 16.0.0），未重建 `.venv`（0s）；開工基線執行 `tests/evalkit` 耗時 `21.86s`（`58 passed`）。
- **已驗證**（受測 SHA：`2a6d600e52248910a00f644a4e90b1f58c39e011`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p2/pytest-evalkit.xml` → `75 passed in 20.99s`（exit code `0`）
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/hooks/test_hook_import_weight.py tests/query/test_import_boundary.py tests/hooks/test_settings.py tests/config -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p2/pytest-boundaries.xml` → `171 passed in 1.39s`（exit code `0`）
  - `git status --porcelain` → 空輸出（工作目錄完全乾淨）
- **未驗證**：
  - 真實本機評估語料（`eval/local/`）與真實 baseline（不在 M2 範圍內；合成案例檔案由 M5 補齊）。
  - Python 3.14 虛擬環境回歸（M2 worktree 僅配備 Python 3.13.15 `.venv`）。

## 4. 驗收證據檔案與 SHA-256

- 完整驗收命令原始輸出：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p2/pytest-m2.log`
  - SHA-256：`d8820c56b296156cd4e302bcb32df1c224f84b4535948c3e773427ac7df5d304`
- JUnit XML（`tests/evalkit`）：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p2/pytest-evalkit.xml`
  - SHA-256：`c56fd071d1130ba3e5800c26c58425cfd80d30b7070ad372136a77c76152761d`
- JUnit XML（import boundary / settings / config）：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p2/pytest-boundaries.xml`
  - SHA-256：`014b65a4e5c2faf890319a10e679ab1e506d6a5cbf60d23323385e41fe7bd7e2`

## 5. 下一步

1. 由整合者呼叫 Codex 對 `feat/plan4-plan5-mvp-p2-autoeval-gates`（`2a6d600e52248910a00f644a4e90b1f58c39e011`）執行 M2 唯讀審查。
2. 審查通過後依 `git-branch-workflow` 4.5 將 M2 squash 合併進整合分支 `feat/plan4-plan5-mvp`，並進入 M5（合成評估案例）與 M6（一鍵自動化驗收腳本）。
