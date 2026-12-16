## 1. 審查範圍與依據

已讀完指定六份審計依據、三個變更檔案、相關評分程式及本輪驗收紀錄；依反偷懶清單執行讀檔、對抗查證及雙層阻塞判定。

- 基準 SHA：`c1edb1beb26c9a66c83682eb5531d4d99fca7955`
- 受審 SHA：`c6f044d0bb189f7573a90bcbf11bf298adbc468e`
- 實際差異僅三個允許檔案，共新增 953 行；工作樹乾淨。
- 本輪限 M6／AC-5；未將啟用 auto_hint、調降門檻或建立新保留集等非目標列為阻塞。

全程未修改檔案、未執行 git 寫入。

## 2. 驗收標準逐項核對

| 項目 | 結果與證據 |
|---|---|
| SQLite 唯讀、單一交易 | 符合。`scripts/calibration_autohint_diag.py:374` 使用 immutable 唯讀 URI；`:380`、`:384` 設定兩項 PRAGMA；`:389`、`:421` 執行 BEGIN／ROLLBACK。本次以 `python -B -c` 載入腳本並對真實連線加 SQL trace，確認一條連線、各一次 BEGIN／ROLLBACK，exit 0。 |
| calibration 分割隔離 | 符合。腳本 `:354` 篩選 calibration，`:522` 拒絕其他分割。實測：`python -B scripts/calibration_autohint_diag.py --frozen <真實凍結集> --partition holdout --sweep-thresholds --out .scratch/readonly-audit-m6.json` exit 2。 |
| 拒絕凍結目錄內輸出 | 符合。腳本 `:74`、`:539` 檢查原始及解析後路徑。實測指定凍結目錄內輸出，exit 2；符號連結斷言見 `tests/evalkit/test_calibration_diag.py:264`。 |
| 前輪 B1：硬連結覆寫 | 已修正。腳本 `:96`、`:545` 拒絕共享 inode；`:564` 建立獨立暫存檔，`:574` 原子替換，`:590` 寫出後再次驗證凍結集。測試 `:296` 涵蓋 manifest 與 SQLite 外部硬連結，並於 `:338` 起核對內容及完整目錄快照。 |
| 漏失正例診斷與啟用缺口 | 符合。腳本 `:225` 輸出覆蓋率分母、切詞及拒絕原因，`:311` 輸出啟用缺口。本次真實資料重算為 16 案、6 個正例、2 個命中，漏失為 coverage 3 案及 CJK 查詢目標未進入前 K 筆結果 1 案，exit 0。 |
| 凍結集雜湊與權限不變 | 本次一般診斷及 20 組 calibration 掃描後，完整快照相同，目錄均為 `0700`、檔案均為 `0600`，exit 0。程式檢查見腳本 `:105`、`:425`、`:590`；寫出流程的不變斷言見測試 `:290`。 |
| 隱私與重複執行 | 本次報告未含 `/Users/`、`/home/`、`/private/`；排除時間及掃描附加欄位後，兩次結果相同，exit 0。語料原文排除斷言見測試 `:229`；報告欄位見腳本 `:454`。 |
| 測試品質與執行紀錄 | 測試使用合成凍結集與真實 CLI，未 mock 核心檢索；見測試 `:61`、`:150`、`:317`。`../tw-p3-p5-token-reliability/logs/m6-r2-verify.log:1` 記錄 16 passed。本次實測：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -s -p no:cacheprovider tests/evalkit/test_gates.py -q -W error` exit 0，9 passed。 |
| 修改邊界與約束 | 實際 diff 僅三個允許檔案，未修改 config 或禁止檔案；`git diff --check c1edb1beb26c9a66c83682eb5531d4d99fca7955 HEAD` exit 0。本機記憶引用經授權的唯讀 `workflow auditor --report … --local-config …` 查驗，exit 0，無 failures／warnings。 |

`raise SystemExit(main())` 是正常 CLI 結束處理。正例命中率低於啟用門檻，是診斷結果，不是 M6 驗收失敗。

## 3. 問題清單

- **[阻塞]：無。** 前輪 B1 已由寫入流程及新增回歸測試處理，未發現其他第一層硬阻塞或符合第二層重大三條件的問題。
- **[建議]：** 將本次 SQL trace 查證加入自動化測試。目前測試 `tests/evalkit/test_calibration_diag.py:188` 主要核對報告旗標，未直接斷言連線 URI 及交易次數。
- **[領域提醒]：** 診斷仍顯示命中率不足、缺少過期內容排序配對，且未提供人工確認 shadow 負例；這些供後續啟用決策使用，不代表已符合啟用條件。證據：腳本 `:331`、驗收紀錄 `:13`、`:29`。

前輪 CJK 原因過度推定已於腳本 `:215` 改為觀察描述並列出可能因素；shadow 負例固定為零的問題已於 `:332` 改為未提供。

## 4. 未驗證項目與原因

- 本次未重跑需要建立合成資料、硬連結及寫出 JSON 的完整測試，因其必須寫入檔案，超出嚴格唯讀範圍；16 passed 屬既有執行紀錄。
- 原 `.scratch/diag/calibration-report.json` 目前不存在，未完成原 JSON 的逐欄比較；本次獨立重算結果已與保存 log 的指標核對。
- 首次內聯查證使用 heredoc，被沙盒拒絕建立暫存檔，exit 1；改用 `python -B -c` 後完成唯讀查證，exit 0。此為執行環境限制。
- 未執行檔案變異測試、全庫回歸及嚴格延遲驗收；後兩項屬 M7，本輪未作通過宣稱。

審計結論：通過
