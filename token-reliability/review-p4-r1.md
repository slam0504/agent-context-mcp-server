## 1. 審查範圍與依據

已讀完需求規格、221 行里程碑規劃、M4 切片、審查包及反偷懶檢查清單，並核對實作、測試、直接呼叫路徑與既有驗收 log。

- 基準 SHA：`5d6cfef5d7c19a18381aa4d9a4139a4f8344ae91`
- 受審 SHA：`b5d89fc6dc5d51de27a579e71af2e2a2e14f0b1c`
- 差異僅涉及允許的四個檔案，未發現禁止檔案變更；工作樹無未提交或未追蹤項目。
- 全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

| M4 驗收項目 | 核對結果與證據 |
|---|---|
| 緊湊 JSON、反序列化等價 | 符合。`src/agent_context/mcp_server.py:163–166` 使用指定 separators；`tests/test_mcp_server.py:860–865` 核對精確序列化格式。本輪以記憶體內 Python 探針驗證往返等價，exit 0；移除 separators 的記憶體內變異可被辨識。 |
| 預設完整欄位、選用 compact | 符合。`src/agent_context/mcp_server.py:130–135` 僅移除 `score_breakdown`；`:222–223` 保留 `limit=10`、`compact=False`。`tests/test_mcp_server.py:899–939` 檢查 schema、非空結果、欄位集合與其餘值完全相等。 |
| AC-1：完整性摘要與隱私 | M4 部分符合。`src/agent_context/mcp_server.py:136–148` 將摘要置於頂層；`:119–125` 維持 freshness allowlist。`tests/test_mcp_server.py:1175–1215` 核對全域／專案計數、同步仍為 clean、七個 freshness 欄位及敏感名稱不外洩；`:1237–1250` 比較五種情境的完整 `not_found` 結構。 |
| 查詢狀態四態 | 符合。`src/agent_context/mcp_server.py:147` 傳遞 `query_status`；`tests/test_mcp_server.py:1177–1199` 分別驗證 `no_searchable_terms`、`truncated`、`no_match`、`ok`。 |
| AC-3：範圍互斥與防放寬 | 符合。兩工具共用 `context_for`（`src/agent_context/mcp_server.py:198–212`）；互斥與不可信路徑處理由 `src/agent_context/query/context.py:29–55` 執行。`tests/test_mcp_server.py:1217–1235` 核對衝突錯誤及不可信 cwd 僅回全域結果。 |
| P1 工具描述與取文協定 | 符合。`src/agent_context/mcp_server.py:56–78` 包含先取五筆、同一專案範圍、候選行號、stale／truncated／空段落／generation 檢查及必要時擴讀原文。既有 trust 優先序描述保留於 `:45–53`。 |
| AC-5：三方契約相容 | M4 部分符合。欄位全等斷言見 `tests/query/test_workflow_contract.py:33–36`；文件標題、退出碼及環境變數檢查見 `tests/query/test_workflow_contract_doc.py:45–100`。本輪獨立重跑 **9 passed，exit 0**。 |
| 驗收結果與假測試檢查 | 既有 `../tw-p0-p2-token-reliability/logs/m4-r1-verify.log:1–3` 記錄 **143 passed**，審查包 `:28` 記錄 exit 0。本輪 collect-only 確認 **143 tests collected，exit 0**。新增案例使用真實索引及 stdio MCP 子程序，未發現 mock 取代受測核心或刪改既有斷言。 |

本輪契約測試實測命令：

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -s -p no:cacheprovider tests/query/test_workflow_contract.py tests/query/test_workflow_contract_doc.py -q -W error
```

結果：exit 0，9 passed。

本機記憶引用另經允許的 `workflow auditor --report … --local-config …` 唯讀介面查驗：exit 0，四份引用均為 approved／active，無 failures 或 warnings。

## 3. 問題清單

- **[阻塞] 無。** 未發現第一層功能、契約、隱私或越界修改問題；亦無同時符合重大三條件的第二層問題。
- **[建議]** `tests/test_mcp_server.py:1251` 有多餘檔尾空白行。實測 `git diff --check 5d6cfef..HEAD` exit 2。此為格式提醒，未列入既定 M4 驗收指令，不影響功能判定。
- **[領域提醒]** stdio SDK 測試可證明協定整合，尚不能代表各實際宿主都會依描述傳遞專案範圍並執行擴讀；測試自身亦明示此限制（`tests/test_mcp_server.py:1–3`）。

## 4. 未驗證項目與原因

- **未獨立重跑全部 143 項**：端到端 fixture 會建立檔案、Git repo 及索引，與本輪嚴格唯讀限制不相容；其通過結果採既有 log，未冒稱本輪實測。
- 初次契約測試因 pytest 預設輸出擷取需建立暫存檔，啟動失敗，exit 1；改用 `-s` 後 9 項通過。這是沙盒限制，並非產品斷言失敗。
- **未重現歷史 TDD 紅燈**：Git 歷史顯示測試提交先於實作，但不足以證明當時失敗原因。
- 凍結集 recall、token 節省、雜湊及全庫 MVP 驗收分屬 M5／M6（`../tw-p0-p2-token-reliability/milestones.md:159–196`），本輪未執行，不宣稱完整 AC-4／AC-5／AC-6 已完成。

本結論限於上述受審 SHA 的 M4 範圍。

審計結論：通過
