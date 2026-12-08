# Handoff: M1 (`plan4-plan5-mvp-p1`)

## 1. 目前狀態與頂端 SHA

- **里程碑**：M1 — 併入 Plan 4 驗收分支與測試環境（第 2 輪）
- **階段 Worktree**：`/Users/eason/playground/project/agent-context-mcp-server-p1`
- **階段分支**：`feat/plan4-plan5-mvp-p1-merge-plan4-tests`（已推送至 `origin/feat/plan4-plan5-mvp-p1-merge-plan4-tests`）
- **起點 Tag**：`plan4-plan5-mvp-base-v1`（`cdfd3346a21c659613af32f5983beed877e4bcb9`）
- **頂端 SHA**：`896002dd0cfb21bb849a4f8544723e23f1a11998`
- **併入來源**：`origin/test/plan4-acceptance-tests`（`git merge --ff-only`，3 個 commit：`162fa22`、`c3c862a`、`896002d`）
- **`git merge-base --is-ancestor origin/test/plan4-acceptance-tests HEAD`**：通過（exit code `0`）
- **`git status --porcelain`**：空（0 行）
- **變更檔案清單**（`git diff --name-only plan4-plan5-mvp-base-v1..HEAD`，僅限預期 5 檔）：
  1. `docs/hosts/claude-code-and-codex.md`
  2. `docs/superpowers/plans/2026-11-19-agent-context-plan-4-hooks-and-injection.md`
  3. `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`
  4. `tests/hooks/test_entry.py`
  5. `tests/hooks/test_prompt.py`

## 2. 已做的決定

1. **Fast-Forward 併入**：無任何衝突，直接以 `git merge --ff-only origin/test/plan4-acceptance-tests` 併入並推送階段分支。
2. **Python 3.14 虛擬環境位置**：依指令建於 repo 外的 `/Users/eason/.cache/agent-context-py314-venv`，確保階段 worktree 的 `git status --porcelain` 保持乾淨。
3. **`rg` (ripgrep) `PATH` 環境問題處理**：
   - 本機預設 `zsh -lc` `PATH` 未包含 `rg`，導致初次執行 Python 3.13 全套 pytest 時，`tests/evalkit/test_run.py` 共 25 個案例因 `RuntimeError: rg (ripgrep) was not found on PATH; the rg baseline cannot run` 失敗（其餘 2611 個測試全數通過）。
   - 未安裝系統套件或修改任何 repo 檔案，改以本機既有的 `ripgrep 16.0.0`（`/opt/homebrew/Caskroom/codex/0.174.0/codex-path/rg`）前置於測試指令的 `PATH` 重新執行 Python 3.13 與 Python 3.14 完整測試，兩者皆全數通過。
   - **對後續里程碑（M2／M6）的提醒**：執行 `tests/evalkit/test_run.py` 與 `scripts/verify_mvp.py` 時，`PATH` 需包含真正的 `rg` 執行檔（依 `eval/schema/cases.schema.md` 規範，建議於本機執行 `brew install ripgrep` 或在環境說明中標記）。

## 3. 已驗證／未驗證與完整測試結果

### 已驗證

1. **Worktree 與祖先檢查**：
   - `git merge-base --is-ancestor origin/test/plan4-acceptance-tests HEAD` → exit `0`
   - `git status --porcelain` → 空
   - `git diff --name-only plan4-plan5-mvp-base-v1..HEAD` → 僅 5 檔，未觸及 `src/`、`scripts/`、`eval/`、`config/`、`pyproject.toml`
2. **Python 3.13 完整測試（未調整 PATH，預設環境）**：
   - 指令：`PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error`
   - 結果：`25 failed, 2611 passed in 231.22s (0:03:51)`（25 個失敗全數位於 `tests/evalkit/test_run.py`，皆為 `RuntimeError: rg (ripgrep) was not found on PATH; the rg baseline cannot run`）
3. **Python 3.13 完整測試（第 2 輪，`PATH` 加入本機既有 `rg`，附原始 log 與 JUnit XML）**：
   - 指令：`PATH="/opt/homebrew/Caskroom/codex/0.174.0/codex-path:$PATH" PYTHONPATH=src .venv/bin/python -m pytest tests -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py313.xml`
   - 結果：`2636 passed in 232.35s (0:03:52)`（`EXIT_CODE=0`，JUnit XML：`tests=2636, failures=0, errors=0, skipped=0`，`time=226.129s`）
   - 原始輸出：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/pytest-py313.log`
   - JUnit XML：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py313.xml`
4. **Python 3.14 完整測試（第 2 輪，`PATH` 加入本機既有 `rg`，附原始 log 與 JUnit XML）**：
   - 指令：`PATH="/opt/homebrew/Caskroom/codex/0.174.0/codex-path:$PATH" PYTHONPATH=src ~/.cache/agent-context-py314-venv/bin/python -m pytest tests -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py314.xml`
   - 結果：`2636 passed in 220.41s (0:03:40)`（`EXIT_CODE=0`，JUnit XML：`tests=2636, failures=0, errors=0, skipped=0`，`time=214.150s`）
   - 原始輸出：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/pytest-py314.log`
   - JUnit XML：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py314.xml`

### 原始證據檔案清單與 SHA-256

| 檔案完整路徑 | 大小 (bytes) | SHA-256 | 摘要 |
|---|---:|---|---|
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/pytest-py313.log` | 4,980 | `ddb3458996fae7ac37a65d93c98a0c414850f5bbe0741dad47dc78be3b71ddbd` | Python 3.13.18、`ripgrep 16.0.0`、`HEAD_SHA=896002dd0cfb21bb849a4f8544723e23f1a11998`，`2636 passed in 232.35s (0:03:52)`，`EXIT_CODE=0` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py313.xml` | 382,769 | `d8dd1c497e1482782a13fdd3798e82446b9880a72f3fdbb9a62dd26c6887875c` | `tests=2636, failures=0, errors=0, skipped=0` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/pytest-py314.log` | 5,008 | `535129703a478eac7cb7811ad00e3a6fe3352aa2957350ab20968618a36e4b58` | Python 3.14.10、`ripgrep 16.0.0`、`HEAD_SHA=896002dd0cfb21bb849a4f8544723e23f1a11998`，`2636 passed in 220.41s (0:03:40)`，`EXIT_CODE=0` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/junit-py314.xml` | 382,769 | `544ab1de2f0d9384571102053b3cae8c38aca2ebaa4935c402c9b5763c5f3190` | `tests=2636, failures=0, errors=0, skipped=0` |
| `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/path-leak-baseline.txt` | 305,709 | `6d1ed4b903ce9ff535baae29c5d3be2d9c49b460588b6df01fc53f1981966285` | `/Users/` 22 檔 67 行；`/Users/\|eason` 114 檔 1,563 行；排除 `reason*` 之 `eason` 10 檔 69 行；兩者去重聯集 27 檔 100 行 |

### 未驗證

- 未測試在「完全無 `rg` 但已執行 `brew install ripgrep`」的標準 Homebrew `/opt/homebrew/bin/rg` 環境（因本機未執行 `brew install`，僅以已存在於 `/opt/homebrew/Caskroom/codex/0.174.0/codex-path/rg` 之 `ripgrep 16.0.0` 驗證）。

## 4. 環境設定與 Worktree 準備時間

- **套件安裝規格**：`-e '.[dev,mcp]'`（共安裝 37 個套件）
- **Python 3.13 venv**：
  - 路徑：`/Users/eason/playground/project/agent-context-mcp-server-p1/.venv`
  - 版本：`Python 3.13.18`（基底 `/opt/homebrew/bin/python3.13`）
  - 建立與安裝耗時：**6.35 秒**
- **Python 3.14 venv**：
  - 路徑：`/Users/eason/.cache/agent-context-py314-venv`
  - 版本：`Python 3.14.10`（基底 `/Users/eason/.local/bin/python3.14`）
  - 建立與安裝耗時：**2.47 秒**
- **本機 `rg` 來源**：`/opt/homebrew/Caskroom/codex/0.174.0/codex-path/rg`（`ripgrep 16.0.0`）

## 5. 路徑洩漏基線掃描摘要（唯讀，供 M6 參考）

原始掃描輸出已存檔至 `/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/path-leak-baseline.txt`（清楚分列 `git grep -n '/Users/'`、排除 `reason*` 後的 `eason` 命中，以及原始 `git grep -nE '/Users/|'$(whoami)` 完整輸出）。

- **實質 `/Users/` 命中（`git grep -n '/Users/' -- .`）**：**22 檔、67 行**
- **原始綜合掃描（`git grep -nE '/Users/|'$(whoami) -- .`，`$(whoami)` 為 `eason`）**：**114 檔、1,563 行**
  - **重要觀察**：因 `eason` 為常見英文字根 `reason`（如 `reason_code`、`reasoning`）的子字串，絕大多數命中（約 1,400+ 行，涵蓋 `src/`、`tests/runtime/`、`tests/store/` 與 Plan 2a/2b 文件）實際上是 `reason` 而非使用者名稱。M6 撰寫路徑洩漏掃描時，應注意比對邊界（例如區分 `/Users/` 與字詞邊界或白名單），以免將 `reason` 誤判為使用者名稱洩漏。
- **排除 `reason`／`reasoning`／`reasonable`／`reasonably`／`reasoned`／`reasons`／`unreason*`／`seasonal`／`treason` 後的 `eason` 命中**：**10 檔、69 行**
- **實質 `/Users/` 與排除 `reason*` 之 `eason` 去重聯集**：**27 檔、100 行**

### A. 實質 `/Users/` 命中（22 檔、67 行）

- `docs/hosts/claude-code-and-codex.md`：11 行（皆為文件範例路徑 `/Users/example/...`）
- `docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md`：25 行（含 `/Users/eason_tseng/...` 範例）
- `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`：4 行
- `docs/superpowers/plans/2026-11-19-agent-context-plan-4-hooks-and-injection.md`：3 行
- `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`：2 行
- `src/agent_context/hooks/prompt.py`：1 行
- `tests/adapters/test_codex.py`：4 行
- `tests/hooks/fixtures/claude_code/*.json`（共 13 個 fixture 檔）：各 1 行（共 13 行）
- `tests/hooks/test_prompt.py`：1 行
- `tests/ownership/test_slug.py`：3 行

### B. 排除 `reason`／`reasoning`／`seasonal`／`treason` 後的實質 `eason` 命中（10 檔、69 行）

- `config/metadata-overrides.yaml`：2 行（`-Users-eason-tseng-playground-...`）
- `docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md`：39 行
- `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`：4 行
- `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`：2 行
- `tests/adapters/test_claude_slug_for.py`：2 行
- `tests/adapters/test_codex.py`：4 行
- `tests/adapters/test_memory.py`：2 行
- `tests/config/test_shipped_config.py`：3 行
- `tests/ownership/test_resolver.py`：3 行
- `tests/ownership/test_slug.py`：8 行

## 6. 下一步

1. 請整合者審查 M1 結果並將 `feat/plan4-plan5-mvp-p1-merge-plan4-tests`（`896002d`）整合至整合分支 `feat/plan4-plan5-mvp`。
2. 請確認是否需於本機補裝 `brew install ripgrep`，讓 `/opt/homebrew/bin/rg` 直接位於標準 `PATH`，以免後續 M2／M6 執行 `tests/evalkit/test_run.py` 時需額外附加 `PATH`。
3. 啟動下一里程碑 M2（Auto 模式評估與 spec 8.6 門檻判定）。

## 7. 相關連結

- 階段 Worktree：`/Users/eason/playground/project/agent-context-mcp-server-p1`
- 整合規劃：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/milestones.md`
- 證據目錄：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p1/`
- 遠端分支：`origin/feat/plan4-plan5-mvp-p1-merge-plan4-tests`（SHA `896002dd0cfb21bb849a4f8544723e23f1a11998`）
