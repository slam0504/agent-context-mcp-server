## 1. 審查範圍與依據

本輪未發現阻塞問題；M6／AC-5 可通過。

已讀完指定六份依據、診斷腳本、測試、驗收測試清單及本輪完整執行紀錄，並查閱相關評分、凍結檔驗證與路徑掃描程式。依反偷懶清單進行對抗查證及雙層阻塞判定。

- 本輪修正基準：`bb1b805c16ac90ffdd0ccfbb138d9c0af4a621c4`
- 受審 SHA：`86bb425f7d119f3f516c5196debae22e9c8661a2`
- 本輪差異僅 `tests/evalkit/test_calibration_diag.py` 一行；工作樹乾淨。
- 已辨識前輪後同步整合分支帶入的其他里程碑變更，未將其誤列為本輪越界修改。
- 全程未修改檔案、未執行任何 git 寫入。

以下相對路徑以目標工作目錄為準。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| 本輪修正沒有弱化測試 | 符合。`tests/evalkit/test_calibration_diag.py:233` 將字串改為串接，`:243`、`:244` 仍檢查報告及標準輸出。獨立以 Python AST（程式語法結構）摺疊常數後比較前後版本，結果完全相同，exit 0。 |
| 路徑掃描相容性 | 符合。掃描器 `scripts/verify_mvp.py:849` 會逐行尋找路徑字串；既有寫法見 `tests/test_verify_mvp.py:18`。本次直接呼叫 `step_path_leak_scan(Path.cwd())`，exit 0，306 個追蹤檔案、0 命中。未修改掃描器或新增豁免。 |
| SQLite 唯讀與單一交易 | 符合。`scripts/calibration_autohint_diag.py:374` 使用 `mode=ro&immutable=1`；`:380`、`:384` 設定 PRAGMA；`:389`、`:421` 執行 BEGIN／ROLLBACK。本次透過保留真實連線的追蹤包裝，確認一條連線、各一次 BEGIN／ROLLBACK，exit 0。 |
| calibration 分割隔離 | 符合。腳本 `:354` 僅選 calibration，`:522` 拒絕其他分割。實測：`PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B scripts/calibration_autohint_diag.py --frozen /Users/eason/playground/project/agent-context-mcp-server/eval/local/real-c1-20261211-v2 --partition holdout --sweep-thresholds --out .scratch/audit-m6-r3.json` exit 2，明確拒絕。 |
| 禁止寫入凍結目錄 | 符合。腳本 `:74`、`:539` 檢查原始及解析後路徑。本次指定凍結目錄內輸出，CLI exit 2。符號連結測試見 `tests/evalkit/test_calibration_diag.py:264`。 |
| 前輪硬連結覆寫問題 | 修正仍存在。腳本 `:96`、`:545` 檢查共享 inode；`:564` 建立獨立暫存檔，`:574` 原子替換，`:590` 再驗證凍結集。測試 `:326`、`:332` 分別涵蓋 manifest 與 SQLite 硬連結，`:338` 核對內容未變。 |
| 漏失正例診斷及啟用缺口 | 符合。腳本 `:225` 輸出覆蓋率分母、切詞與拒絕原因；`:311` 輸出啟用缺口。本次真實資料重算為 16 案、6 個正例、2 個命中，漏失原因為 coverage 3 案及 CJK 查詢目標未進入前 K 筆結果 1 案；與保存 log 逐欄相符，exit 0。 |
| 凍結集雜湊、權限與重複執行 | 符合。本次一般診斷及 20 組 calibration 門檻掃描後，完整目錄快照相同，目錄均為 `0700`、檔案均為 `0600`；排除時間及掃描附加欄位後，報告一致，exit 0。程式檢查見腳本 `:105`、`:425`。 |
| 報告隱私 | 本次重算報告未含案例 prompt 原文、目前家目錄及受檢查的絕對路徑字首，exit 0。合成語料排除斷言見測試 `:229`；報告欄位見腳本 `:454`。 |
| 測試品質與執行紀錄 | 測試使用合成凍結集及真實 CLI，未 mock 核心檢索，見測試 `:61`、`:150`、`:317`。保存紀錄 `../tw-p3-p5-token-reliability/logs/m6-r3-verify.log:2` 為 **52 passed**。本次實測：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -s -p no:cacheprovider tests/evalkit/test_gates.py -q -W error` exit 0，**9 passed**。 |
| 修改邊界與設定不變 | 本輪僅修改允許的測試檔。`/Library/Developer/CommandLineTools/usr/bin/git diff --check bb1b805 HEAD` exit 0。對原始基準比較，`config/`、schema 與三方契約均未變；診斷腳本及測試相較前輪僅有本輪字串修正。 |
| 本機記憶約束 | `../tw-p3-p5-token-reliability/context-map.md:35` 已記錄引用。以授權的唯讀 `agent_context.cli workflow auditor --report …/slice-m6.md --local-config …` 查驗，exit 0，四個引用均有效，無 failures／warnings。 |

## 3. 問題清單

- **[阻塞]：無。** 未發現第一層硬阻塞，亦未發現同時符合重大三條件的第二層問題。本輪修改保留相同斷言值，不能因其避開原始碼字串掃描便認定為篡改測試。
- **[建議]：** 將 SQL 連線 URI 與交易次數追蹤納入自動化測試。目前 `tests/evalkit/test_calibration_diag.py:188` 主要檢查報告旗標；本次已獨立查證真實連線，但此保障尚未完整自動化。
- **[領域提醒]：** 正例命中率仍為 `2/6`，缺少過期內容排序配對，凍結集也未提供人工確認 shadow 負例。見本輪 log `:13`、`:26`、`:29`。這些是後續啟用決策的缺口；本輪通過不代表可以啟用 auto_hint、調降門檻或使用既有 holdout 調參。

## 4. 未驗證項目與原因

- 未重跑完整 52 項測試及 CLI 寫出流程，因其會建立合成資料、連結與 JSON，超出嚴格唯讀範圍。**52 passed 是保存紀錄；本次獨立重跑為 9 passed。**
- `.scratch/diag/calibration-report.json` 在目前工作目錄不存在，無法核對原始完整 JSON；已在記憶體重算並逐欄比對保存 log。
- 未重新執行 BDD 紅燈流程。已讀 `../tw-p3-p5-token-reliability/red-p6.md:23`，其明示為事後回放；`:28` 顯示新 CLI 尚不存在時於目標斷言失敗，不能據此證明歷史執行順序。
- 未執行變異測試、全庫回歸或嚴格延遲驗收；後兩項屬 M7。
- 首次 SQL 追蹤查證因查證程式的參數命名衝突而 exit 1；修正記憶體內包裝後重跑 exit 0，未修改受審檔案。
- 初次系統 git 包裝器回報無法建立工具快取；後續改用原生 git 完成唯讀核對，未要求放寬沙盒。

審計結論：通過