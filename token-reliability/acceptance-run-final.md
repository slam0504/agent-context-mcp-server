# 完整驗收（--run）

## 結論與執行資訊

結論：通過

- 必驗案例 10 個（規格共 10 個案例，核准例外 0 個）：通過 10 個、未通過 0 個
- 指令：PATH=/opt/homebrew/Caskroom/codex/0.174.0/codex-path:/opt/homebrew/bin:/usr/bin:/bin PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/query/test_parser.py tests/query/test_get.py tests/query/test_search.py tests/query/test_integrity.py tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_states.py tests/test_mcp_server.py tests/evalkit/test_replay_token_eval.py -q -W error --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T19:34:45.630+08:00
- 結束：2026-12-16T19:36:32.486+08:00
- 測試指令結束碼：0
- HEAD：c65080ea6c182a013eaa0fd92dce557056c2ed4b
- 規格：docs/acceptance/token-reliability.md
- 規格雜湊：7d81752d237a998525f92bb542ff0a18505570ed
- 核准紀錄版本：v1
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：2387219ccdf6e7a71a1372792325d8b18cc9857d
- ac_trace.py 所在 commit：04fd1fff5ace559cb26f6e94331cff7fad2c0745
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/playground/project/agent-context-mcp-server/.scratch/ac-runs/a8f2cc04

## 未通過案例

- 無

## 核准例外

- 無

## 逐案例證據表

實際資料模式只是測試自己宣告的內容，宣告與程式碼是否一致需由審查核對。

### 紅燈證據綁定

- 紅燈 commit 4ea87891a1ab0a9b52efae5881b2bef95b38d655 不是 HEAD 的祖先；經 squash commit 5bbaf9bd3644e4fe2ac60d2915e4086831b270a3（Phase token-reliability-p1、Reviewed-SHA 48e8b2190c8f9335110c0d5ff62dd2bf4370e90f）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0 不是 HEAD 的祖先；經 squash commit 23fc48ce304b82b3746d4607c514c9997c127ce2（Phase token-reliability-p2、Reviewed-SHA 36d1270bdaea9f6124d326329e3c9a492bfb8835）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0 不是 HEAD 的祖先；經 squash commit 23fc48ce304b82b3746d4607c514c9997c127ce2（Phase token-reliability-p2、Reviewed-SHA 36d1270bdaea9f6124d326329e3c9a492bfb8835）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0 不是 HEAD 的祖先；經 squash commit 23fc48ce304b82b3746d4607c514c9997c127ce2（Phase token-reliability-p2、Reviewed-SHA 36d1270bdaea9f6124d326329e3c9a492bfb8835）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 6c1a477bfea8118495dcbfa7da4eeb6f50571dc5 不是 HEAD 的祖先；經 squash commit b057613fda4d62c3752d05531aca5fe86b874e97（Phase token-reliability-p3、Reviewed-SHA 252d68456ba42dc1d1ed8088826ebbcae46900e9）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 6c1a477bfea8118495dcbfa7da4eeb6f50571dc5 不是 HEAD 的祖先；經 squash commit b057613fda4d62c3752d05531aca5fe86b874e97（Phase token-reliability-p3、Reviewed-SHA 252d68456ba42dc1d1ed8088826ebbcae46900e9）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 866b7667754a1dee4555b38de41a8e3e3a6204cd 不是 HEAD 的祖先；經 squash commit 6cf83204210492fe68071573400b1b420944fb6b（Phase token-reliability-p4、Reviewed-SHA b5d89fc6dc5d51de27a579e71af2e2a2e14f0b1c）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 01c08c3da55190192434f5ea667629106334083f 不是 HEAD 的祖先；經 squash commit b2df880742f19b1cd468ba928bab315f1edc0f57（Phase token-reliability-p5、Reviewed-SHA 806d3f775e58c7f39783fc1097b67a4e30dabf69）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同

### 以 fake 通過

- ACTR_S01_1｜通過｜預期：16 個雙字母短詞不會擠掉 `memory`，`fts_match` 包含 `"memory"`，`fragments_truncated` 為 `False`，`PARSER_VERSION` 為 `"p2"` 且 `ranker_version` 反映新解析器版本雜湊｜關鍵斷言：tests/query/test_parser.py:123 # AC-ASSERT: ACTR_S01_1 16 leading skipped short ASCII tokens do not evict searchable token memory and PARSER_VERSION is p2｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p1.md｜紅燈 commit 4ea87891a1ab0a9b52efae5881b2bef95b38d655｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version｜｜AssertionError: assert 'memory' in ((None or '')) + where None = ParsedQuery(normalized='aa ab ac ad ae af ag ah ai aj ak al am an ao ap memory', fragments=(Fra…
    - 測試 tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version｜tests/query/test_parser.py:112｜通過｜資料模式：fake
- ACTR_S01_2｜通過｜預期：超過 16 個有效詞時保留前 16 個有效詞且 `fragments_truncated` 為 `True`；超過 1000 字元時 `truncated` 為 `True`；全短詞時 `searchable_count` 為 `0` 且 `fts_match` 為 `None`；三大上限常數維持不變｜關鍵斷言：tests/query/test_parser.py:155 # AC-ASSERT: ACTR_S01_2 fragments_truncated, truncated, searchable_count, and parser cap constants match boundary spec｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p1.md｜紅燈 commit 4ea87891a1ab0a9b52efae5881b2bef95b38d655｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags｜｜AssertionError: assert None is True + where None = getattr(ParsedQuery(normalized='term00 term01 term02 term03 term04 term05 term06 term07 term08 term09 term10 …
    - 測試 tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags｜tests/query/test_parser.py:146｜通過｜資料模式：fake
- ACTR_S02_1｜通過｜預期：`truncated` 為 `True`；僅含首行 20 字無換行時回傳 `Segment.end_line == 15` 且 `covered_range == (15, 15)`；尾端恰為 `\n` 時不虛報下一行行號｜關鍵斷言：tests/query/test_get.py:354 # AC-ASSERT: ACTR_S02_1 partial first-line truncation reports Segment.end_line == 15 and covered_range == (15, 15)｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p2.md｜紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range｜｜AssertionError: assert 24 == 15 + where 24 = Segment(ordinal=1, start_line=15, end_line=24, heading_path=['Preface heading', 'Section fifteen heading over twent…
    - 測試 tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range｜tests/query/test_get.py:328｜通過｜資料模式：fake
- ACTR_S02_2｜通過｜預期：`SearchResponse.query_status` 分別為 `"no_searchable_terms"`、`"truncated"`、`"no_match"` 與 `"ok"`，且全短詞查詢於 `run_search` 對 SQLite 執行 `0` 次 SQL｜關鍵斷言：tests/query/test_search.py:508 # AC-ASSERT: ACTR_S02_2 query_status distinguishes no_searchable_terms (0 SQL), truncated, no_match, and ok｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p2.md｜紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped｜｜AttributeError: 'SearchResponse' object has no attribute 'query_status'
    - 測試 tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped｜tests/query/test_search.py:494｜通過｜資料模式：fake
- ACTR_S02_3｜通過｜預期：無專案範圍僅計入全域來源錯誤數；專案 alpha 範圍僅計入全域與 alpha 錯誤數（完全不含 beta 計數）；回傳結構僅含 `incomplete`、`count`、`by_kind`，不含任何檔名或路徑｜關鍵斷言：tests/query/test_integrity.py:150 # AC-ASSERT: ACTR_S02_3 ingest_integrity counts only caller-visible non-excluded errors without leaking paths｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p2.md｜紅燈 commit d6f111091f98ff5fa04dbea884ffb33edaab8eb0｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak｜｜ModuleNotFoundError: No module named 'agent_context.query.integrity'
    - 測試 tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak｜tests/query/test_integrity.py:46｜通過｜資料模式：fake
- ACTR_S03_1｜通過｜預期：兩者退出碼皆為 `0`、`state` 為 `"clean"`；`--json` 的 `ingest_errors` 與文字輸出皆明確列出錯誤總數、`by_kind` 統計及各筆 `source_root_id`、`relative_path`、`error_kind`、`message`，且 `render_text`/`render_json` 無尾端多餘換行｜關鍵斷言：tests/runtime/test_doctor_cli.py:228 # AC-ASSERT: ACTR_S03_1 doctor json and text expose ingest_errors summary and details while keeping state clean and exit 0｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p3.md｜紅燈 commit 6c1a477bfea8118495dcbfa7da4eeb6f50571dc5｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean｜｜AssertionError: assert 'ingest_errors' in {'db_path': '/private/var/folders/g7/mwrh_j4n30b_xvx_dn62ydw80000gn/T/pytest-of-eason/pytest-727/test_ACTR_S03_1_docto…
    - 測試 tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean｜tests/runtime/test_doctor_cli.py:210｜通過｜資料模式：fake
- ACTR_S03_2｜通過｜預期：不拋出未處理例外，`report.ingest_errors` 為空預設結構，且 `state`、`reason` 與退出碼（`1`）維持既有規格行為｜關鍵斷言：tests/runtime/test_doctor_states.py:591 # AC-ASSERT: ACTR_S03_2 doctor.collect safely falls back to empty ingest_errors on missing, incompatible, or damaged DB｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p3.md｜紅燈 commit 6c1a477bfea8118495dcbfa7da4eeb6f50571dc5｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table｜｜AssertionError: DoctorReport must expose ingest_errors assert False + where False = hasattr(DoctorReport(generated_at=datetime.datetime(2026, 10, 8, 0, 0, tzinf…
    - 測試 tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table｜tests/runtime/test_doctor_states.py:563｜通過｜資料模式：fake
- ACTR_S04_1｜通過｜預期：回應文字為 `separators=(",", ":")` 緊湊 JSON 且 `json.loads` 結構等價；`limit` schema 預設仍為 `10`；`compact=False` 每筆結果欄位集合嚴格等於 `_RESULT_FIELDS`（與 `contract.HIT_FIELDS` 全等），`compact=True` 僅移除 `score_breakdown` 並保留其餘全部可追溯欄位與 7 鍵 `freshness`｜關鍵斷言：tests/test_mcp_server.py:907 # AC-ASSERT: ACTR_S04_1 default search_context, compact=False, and get_context emit compact JSON and lock contract fields｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p4.md｜紅燈 commit 866b7667754a1dee4555b38de41a8e3e3a6204cd｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract｜｜AssertionError: assert 'compact' in {'query': {'title': 'Query', 'type': 'string'}, 'scope': {'default': 'default', 'enum': ['default', 'all'], 'title': '...tit…
    - 測試 tests.test_mcp_server::test_ACTR_S04_1_compact_json_optional_compact_mode_and_locked_three_party_contract｜tests/test_mcp_server.py:868｜通過｜資料模式：fake
- ACTR_S04_2｜通過｜預期：`search_context` 頂層含 `query_status` 與僅計可見範圍之 `ingest_integrity`；同時傳 `cwd` 與 `project` 回 `conflicting_project_arguments`；不可信 `cwd` 回 `trusted=False` 且僅搜 `global`；`get_context` 對跨專案、`excluded`、超限未收錄與不存在文件回傳完全一致的 `not_found` 且零本機絕對路徑外洩；工具描述含範圍規則與 `limit=5` 按行號取文協定｜關鍵斷言：tests/test_mcp_server.py:1155 # AC-ASSERT: ACTR_S04_2 search_context and get_context descriptions advertise range, protocol, and freshness rules｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p4.md｜紅燈 commit 866b7667754a1dee4555b38de41a8e3e3a6204cd｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions｜｜AssertionError: project_context assert 'project_context' in 'Search the agent-context index (manual mode). Pass cwd (absolute path) or project, not both; with n…
    - 測試 tests.test_mcp_server::test_ACTR_S04_2_mcp_query_status_scoped_integrity_scope_guards_not_found_and_descriptions｜tests/test_mcp_server.py:943｜通過｜資料模式：fake
- ACTR_S05_1｜通過｜預期：腳本以 `mode=ro&immutable=1` 唯讀執行成功（exit `0`），報告載明 `limit=5`＋按命中行號取文 `0` 截斷、`compact=True` 較預設全文取文字元／token 下降，重複執行結果一致，且凍結資料集全部檔案 SHA-256 與權限在執行前後完全不變｜關鍵斷言：tests/evalkit/test_replay_token_eval.py:165 # AC-ASSERT: ACTR_S05_1 replay CLI executes cleanly twice in read-only immutable mode｜紅燈證據：/Users/eason/playground/project/agent-context-mcp-server-records/token-reliability/red-p5.md｜紅燈 commit 01c08c3da55190192434f5ea667629106334083f｜規格雜湊 7d81752d237a998525f92bb542ff0a18505570ed｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.evalkit.test_replay_token_eval::test_ACTR_S05_1_readonly_immutable_replay_cli_verifies_zero_truncation_savings_and_frozen_hashes｜｜AssertionError: replay CLI run 1 failed: /Users/eason/.cache/agent-context-py314-venv/bin/python: can't open file '/Users/eason/.gemini/antigravity-cli/brain/66…
    - 測試 tests.evalkit.test_replay_token_eval::test_ACTR_S05_1_readonly_immutable_replay_cli_verifies_zero_truncation_savings_and_frozen_hashes｜tests/evalkit/test_replay_token_eval.py:108｜通過｜資料模式：fake

### 以 sandbox／real 通過

- 無

### 未通過或核准例外（不計入通過）

- 無

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
