# Handoff: p7-install (M7)

- 階段：M7 (`p7-install` — `install.sh` 整合與 E2E 驗收)
- 階段分支：`feat/agent-neutral-installer-p7-install`
- 基準 commit：`ec6e378013c9a8daa14d130acb1004c70965ce2d` (`agent-neutral-installer-base-v5`)
- 紅燈 commit：`90d8e9f7877eabe17f0e364048abf802ce474ab0` (`red-p7.md`)
- 最終受審 SHA：`b0da51bee1501ccd73c16b821543f7e351ba2909`
- 獨立審計結果：第 7 輪通過（`review-p7-r7.md`，`審計結論：通過`）

## 變更摘要
- `install.sh`：
  - 整合 M1–M6（adapter 註冊表、互動／非互動 CLI 解析與唯讀 `--status`、Python/venv/pip/hooks/rebuild 步驟、`sources.local.yaml` 產生與多 Agent MCP 設定讀寫）。
  - 全量預檢（Python 3.13+、路徑重疊、`state_dir` symlink 禁止、`writer.lock` 非阻塞檢查、既有 DB 可讀性、必要來源路徑型別與衝突預檢、所有設定檔衝突檢查）全部通過後才寫入；`--dry-run` 零寫入。
  - 寫入順序：`sources.local.yaml` + 必要來源初始化（`approved_memory_dir`、`scan_root` 與已選 Agent 必要來源）→ venv/套件 → MCP → hooks → 單鎖暫存 staged rebuild。
  - 完整失敗復原：Steps 1–4 完整快照與逆序復原（含既有 venv 完整樹狀快照復原）；Step 5 在單一連續 `writer.lock` 下於暫存區執行 `rebuild`，失敗零觸碰正式 `state_dir`/`db_path`，成功才於同鎖下原子提交（保留併發 `dirty/`/`requests/pending/` 與既有 `writer.lock` inode）；提交途中發生 I/O 失敗時逆序還原，復原不完整則採 3 層不依賴磁碟寫入的救援保留防線（內部碼 `91` 對外映射 `1`、記憶體旗標 `_AC_RB_PRESERVE`、殘留 `step5-stage.*` 偵測）。
- `tests/test_installer_e2e.py`：17 個整合測試（涵蓋 `ACINS_S04_1..3`、各 Agent 單選與全選、custom adapter、衝突／備份、既有 venv 復原、真實 `agent_context.cli rebuild` 全新安裝成功與失敗復原、並行 `writer.lock` 協調、state symlink 拒絕、提交途中 OS 權限／型別失敗復原與救援目錄保留）。
- `docs/acceptance/agent-neutral-installer.tests.md`：更新 `## ACINS_S04` 對應測試項目。

## 驗證摘要
- `/bin/bash -n install.sh` 與 Bash 3.2 禁用語法及 `/Users/` 路徑外洩檢查：exit `0`。
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_e2e.py`：17 passed（exit `0`）。
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer*.py tests/scripts/test_apply_claude_hooks.py`：174 passed（exit `0`）。
- 局部 BDD 驗收（`ACINS_S04_1..3`）：3/3 通過（`ac_trace.py --run --cases ...` exit `3`）。
