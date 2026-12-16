# 完整驗收（--run）

## 結論與執行資訊

結論：通過

- 必驗案例 7 個（規格共 7 個案例，核准例外 0 個）：通過 7 個、未通過 0 個
- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -p no:cacheprovider tests/ownership/test_slug_scandir.py tests/ownership/test_resolver.py tests/query/test_get.py tests/hooks/test_prompt.py tests/evalkit/test_shadow_report_cli.py tests/evalkit/test_calibration_diag.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-17T01:47:48.991+08:00
- 結束：2026-12-17T01:48:10.949+08:00
- 測試指令結束碼：0
- HEAD：db49fd5cda8237b8d3428fe1f21ad0fd4c6b797a
- 規格：docs/acceptance/p3-p5-token-reliability.md
- 規格雜湊：570cfae625cce81ec3557b0ed217cdf75f942540
- 核准紀錄版本：v2
- Python 版本：3.14.10
- 作業系統：Darwin
- ac_trace.py 路徑：/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py
- ac_trace.py 內容雜湊：2387219ccdf6e7a71a1372792325d8b18cc9857d
- ac_trace.py 所在 commit：04fd1fff5ace559cb26f6e94331cff7fad2c0745
- ac_trace.py 位於受測工作目錄之外：是
- 執行型態：事後回放
- 執行目錄：/Users/eason/playground/project/agent-context-mcp-server/.scratch/ac-runs/f2b90338

## 未通過案例

- 無

## 核准例外

- 無

## 逐案例證據表

實際資料模式只是測試自己宣告的內容，宣告與程式碼是否一致需由審查核對。

### 紅燈證據綁定

- 紅燈 commit 58653da78dc86710d1aaf9cfc638f14a54bd9455 不是 HEAD 的祖先；經 squash commit 8a67cda248d685936506d0d44b41ba85d593149d（Phase p3-p5-token-reliability-p1、Reviewed-SHA 9e25692b3aa13310c691c075a086b0118cfa0713）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 28fb73e27b36747f27cef0aa257c12e8e65b3214 不是 HEAD 的祖先；經 squash commit 9787467175417b9df93a4e675e4170b6397cfc51（Phase p3-p5-token-reliability-p2、Reviewed-SHA ed537d33748865e7b35462c0e1b522c1f65df7fa）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 3ee400d7284a9297cf313056871ab3285e8aceba 不是 HEAD 的祖先；經 squash commit 0430319f4846a66be2f84ac5b06a48dc8c78acc4（Phase p3-p5-token-reliability-p3、Reviewed-SHA 7447b201faea743536bd87aee751a4dd802bad8f）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 8160eba85c1257747072d639565f54d707212474 不是 HEAD 的祖先；經 squash commit 1be61e2a605eda95469226b069c6b411ca155525（Phase p3-p5-token-reliability-p4、Reviewed-SHA c83405cece40398e057b9cf986c9ac6621c6584a）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 78cc5b504c15a2135a1befcea924590f697b995b 不是 HEAD 的祖先；經 squash commit e287eedca28cf2b6da411df19d3f6e65cc119200（Phase p3-p5-token-reliability-p5、Reviewed-SHA 4dc41863591bfddf038fb7168d668da46139e718）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同
- 紅燈 commit 25e40862ab9d60ab30747a8e312cf01bcb2e4d13 不是 HEAD 的祖先；經 squash commit 4a70f7fecd47ff1863dec9cf6ecb058ff9c96af1（Phase p3-p5-token-reliability-p6、Reviewed-SHA 86bb425f7d119f3f516c5196debae22e9c8661a2）追溯，測試檔在 Reviewed-SHA 與 HEAD 相同

### 以 fake 通過

- ACP35_S01_1｜通過｜預期：`_descendant_dirs` 期間 `Path.iterdir` 呼叫次數為 `0`、同時開啟之 `ScandirIterator` 深度上限為 `1`（先 `close` 後遞迴）；`FileNotFoundError` 靜默忽略、符號連結跳過、權限與 `stat` `OSError` 均記入 `SlugIndexError` 且 `plan_run.ownership_complete` 為 `False`，有效目錄之 `dirs_by_slug` 排序與指紋完全正確｜關鍵斷言：tests/ownership/test_slug_scandir.py:256 # AC-ASSERT: ACP35_S01_1 _descendant_dirs uses os.scandir without Path.iterdir, closes iterator before recursion, and preserves error semantics｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p1.md｜紅燈 commit 58653da78dc86710d1aaf9cfc638f14a54bd9455｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.ownership.test_slug_scandir::test_ACP35_S01_1_scandir_closes_iterator_before_recursion_skips_path_iterdir_and_preserves_error_semantics｜｜assert 9 == 0
    - 測試 tests.ownership.test_slug_scandir::test_ACP35_S01_1_scandir_closes_iterator_before_recursion_skips_path_iterdir_and_preserves_error_semantics｜tests/ownership/test_slug_scandir.py:147｜通過｜資料模式：fake
- ACP35_S02_1｜通過｜預期：多層目錄實際產生平行執行（同時活躍 worker 數 `>= 2` 且 `<= 3`）、解析之 `project_ids` 與 `trusted=True` 與循序結果完全相等、函式返回時無殘留 worker 執行緒；單層目錄（`len(dirs) <= 1`）不建立 `ThreadPoolExecutor`；別名查表不增加額外 `canonical_path` 呼叫｜關鍵斷言：tests/ownership/test_resolver.py:960 # AC-ASSERT: ACP35_S02_1 multi-ancestor session_context runs 2..3 concurrent workers, leaves no orphan threads, and skips pool for <=1 dir｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p2.md｜紅燈 commit 28fb73e27b36747f27cef0aa257c12e8e65b3214｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.ownership.test_resolver::test_ACP35_S02_1_session_context_resolves_ancestors_in_parallel_up_to_three_workers_and_skips_pool_on_single_dir｜｜assert 2 <= 1
    - 測試 tests.ownership.test_resolver::test_ACP35_S02_1_session_context_resolves_ancestors_in_parallel_up_to_three_workers_and_skips_pool_on_single_dir｜tests/ownership/test_resolver.py:900｜通過｜資料模式：fake
- ACP35_S02_2｜通過｜預期：`session_context` 等待所有已派發 worker 收斂結束後整組撤銷信任，回傳 `trusted` 為 `False`、`project_ids` 嚴格為空 `frozenset()`（零部分專案殘留）且 `error` 非空｜關鍵斷言：tests/ownership/test_resolver.py:1085 # AC-ASSERT: ACP35_S02_2 concurrent ancestor OSError converges all workers and fails closed with empty project_ids and trusted=False｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p2.md｜紅燈 commit 28fb73e27b36747f27cef0aa257c12e8e65b3214｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.ownership.test_resolver::test_ACP35_S02_2_parallel_session_context_fails_closed_across_concurrent_ancestor_error｜｜assert False is True
    - 測試 tests.ownership.test_resolver::test_ACP35_S02_2_parallel_session_context_fails_closed_across_concurrent_ancestor_error｜tests/ownership/test_resolver.py:1018｜通過｜資料模式：fake
- ACP35_S03_1｜通過｜預期：`SCHEMA_VERSION` 維持 `1`；跨專案、`excluded`、`manual-only`（`auto` 模式）、不存在文件與「同組另有可見複本但所請複本本身跨範圍」均由第一步主鍵查詢直接攔截並回傳逐字相同之 `not_found`（不執行全表視窗排序）；可見之非代表複本單次同組查詢即回 `not_representative` 指向代表文件；代表文件回傳正確內容與可見同組 `duplicate_count`｜關鍵斷言：tests/query/test_get.py:547 # AC-ASSERT: ACP35_S03_1 run_get checks PK visibility without window CTE on not_found and restricts representative ranking to target content_group_id｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p3.md｜紅燈 commit 3ee400d7284a9297cf313056871ab3285e8aceba｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.query.test_get::test_ACP35_S03_1_run_get_checks_primary_key_visibility_first_and_scopes_group_ranking_to_single_content_group｜｜AssertionError: ["WITH eligible AS ( SELECT d.source_root_id, d.relative_path, d.canonical_path, d.source_kind, d.content_group_id,...FROM eligible e ) SELECT *…
    - 測試 tests.query.test_get::test_ACP35_S03_1_run_get_checks_primary_key_visibility_first_and_scopes_group_ranking_to_single_content_group｜tests/query/test_get.py:513｜通過｜資料模式：fake
- ACP35_S04_1｜通過｜預期：一般 20 筆候選（含真實長路徑）單筆 JSONL `<= 8192` bytes（`SHADOW_RECORD_MAX_BYTES = 8192`）且 `truncated` 為 `False`；入選候選完整原樣保留 7 項特徵 `{raw, normalized, weight}` 之 `score_breakdown`，未入選候選保留 `source_root_id`、`relative_path`、`accepted=False`、`reject_reason` 與精簡 `score`/`coverage`（不含嵌套 `score_breakdown`）；頂層含裁切前 `candidate_total`、`accepted_sources`、`rejection_reasons` 且在超長 `prompt_text` 觸發 `truncated=True` 後仍完整保留；非 `clean` 狀態維持 `would_notify=True` 且不執行搜尋｜關鍵斷言：tests/hooks/test_prompt.py:661 # AC-ASSERT: ACP35_S04_1 20-candidate shadow decision stays <= 8192 bytes with untouched accepted 7-feature score_breakdown, slimmed rejected candidates, and pre-truncation top-level stats｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p4.md｜紅燈 commit 8160eba85c1257747072d639565f54d707212474｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats｜｜assert True is False
    - 測試 tests.hooks.test_prompt::test_ACP35_S04_1_shadow_decision_slims_rejected_candidates_fits_20_candidates_and_preserves_pre_truncation_stats｜tests/hooks/test_prompt.py:604｜通過｜資料模式：fake
- ACP35_S04_2｜通過｜預期：匯出檔案權限為 `0600`、預設不含 `prompt_text`，每筆匯出列皆含布林 `truncated` 欄位（舊格式安全回退 `False`）；`analyze_shadow_dir` 與 `shadow_report.py --format json` 即使面對尾端候選被裁切的紀錄仍能精確還原全部 `rejection_reasons` 與 `accepted_sources` 計數，並輸出 `would_notify` 各 `observed_state` 分佈｜關鍵斷言：tests/evalkit/test_shadow_report_cli.py:364 # AC-ASSERT: ACP35_S04_2 負例匯出權限 0600、預設不含 prompt_text、每筆含布林 truncated（舊格式回退 False）｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p5.md｜紅燈 commit 78cc5b504c15a2135a1befcea924590f697b995b｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats｜｜assert False + where False = all(<generator object test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_sta…
    - 測試 tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats｜tests/evalkit/test_shadow_report_cli.py:143｜通過｜資料模式：fake
- ACP35_S05_1｜通過｜預期：預設僅分析 `calibration` 並以 `mode=ro&immutable=1`、`PRAGMA query_only=ON` 唯讀執行成功（exit `0`），報告含漏失正例之 `coverage` 分母／CJK 切詞明細與 §8.6 啟用缺口且不含任何本機絕對路徑，雙次重播除時間戳外完全一致；`--out` 落於 `--frozen` 內或對 `holdout` 掃描門檻皆回傳非 `0` 退出碼且不產生非法輸出；執行前後凍結集全部檔案 SHA-256 與 `0700`/`0600` 權限完全不變｜關鍵斷言：tests/evalkit/test_calibration_diag.py:163 # AC-ASSERT: ACP35_S05_1 calibration_autohint_diag runs read-only on calibration, diagnoses coverage/CJK misses and 8.6 gaps without leaking paths or corpus text, and rejects frozen writes or holdout sweeps｜紅燈證據：/Users/eason/.gemini/antigravity-cli/brain/66be624c-047a-4f56-b057-d3fa2b1f3757/scratch/tw-p3-p5-token-reliability/red-p6.md｜紅燈 commit 25e40862ab9d60ab30747a8e312cf01bcb2e4d13｜規格雜湊 570cfae625cce81ec3557b0ed217cdf75f942540｜規格資料計畫：fake｜實際資料模式：fake
    - 紅燈失敗訊息：tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses｜｜AssertionError: diag CLI run 1 failed: /Users/eason/.cache/agent-context-py314-venv/bin/python: can't open file '/Users/eason/.gemini/antigravity-cli/brain/66be…
    - 測試 tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses｜tests/evalkit/test_calibration_diag.py:77｜通過｜資料模式：fake

### 以 sandbox／real 通過

- 無

### 未通過或核准例外（不計入通過）

- 無

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
