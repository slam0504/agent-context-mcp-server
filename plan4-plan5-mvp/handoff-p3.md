# 交接紀錄：plan4-plan5-mvp-p3-shadow-report

- **目前狀態**：待複審（r2 修正完成；分支：`feat/plan4-plan5-mvp-p3-shadow-report`，最新 SHA：`fd8267f7e2ec624493e0fc6939f1951d7f1b600b`，已推送至 `origin/feat/plan4-plan5-mvp-p3-shadow-report`）
- **基準起點**：`plan4-plan5-mvp-base-v2`（`3c515260fc119f20c06bc49fc28531894d36b2a8`）
- **相關連結**：規劃書 `plan4-plan5-mvp-plan-v1`（`milestones.md` C1、C4、M3） ｜ 票單 `plan4-plan5-mvp-plan-v1` ｜ 審查紀錄 r1 `audit-m3-r1.md`（待 Codex M3 r2 複審）

## 1. 已做的決定與設計摘要

- **完全隔離 `hooks/` 與平行階段檔案**：所有解析與統計實作於 `src/agent_context/evalkit/shadow.py`，未修改 `src/agent_context/hooks/*`、`evalkit/__init__.py`、`evalkit/run.py`、`evalkit/freeze.py`、`scripts/eval.py`；內建 nearest-rank `percentile`，不 import `scripts/` 亦不 import `evalkit.gates`。
- **跨檔 `invocation_id` 配對與孤立 `.overflow` 偵測**：
  - 僅掃描檔名符合 `shadow-YYYYMMDD.(jsonl|overflow)` 且日期合法的檔案，依檔名排序，忽略其他無關或格式／日期錯誤之檔案；空目錄正常回傳零統計報告。
  - `unmatched_begins` 跨全目錄所有日期 `.jsonl` 以非空 `invocation_id` 配對，涵蓋 `begin` 在日期 D、`decision` 在 D+1 的情況；缺少或為 `None`／空字串之 `invocation_id` 不會互相誤配對。
  - 即使某日只有 `.overflow` 檔而無 `.jsonl`，仍納入 `overflow_days`（ISO 日期 `YYYY-MM-DD`）與 `overflow_count`。
- **C1 門檻清單與 D14 無法偵測邊界**：
  - `gates` 清單沿用 C1 形狀（`name`、`threshold`、`observed`、`status`、`detail`），包含 `shadow_overflow_days`、`shadow_corrupt_lines`、`shadow_unmatched_begins` 三項檢查；任一項 `> 0` 時 `loss_detected` 為 `True`。
  - `UNDETECTABLE_BOUNDARIES` 固定列出對齊 `docs/hosts/claude-code-and-codex.md` D14 之三項邊界（連 `begin` 都未寫成的呼叫、因 14 天 retention 刪除的檔案、不得將紀錄數當成 hook 呼叫總數），並於測試檔內以獨立硬寫之 `EXPECTED_D14_UNDETECTABLE_BOUNDARIES` 精確鎖定 JSON 與 Markdown 輸出。
- **r2 修正摘要（對應 `audit-m3-r1.md` B1 與 S1）**：
  - **[B1] 獨立鎖定 D14 無法偵測邊界**：移除 `tests/evalkit/test_shadow.py` 對實作常數 `UNDETECTABLE_BOUNDARIES` 的匯入，改以獨立硬寫之 `EXPECTED_D14_UNDETECTABLE_BOUNDARIES` 精確比對 `report.undetectable_boundaries`、`report.to_dict()["undetectable_boundaries"]`、JSON 序列化結果及 `render_shadow_markdown(report)` 的 D14 段落，並於空目錄測試同步核對獨立預期值。
  - **[S1] `invocation_id` 型別驗證與安全略過**：在 `src/agent_context/evalkit/shadow.py` 的 `_read_records` 拒收非 `None` 且非 `str` 之 `invocation_id`（如 `dict`、`list`、`int`），計入 `corrupt_lines` 並安全略過；另以 `_valid_invocation_id` 確保跨檔配對僅使用非空 `str`，並於 `tests/evalkit/test_shadow.py` 補齊 `{}`、`[]`、`123` 與 `""` 測試。
- **負例審查匯出與私密寫檔（`0o600`）**：
  - `export_negative_candidates(shadow_dir, out_path)` 匯出非略過且非 `would_notify` 的評估 `decision` 紀錄；僅於來源紀錄已含 `prompt_text` 時才輸出該欄位，否則不輸出。
  - 使用 `os.open(..., 0o600)` 與 `os.chmod(..., 0o600)` 確保負例匯出檔及 CLI `--out` 檔案權限嚴格為 `0o600`。
- **CLI 結束碼**：`scripts/shadow_report.py` 支援 `--shadow-dir`、`--format json|md`、`--out`、`--export-negatives`、`--fail-on-loss`；成功回傳 `0`、錯誤回傳 `1`、偵測到任一可偵測遺失且帶 `--fail-on-loss` 回傳 `2`。

## 2. 修改／新增檔案清單

- `src/agent_context/evalkit/shadow.py`（新增）
- `scripts/shadow_report.py`（新增）
- `tests/evalkit/test_shadow.py`（新增）
- `tests/evalkit/test_shadow_report_cli.py`（新增）

## 3. 環境準備時間與已驗證／未驗證

- **環境準備時間**：`.venv` 已預先存在（Python 3.13.15），以 `pytest tests/hooks/test_shadowlog.py -q -W error` 驗證環境耗時 `6.39s`（未重建 `.venv`）。
- **已驗證**（r2 受測 SHA：`fd8267f7e2ec624493e0fc6939f1951d7f1b600b`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_shadow.py tests/evalkit/test_shadow_report_cli.py tests/hooks/test_shadowlog.py tests/hooks/test_hook_import_weight.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3-r2.xml` → `36 passed in 1.60s`（exit code `0`）
- **前輪已驗證**（r1 受測 SHA：`f7bf44ee7a6e7021176d05c5d757d5654d9d1a37`）：
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit/test_shadow.py tests/evalkit/test_shadow_report_cli.py tests/hooks/test_shadowlog.py tests/hooks/test_hook_import_weight.py -q -W error --junitxml=/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3.xml` → `35 passed in 1.56s`（exit code `0`）
  - `PYTHONPATH=src .venv/bin/python -m pytest tests/evalkit -q -W error` → `71 passed in 17.48s`（exit code `0`）
- **未驗證**：
  - 真實 host（Claude Code / Codex）產生之 shadow log 現場資料（不在 M3 範圍內）。
  - Python 3.14 虛擬環境回歸（M3 worktree 僅配備 Python 3.13.15 `.venv`）。

## 4. 驗收證據檔案與 SHA-256

- **r2 驗收證據**（受測 SHA：`fd8267f7e2ec624493e0fc6939f1951d7f1b600b`）：
  - 原始測試紀錄：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3-r2.log`
    - SHA-256：`9c31bc94e2b3b15128735e6267e32a3993f3fbe0b455dea289af847361e5abb8`
  - JUnit XML：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3-r2.xml`
    - SHA-256：`b309846f398c538d6e083e16208f7eeea6f6d58afa39d587445c38609bc9ccd4`
- **r1 驗收證據**（受測 SHA：`f7bf44ee7a6e7021176d05c5d757d5654d9d1a37`）：
  - 原始測試紀錄：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3.log`
    - SHA-256：`5a92ac9290967e0f372914ae1558ca7ee6b05c7599c9d9a34c32f8e3bc63077f`
  - JUnit XML：`/Users/eason/playground/project/agent-context-mcp-server-records/plan4-plan5-mvp/evidence/p3/pytest-m3.xml`
    - SHA-256：`41ae41e3a302d546679a564205a1339f0719dc844cb3d4fa3a359c1d88f553e5`

## 5. 下一步

1. 由整合者呼叫 Codex 對 `feat/plan4-plan5-mvp-p3-shadow-report`（`fd8267f7e2ec624493e0fc6939f1951d7f1b600b`）執行 M3 r2 唯讀複審。
2. 審查通過後依 `git-branch-workflow` 4.5 將 M3 squash 合併進整合分支 `feat/plan4-plan5-mvp`。
