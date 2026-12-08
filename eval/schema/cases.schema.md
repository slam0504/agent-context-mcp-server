# 評估案例格式（cases.yaml）

本檔只說明格式，不含任何真實 prompt 或 memory 內容。真實案例與凍結後的資料集放在 `eval/local/`（整個目錄 gitignore）。

## 頂層

```yaml
cases:
  - id: ...
```

## 欄位

| 欄位 | 必填 | 說明 |
|---|---|---|
| `id` | 是 | 案例識別碼，同一檔內不可重複 |
| `partition` | 是 | `calibration` 或 `holdout` |
| `prompt` | 是 | 查詢或 prompt 原文 |
| `baseline_terms` | 是 | 給 rg 基線用的搜尋詞（`list[str]`，不可為空），獨立於 parser 撰寫 |
| `cwd` | 否 | 模擬的工作目錄 |
| `mode` | 否 | `auto` 或 `manual`，預設 `manual` |
| `expected_paths` | 否 | 草稿用：預期命中的 `canonical_path`，任一命中即算 hit |
| `must_not_return_paths` | 否 | 草稿用：不得出現在結果中的 `canonical_path` |
| `expected_content_groups` | 否 | 凍結後：以 `content_group_id` 判定的預期命中（對應 spec 8.5 的 `expected_any_of` 任一命中語意；auto 正例亦以此作為允許清單） |
| `must_not_return` | 否 | 凍結後：不得出現在結果中的 `content_group_id` |
| `must_not_inject_paths` | 否 | 草稿用：不得被自動注入的 `canonical_path` |
| `must_not_inject` | 否 | 凍結後：不得被自動注入的 `content_group_id`（草稿亦可寫 `canonical_path`，freeze 時一併轉換並驗證） |
| `rank_constraints` | 否 | 排序約束，每項 `{before, after}`，例如 current 必須排在 superseded 之前；草稿寫路徑，凍結後為 `content_group_id` |
| `project_context` | 否 | `{source, project_ids, trusted}`；草稿可省略，freeze 時以 `cwd` 解析一次後填入 |

未知欄位、重複的 `id`、不合法的 `partition` 或 `mode`、缺少 `baseline_terms` 都會被 `load_cases` 以 `ValueError` 拒絕。

## 凍結

```
python scripts/eval.py freeze --cases eval/local/drafts/<草稿>/cases.yaml --out eval/local/<name>
```

- `--out` 必須是不存在的目錄，由 freeze 建立（目錄 `0700`、檔案 `0600`）。
- 草稿旁若有 `FROZEN.sha256`，草稿的 sha256 必須相符，否則拒絕。
- 草稿路徑以索引快照內的 `canonical_path` 對應成 `content_group_id`；對應不到的路徑會全部列出並拒絕。
- 資料集分成三層：`raw/`（原始 bytes）、`index.sqlite3`（同一個 snapshot 的索引副本）、`config/`（評估設定副本，含 `source-policies.yaml`、`metadata-overrides.yaml`、`ranker.yaml`、`auto-hint.yaml` 與 `sources.local.yaml`），另有 `cases.yaml` 與 `manifest.yaml`。
- `raw/` 中與索引 `content_hash` 不符的來源檔不會複製，改列入 `manifest.yaml` 的 `raw_mismatches`。
- `manifest.yaml` 的 `scored_at` 等於 `created_at`，之後所有執行的 recency 都以此為準。

## 執行

```
python scripts/eval.py run --dataset eval/local/<name> --partition calibration [--modes manual|auto|all] [--baseline PATH] [--gates]
```

- `--modes`：預設 `manual`（僅評 `mode: manual` 案例，其餘列入 `not_evaluated`）；`auto` 僅評 `mode: auto` 案例；`all` 同時評兩種模式。
- 預設 `--modes manual` 且未提供 `--baseline` 時，JSON 與 Markdown 報告維持既有相容格式（不附帶 `auto` 與 `gates` 擴充區塊）；僅在啟用 `auto` 模式或提供 `--baseline` 時才輸出對應擴充區塊。
- `auto` 模式使用資料集凍結的 `config/auto-hint.yaml`，依 `run_search(mode="auto")` → `eligible_hints` → 與 hook 相同之選擇規則（含 `min_prompt_chars`、slash command 略過、`max_hints`、`max_total_chars`，新 session 無去重）模擬注入結果：
  - 正例：`mode: auto` 且 `expected_content_groups` 非空；負例：`mode: auto` 且 `expected_content_groups` 為空。
  - 允許清單：`expected_content_groups`（排除 `must_not_inject`）。
- `--baseline PATH`：選用，指定先前 `manual` 報告 JSON 路徑，供 `holdout` 分區判定 `manual_recall_drop`（`group_recall@5` 須為 `[0, 1]` 有限數值或 `null`，並在門檻 `detail` 記錄 baseline SHA-256、partition 與指標名稱）。
- `--gates`：啟用 spec 8.6 門檻判定；若有任一 gate 為 `fail`，程序以 exit code `2` 結束（`0` = 通過或未加 `--gates` 且評分成功，`1` = 執行或輸入錯誤）。
- Gate 語意（缺少前置資料時回傳 `n/a` 並附 `detail`，不視為失敗）：
  - `manual_recall_drop`：`holdout` 分區且提供 baseline 時，`baseline group_recall@5 - current group_recall@5 <= 0.05`；缺少 baseline 或非 `holdout` 時為 `n/a`（第一版只建立 baseline）。
  - `negative_false_injection`：負例錯誤注入數 `== 0`（依 spec 8.6 需至少 10 個負例才可判定通過；0 個負例或 1–9 個負例且 0 錯誤注入時為 `n/a`，有任一錯誤注入即 `fail`）。
  - `positive_prompt_hit_rate`：正例至少取得一筆允許提示的比例 `>= 0.80`（無正例時 `n/a`）。
  - `prompt_level_clean_precision`：收到注入的案例中，所有注入項目皆屬於允許清單的比例 `== 1.0`（無注入案例時 `n/a`）。
  - `superseded_rank_order`：已評分案例之 `rank_constraints` 成立比例 `== 1.0`（無約束時 `n/a`）。
- 執行前會重新計算 `manifest.yaml` 的 `files` 所列檔案的 sha256；任何檔案被改動或遺失都會拒絕執行。
- rg 基線需要 PATH 上有真正的 ripgrep 執行檔（`rg`）；shell function 或 alias 不算，子行程看不到。找不到時會直接報錯。
- 報告的「LIKE 逾時截斷」段落列出 LIKE 階段被 `manual_deadline_ms` 截斷的案例；這些案例的結果取決於執行速度，不可重現。

