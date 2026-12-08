# 交接紀錄：plan4-plan5-mvp-p5-synthetic-cases

- **目前狀態**：待審查（r2 修正完成；分支：`feat/plan4-plan5-mvp-p5-synthetic-cases`，最新 SHA：`2537062ef6f0e2b281be032bc9a2bc25fe032f06`）
- **基準起點**：`plan4-plan5-mvp-base-v3`（`1f6179b004f99bc88fa7d8733050e747c9a731ed`）
- **相關連結**：規劃書 `plan4-plan5-mvp-plan-v1` ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 r1 審計報告 `audit-m5-r1.md`（待 Codex r2 複審）

## 1. 已做的決定
- **`cases.yaml` 相對路徑解析與隔離建置**：`eval/synthetic/cases.yaml` 採用 `eval/schema/cases.schema.md` draft 格式，路徑欄位（`expected_paths`、`must_not_return_paths`、`must_not_inject_paths`、`rank_constraints.{before,after}`）以 `corpus/<檔名>.md` 相對路徑撰寫，確保 repo 內不含 `/Users/` 或本機使用者名稱；`build_synthetic_env(root)` 將 `eval/synthetic/corpus/` 與 repo `config/` 複製至 `root` 內，寫入指向隔離語料與 `root/state/index.db` 的 `sources.local.yaml`（`auto_hint.mode: "off"`），執行 `sync.rebuild(config)` 後再依索引內 `canonical_path` 解析並寫出 `root/cases.yaml` 供 `freeze_dataset` 使用。
- **不改動既有 8 份語料並避免關鍵字碰撞**：既有 8 份語料檔（`boundary.md`、`chunk-heavy.md`、`chunk-light.md`、`dated.md`、`frontmatter-only.md`、`short-term.md`、`tie-a.md`、`tie-b.md`）維持原樣；新增 11 份合成語料涵蓋 `active` / `superseded` / `deprecated` / `【已失效】` / `manual-only`，並刻意避開既有 `tests/evalkit/test_run.py` 與 `test_autoeval.py` 所查詢的字詞，確保 `_prepare()` 複製全部 `corpus/*.md` 時不會干擾既有測試。
- **反證測試鎖定門檻非恆真**：於 `tests/evalkit/test_synthetic_cases.py` 刻意加入負例誤注入與反轉 `rank_constraints` 的案例，驗證對應 gate（`negative_false_injection`、`prompt_level_clean_precision`、`superseded_rank_order`）確切回報 `fail` 且 `scripts/eval.py run --modes auto --gates` 回傳 exit code `2`。
- **r2 修正（解決 Codex r1 B1 與 S1）**：
  - **B1（manual 負例嚴格驗證不應回傳結果）**：於 `eval/synthetic/cases.yaml` 為 `cal-manual-neg-absent`（`corpus/release-current.md`、`corpus/stale-runbook.md`、`corpus/chunk-heavy.md`、`corpus/manual-draft-note.md`）與 `hold-manual-neg-boundary`（`corpus/boundary.md`、`corpus/cache-current.md`、`corpus/stale-runbook.md`、`corpus/manual-draft-note.md`）補齊 `must_not_return_paths`；於 `tests/evalkit/test_synthetic_cases.py` 透過 `_assert_manual_negatives_empty()` 逐例斷言 `top5 == []` 與 `must_not_return_violations == []`，並新增 `test_manual_negative_checks_fail_when_results_returned` 反證測試確認誤回傳非空結果時 `must_not_return_violations` 與 `_assert_manual_negatives_empty()` 確切失敗。
  - **S1（鎖定既有 8 份語料 SHA-256）**：於 `tests/evalkit/test_synthetic_cases.py` 新增 `EXISTING_CORPUS_SHA256` 與 `_assert_existing_corpus_unchanged()`，以固定 SHA-256 雜湊逐位元組驗證 8 份既有語料未遭更動。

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
- **已驗證（r2 最新）**（受測 SHA：`2537062ef6f0e2b281be032bc9a2bc25fe032f06`，Python `3.13.15`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_synthetic_cases.py -q -W error` → 通過（`4 passed in 2.45s`，exit code `0`）
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error` → 通過（`102 passed in 26.51s`，exit code `0`）
  - 路徑洩漏檢查 `! git grep -nE "/Users/|\b$(whoami)\b" -- eval/synthetic src/agent_context/evalkit/synthetic.py tests/evalkit/test_synthetic_cases.py` → 通過（無命中，exit code `0`）
  - `git status --porcelain` → 空（乾淨工作目錄）
- **已驗證（r1 歷史）**（受測 SHA：`185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`，Python `3.13.15`）：
  - `tests/evalkit/test_synthetic_cases.py` → `3 passed in 2.00s`；`tests/evalkit` → `101 passed in 26.35s`；路徑洩漏檢查 exit code `0`
- **未驗證**：
  - 全套 `tests/` 回歸與 M6 `scripts/verify_mvp.py` 端到端串接 → 待 M5 合併後由整合者與 M6 執行。

## 5. 證據檔案與 SHA-256（位於 `evidence/p5/`）
- **r2（對應 `2537062ef6f0e2b281be032bc9a2bc25fe032f06`）**：
  - `evidence/p5/pytest-synthetic-cases-r2.txt`：`5df21893c30d1870f64181e4948eff219980fc4c055ccc348cbc7964e0d43e43`
  - `evidence/p5/junit-synthetic-cases-r2.xml`：`2051345fcb99d4b58e0ae082110746563cb6a7f6c90ac7690cd126a44c85d2ef`
  - `evidence/p5/pytest-evalkit-r2.txt`：`5c699c250bb50985d40254aad927c6ae0b0704780f6e8a028c93602f48912cdc`
  - `evidence/p5/junit-evalkit-r2.xml`：`5e012bffb454a524b01002a4b0abb99d6398f5f8b501070a5aa722db3f0eed5c`
  - `evidence/p5/path-leak-check-r2.txt`：`71911e54ed15e537ba5e88535c953d3b0000ab7b9e63c19757df8b114e699c90`
- **r1（對應 `185b8c5f4eeeb5f5b65b461f4236c4900f09f12b`）**：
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
1. 由整合者呼叫 Codex（read-only）複審 `feat/plan4-plan5-mvp-p5-synthetic-cases`（受審 SHA：`2537062ef6f0e2b281be032bc9a2bc25fe032f06`）。
2. 審查通過後依工作流 4.5 / 4.6 squash 合併回 `feat/plan4-plan5-mvp` 並執行整合驗證，接著推進 M6（`scripts/verify_mvp.py`）。
