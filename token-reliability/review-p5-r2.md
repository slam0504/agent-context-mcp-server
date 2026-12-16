## 1. 審查範圍與依據

本輪未發現阻塞問題，前輪三項阻塞均已解除。

已完整閱讀指定六份依據、三個變更檔案及 119 行驗收紀錄，並查閱直接相依的搜尋、取文、計分、基準載入與契約實作。

- 基準 SHA：`77df5572b06bca8743cab3451ea2d1af7b762e58`
- 受審 SHA：`806d3f775e58c7f39783fc1097b67a4e30dabf69`
- 以下程式路徑相對於目標工作目錄；證據目錄為 `../tw-p0-p2-token-reliability/`。

實測 `git diff 77df557 HEAD --name-only` exit 0，僅有允許的三個檔案；`git status --porcelain` exit 0，無輸出。全程未修改檔案、未執行 Git 寫入，未觸碰受保護資料。

## 2. 驗收標準逐項核對

| 項目 | 結果與證據 |
|---|---|
| 凍結索引唯讀開啟 | 符合。使用 `mode=ro&immutable=1`、`query_only=ON`、單一交易及記憶體暫存。`scripts/replay_token_eval.py:199`、`:203`、`:207`、`:208`。 |
| 凍結資料前後不變 | 本輪直接呼叫 `_run_replay` 成功；前後檔案清單、權限與 SHA-256 比對未失敗。`scripts/replay_token_eval.py:167`、`:409`。 |
| AC-4：12/12 命中、零截斷、holdout 不退步 | 本輪唯讀重播重現 **12/12、零截斷、recall 1.0→1.0**，與 `logs/m5-r2-verify.log:6`、`:13`、`:29` 一致。 |
| 按行號取文與所有候選協定檢查 | 符合。每筆候選均檢查 stale、截斷、空段落及 generation。`scripts/replay_token_eval.py:270`、`:285`、`:433`。 |
| 前輪問題 1：漏失正例、缺少基準仍成功 | 已解除。全部正例命中及 recall 狀態 `pass` 已納入成功條件。`:432`、`:558`。本輪記憶體反例分別得到 11/12 與基準 `n/a`，`_replay_exit_code` 均回傳 1。 |
| 前輪問題 2：token 與固定基準比較缺漏 | 已解除。本輪實測重建基準精確符合 **157,247 tokens／402,358 chars**。按行號取文後為 **39,856 tokens／119,860 chars**，下降 **74.65%／70.21%**；compact 後為 **30,367／92,220**，下降 **80.69%／77.08%**。`:508`、`:526`；`logs/m5-r2-verify.log:30`、`:110`。 |
| 前輪問題 3：非目標候選異常未影響結果 | 已解除。本輪分別注入非目標候選截斷、stale、空段落及 generation 不一致，每類實際影響 15 筆候選，均使協定失敗且退出判定為 1。`:285`、`:434`。 |
| JSON 等價與 compact 欄位 | 重播已執行搜尋及取文反序列化等價檢查。`:348`。compact 僅移除 `score_breakdown`，見 `src/agent_context/mcp_server.py:130`。 |
| 三方契約 | 實測：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -s -p no:cacheprovider tests/query/test_workflow_contract.py tests/query/test_workflow_contract_doc.py -q -W error` exit 0，**9 passed**。 |
| 測試完整性 | 新增測試使用真實合成索引、凍結流程與 CLI 子程序，未以 mock 取代核心流程，無 skip。`tests/evalkit/test_replay_token_eval.py:118`、`:142`、`:166`。本輪收集 **64 項**，與既有紀錄 **64 passed** 相符；紀錄見 `logs/m5-r2-verify.log:1`。 |
| 本機記憶引用 | 唯讀 `workflow auditor --report … --local-config …` 實測 exit 0，三份引用均為 active／approved，無 failures 或 warnings；引用對照見 `context-map.md:42`、`:43`。 |

審查包的 `raise SystemExit(main())` 紅旗屬正常 CLI 入口，不構成缺陷。

## 3. 問題清單

- **[阻塞] 無。** 未發現第一層硬阻塞，也無符合第二層重大三條件的新增問題。
- **[建議]** 將非目標候選的 stale、空段落及 generation 不一致補成持久回歸測試。目前對應實作已通過本輪記憶體反例，但既有非目標候選測試僅涵蓋截斷。證據：`tests/evalkit/test_replay_token_eval.py:454`、`scripts/replay_token_eval.py:285`。
- **[領域提醒]** 節省量的計量範圍是「一次搜尋＋一筆預期命中文件取文」；雖然協定檢查取回全部候選，耗用量未加總全部候選取文。對外引用上述百分比時應保留此範圍。證據：`scripts/replay_token_eval.py:354`、`:359`。此項不影響本次指定基準的比較成立。

## 4. 未驗證項目與原因

- 未重新執行需要建立合成語料、索引及輸出報告的完整 64 項測試；**64 passed 為已讀既有紀錄**，本輪獨立執行的是 9 項契約測試、測試收集、真實凍結集重播與記憶體反例。
- 未執行 CLI 報告寫入；改直接呼叫 `_run_replay` 及 `_replay_exit_code`，未將函式結果冒稱為 CLI 寫檔驗證。
- 初次 heredoc 因沙盒禁止建立暫存檔而 exit 1，改用 `python -c`。未指定 tokenizer 快取時，也因 `tempfile.gettempdir()` 的可寫性探測失敗而 exit 1；明確指定既有 `TIKTOKEN_CACHE_DIR` 後重播成功。兩者屬本輪唯讀環境限制。
- 未獨立重現歷史 TDD 失敗；提交名稱不足以證明當時失敗原因。
- 全庫回歸、MVP 與嚴格延遲驗收屬 M6，本輪未執行。
- Git 唯讀命令出現系統快取寫入遭拒警告，但上述查詢均正常回傳。

審計結論：通過
