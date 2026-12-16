# 核准紀錄：Token 消耗、檢索正確性與收錄完整性改善（P0–P2） v1

- 版本：v1
- 規格路徑：docs/acceptance/token-reliability.md
- 規格 commit：7c308d1d8555ada93d64ab174aeaa94ee4fe0bd6
- 規格雜湊：7d81752d237a998525f92bb542ff0a18505570ed
- 核准日期：2026-12-16
- 使用者原話：「核准 v1 規格（commit 7c308d1）」
- 核准範圍：新增 10、修改 0、移除 0、未變 0；區段變動：開頭、案例展開檢查清單、人工例外申請、索取清單

## 接受的例外

| 案例 ID | 例外種類 | 剩餘風險 |
|---|---|---|

## 本版差異

- 摘要：新增 10、修改 0、移除 0、未變 0；區段變動：開頭、案例展開檢查清單、人工例外申請、索取清單

| 異動 | 項目 | 說明 | 來源 |
|---|---|---|---|
| 新增 | ACTR_S01_1 | 前置 16 個雙字母 ASCII 短詞加第 17 個有效詞（`aa` 至 `ap` 加 `memory`）於 `manual` 與 `auto` 模式解析並計算 `ranker_version` | 交接檔 P0 解析（`parser.py:115-131`）與 AC-2 |
| 新增 | ACTR_S01_2 | 分別解析超過 16 個不同有效詞、超過 1000 字元超長查詢與全短詞查詢（如 `Go CI`） | 交接檔 P0 解析（保留上限與截短區分）與 AC-2 |
| 新增 | ACTR_S02_1 | 對跨多行（如第 15–24 行）之單一段落以小 `max_chars`（僅夠首行前 20 字無換行，以及剛好停在換行字元邊界）執行 `run_get` | 交接檔 P1 取文（`engine.py:513-518` `covered_range` 修正）與 AC-4 |
| 新增 | ACTR_S02_2 | 對索引分別執行全短詞查詢（`Go CI`）、超過 16 個有效詞之截短查詢、有可搜尋詞但無匹配之查詢與正常命中查詢 | 交接檔 P0 解析（空結果三態區分）與 AC-2 |
| 新增 | ACTR_S02_3 | 索引同時存在全域來源、專案 alpha 與專案 beta 的 `ingest_errors`（如 `too_large`），分別以無專案範圍與專案 alpha 範圍查詢收錄完整性摘要 | 交接檔 P0 完整性（僅提供可見範圍提示、零洩漏）與 AC-1 |
| 新增 | ACTR_S03_1 | 索引同步完成且含 `too_large` 與 `utf8_decode` 記錄時，透過 CLI 執行 `doctor` 與 `doctor --json` | 交接檔 P0 完整性（本機診斷顯示未收錄原因）與 AC-1 |
| 新增 | ACTR_S03_2 | 資料庫不存在（`no_index`）、`schema_version` 不相容或 `ingest_errors` 資料表遺失時執行 `doctor.collect` | 設計規格 §6.1/§6.7 `doctor` 異常狀態韌性與 AC-1 |
| 新增 | ACTR_S04_1 | 透過 stdio MCP 呼叫 `search_context`（預設 `compact=False` 與 `compact=True`）及 `get_context`，並核對 `workflow_adapter/contract.py` | 交接檔 P2 格式（緊湊 JSON、選用 `compact`、鎖定三方契約）與 AC-5 |
| 新增 | ACTR_S04_2 | 透過 stdio MCP 檢驗 `search_context` 之 `query_status`/`ingest_integrity`、`cwd` 與 `project` 互斥／不可信退回 `global`、`get_context` 對未收錄／跨專案／`excluded` 文件之 `not_found`，以及工具描述 | 交接檔 P0 完整性／P0 範圍／P1 取文協定與 AC-1、AC-3 |
| 新增 | ACTR_S05_1 | 對含 `manifest.yaml` 雜湊鎖定之隔離凍結資料集連續執行 `scripts/replay_token_eval.py` CLI 並檢驗輸出報告與來源完整性 | 交接檔 P1/P2 Token 基準重播與凍結集唯讀保護（AC-4、AC-5） |
| 區段新增 | 區段：開頭 | 不影響案例指紋 | 初始建立 P0–P2 驗收規格 v1 |
| 區段新增 | 區段：案例展開檢查清單 | 不影響案例指紋 | 依 `bdd-acceptance` 八項檢查清單逐項展開 |
| 區段新增 | 區段：人工例外申請 | 不影響案例指紋 | 本規格全數自動化，無人工例外 |
| 區段新增 | 區段：索取清單 | 不影響案例指紋 | 單元與整合驗收皆採隔離 `fake` 資料自建自清 |

## 指紋表

| 項目 | 指紋 | 狀態 | 核准於 |
|---|---|---|---|
| ACTR_S01_1 | 259ebc3d2475474cd50beaa8f88e67800d59cfc18e8c63b7370121c256782b5f | 有效 | v1 |
| ACTR_S01_2 | 5422ab8470dc928b0780d311bf86e1a4d490ba95f7d6bfa007dfb5b84abf8424 | 有效 | v1 |
| ACTR_S02_1 | 176ec55da5915a07367b8cdcbfda2bb46727cf0595369defce0ba9efe01079fc | 有效 | v1 |
| ACTR_S02_2 | c898ba1ee71b14c118bfe8c6493640ab301cbe34495efbd68d43a5a817fb549b | 有效 | v1 |
| ACTR_S02_3 | 3f372f3e8a7aa16e2c869ebb32a9556c694d80ed23a62d6dcae8940fe96705c5 | 有效 | v1 |
| ACTR_S03_1 | 945d399ff9a7b6c825c8d030ed2e9a61fe47fb8484d3cf195ecdb629ce78ee91 | 有效 | v1 |
| ACTR_S03_2 | 2aff17b9700532371400e5f634ef4283bcd634af932aa042c4f25c93e11c9039 | 有效 | v1 |
| ACTR_S04_1 | 9be1623c7c0ffc1e60b6f96421a622316de10bf57e470337a51911cb73396fa5 | 有效 | v1 |
| ACTR_S04_2 | f4bc32e1649a7393244e65356588d9bbcb3d32e58f9f8d86847ce39419c0f0f5 | 有效 | v1 |
| ACTR_S05_1 | 22769c658c5f51c233309af7a340885c979b930e369bee4a532c970d0202d050 | 有效 | v1 |
| 區段：開頭 | 2def419fdb0763f993adb84ce1cfa2b699f0e907c9d40124008f5e9c1fcfc0af | 有效 | v1 |
| 區段：案例展開檢查清單 | ca297df00136f43c7115798248d04604eccb78d627dd563c5ad1409d9ab08ac0 | 有效 | v1 |
| 區段：人工例外申請 | ee5a7cd22f00fc36baa7315e1f84824c87342c8698b20e1d7b9b4d66ae417014 | 有效 | v1 |
| 區段：索取清單 | 08d703314c0213e6ed881f4e041c9612ac8e16ceefea3f1a8309b5625e8c901a | 有效 | v1 |
