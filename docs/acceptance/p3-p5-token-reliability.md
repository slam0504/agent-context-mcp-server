# 驗收規格：目錄掃描加速、查詢延遲最佳化與自動提示診斷強化（P3–P5）

- 主題：在不改變掃描範圍、SQLite `SCHEMA_VERSION = 1`、三方唯讀契約與 `auto_hint.mode="off"` 出貨預設的前提下，以 `os.scandir`＋顯式 `lstat` 加速目錄索引（P3-1）、以最多 3 執行緒平行解析 `cwd` 祖先且維持嚴格 fail-closed（P4-1）、將 `run_get` 改為主鍵可見性先查加單一群組代表計算（P4-2）、為 Hook Shadow 紀錄防截斷瘦身並補齊匯出 `truncated` 與截斷前統計（P5-1），以及建立唯讀校準集 `auto_hint` 診斷工具與 §8.5 保留集防洩漏護欄（P5-2）
- ID 前綴：ACP35

## 案例展開檢查清單

| 項目 | 是否適用 | 對應情境或不適用原因 |
|---|---|---|
| 正常流程 | 適用 | ACP35_S01_1, ACP35_S02_1, ACP35_S03_1, ACP35_S04_1, ACP35_S04_2, ACP35_S05_1 |
| 輸入邊界值 | 適用 | ACP35_S02_1（單層目錄不建執行緒池 vs 多層目錄上限 3 worker）, ACP35_S04_1（20 筆候選 `<= 8192` bytes 不截斷 vs 超長 `prompt_text` 觸發 `_fit` 截斷仍保留頂層統計） |
| 無效輸入 | 適用 | ACP35_S05_1（`--out` 指向 `--frozen` 目錄內部，或要求對 `holdout` 執行門檻掃描時拒絕並回傳非 0 退出碼） |
| 權限不足 | 適用 | ACP35_S01_1（子目錄無讀取權限或 `lstat` 失敗寫入 `SlugIndexError` 並使 `ownership_complete=False`）, ACP35_S03_1（跨專案、`excluded`、`manual-only` 於 `auto` 模式及同組跨範圍複本皆回傳逐字一致之 `not_found`） |
| 外部相依失敗 | 適用 | ACP35_S01_1（列舉中項目消失 `FileNotFoundError` 靜默忽略）, ACP35_S02_2（任一層祖先 `directory_project_id` 拋出 `OSError` 時整組撤銷信任 `trusted=False`） |
| 重複或併發操作 | 適用 | ACP35_S02_1, ACP35_S02_2（多執行緒併發祖先解析完成收斂、零孤兒執行緒）, ACP35_S05_1（`mode=ro&immutable=1` 重複執行冪等且凍結檔雜湊零變動） |
| 狀態轉換 | 適用 | ACP35_S04_1, ACP35_S04_2（`observed_state` 為 `running`/`requested` 非 `clean` 時維持 `would_notify=True` 略過搜尋，並於報表按狀態分佈統計） |
| 真實入口路徑 | 適用 | ACP35_S04_2（`scripts/shadow_report.py` CLI 入口）, ACP35_S05_1（`scripts/calibration_autohint_diag.py` CLI 子程序入口） |

## 人工例外申請

無。

## 索取清單

無。

## ACP35_S01 目錄掃描 os.scandir 加速、FD 收斂與錯誤語意保留

```gherkin
Scenario: 目錄掃描以 os.scandir 與顯式 stat 取代逐檔 Path 建構並在遞迴前關閉當層描述元
  Given 掃描根目錄下包含大量一般檔案、巢狀子目錄、exclude_dirs、符號連結、列舉中消失項目與無權限或 stat 失敗項目
  When 執行 build_slug_index 與 plan_run 建立目錄歸屬索引
  Then 直接透過 os.scandir 與 DirEntry.stat(follow_symlinks=False) 列舉而不呼叫 Path.iterdir、每層於遞迴子目錄前先關閉 ScandirIterator，且 dirs_by_slug、SlugIndexError 與 ownership_complete=False 語意完全一致
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACP35_S01_1 | 對含多層子目錄、大量一般檔案、`exclude_dirs`、符號連結、動態消失項目與無權限／`stat` 錯誤項目之 `scan_roots` 執行 `build_slug_index` 與 `plan_run` | `_descendant_dirs` 期間 `Path.iterdir` 呼叫次數為 `0`、同時開啟之 `ScandirIterator` 深度上限為 `1`（先 `close` 後遞迴）；`FileNotFoundError` 靜默忽略、符號連結跳過、權限與 `stat` `OSError` 均記入 `SlugIndexError` 且 `plan_run.ownership_complete` 為 `False`，有效目錄之 `dirs_by_slug` 排序與指紋完全正確 | 正常 | 新增 | integration | fake（於 `tmp_path` 建立多層目錄樹搭配 `os.scandir` 追蹤包裝器、真實權限拒絕與錯誤注入驗證） |

## ACP35_S02 平行 cwd 祖先目錄解析與嚴格 Fail-Closed 信任撤銷

```gherkin
Scenario: ProjectResolver.session_context 以受限執行緒池平行解析多層祖先並在任一層失敗時整組撤銷信任
  Given 呼叫端傳入單層或多層巢狀 cwd 路徑及選用 claude_slug_aliases 設定
  When 執行 ProjectResolver.session_context 解析專案歸屬集合
  Then 多層目錄以最多 3 個 worker 平行呼叫模組層級 directory_project_id 並於返回前完整收斂、單層不建執行緒池，且任一層拋出 OSError 時一律回傳空 project_ids 與 trusted=False
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACP35_S02_1 | 分別對多層巢狀目錄（至少 4 層祖先）與單層根下目錄執行 `ProjectResolver.session_context` 並量測併發度與返回後執行緒狀態 | 多層目錄實際產生平行執行（同時活躍 worker 數 `>= 2` 且 `<= 3`）、解析之 `project_ids` 與 `trusted=True` 與循序結果完全相等、函式返回時無殘留 worker 執行緒；單層目錄（`len(dirs) <= 1`）不建立 `ThreadPoolExecutor`；別名查表不增加額外 `canonical_path` 呼叫 | 正常 | 新增 | unit | fake（於 `tmp_path` 建立多層 Git／一般目錄並以執行緒同步探針包裝模組層級 `directory_project_id` 驗證） |
| ACP35_S02_2 | 多層祖先平行執行期間，令首層、中層或末層其中一個祖先的 `directory_project_id` 拋出 `OSError` 而其餘層同時成功回傳專案 ID | `session_context` 等待所有已派發 worker 收斂結束後整組撤銷信任，回傳 `trusted` 為 `False`、`project_ids` 嚴格為空 `frozenset()`（零部分專案殘留）且 `error` 非空 | 錯誤 | 新增 | unit | fake（於 `tmp_path` 以併發事件同步成功 worker 與拋出 `OSError` 之 worker 驗證 fail-closed 收斂） |

## ACP35_S03 run_get SQL 主鍵可見性先查與單一群組代表文件篩選

```gherkin
Scenario: run_get 先以主鍵驗證目標文件可見範圍再僅對同內容群組計算代表排序與複本數
  Given SQLite 索引（維持 SCHEMA_VERSION=1）包含多個不同內容群組及同群組跨來源／跨專案複本
  When 以不同 scope、mode 與 ProjectContext 呼叫 run_get 取回不存在、隱藏、跨專案、非代表複本或代表文件
  Then 先透過主鍵 SQL 檢查目標可見性（不可見立即回一致 not_found 且不執行群組代表查詢），可見時僅針對該 content_group_id 計算代表與 duplicate_count，語意與既有契約 100% 一致
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACP35_S03_1 | 於含多群組與多複本（canonical vs mirror、main checkout vs worktree、同組跨專案複本、`excluded`、`manual-only`）之 `SCHEMA_VERSION=1` 索引執行 `run_get` 並追蹤 SQL 查詢計畫 | `SCHEMA_VERSION` 維持 `1`；跨專案、`excluded`、`manual-only`（`auto` 模式）、不存在文件與「同組另有可見複本但所請複本本身跨範圍」均由第一步主鍵查詢直接攔截並回傳逐字相同之 `not_found`（不執行全表視窗排序）；可見之非代表複本單次同組查詢即回 `not_representative` 指向代表文件；代表文件回傳正確內容與可見同組 `duplicate_count` | 權限 | 新增 | integration | fake（於 `tmp_path` 經真實 writer 建立多群組多複本索引，搭配 SQL trace 與 `EXPLAIN QUERY PLAN` 驗證） |

## ACP35_S04 Hook Shadow 紀錄防截斷瘦身、匯出補齊 truncated 與增強診斷統計

```gherkin
Scenario: Hook Shadow 決策紀錄精簡未入選候選並保留截斷前統計，且匯出與分析報表完整呈現截斷與略過分佈
  Given auto_hint 設為 shadow 模式，索引處於 clean（含最多 20 筆搜尋候選）或 running／requested 同步狀態
  When 觸發 UserPromptSubmit hook 寫入 shadow JSONL 並執行 export_negative_candidates 與 shadow_report 分析
  Then 20 筆候選之一般搜尋決策小於等於 8192 bytes 不截斷且入選候選完整原樣保留 score_breakdown、超長截斷時仍保留頂層拒絕與入選統計、負例匯出每筆含 truncated 旗標，且同步中維持不搜尋並按 observed_state 統計略過分佈
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACP35_S04_1 | 於 `shadow` 模式下對含 20 筆匹配文件之 `clean` 索引執行 `UserPromptSubmit` hook（一般長度 prompt 與觸發 `_fit` 裁切之超長 `prompt_text`），並測試 `running`/`requested` 非 `clean` 狀態 | 一般 20 筆候選（含真實長路徑）單筆 JSONL `<= 8192` bytes（`SHADOW_RECORD_MAX_BYTES = 8192`）且 `truncated` 為 `False`；入選候選完整原樣保留 7 項特徵 `{raw, normalized, weight}` 之 `score_breakdown`，未入選候選保留 `source_root_id`、`relative_path`、`accepted=False`、`reject_reason` 與精簡 `score`/`coverage`（不含嵌套 `score_breakdown`）；頂層含裁切前 `candidate_total`、`accepted_sources`、`rejection_reasons` 且在超長 `prompt_text` 觸發 `truncated=True` 後仍完整保留；非 `clean` 狀態維持 `would_notify=True` 且不執行搜尋 | 邊界 | 新增 | integration | fake（於 `tmp_path` 建立 20+ 份測試文件索引並呼叫真實 hook 決策與 `shadowlog` 寫入驗證） |
| ACP35_S04_2 | 對混合新格式（含未截斷、超長截斷與不同 `observed_state` 之 `would_notify`）與舊格式（無頂層統計欄位）之 shadow 目錄執行 `export_negative_candidates` 與 `scripts/shadow_report.py` CLI | 匯出檔案權限為 `0600`、預設不含 `prompt_text`，每筆匯出列皆含布林 `truncated` 欄位（舊格式安全回退 `False`）；`analyze_shadow_dir` 與 `shadow_report.py --format json` 即使面對尾端候選被裁切的紀錄仍能精確還原全部 `rejection_reasons` 與 `accepted_sources` 計數，並輸出 `would_notify` 各 `observed_state` 分佈 | 入口 | 新增 | integration | fake（於 `tmp_path` 構造新舊格式與截斷 shadow JSONL，呼叫 `export_negative_candidates` 與 `shadow_report.py` CLI 子程序驗證） |

## ACP35_S05 唯讀校準集 auto_hint 診斷工具與 §8.5 保留集防洩漏護欄

```gherkin
Scenario: 校準集診斷腳本以唯讀 immutable 模式拆解自動提示漏失成因並嚴格拒絕寫入凍結集或掃描保留集門檻
  Given 隔離目錄中存在具 manifest.yaml 雜湊鎖定之凍結評估集（含 calibration 與 holdout 分割）
  When 連續執行 scripts/calibration_autohint_diag.py 分析 calibration，並嘗試非法輸出至凍結目錄或對 holdout 執行門檻掃描
  Then 合法執行以 mode=ro&immutable=1 退出 0 並輸出覆蓋分母／CJK 切詞診斷與 §8.6 啟用缺口（重複執行結果一致、零本機路徑外洩、凍結檔雜湊與權限零變動），非法輸出路徑或 holdout 門檻掃描均以非 0 退出碼拒絕
```

| 案例 ID | 描述 | 預期結果 | 類型 | 行為狀態 | 自動化手段 | 資料計畫 |
|---|---|---|---|---|---|---|
| ACP35_S05_1 | 對隔離合成凍結評估集連續執行 `scripts/calibration_autohint_diag.py` CLI，並測試 `--out` 指向 `--frozen` 內部與對 `holdout` 請求門檻敏感度掃描之防呆拒絕 | 預設僅分析 `calibration` 並以 `mode=ro&immutable=1`、`PRAGMA query_only=ON` 唯讀執行成功（exit `0`），報告含漏失正例之 `coverage` 分母／CJK 切詞明細與 §8.6 啟用缺口且不含任何本機絕對路徑，雙次重播除時間戳外完全一致；`--out` 落於 `--frozen` 內或對 `holdout` 掃描門檻皆回傳非 `0` 退出碼且不產生非法輸出；執行前後凍結集全部檔案 SHA-256 與 `0700`/`0600` 權限完全不變 | 入口 | 新增 | integration | fake（於 `tmp_path` 建立含 CJK／混合詞漏失案例之合成凍結集，以 CLI 子程序與 `_verify_frozen_files` 驗證） |
