# 紅燈證據（--red）

結論：通過

本報告記錄選定案例的測試在目前 HEAD 全部失敗（紅燈）；只有結論為通過時才附證據區塊。

## 執行資訊

- 指令：PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -o cache_dir=/tmp/ac-red-p3 tests/runtime/test_doctor_cli.py tests/runtime/test_doctor_states.py --junitxml={junit_dir}/junit.xml
- 開始：2026-12-16T16:50:09.273+08:00
- 結束：2026-12-16T16:50:11.027+08:00
- 測試指令結束碼：1
- HEAD：6c1a477bfea8118495dcbfa7da4eeb6f50571dc5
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
- 執行目錄：/Users/eason/.gemini/antigravity-cli/worktrees/66be624c-047a-4f56-b057-d3fa2b1f3757/subagent-M3-Doctor-Builder-self-a2756042/.scratch/ac-runs/0d91c0ee

## 紅燈結果

- ACTR_S03_1｜tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean｜failure｜｜AssertionError: assert 'ingest_errors' in {'db_path': '/private/var/folders/g7/mwrh_j4n30b_xvx_dn62ydw80000gn/T/pytest-of-eason/pytest-727/test_ACTR_S03_1_docto...'ok', 'discovery': {'ambiguous': [], 'baseline': 'present', 'complete': True, 'error': None, ...}, 'exit_code': 0, ...}
- ACTR_S03_2｜tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table｜failure｜｜AssertionError: DoctorReport must expose ingest_errors assert False + where False = hasattr(DoctorReport(generated_at=datetime.datetime(2026, 10, 8, 0, 0, tzinfo=datetime.timezone.utc), state='unavailable', rea...s=(), identity_error=None, error=None), suggestions=('There is no index yet: build it with `agent-context rebuild`.',)), 'ingest_errors')

## 發現

- 無

## 證據區塊

```json ac-trace-evidence
{"mode": "red", "run_type": "事後回放", "head": "6c1a477bfea8118495dcbfa7da4eeb6f50571dc5", "spec_path": "docs/acceptance/token-reliability.md", "spec_hash": "7d81752d237a998525f92bb542ff0a18505570ed", "approval_version": "v1", "cases": {"ACTR_S03_1": [{"test": "tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean", "result": "failure", "type": "", "message": "AssertionError: assert 'ingest_errors' in {'db_path': '/private/var/folders/g7/mwrh_j4n30b_xvx_dn62ydw80000gn/T/pytest-of-eason/pytest-727/test_ACTR_S03_1_docto...'ok', 'discovery': {'ambiguous': [], 'baseline': 'present', 'complete': True, 'error': None, ...}, 'exit_code': 0, ...}"}], "ACTR_S03_2": [{"test": "tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table", "result": "failure", "type": "", "message": "AssertionError: DoctorReport must expose ingest_errors\nassert False\n +  where False = hasattr(DoctorReport(generated_at=datetime.datetime(2026, 10, 8, 0, 0, tzinfo=datetime.timezone.utc), state='unavailable', rea...s=(), identity_error=None, error=None), suggestions=('There is no index yet: build it with `agent-context rebuild`.',)), 'ingest_errors')"}]}, "tool": {"path": "/Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py", "commit": "04fd1fff5ace559cb26f6e94331cff7fad2c0745", "hash": "2387219ccdf6e7a71a1372792325d8b18cc9857d", "outside_worktree": true}, "external_tools": []}
```

本報告只保證規格、測試清單、本次結果與紅燈證據之間的對照；測試是否真的驗證了預期行為，需由審查核對交付證據。
