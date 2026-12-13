# Handoff: p8-uninstall (M8)

- 階段：M8 (`p8-uninstall` — `uninstall.sh` 與 `lib/ac_hooks_remove.py`)
- 階段分支：`feat/agent-neutral-installer-p8-uninstall`
- 基準 commit：`097fa8ea5fd56c1653431e2f535fd063c930edc4` (`agent-neutral-installer-base-v6`)
- 紅燈 commit：`b94efdd932c62c2c0d0fb5f91a2f311c711b23b4` (`red-p8.md`)
- 最終受審 SHA：`5df741a3754c0af61b66e6a70ed43d793e4061d6`
- 獨立審計結果：第 4 輪通過（`review-p8-r4.md`，`審計結論：通過`）

## 變更摘要
- `uninstall.sh`（Bash 3.2 相容、`chmod +x`）：
  - 支援 `--yes`、`--purge-config`（必搭 `--yes`，否則 exit `2` 零寫入）、`--agents <csv>`、`--home <dir>`、`--local-config <path>`、`--venv-dir`/`--venv <dir>`、`--python <path>`、`--backup`、`--dry-run`、`-h`/`--help`。
  - 預設（無 `--yes`）與 `--dry-run` 皆為純預覽零寫入；全量預檢涵蓋 adapter 載入、canonical 路徑重疊、JSON/TOML/hooks 嚴格語法與歸屬驗證及父目錄可寫檢查。
  - 精確安裝歸屬判定：移除 `agent-context` MCP 項目前驗證 `command`（以 `(realpath(parent), basename)` 比對執行檔、不誤消 symlink+`..` 亦不解譯最終 python symlink）、唯讀 `mcp` `args`、`--config-dir`、`--local-config`、`PYTHONPATH`；非本安裝器項目完整保留（`[KEEP]`）。
  - 具完整交易式失敗復原（還原檔案位元組、權限、symlink 與清理新備份）及 `_AC_RB_PRESERVE` 救援保護。
- `lib/ac_hooks_remove.py`（Python 3.9+ stdlib）：
  - 嚴格 JSON 解析（`_JsonRawNumber` 精確保留數字字面量、拒重複鍵與 `NaN`/`Infinity`）、原子寫檔與 stage-before-backup。
  - 強制帶入 `--ac-root`、`--ac-python`、`--config-dir`、`--local-config`，以 `shlex` 嚴格比對安裝器寫入的 `PostToolUse`／`SessionStart` 指令並保留他人與異路徑自訂 hooks。
- `tests/test_installer_uninstall.py`：19 個整合與單元測試（涵蓋 `ACINS_S06_1..3`、子集與 custom adapter 卸載、異路徑／自訂執行檔／symlink+`..` 保留、損毀檔 fail-closed、真實 OS 權限中途失敗復原與 helper 單元驗證）。
- `docs/acceptance/agent-neutral-installer.tests.md`：更新 `## ACINS_S06` 對應測試項目。

## 驗證摘要
- `/bin/bash -n uninstall.sh`、Bash 3.2 禁用語法、`/Users/` 路徑外洩檢查與 `git diff --check`：exit `0`。
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_uninstall.py`：19 passed（exit `0`）。
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer*.py tests/scripts/test_apply_claude_hooks.py`：193 passed（exit `0`）。
- 局部 BDD 驗收（`ACINS_S06_1..3`）：3/3 通過（`ac_trace.py --run --cases ...` exit `3`）。
