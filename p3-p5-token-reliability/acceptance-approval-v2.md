# 核准紀錄：目錄掃描加速、查詢延遲最佳化與自動提示診斷強化（P3–P5） v2

- 版本：v2
- 前一版：v1
- 前一版雜湊：9aec71f1fa199b7408a82ad220505d02256384a7
- 規格路徑：docs/acceptance/p3-p5-token-reliability.md
- 規格 commit：c3f549ccd779eb639985e014cbc14d6a25f9990f
- 規格雜湊：570cfae625cce81ec3557b0ed217cdf75f942540
- 核准日期：2026-12-17
- 使用者原話：「核准 v2 規格（commit c3f549c）」
- 核准範圍：新增 0、修改 2、移除 0、未變 5；區段變動：案例展開檢查清單

## 接受的例外

| 案例 ID | 例外種類 | 剩餘風險 |
|---|---|---|

## 本版差異

- 摘要：新增 0、修改 2、移除 0、未變 5；區段變動：案例展開檢查清單

| 異動 | 項目 | 說明 | 來源 |
|---|---|---|---|
| 修改 | ACP35_S04_1 | 於 `shadow` 模式下對含 20 筆匹配文件之 `clean` 索引執行 `UserPromptSubmit` hook（一般長度 prompt 與觸發 `_fit` 裁切之超長 `prompt_text`），並測試 `running`/`requested` 非 `clean` 狀態 | 依使用者契約決策（M4 R1 位元組算術衝突處理）：將 `SHADOW_RECORD_MAX_BYTES` 調升至 `8192`（仍低於 macOS `16384B` page size 且維持 `5MiB` 日上限），要求入選候選完整原樣保留 7 項特徵 `{raw, normalized, weight}` 之 `score_breakdown`，並使含真實長路徑之 20 筆候選零截斷 |
| 修改 | ACP35_S04_2 | 對混合新格式（含未截斷、超長截斷與不同 `observed_state` 之 `would_notify`）與舊格式（無頂層統計欄位）之 shadow 目錄執行 `export_negative_candidates` 與 `scripts/shadow_report.py` CLI | 與 `ACP35_S04_1` 共用 `## ACP35_S04` 情境 Gherkin（`4096` -> `8192` 與原樣保留 `score_breakdown` 描述同步），案例列本身未變，將於 M5 建立 `v2` 紅燈證據 |
| 區段修改 | 區段：案例展開檢查清單 | 不影響案例指紋 | 同步更新「輸入邊界值」列 `ACP35_S04_1` 之單筆上限描述（`< 4096` -> `<= 8192`） |

## 指紋表

| 項目 | 指紋 | 狀態 | 核准於 |
|---|---|---|---|
| ACP35_S01_1 | 5ff64819ec537e364587849d15ff5111c141fc26eb655bfcf75cf5faff5f84de | 有效 | v1 |
| ACP35_S02_1 | 126f8a8cf856edc6e1018a720cf7207f6224b6647f49844904f9acd60eff5a57 | 有效 | v1 |
| ACP35_S02_2 | 9007542e97e0524bed85c416a0e0d7a5efdb384058c47cd92e25887f62e3ce49 | 有效 | v1 |
| ACP35_S03_1 | 9b6daab4c73179db6ae306c3a7d33eb116a6623231eb85cbfdbcd320df9efc38 | 有效 | v1 |
| ACP35_S04_1 | 844bcc7ed9655f313de92126377b3e9b9960c8aab0b2150a901bee2e3208ac9f | 有效 | v2 |
| ACP35_S04_2 | b3a3bce25e642e7a5a25640ae5e8e00b82352bd0ea2f929d63ff3b39f7d020d9 | 有效 | v2 |
| ACP35_S05_1 | a9b29c432caf0be0bd2d18a535d08b0da871b329b4441fa7368264ee789f9480 | 有效 | v1 |
| 區段：開頭 | e3d96e0afacfec3e57c11cf89d7544cf9a8c55458647895208fd7c2537ccd2e7 | 有效 | v1 |
| 區段：案例展開檢查清單 | b16c6bc5818b2861a763d8458fe9283bb0886233fdacf70476d930a436d981b7 | 有效 | v2 |
| 區段：人工例外申請 | ee5a7cd22f00fc36baa7315e1f84824c87342c8698b20e1d7b9b4d66ae417014 | 有效 | v1 |
| 區段：索取清單 | 08d703314c0213e6ed881f4e041c9612ac8e16ceefea3f1a8309b5625e8c901a | 有效 | v1 |
