# 核准紀錄：目錄掃描加速、查詢延遲最佳化與自動提示診斷強化（P3–P5） v1

- 版本：v1
- 規格路徑：docs/acceptance/p3-p5-token-reliability.md
- 規格 commit：cb24895a02e1a923a15aae6a5ef436a57fd04a58
- 規格雜湊：dc08ef4051f1ce3de98eea6bfd0578557ceb76e7
- 核准日期：2026-12-16
- 使用者原話：「核准 v1 規格（commit cb24895）」
- 核准範圍：新增 7、修改 0、移除 0、未變 0；區段變動：開頭、案例展開檢查清單、人工例外申請、索取清單

## 接受的例外

| 案例 ID | 例外種類 | 剩餘風險 |
|---|---|---|

## 本版差異

- 摘要：新增 7、修改 0、移除 0、未變 0；區段變動：開頭、案例展開檢查清單、人工例外申請、索取清單

| 異動 | 項目 | 說明 | 來源 |
|---|---|---|---|
| 新增 | ACP35_S01_1 | 對含多層子目錄、大量一般檔案、`exclude_dirs`、符號連結、動態消失項目與無權限／`stat` 錯誤項目之 `scan_roots` 執行 `build_slug_index` 與 `plan_run` | 交接檔 P3 掃描（`ownership/slug.py:192-279` `os.scandir`＋顯式 `stat` 與 FD 收斂）與 AC-1（M1） |
| 新增 | ACP35_S02_1 | 分別對多層巢狀目錄（至少 4 層祖先）與單層根下目錄執行 `ProjectResolver.session_context` 並量測併發度與返回後執行緒狀態 | 交接檔 P4 延遲（`ownership/resolver.py:288-315` 最多 3 執行緒平行解析 `cwd`）與 AC-2（M2） |
| 新增 | ACP35_S02_2 | 多層祖先平行執行期間，令首層、中層或末層其中一個祖先的 `directory_project_id` 拋出 `OSError` 而其餘層同時成功回傳專案 ID | 交接檔 P4 延遲（任一層失敗時整組撤銷信任 fail-closed）與 AC-2（M2） |
| 新增 | ACP35_S03_1 | 於含多群組與多複本（canonical vs mirror、main checkout vs worktree、同組跨專案複本、`excluded`、`manual-only`）之 `SCHEMA_VERSION=1` 索引執行 `run_get` 並追蹤 SQL 查詢計畫 | 交接檔 P4 延遲（`query/engine.py:481-522` SQL 主鍵可見性先查＋單群組代表計算）與 AC-3（M3） |
| 新增 | ACP35_S04_1 | 於 `shadow` 模式下對含 20 筆匹配文件之 `clean` 索引執行 `UserPromptSubmit` hook（一般長度 prompt 與觸發 `_fit` 裁切之超長 `prompt_text`），並測試 `running`/`requested` 非 `clean` 狀態 | 交接檔 P5 先修診斷（`hooks/prompt.py`／`shadowlog.py` 防 4096-byte 截斷瘦身與截斷前統計保留）與 AC-4（M4） |
| 新增 | ACP35_S04_2 | 對混合新格式（含未截斷、超長截斷與不同 `observed_state` 之 `would_notify`）與舊格式（無頂層統計欄位）之 shadow 目錄執行 `export_negative_candidates` 與 `scripts/shadow_report.py` CLI | 交接檔 P5 先修診斷（`evalkit/shadow.py:421-447` 匯出補齊 `truncated` 與增強拒絕／略過統計）與 AC-4（M5） |
| 新增 | ACP35_S05_1 | 對隔離合成凍結評估集連續執行 `scripts/calibration_autohint_diag.py` CLI，並測試 `--out` 指向 `--frozen` 內部與對 `holdout` 請求門檻敏感度掃描之防呆拒絕 | 交接檔 P5 再評估檢索與設計規格 §8.5/§8.6（唯讀 `calibration` 診斷與 `holdout` 禁掃描護欄）與 AC-5（M6） |
| 區段新增 | 區段：開頭 | 不影響案例指紋 | 初始建立 P3–P5 驗收規格 v1 |
| 區段新增 | 區段：案例展開檢查清單 | 不影響案例指紋 | 依 `bdd-acceptance` 八項檢查清單逐項展開 |
| 區段新增 | 區段：人工例外申請 | 不影響案例指紋 | 本規格全數自動化，無人工例外 |
| 區段新增 | 區段：索取清單 | 不影響案例指紋 | 單元與整合驗收皆採隔離 `fake` 資料自建自清 |

## 指紋表

| 項目 | 指紋 | 狀態 | 核准於 |
|---|---|---|---|
| ACP35_S01_1 | 5ff64819ec537e364587849d15ff5111c141fc26eb655bfcf75cf5faff5f84de | 有效 | v1 |
| ACP35_S02_1 | 126f8a8cf856edc6e1018a720cf7207f6224b6647f49844904f9acd60eff5a57 | 有效 | v1 |
| ACP35_S02_2 | 9007542e97e0524bed85c416a0e0d7a5efdb384058c47cd92e25887f62e3ce49 | 有效 | v1 |
| ACP35_S03_1 | 9b6daab4c73179db6ae306c3a7d33eb116a6623231eb85cbfdbcd320df9efc38 | 有效 | v1 |
| ACP35_S04_1 | f94258228a62a4d1a03253b8ea2d4e05d2843cea8a3c121f4459b2f410ab39c8 | 有效 | v1 |
| ACP35_S04_2 | 74a786fa60028d6d66e0311291d00f62c0fa0818fff31f96b2a66c6b54995d26 | 有效 | v1 |
| ACP35_S05_1 | a9b29c432caf0be0bd2d18a535d08b0da871b329b4441fa7368264ee789f9480 | 有效 | v1 |
| 區段：開頭 | e3d96e0afacfec3e57c11cf89d7544cf9a8c55458647895208fd7c2537ccd2e7 | 有效 | v1 |
| 區段：案例展開檢查清單 | 390f11d4c3a3911a7b189e625f9ddb464bfafda1e65f133a8029d6f181f245eb | 有效 | v1 |
| 區段：人工例外申請 | ee5a7cd22f00fc36baa7315e1f84824c87342c8698b20e1d7b9b4d66ae417014 | 有效 | v1 |
| 區段：索取清單 | 08d703314c0213e6ed881f4e041c9612ac8e16ceefea3f1a8309b5625e8c901a | 有效 | v1 |
