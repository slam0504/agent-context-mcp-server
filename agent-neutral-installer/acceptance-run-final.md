# 完整驗收（--run）

## 結論與執行資訊

結論：不通過

- 必驗案例 19 個（規格共 19 個案例，核准例外 0 個）：通過 19 個、未通過 0 個
- 指令：PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer*.py tests/test_plan5_docs.py tests/config/test_shipped_config.py tests/query/test_workflow_contract_doc.py tests/scripts/test_apply_claude_hooks.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-13T15:23:36.646+08:00
- 結束：2026-12-13T15:27:34.900+08:00
- 測試指令結束碼：0
- HEAD：8133da9834ed1ec781cd3a46d4ed655de4f4c2d5
- 規格：docs/acceptance/agent-neutral-installer.md
- 規格雜湊：bae1b52696b7c8be92ad3451743eed498d2c1195
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：e51f3325bf662f9a2199145ea9eca1ab5c89b46d
- ac_trace.py 所在 commit：cf3a6bcb520460225ff2e2b77af18ead21ba0102
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/playground/project/agent-context-mcp-server/.scratch/ac-runs/2cd5ad43

## 未通過案例

- ACINS_S01_1：紅燈證據 無法追溯到紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471：紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S01_2：紅燈證據 無法追溯到紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471：紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S01_3：紅燈證據 無法追溯到紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471：紅燈 commit 27760be1390fda446ddfa24cf715594b9b3af471 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S02_1：紅燈證據 無法追溯到紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399：紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S02_2：紅燈證據 無法追溯到紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399：紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S02_3：紅燈證據 無法追溯到紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399：紅燈 commit 7847c84231b201baf22de53e52cddea8d963e399 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S02_4：紅燈證據 無法追溯到紅燈 commit cb92ebd7ecf83712239378bc486a7593c28acc4f：紅燈 commit cb92ebd7ecf83712239378bc486a7593c28acc4f 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S03_1：紅燈證據 無法追溯到紅燈 commit bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c：紅燈 commit bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S03_2：紅燈證據 無法追溯到紅燈 commit bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c：紅燈 commit bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S04_1：紅燈證據 無法追溯到紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0：紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S04_2：紅燈證據 無法追溯到紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0：紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S04_3：紅燈證據 無法追溯到紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0：紅燈 commit 90d8e9f7877eabe17f0e364048abf802ce474ab0 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S05_1：紅燈證據 無法追溯到紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6：紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S05_2：紅燈證據 無法追溯到紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6：紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S05_3：紅燈證據 無法追溯到紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6：紅燈 commit b8ae1cacdc75e319ced141b341e963215c1d12d6 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S06_1：紅燈證據 無法追溯到紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4：紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S06_2：紅燈證據 無法追溯到紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4：紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S06_3：紅燈證據 無法追溯到紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4：紅燈 commit b94efdd932c62c2c0d0fb5f91a2f311c711b23b4 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯
- ACINS_S07_1：紅燈證據 無法追溯到紅燈 commit bdfa61232e92607053d1338197dfbcc42099ca42：紅燈 commit bdfa61232e92607053d1338197dfbcc42099ca42 的有效 trailer 段沒有唯一且非空的 Phase，不能追溯

## 核准例外

- 無

## 逐案例證據表

實際資料模式只是測試自己宣告的內容，宣告與程式碼是否一致需由審查核對。

### 以 fake 通過

- ACINS_S01_1｜通過｜預期：三者皆可列舉，回傳正確 label、cli_bin、mcp_config_relpath、mcp_config_format、hooks_support 與 source_kinds，且全部 `.sh` 通過 `bash -n` 與禁用語法檢查｜關鍵斷言：tests/test_installer_registry.py:33 # AC-ASSERT: ACINS_S01_1 all built-in shell files exist, pass bash -n, and avoid Bash 4+ syntax｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_registry::test_ACINS_S01_1_builtin_adapters_and_bash32_compat｜tests/test_installer_registry.py:17｜通過｜資料模式：來源未確認
- ACINS_S01_2｜通過｜預期：未修改任何核心腳本即可列舉並載入 `custom` adapter 之契約欄位｜關鍵斷言：tests/test_installer_registry.py:119 # AC-ASSERT: ACINS_S01_2 custom adapter in AC_AGENTS_DIR is discovered and loaded without modifying core｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_registry::test_ACINS_S01_2_custom_adapter_via_ac_agents_dir｜tests/test_installer_registry.py:79｜通過｜資料模式：來源未確認
- ACINS_S01_3｜通過｜預期：回傳非 0 退出碼並於 stderr 指出缺少的函式名稱｜關鍵斷言：tests/test_installer_registry.py:164 # AC-ASSERT: ACINS_S01_3 missing agent_broken_source_kinds fails non-zero and names the missing function｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_registry::test_ACINS_S01_3_missing_contract_function_fails_loudly｜tests/test_installer_registry.py:128｜通過｜資料模式：來源未確認
- ACINS_S02_1｜通過｜預期：寫入 `mcpServers.agent-context`（含顯式 `--config-dir` 與 `--local-config`，不含 `--trust-process-cwd-for` 與 `rebuild`/`reconcile`/`index`/`worker`），保留其他既有 server，第二次執行回報 `unchanged` 且位元組不變｜關鍵斷言：tests/test_installer_mcp_config.py:106 # AC-ASSERT: ACINS_S02_1 missing JSON config reports config-absent without creating files｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_mcp_config::test_ACINS_S02_1_json_apply_preserves_servers_and_is_idempotent｜tests/test_installer_mcp_config.py:85｜通過｜資料模式：來源未確認
- ACINS_S02_2｜通過｜預期：寫入 `[mcp_servers.agent-context]`（含顯式 `--config-dir` 與 `--local-config`，不含 `--trust-process-cwd-for` 與可寫子命令），保留其他既有設定與表格，第二次執行回報 `unchanged`｜關鍵斷言：tests/test_installer_mcp_config.py:234 # AC-ASSERT: ACINS_S02_2 TOML apply registers [mcp_servers.agent-context] while preserving existing content｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_mcp_config::test_ACINS_S02_2_toml_apply_preserves_tables_comments_and_is_idempotent｜tests/test_installer_mcp_config.py:177｜通過｜資料模式：來源未確認
- ACINS_S02_3｜通過｜預期：未帶 `--backup` 時回傳退出碼 `4` 且原檔位元組完全不變；帶 `--backup` 時建立備份檔並原子寫入新設定｜關鍵斷言：tests/test_installer_mcp_config.py:317 # AC-ASSERT: ACINS_S02_3 JSON conflict without --backup exits 4 with zero writes and no backup｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_mcp_config::test_ACINS_S02_3_conflict_fail_closed_and_backup_override｜tests/test_installer_mcp_config.py:269｜通過｜資料模式：來源未確認
- ACINS_S02_4｜通過｜預期：預檢 fail-closed 回傳非 0，所有目標設定檔皆維持原狀（零寫入）｜關鍵斷言：tests/test_installer_mcp_wrapper.py:111 # AC-ASSERT: ACINS_S02_4 corrupt JSON aborts preflight with rc 3 and leaves all agent files untouched｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_mcp_wrapper::test_ACINS_S02_4_corrupt_files_and_multi_agent_conflict_fail_closed｜tests/test_installer_mcp_wrapper.py:89｜通過｜資料模式：來源未確認
- ACINS_S03_1｜通過｜預期：產出通過 `agent_context.config.loader.load_config` 嚴格驗證，`approved_memory` 恰有一筆 `canonical: true`，未選 Agent 來源非 `required: true`，`auto_hint.mode` 為 `"off"` 且 `log_prompt_text` 為 `false`｜關鍵斷言：tests/test_installer_sources.py:100 # AC-ASSERT: ACINS_S03_1 generator exits 0 and prints created for new file｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_sources::test_ACINS_S03_1_generates_and_validates_sources_local_yaml｜tests/test_installer_sources.py:44｜通過｜資料模式：來源未確認
- ACINS_S03_2｜通過｜預期：未帶 `--backup` 時 fail-closed 回傳非 0 且原檔不變；帶 `--backup` 時保留備份檔並原子更新｜關鍵斷言：tests/test_installer_sources.py:147 # AC-ASSERT: ACINS_S03_2 conflict without --backup fails closed with exit 4 and zero modification｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_sources::test_ACINS_S03_2_conflict_fail_closed_and_backup_overwrite｜tests/test_installer_sources.py:134｜通過｜資料模式：來源未確認
- ACINS_S04_1｜通過｜預期：終端列出可用 Agent 與偵測狀態，依選取完成對應 Agent 的設定與 MCP 註冊，未選 Agent 不產生設定檔｜關鍵斷言：tests/test_installer_e2e.py:231 # AC-ASSERT: ACINS_S04_1 interactive menu lists available agents with CLI detection status and installs selected numbers｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_e2e::test_ACINS_S04_1_interactive_stdin_numbers_and_ids｜tests/test_installer_e2e.py:211｜通過｜資料模式：來源未確認
- ACINS_S04_2｜通過｜預期：`--dry-run` 輸出預覽且零檔案寫入；正式安裝成功且重跑冪等；`--status` 唯讀輸出各 Agent MCP 狀態且不修改檔案｜關鍵斷言：tests/test_installer_e2e.py:332 # AC-ASSERT: ACINS_S04_2 --dry-run previews planned actions and creates zero files or directories｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_e2e::test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status｜tests/test_installer_e2e.py:304｜通過｜資料模式：來源未確認
- ACINS_S04_3｜通過｜預期：回傳非 0 退出碼、於 stderr 說明原因，且隔離 home 前後檔案樹雜湊完全相同（零寫入）｜關鍵斷言：tests/test_installer_e2e.py:483 # AC-ASSERT: ACINS_S04_3 invalid input exits 2 with stderr message and leaves home file tree hashes untouched｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_e2e::test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes｜tests/test_installer_e2e.py:437｜通過｜資料模式：來源未確認
- ACINS_S05_1｜通過｜預期：預檢回傳非 0 並輸出明確的 Python 3.13+ 操作指引，隔離 home 零寫入｜關鍵斷言：tests/test_installer_steps.py:73 # AC-ASSERT: ACINS_S05_1 explicit Python < 3.13 fails with exit 3, actionable 3.13+ stderr, and zero home writes｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_steps::test_ACINS_S05_1_python_version_preflight_fails_below_313｜tests/test_installer_steps.py:59｜通過｜資料模式：來源未確認
- ACINS_S05_2｜通過｜預期：預設流程依序呼叫 venv 建立、pip 安裝含 `[mcp]` 與 `rebuild`；指定既有 Python／跳過旗標時按參數略過對應步驟｜關鍵斷言：tests/test_installer_steps.py:199 # AC-ASSERT: ACINS_S05_2 installer-steps.sh passes bash -n, avoids Bash 4+ syntax, and sources cleanly｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_steps::test_ACINS_S05_2_venv_mcp_install_and_rebuild_steps｜tests/test_installer_steps.py:158｜通過｜資料模式：來源未確認
- ACINS_S05_3｜通過｜預期：選 `claude` 並啟用時安全合併 `PostToolUse` 與 `SessionStart` 至 `settings.json`（保留既有自訂 hooks、`0600` 權限）；僅選 `agy`／`codex` 時自動略過不建檔亦不報錯｜關鍵斷言：tests/test_installer_steps.py:343 # AC-ASSERT: ACINS_S05_3 selecting agy,claude,codex with hooks enabled merges Claude hooks, preserves custom hooks and 0600 mode, and skips agy/codex｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_steps::test_ACINS_S05_3_capability_gated_hooks_application｜tests/test_installer_steps.py:315｜通過｜資料模式：來源未確認
- ACINS_S06_1｜通過｜預期：預設模式僅輸出預覽且前後檔案樹雜湊不變；單獨 `--purge-config` 回傳非 0 且零變更｜關鍵斷言：tests/test_installer_uninstall.py:284 # AC-ASSERT: ACINS_S06_1 default uninstall.sh previews planned removals without modifying any files or directories｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_uninstall::test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes｜tests/test_installer_uninstall.py:265｜通過｜資料模式：來源未確認
- ACINS_S06_2｜通過｜預期：僅移除各 Agent 設定中的 `agent-context` MCP 項目與本安裝器寫入的 Claude hooks，其他 MCP server 與使用者自訂 hooks 完整保留；第二次執行冪等成功｜關鍵斷言：tests/test_installer_uninstall.py:359 # AC-ASSERT: ACINS_S06_2 --yes removes only agent-context MCP entries and installer hooks while preserving other configs and sources.local.yaml｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_uninstall::test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent｜tests/test_installer_uninstall.py:317｜通過｜資料模式：來源未確認
- ACINS_S06_3｜通過｜預期：除移除 MCP 與 hooks 項目外，同步移除本機 `sources.local.yaml`，未波及目錄內其他無關檔案｜關鍵斷言：tests/test_installer_uninstall.py:460 # AC-ASSERT: ACINS_S06_3 --yes --purge-config removes MCP, hooks, and sources.local.yaml while keeping sibling config, memories, and index.db untouched｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_uninstall::test_ACINS_S06_3_yes_purge_config_removes_sources_local_only｜tests/test_installer_uninstall.py:436｜通過｜資料模式：來源未確認
- ACINS_S07_1｜通過｜預期：`sources.local.example.yaml` 通過 `load_config` 且 `auto_hint.mode` 為 `"off"`、`README.md` 與 `docs/hosts/` 記載之旗標與 `install.sh --help`／`uninstall.sh --help` 一致、不含真實家目錄或使用者名稱，且 `test_plan5_docs.py`、`test_shipped_config.py`、`test_workflow_contract_doc.py`、`test_apply_claude_hooks.py` 全數通過｜關鍵斷言：tests/test_installer_docs.py:169 # AC-ASSERT: ACINS_S07_1 sources.local.example.yaml loads via load_config with auto_hint off and agent roots optional｜紅燈證據：無（此案例有測試沒有通過綁定的紅燈報告）｜規格資料計畫：fake｜實際資料模式：來源未確認
    - 測試 tests.test_installer_docs::test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity｜tests/test_installer_docs.py:153｜通過｜資料模式：來源未確認

### 以 sandbox／real 通過

- 無

### 未通過或核准例外（不計入通過）

- 無

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
