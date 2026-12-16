# 驗收規格：Token 消耗、檢索正確性與收錄完整性改善（P0–P2）

- 主題：改善 `agent-context-mcp-server` 的收錄完整性診斷（P0-1）、查詢解析短詞過濾與三態標記（P0-2）、專案範圍防呆（P0-3）、取文截斷行號精確性與精準取文協定（P1），以及 MCP 緊湊 JSON 與選用 `compact` 模式（P2），同時鎖定三方唯讀契約與零路徑／隱藏文件洩漏
- ID 前綴：ACTR

## 案例展開檢查清單

| 項目 | 是否適用 | 對應情境或不適用原因 |
|---|---|---|
| 正常流程 | 適用 | ACTR_S01_1, ACTR_S02_2, ACTR_S04_1, ACTR_S05_1 |
| 輸入邊界值 | 適用 | ACTR_S01_2（16 個有效片段上限、1000 字元上限與全短詞）, ACTR_S02_1（`max_chars` 截斷多行段落與尾端換行邊界） |
| 無效輸入 | 適用 | ACTR_S04_2（`cwd` 與 `project` 同時傳入衝突、相對或不存在之不可信 `cwd`） |
| 權限不足 | 適用 | ACTR_S02_3, ACTR_S04_2（跨專案 `ingest_errors` 不入計數、跨專案／`excluded`／不存在文件於 `get_context` 回傳一致 `not_found` 且零路徑外洩） |
| 外部相依失敗 | 適用 | ACTR_S03_2（資料庫缺失、`schema_mismatch` 或 `ingest_errors` 表損毀不可讀時 `doctor` 安全回退空結構） |
| 重複或併發操作 | 適用 | ACTR_S05_1（以 `mode=ro&immutable=1` 重複執行離線重播冪等且凍結檔案 SHA-256 零變動） |
| 狀態轉換 | 適用 | ACTR_S01_1（`PARSER_VERSION` 由 `p1` 升為 `p2` 連動更新 `ranker_version`）, ACTR_S03_1（同步狀態 `clean` 與收錄不完整 `ingest_errors` 並存分離） |
| 真實入口路徑 | 適用 | ACTR_S03_1（`agent-context doctor` CLI）, ACTR_S04_1, ACTR_S04_2（真實 stdio MCP server 子程序）, ACTR_S05_1（`scripts/replay_token_eval.py` CLI） |

## 人工例外申請

無。

## 索取清單

無。

## ACTR_S01 查詢解析器短詞排除、截短標記與版本遞增

```gherkin
Scenario: 查詢解析在套用有效片段上限前先排除無法搜尋短詞並標記截短狀態
  Given 查詢解析器維持 MAX_QUERY_CHARS=1000、MAX_FRAGMENTS=16 與 MAX_COVERAGE_GRAMS=64
  When 輸入含前置大量無法搜尋短詞、超過 16 個有效片段、超過 1000 字元或全短詞之查詢
  Then 先排除 skipped 短詞再截斷有效片段、精確標記字元與有效片段截短狀態，且 PARSER_VERSION 升為 p2 連動更新 ranker_version
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACTR_S01_1 | 前置 16 個雙字母 ASCII 短詞加第 17 個有效詞（`aa` 至 `ap` 加 `memory`）於 `manual` 與 `auto` 模式解析並計算 `ranker_version` | 16 個雙字母短詞不會擠掉 `memory`，`fts_match` 包含 `"memory"`，`fragments_truncated` 為 `False`，`PARSER_VERSION` 為 `"p2"` 且 `ranker_version` 反映新解析器版本雜湊 | 正常 | 新增 | unit | fake（直接呼叫 `parse_query` 與 `ranker_version` 驗證純函式輸出） |
| ACTR_S01_2 | 分別解析超過 16 個不同有效詞、超過 1000 字元超長查詢與全短詞查詢（如 `Go CI`） | 超過 16 個有效詞時保留前 16 個有效詞且 `fragments_truncated` 為 `True`；超過 1000 字元時 `truncated` 為 `True`；全短詞時 `searchable_count` 為 `0` 且 `fts_match` 為 `None`；三大上限常數維持不變 | 邊界 | 新增 | unit | fake（構造合成短詞、多有效詞與超長字串呼叫 `parse_query`） |

## ACTR_S02 取文截斷行號精確性、查詢三態與可見範圍完整性彙總

```gherkin
Scenario: 查詢引擎精確計算截斷行號、區分空結果原因並按可見範圍彙總未收錄計數
  Given 已建立含多行段落與多專案 ingest_errors 的測試 SQLite 索引
  When 執行小 max_chars 截斷取文、不同空結果型態搜尋及帶不同 ProjectContext 的完整性彙總
  Then covered_range 精確對應實際保留文字行號、SearchResponse 標示查詢狀態且全短詞維持 0 SQL，完整性摘要僅計入呼叫端可見範圍且不含檔名或路徑
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACTR_S02_1 | 對跨多行（如第 15–24 行）之單一段落以小 `max_chars`（僅夠首行前 20 字無換行，以及剛好停在換行字元邊界）執行 `run_get` | `truncated` 為 `True`；僅含首行 20 字無換行時回傳 `Segment.end_line == 15` 且 `covered_range == (15, 15)`；尾端恰為 `\n` 時不虛報下一行行號 | 邊界 | 新增 | integration | fake（於 `tmp_path` 透過真實 writer 建立多行文件索引並呼叫 `run_get`） |
| ACTR_S02_2 | 對索引分別執行全短詞查詢（`Go CI`）、超過 16 個有效詞之截短查詢、有可搜尋詞但無匹配之查詢與正常命中查詢 | `SearchResponse.query_status` 分別為 `"no_searchable_terms"`、`"truncated"`、`"no_match"` 與 `"ok"`，且全短詞查詢於 `run_search` 對 SQLite 執行 `0` 次 SQL | 正常 | 新增 | integration | fake（於 `tmp_path` 真實索引搭配 SQL trace callback 呼叫 `run_search`） |
| ACTR_S02_3 | 索引同時存在全域來源、專案 alpha 與專案 beta 的 `ingest_errors`（如 `too_large`），分別以無專案範圍與專案 alpha 範圍查詢收錄完整性摘要 | 無專案範圍僅計入全域來源錯誤數；專案 alpha 範圍僅計入全域與 alpha 錯誤數（完全不含 beta 計數）；回傳結構僅含 `incomplete`、`count`、`by_kind`，不含任何檔名或路徑 | 權限 | 新增 | integration | fake（於 `tmp_path` 建立雙專案與全域超限檔案經真實 writer 寫入 `ingest_errors`） |

## ACTR_S03 本機 doctor 未收錄錯誤揭露與異常資料庫韌性

```gherkin
Scenario: 本機管理員執行 agent-context doctor 檢視未收錄原因且同步狀態維持 clean
  Given 本機索引同步完成但含有 ingest_errors，或資料庫處於缺失／損毀異常狀態
  When 執行 agent-context doctor 文字模式與 --json 模式
  Then 正常索引維持 state=clean 與 exit 0 並完整列出 ingest_errors 統計與明細，異常資料庫安全回退空結構不崩潰
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACTR_S03_1 | 索引同步完成且含 `too_large` 與 `utf8_decode` 記錄時，透過 CLI 執行 `doctor` 與 `doctor --json` | 兩者退出碼皆為 `0`、`state` 為 `"clean"`；`--json` 的 `ingest_errors` 與文字輸出皆明確列出錯誤總數、`by_kind` 統計及各筆 `source_root_id`、`relative_path`、`error_kind`、`message`，且 `render_text`/`render_json` 無尾端多餘換行 | 入口 | 新增 | integration | fake（於 `tmp_path` 建立超限與非法 UTF-8 檔案執行 `rebuild` 後呼叫 `cli.main(["doctor", ...])`） |
| ACTR_S03_2 | 資料庫不存在（`no_index`）、`schema_version` 不相容或 `ingest_errors` 資料表遺失時執行 `doctor.collect` | 不拋出未處理例外，`report.ingest_errors` 為空預設結構，且 `state`、`reason` 與退出碼（`1`）維持既有規格行為 | 錯誤 | 新增 | unit | fake（於 `tmp_path` 模擬缺 DB、竄改 `meta.schema_version` 與 `DROP TABLE ingest_errors`） |

## ACTR_S04 MCP 緊湊回應、選用 compact、範圍防呆與三方契約鎖定

```gherkin
Scenario: MCP 伺服器提供緊湊 JSON、選用 compact 模式與可見範圍完整性提示且不洩漏隱藏文件或破壞三方契約
  Given 啟動真實 stdio MCP 伺服器子程序連接含多專案與 ingest_errors 之測試索引
  When 呼叫 search_context（含 compact 切換、範圍參數組合）與 get_context（含未收錄／跨專案／隱藏文件）
  Then 預設緊湊 JSON 反序列化等價且鎖定三方契約欄位，compact=True 僅省去 score_breakdown，隱藏與跨專案文件維持一致 not_found 且零路徑外洩
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACTR_S04_1 | 透過 stdio MCP 呼叫 `search_context`（預設 `compact=False` 與 `compact=True`）及 `get_context`，並核對 `workflow_adapter/contract.py` | 回應文字為 `separators=(",", ":")` 緊湊 JSON 且 `json.loads` 結構等價；`limit` schema 預設仍為 `10`；`compact=False` 每筆結果欄位集合嚴格等於 `_RESULT_FIELDS`（與 `contract.HIT_FIELDS` 全等），`compact=True` 僅移除 `score_breakdown` 並保留其餘全部可追溯欄位與 7 鍵 `freshness` | 入口 | 新增 | integration | fake（於 `tmp_path` 啟動真實 `agent_context.cli mcp` 子程序並以 MCP stdio client 呼叫驗證） |
| ACTR_S04_2 | 透過 stdio MCP 檢驗 `search_context` 之 `query_status`/`ingest_integrity`、`cwd` 與 `project` 互斥／不可信退回 `global`、`get_context` 對未收錄／跨專案／`excluded` 文件之 `not_found`，以及工具描述 | `search_context` 頂層含 `query_status` 與僅計可見範圍之 `ingest_integrity`；同時傳 `cwd` 與 `project` 回 `conflicting_project_arguments`；不可信 `cwd` 回 `trusted=False` 且僅搜 `global`；`get_context` 對跨專案、`excluded`、超限未收錄與不存在文件回傳完全一致的 `not_found` 且零本機絕對路徑外洩；工具描述含範圍規則與 `limit=5` 按行號取文協定 | 權限 | 新增 | integration | fake（於 `tmp_path` 啟動真實 MCP 子程序測試跨專案、超限檔與參數組合） |

## ACTR_S05 唯讀評估重播工具與 Token／截斷率驗證

```gherkin
Scenario: 離線評估重播腳本以唯讀 immutable 模式驗證精準取文與緊湊格式之節省效益且不改動凍結資料集
  Given 隔離目錄中存在具 manifest 雜湊保護之凍結評估集快照
  When 執行 scripts/replay_token_eval.py 重播預設取文、limit=5 按行號取文、緊湊 JSON 與 compact=True
  Then 輸出結構化比較報告至指定暫存路徑、驗證按行號取文 0 截斷與字元／token 顯著下降，且凍結評估集前後檔案雜湊完全不變
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACTR_S05_1 | 對含 `manifest.yaml` 雜湊鎖定之隔離凍結資料集連續執行 `scripts/replay_token_eval.py` CLI 並檢驗輸出報告與來源完整性 | 腳本以 `mode=ro&immutable=1` 唯讀執行成功（exit `0`），報告載明 `limit=5`＋按命中行號取文 `0` 截斷、`compact=True` 較預設全文取文字元／token 下降，重複執行結果一致，且凍結資料集全部檔案 SHA-256 與權限在執行前後完全不變 | 入口 | 新增 | integration | fake（於 `tmp_path` 建立合成凍結評估集執行 `scripts/replay_token_eval.py` 並以 `_verify_frozen_files` 驗證） |
