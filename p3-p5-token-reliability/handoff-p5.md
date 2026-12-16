# Handoff: p3-p5-token-reliability-p5 (M5: evalkit Shadow 匯出補齊 truncated 與增強診斷統計)

結論：完成 M5（ACP35_S04_2），於 `export_negative_candidates` 補齊 `truncated` 旗標、以原子 `os.replace` 強化 `0o600` 寫檔，並於 `analyze_shadow_dir`／`shadow_report.py` 還原截斷前 `accepted_sources`／`rejection_reasons` 計數與 `would_notify` 按 `observed_state` 分佈統計。

- 基準 SHA（base-v3）：`60d6b17f3757ab3602b36e550a2609ed253f5315`
- 紅燈 SHA（RED）：`78cc5b504c15a2135a1befcea924590f697b995b`（`red-p5.md` 通過 `ac_trace.py --red ACP35_S04_2`）
- 受審 SHA（GREEN）：`4dc41863591bfddf038fb7168d668da46139e718`（分支 `feat/p3-p5-token-reliability-p5-shadow-eval` 已推送）
- 修改檔案：`src/agent_context/evalkit/shadow.py`、`tests/evalkit/test_shadow.py`、`tests/evalkit/test_shadow_report_cli.py`、`docs/acceptance/p3-p5-token-reliability.tests.md`
- 驗證結果：`pytest tests/hooks/test_prompt.py tests/hooks/test_shadowlog.py tests/evalkit/test_shadow.py tests/evalkit/test_shadow_report_cli.py -q -W error`（84 passed）及 `ac_trace.py --run --cases ACP35_S04_2`（exit 3 通過）
