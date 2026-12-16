## 1. 審查範圍與依據

本輪發現一項阻塞：新增收錄錯誤查詢未符合單一唯讀交易要求。

已讀完指定的 request、milestones、checklist、slice 與 review pack，並檢查四個變更檔全文、CLI 呼叫路徑及 SQLite 連線實作。

- 基準 SHA：`841636214b4c766adcd80ff28babf71064621c15`
- 受審 SHA：`2f66e38c8f51df4a8650be0ed2f97b9f781d7129`
- 差異僅涉及允許的四個檔案；工作樹無未提交變更。
- 下列程式路徑皆相對於指定工作目錄。全程未修改檔案或執行 Git 寫入。

## 2. 驗收標準逐項核對

| 核對項目 | 結果與證據 |
|---|---|
| AC-1／ACTR_S03_1：統計與明細 | 實作包含總數、分類計數及四項明細欄位：`src/agent_context/runtime/doctor.py:465`、`:509`、`:839`、`:950`。測試透過真實 `sync.rebuild` 產生 `too_large`、`utf8_decode`，再呼叫 CLI：`tests/runtime/test_doctor_cli.py:217`。 |
| 同步狀態維持 `clean` | `collect` 沿用 `observe` 結果，未以收錄錯誤覆寫狀態：`src/agent_context/runtime/doctor.py:270`、`:288`。測試斷言兩種輸出皆為 `clean`、exit 0：`tests/runtime/test_doctor_cli.py:229`、`:247`。 |
| ACTR_S03_2：異常時空結構 | 無索引或讀取失敗時使用空結構：`src/agent_context/runtime/doctor.py:279`、`:311`、`:482`。缺 DB、版本不符、缺表測試見 `tests/runtime/test_doctor_states.py:573`。 |
| 既有狀態比對 | `_expected` 增加空結構，未刪除既有狀態斷言：`tests/runtime/test_doctor_states.py:89`、`:141`。 |
| renderer 不帶尾端換行 | 實作與測試符合：`src/agent_context/runtime/doctor.py:861`、`:1003`；`tests/runtime/test_doctor_cli.py:256`。 |
| 輕量匯入與 CLI 參數 | 實測：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -p no:cacheprovider --capture=sys tests/runtime/test_doctor_cli.py::test_doctor_is_a_subcommand_with_only_the_config_options_and_json tests/runtime/test_doctor_cli.py::test_importing_the_cli_does_not_load_doctor_or_the_sync_core -q -W error` exit 0，**2 passed**。 |
| 案例總數 | 同一環境以 `--collect-only` 收集兩個驗收檔，exit 0，**49 tests collected**；與已讀取的 `logs/m3-r1-verify.log:1` 所載 49 passed 一致，但收集不代表重跑通過。 |
| 唯讀連線與單一交易 | 使用 `schema.open_reader`，但**未符合單一交易要求**，詳見阻塞 B1。 |
| 約束引用 | 已核對 `context-map.md:42` 的引用；實測指定 `workflow auditor --report …/review-pack-m3-r1.md --local-config …/sources.local.yaml` exit 0，四項引用有效、`failures=[]`。 |

## 3. 問題清單

- **[阻塞] B1：`_read_index` 的多次查詢未共用單一讀取交易。**  
  證據：`src/agent_context/runtime/doctor.py:453` 開啟連線後，於 `:457`、`:458`、`:461`、`:465` 分別讀取 meta、來源、repo 與收錄錯誤，沒有 `BEGIN`；`src/agent_context/store/schema.py:267` 明確使用 `isolation_level=None`，`:269` 的 `query_only=ON` 只限制寫入，不會建立跨查詢快照。  
  對抗查證結果：`open_reader` 本身確實沒有包住這些查詢的交易；既有 `src/agent_context/query/snapshot.py:59` 則有明確 `BEGIN`。因此同步程序若在查詢之間提交，報告可能混用不同版本的資料。  
  雖然缺少交易的寫法原已存在，M3 擴充此讀取流程後仍須符合 `slice-m3.md:35` 與 `milestones.md:54` 的明確要求。此項屬**第一層「規格未達」**，不以第二層重大三條件判定。請在 `_read_index` 內建立單一唯讀交易、確保關閉，並補上快照一致性測試；不需修改禁止檔案。

- **[建議] 補強文字輸出的精確斷言。**  
  `tests/runtime/test_doctor_cli.py:251` 目前只檢查種類與檔名出現；若文字輸出漏掉總數、分類計數、來源 ID 或 message，仍可能通過。建議核對完整摘要與各筆明細。

- **[建議] 釐清 BDD 文件的缺表退出碼。**  
  `docs/acceptance/token-reliability.md:68` 將異常案例退出碼概括為 1，但 `tests/runtime/test_doctor_states.py:606` 要求缺表時維持 `clean`／exit 0；既有缺表行為亦如此（`:448`）。應修正文案，避免後續驗收誤讀；本項不要求改變既有狀態語意。

- **[領域提醒] 無其他新增提醒。** 已明列的非目標未列為阻塞。

## 4. 未驗證項目與原因

- **完整 49 個測試未獨立重跑**：fixtures 需要建立檔案、資料庫及執行 rebuild，與本次嚴格唯讀限制不符。既有 log 的 49 passed 僅作外部執行證據。
- **TDD 原始失敗原因未驗證**：歷程顯示測試提交先於實作，但未取得紅燈執行 log，不能僅憑提交名稱確認不是假紅。
- **併發提交造成混合快照的情境未實測**：B1 依實際連線設定與完整控制流程判定，未宣稱已重現併發錯誤。
- MCP、凍結集與全庫回歸屬其他里程碑，本輪未執行；未觸碰受保護資料。
- MCP 記憶查詢因互動核准不可用而取消；已改用明示允許的唯讀 `workflow auditor` CLI 完成引用查核。

審計結論：需修正
