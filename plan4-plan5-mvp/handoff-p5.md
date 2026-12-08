# 交接紀錄：plan4-plan5-mvp-p5-synthetic-cases

- **目前狀態**：待審查（分支：`feat/plan4-plan5-mvp-p5-synthetic-cases`，最新 SHA：`185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`）
- **基準起點**：`plan4-plan5-mvp-base-v3`（`1f6179b004f99bc88fa7d8733050e747c9a731ed`）
- **相關連結**：規劃書 `plan4-plan5-mvp-plan-v1` ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 待 Codex r1 審查

## 1. 已做的決定
- **`cases.yaml` 相對路徑解析與隔離建置**：`eval/synthetic/cases.yaml` 採用 `eval/schema/cases.schema.md` draft 格式，路徑欄位（`expected_paths`、`must_not_return_paths`、`must_not_inject_paths`、`rank_constraints.{before,after}`）以 `corpus/<檔名>.md` 相對路徑撰寫，確保 repo 內不含 `/Users/` 或本機使用者名稱；`build_synthetic_env(root)` 將 `eval/synthetic/corpus/` 與 repo `config/` 複製至 `root` 內，寫入指向隔離語料與 `root/state/index.db` 的 `sources.local.yaml`（`auto_hint.mode: "off"`），執行 `sync.rebuild(config)` 後再依索引內 `canonical_path` 解析並寫出 `root/cases.yaml` 供 `freeze_dataset` 使用。
- **不改動既有 8 份語料並避免關鍵字碰撞**：既有 8 份語料檔（`boundary.md`、`chunk-heavy.md`、`chunk-light.md`、`dated.md`、`frontmatter-only.md`、`short-term.md`、`tie-a.md`、`tie-b.md`）維持原樣；新增 11 份合成語料涵蓋 `active` / `superseded` / `deprecated` / `【已失效】` / `manual-only`，並刻意避開既有 `tests/evalkit/test_run.py` 與 `test_autoeval.py` 所查詢的字詞，確保 `_prepare()` 複製全部 `corpus/*.md` 時不會干擾既有測試。
- **反證測試鎖定門檻非恆真**：於 `tests/evalkit/test_synthetic_cases.py` 刻意加入負例誤注入與反轉 `rank_constraints` 的案例，驗證對應 gate（`negative_false_injection`、`prompt_level_clean_precision`、`superseded_rank_order`）確切回報 `fail` 且 `scripts/eval.py run --modes auto --gates` 回傳 exit code `2`。

## 2. 修改檔案清單（15 個新增檔案，0 個修改檔案）
- `src/agent_context/evalkit/synthetic.py`
- `eval/synthetic/cases.yaml`
- `eval/synthetic/README.md`
- `tests/evalkit/test_synthetic_cases.py`
- `eval/synthetic/corpus/` 新增 11 份語料（既有 8 份未改動）：
  - `auth-session-guide.md`
  - `backup-policy.md`
  - `cache-current.md`
  - `cache-superseded.md`
  - `incident-triage.md`
  - `manual-draft-note.md`
  - `old-cron-policy.md`
  - `release-current.md`
  - `release-superseded.md`
  - `stale-runbook.md`
  - `telemetry-policy.md`

## 3. 合成案例統計（共 38 例）
- **`calibration`（19 例）**：
  - `manual`：4 例（正例 3、負例 1，含 `expected_paths`、`must_not_return_paths`、current/superseded 與 chunk-heavy/light `rank_constraints`）
  - `auto`：15 例（正例 5、負例 10，含 `expected_paths`、`must_not_inject_paths`、current/superseded `rank_constraints`，涵蓋低 coverage、short prompt、slash command、`【已失效】`、`manual-only` 負例）
- **`holdout`（19 例）**：
  - `manual`：4 例（正例 3、負例 1，含 `expected_paths`、`must_not_return_paths`、current/superseded 與 tie-a/tie-b `rank_constraints`）
  - `auto`：15 例（正例 5、負例 10，含 `expected_paths`、`must_not_inject_paths`、current/superseded `rank_constraints`，涵蓋低 coverage、short prompt、slash command、`superseded` 與 chunk boundary 負例）

## 4. 已驗證／未驗證
- **已驗證**（受測 SHA：`185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`，Python `3.13.15`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_synthetic_cases.py -q -W error` → 通過（`3 passed in 2.00s`，exit code `0`）
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error` → 通過（`101 passed in 26.35s`，exit code `0`）
  - 路徑洩漏檢查 `! git grep -nE "/Users/|\b$(whoami)\b" -- eval/synthetic src/agent_context/evalkit/synthetic.py tests/evalkit/test_synthetic_cases.py` → 通過（無命中，exit code `0`）
  - `git status --porcelain` → 空（乾淨工作目錄）
- **未驗證**：
  - 全套 `tests/` 回歸與 M6 `scripts/verify_mvp.py` 端到端串接 → 待 M5 合併後由整合者與 M6 執行。

## 5. 證據檔案與 SHA-256（位於 `evidence/p5/`）
- `evidence/p5/pytest-synthetic-cases.txt`：`0355c95e89ebff817591349dd7f52ce72eb510b1e7dc71862af2623f2e4be4d9`
- `evidence/p5/junit-synthetic-cases.xml`：`9000076dd37cf510af09e0939933b191849645728414a76df09bdef468ae5709`
- `evidence/p5/pytest-evalkit.txt`：`b8edd923ff1949a8608110c0ba2b1caf09ad3c723ea84c019819bbb7ba45f47a`
- `evidence/p5/junit-evalkit.xml`：`0dc209f05360854a61dabfec7d00a708f6d1dd366654d2749e09c698676fb0fe`
- `evidence/p5/path-leak-check.txt`：`4da39e3368efcd5f10c954e7bca51201f5b6fdf4c485b7ced97f6eedb5ffcd80`

## 6. 環境設定與準備時間
- stage worktree：`/Users/eason/playground/project/agent-context-mcp-server-p5`
- Python 3.13 `.venv` 準備時間：
  - `uv venv --python 3.13 .venv`：`real 0.01` 秒
  - `uv pip install --python .venv/bin/python -e ".[dev,mcp]"`：`real 1.10` 秒（總計約 `1.11` 秒）

## 7. 下一步
1. 由整合者呼叫 Codex（read-only）審查 `feat/plan4-plan5-mvp-p5-synthetic-cases`（受審 SHA：`185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`）。
2. 審查通過後依工作流 4.5 / 4.6 squash 合併回 `feat/plan4-plan5-mvp` 並執行整合驗證，接著推進 M6（`scripts/verify_mvp.py`）。
