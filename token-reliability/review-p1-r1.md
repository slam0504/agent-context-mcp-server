## 1. 審查範圍與依據

已讀完需求規格、221 行里程碑規劃、反偷懶檢查清單、M1 切片及審查包，並檢查實際差異、解析器、排序器、相關呼叫端與測試。

- 基準 SHA：`841636214b4c766adcd80ff28babf71064621c15`
- 受審 SHA：`48e8b2190c8f9335110c0d5ff62dd2bf4370e90f`
- 差異僅涉及三個允許檔案，與審查包相符；工作樹乾淨。
- 本次只判定 M1，搜尋回應三態、凍結集評估及全庫回歸分屬後續里程碑，不宣告完整 AC-2 或全案完成。

全程未修改檔案，未執行 git 寫入。

## 2. 驗收標準逐項核對

| 核對項目 | 結果與證據 |
|---|---|
| 前置 16 個短詞不擠掉有效詞，涵蓋兩種模式 | 通過。先路由並計算有效詞名額，再保留前批有效詞。`src/agent_context/query/parser.py:122`、`tests/query/test_parser.py:119`。本次另以舊版解析器於記憶體重現缺陷，現版兩種模式皆保留 `"memory"`。 |
| 有效片段超過 16 個時標記截短 | 通過。`fragments_truncated` 依有效片段總數判定，保留前 16 個。`src/agent_context/query/parser.py:124`、`tests/query/test_parser.py:153`。另實測 15／16／17 個片段邊界。 |
| 字元上限與全短詞狀態 | 通過。字元截短仍由 `truncated` 表示，全短詞為 `searchable_count=0`。`src/agent_context/query/parser.py:45`、`tests/query/test_parser.py:161`。另實測 999／1000／1001 字元與空輸入。 |
| 中英混合、短詞與 Hypothesis 性質測試 | 通過本次可唯讀執行部分。`tests/query/test_parser.py:38`、`:103`、`:177`；驗證片段有界、有效詞不被短詞排擠，未使用核心邏輯 mock。 |
| 版本遞增及排序器版本連動 | 通過。`PARSER_VERSION="p2"`；排序器既有雜湊已引用此常數，因此不必修改排序器。`src/agent_context/query/parser.py:12`、`src/agent_context/query/ranker.py:129`、`tests/query/test_parser.py:127`。本次算得 `r1-b2bc91643ae0`。 |
| 三個上限常數不變 | 通過，仍為 1000／16／64。`src/agent_context/query/parser.py:13`、`tests/query/test_parser.py:172`。 |
| BDD／TDD 與測試有效性 | 已讀紅燈 XML：兩個新增案例分別敗於有效詞消失及缺少截短欄位，並非匯入或 fixture 失敗。證據：`.scratch/ac-runs/b2516f02/junit.xml:1`。本次將舊版解析器載入記憶體後，兩個案例均拒絕舊版、接受現版。 |
| 修改邊界與殘留檔 | 通過。實測：`/Library/Developer/CommandLineTools/usr/bin/git diff --check 8416362..HEAD` exit 0；`git --no-optional-locks status --porcelain=v1 --untracked-files=all` 無輸出。未發現刪除既有斷言、skip、stub 或越界修改。 |

執行結果分列：

- **本次實測**：以記憶體中的 pytest 外掛停用 Hypothesis 資料庫、pytest 快取及檔案擷取，排除需要 `tmp_path` 的案例；**28 passed、13 deselected，exit 0**。
- **既有執行證據**：審查包指定 log 記錄 **41 passed**；`.scratch/ac-runs/fce6593b/junit.xml:1` 記錄解析器 **14 項通過、零失敗、零略過**。這些不冒充本次完整重跑。
- **本機記憶引用**：允許的 `workflow auditor --report … --local-config …` 唯讀 CLI exit 0，四筆引用皆有效，無失敗或警告；亦已核對 `context-map.md` 有記錄來源。

## 3. 問題清單

- **[阻塞]：無。** 第一層未發現實作驗收失敗、假測試、越界或安全缺陷；第二層未發現同時符合重大三條件的問題。
- **[建議]** 審查包驗收指令使用 `/tmp/m1-preaudit`，與暫存資料應放工作目錄的規則不一致。後續請改用受忽略的 `.scratch/`，或停用 pytest 快取。證據：`review-pack-m1-r1.md:26`、`slice-m1.md:40`。
- **[領域提醒]** 原始 AC-2 使用統一的 `truncated=True` 措辭，M1 契約則分成字元與片段兩個旗標。本次依明確切片判定；M2／M4 必須將兩者納入對外截短狀態，才能完成原始需求。證據：`request.md:24`、`milestones.md:28`、`milestones.md:96`。

## 4. 未驗證項目與原因

- **13 項需要 `tmp_path` 的排序器測試未獨立重跑**：嚴格唯讀環境無法建立測試檔案。pytest 預設擷取也曾因無可寫暫存目錄而退出；調整為唯讀執行方式後，其餘 28 項通過。此環境限制未判為產品測試失敗。
- 初次自訂 pytest 啟動因提前匯入 Hypothesis 引發斷言重寫警告；已修正啟動方式，未將該次結果當成功能證據。
- 搜尋實際命中、對外三態、凍結集 recall、全庫回歸與 MVP 驗收未於本輪執行，分屬後續里程碑。
- Git 歷史及紅綠燈產物支持先測試後實作，但不足以獨立證明歷史操作由哪個代理人執行。

結論限於上述受審 SHA 的 M1 切片；無阻塞問題，保留已揭露的驗證限制。

審計結論：通過
