# Handoff: p9-docs (M9)

- 階段：M9 (`p9-docs` — Agent-Neutral 文件與範例設定改寫)
- 階段分支：`feat/agent-neutral-installer-p9-docs`
- 基準 commit：`b0ec139dd72e2cbcf516fdfc08b00a97217fa3ee` (`agent-neutral-installer-base-v7`)
- 紅燈 commit：`bdfa61232e92607053d1338197dfbcc42099ca42` (`red-p9.md`)
- 最終受審 SHA：`dce755f8e5276e0c5ed7a1b461e04f4ca7abb4ba`
- 獨立審計結果：第 1 輪一次通過（`review-p9-r1.md`，`審計結論：通過`）

## 變更摘要
- `config/sources.local.example.yaml`：保留全部 6 個必要頂層鍵與 `auto_hint.mode: "off"`／`log_prompt_text: false`，改採 `/Users/example/.config/agent-context/memories/{approved,review}` 中立預設路徑，並將三個 Agent 專屬來源改為 `required: false`。
- `docs/hosts/README.md`：新增 Agent-Neutral 宿主整合指南，涵蓋 `agents.d/` 註冊表、`agy`/`claude`/`codex` 內建對照、自訂 adapter 6 函式契約與 `AC_AGENTS_DIR`、安全唯讀 MCP 規則、`install.sh`/`uninstall.sh` 用法與 `claude-code-and-codex.md` 連結。
- `docs/hosts/claude-code-and-codex.md`：完整保留 Plan 4/5 既有鎖定內容，於頂部補充指向 `docs/hosts/README.md` 與 `install.sh`/`uninstall.sh` 之導覽。
- `README.md`：改寫為 Agent-Neutral 定位，完整記錄內建 Agent 列表、`agents.d/`、`install.sh`（全部 20 個長旗標）與 `uninstall.sh`（全部 11 個長旗標）、預設中立記憶路徑與 `--approved-memory-dir`/`--review-memory-dir` 覆寫。
- `tests/test_installer_docs.py` 與 `docs/acceptance/agent-neutral-installer.tests.md`：新增 `ACINS_S07_1` 驗收測試，驗證 `load_config`、雙腳本 `--help` 旗標一致性、安全 MCP 規範與零路徑外洩。

## 驗證摘要
- `git diff --check`：exit `0`。
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_docs.py tests/test_plan5_docs.py tests/config/test_shipped_config.py tests/query/test_workflow_contract_doc.py tests/scripts/test_apply_claude_hooks.py`：40 passed（exit `0`）。
- 局部 BDD 驗收（`ACINS_S07_1`）：1/1 通過（`ac_trace.py --run --cases ACINS_S07_1` exit `3`）。
