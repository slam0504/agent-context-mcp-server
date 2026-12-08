M4 第 1 輪需修正。發現三項阻塞：失敗的 hook 可取得通過門檻、併發量測缺少重疊保證，以及暫存目錄未符合工作目錄內隔離的規範。

**1. 審查範圍與依據**

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p4`
- 受審 SHA：`37db3a0a06b6a561f5f26f797fa48f5d6c3dbc02`
- 基準 SHA：`3c515260fc119f20c06bc49fc28531894d36b2a8`
- 依據：指定的 `request.md`、`milestones.md`（C5、M4）、`audit-checklist.md`，以及專案 spec 8.6。
- 完整閱讀三個新增檔案，並核對 hook 入口、deadline、prompt 處理、MCP 查詢呼叫與既有 benchmark 測試。
- diff 僅新增 M4 允許的三個檔案；未修改既有測試、hooks、query 或依賴設定。審計全程未修改檔案、未執行 git 寫入。

**2. 驗收標準逐項核對**

本輪對應 AC-4；其他 AC 不作本輪完成判定。

| 核對項目 | 結果與證據 |
|---|---|
| 不修改 hooks，以外部方式取消 300ms 截止 | 靜態符合。[bench.py:78](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:78) 在子程序將 deadline 改為 60 秒，再走正式 CLI。這是放寬至 60 秒，仍有安全上限。 |
| 自行建立合成語料、設定與索引 | 已實作，[bench.py:269](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:269)、[bench.py:371](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:371)。暫存位置有 B3 問題。 |
| p50／p95 與門檻純函式 | 相關測試實際通過；涵蓋 nearest-rank percentile、250ms、1%、99／100 次邊界。[test_bench.py:28](/Users/eason/playground/project/agent-context-mcp-server-p4/tests/evalkit/test_bench.py:28)、[test_bench.py:90](/Users/eason/playground/project/agent-context-mcp-server-p4/tests/evalkit/test_bench.py:90)。 |
| 技術性略過分類 | 注入樣本測試通過，涵蓋短 prompt、slash command、功能關閉、非 clean、逾時、例外及資源不足。[test_bench.py:44](/Users/eason/playground/project/agent-context-mcp-server-p4/tests/evalkit/test_bench.py:44)。 |
| 無截止 hook 端到端量測 | 已實作 subprocess 計時，但失敗樣本仍可得到通過門檻，見 B1。 |
| Production 300ms、至少 100 次 | 正式 hook 入口與統計已實作，[bench.py:505](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:505)。本次 100 次指令因沙盒限制未完成。 |
| search 冷啟動 | 每次啟動新 CLI 子程序，檢查 exit code 與非空結果，[bench.py:611](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:611)。實際延遲未驗證。 |
| writer 執行期間 reader 查詢 | 使用與 MCP 相同的 `search()` 核心，但缺少實際重疊保證，見 B2。 |
| JSON／Markdown、report-only／`--enforce` | 已實作；出口判定測試通過，[bench_latency.py:63](/Users/eason/playground/project/agent-context-mcp-server-p4/scripts/bench_latency.py:63)。整合輸出未完成實測。 |
| 與 bench_sync 互補、標示合成限制 | 既有工具未修改；報告與各 gate 有合成資料聲明，[bench.py:50](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:50)。 |
| 完整自動化驗收 | 尚不足。唯讀可執行部分通過，整合測試受限；另缺少 B1、B2 的故障與同步測試。 |

**3. 問題清單**

**[阻塞] B1：hook 全部失敗仍可通過延遲門檻，`--enforce` 回傳 0**

[bench.py:484](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:484) 將非零退出的耗時加入樣本，只把錯誤放入 `unexpected_skips`；[bench.py:760](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:760) 判定門檻時只使用 p95，未檢查量測是否成功。

本次以**記憶體內故障注入**，令三次 hook 都回傳 exit 1，實際得到：

```text
injected_count = 0
unexpected_skips = ["exit:1", "exit:1", "exit:1"]
hook_no_deadline_p95.status = "pass"
--enforce exit code = 0
```

這不是效能量測結果，而是已重現的錯誤判定。應將執行有效性與延遲門檻分開；無有效成功量測時不得宣稱延遲通過，並補對應回歸測試。

**[阻塞] B2：reader_under_writer 無法保證量到寫入期間的查詢**

[bench.py:101](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:101) 在首次 `run_writer()` 前就發出 ready；父程序看到 ready 後立即查詢。writer 可能在 reader 樣本收集完後才開始寫入。

[bench.py:723](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:723) 最後讀到的 `writer_iterations`，以及 [test_bench.py:165](/Users/eason/playground/project/agent-context-mcp-server-p4/tests/evalkit/test_bench.py:165) 的 `>= 1` 斷言，都不能證明查詢與寫入重疊。

此外，reader 例外及空結果只累計為 `errors`，仍產出一般延遲報告，未使 CLI 判定量測失敗。

應新增可驗證的寫入中同步條件或重疊證據，並測試「writer 延後開始」與「reader 查詢失敗」兩條路徑。

**[阻塞] B3：benchmark 預設使用系統暫存位置**

[bench.py:747](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:747) 呼叫 `TemporaryDirectory()` 未指定 `dir`，依賴外部 `TMPDIR` 或系統預設位置，未符合本次規範要求的工作目錄內隔離位置。實際指令也顯示它嘗試使用系統暫存候選路徑。

應明確指定工作目錄內、獨立且未納入追蹤的暫存位置。pytest 既有 `tmp_path` 機制不屬於此問題。

**[建議] S1：說明 reader 延遲的量測邊界**

目前直接呼叫 query engine，未經 MCP tool dispatch 與序列化。[bench.py:696](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/evalkit/bench.py:696) 與 [mcp_server.py:204](/Users/eason/playground/project/agent-context-mcp-server-p4/src/agent_context/mcp_server.py:204) 使用相同搜尋核心；報告宜明示量測涵蓋範圍，避免被理解成完整 MCP 呼叫延遲。

**4. 實測結果與未驗證項目**

- Python 3.13：關閉 bytecode、pytest cache 與全域輸出擷取後，不需暫存寫入的 M4 測試為 **40 passed、2 deselected**。
- 既有 bench_sync percentile 測試：**1 passed、10 deselected**。
- M4 整份測試重跑：**40 passed、1 failed、1 error**；後兩項均因唯讀沙盒無法建立暫存目錄，尚未進入完整整合驗證，不能視為已確認的產品功能失敗。
- `--suite all --runs 5 --format json` 與 `--suite deadline --runs 100 --format json` 均 exit 1，原因為 `No usable temporary directory found`；未取得任何有效延遲或 100 次壓測結果。
- 完整 bench_sync、AC-4 所列整份 evalkit、Python 3.14 未執行；本輪未完成其整合驗證。
- `progress.md:14` 記錄「63 passed、100 runs 0 skip」，但此次僅取得摘要，未取得對應原始輸出，不能列為獨立確認結果。
- BDD→TDD 的先後順序無法由單一成果 commit 證明，列為未驗證。
- 未發現刪除／skip 既有測試、硬編碼案例答案或未實作 stub；但 B1 已證明存在錯誤通過路徑。

上述沙盒限制未透過提權繞過，以遵守本次嚴格唯讀要求。

審計結論：需修正