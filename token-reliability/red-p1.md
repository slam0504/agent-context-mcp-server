# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -o cache_dir=/tmp/ac-red-p1 tests/query/test_parser.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T16:49:41.789+08:00
- 結束：2026-12-16T16:49:42.268+08:00
- 測試指令結束碼：1
- HEAD：4ea87891a1ab0a9b52efae5881b2bef95b38d655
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
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/66be624c-047a-4f56-b057-d3fa2b1f3757/subagent-M1-Parser-Builder-self-e377cbd9/.scratch/ac-runs/b2516f02

## 紅燈結果

- ACTR_S01_1｜tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version｜failure｜｜AssertionError: assert 'memory' in ((None or '')) + where None = ParsedQuery(normalized='aa ab ac ad ae af ag ah ai aj ak al am an ao ap memory', fragments=(Fragment(text='aa', kind='...agment(text='ap', kind='word', route='skipped')), fts_match=None, like_patterns=(), coverage_grams=(), truncated=False).fts_match
- ACTR_S01_2｜tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags｜failure｜｜AssertionError: assert None is True + where None = getattr(ParsedQuery(normalized='term00 term01 term02 term03 term04 term05 term06 term07 term08 term09 term10 term11 term12 ter...1', 'm02', 'm03', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14', 'm15'), truncated=False), 'fragments_truncated', None)

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "4ea87891a1ab0a9b52efae5881b2bef95b38d655", "spec_path": "docs/acceptance/token-reliability.md", "spec_hash": "7d81752d237a998525f92bb542ff0a18505570ed", "approval_version": "v1", "cases": {"ACTR_S01_1": [{"test": "tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version", "result": "failure", "type": "", "message": "AssertionError: assert 'memory' in ((None or ''))\n +  where None = ParsedQuery(normalized='aa ab ac ad ae af ag ah ai aj ak al am an ao ap memory', fragments=(Fragment(text='aa', kind='...agment(text='ap', kind='word', route='skipped')), fts_match=None, like_patterns=(), coverage_grams=(), truncated=False).fts_match"}], "ACTR_S01_2": [{"test": "tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags", "result": "failure", "type": "", "message": "AssertionError: assert None is True\n +  where None = getattr(ParsedQuery(normalized='term00 term01 term02 term03 term04 term05 term06 term07 term08 term09 term10 term11 term12 ter...1', 'm02', 'm03', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14', 'm15'), truncated=False), 'fragments_truncated', None)"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
