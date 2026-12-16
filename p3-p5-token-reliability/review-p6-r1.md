## 1. 審查範圍與依據

已讀完指定的 request、milestones、audit-checklist、slice 及 review-pack 全文，並讀完本輪三個變更檔案、相關評分程式與執行紀錄。

- 基準 SHA：`c1edb1beb26c9a66c83682eb5531d4d99fca7955`
- 受審 SHA：`9839546906298c7ea01961d4ab816ba5e9475928`
- 實際 diff 為三個允許檔案、833 行新增；工作樹乾淨，未見禁止檔案變更。
- 本機記憶引用經唯讀 `agent_context.cli workflow auditor --report … --local-config …` 查驗，exit 0，無 failures 或 warnings。

全程未修改檔案、未執行 git 寫入。本輪僅審 M6／AC-5，不將啟用 auto_hint、調整門檻或建立新 holdout 等非目標列為阻塞。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| SQLite 唯讀與單一交易 | 符合。`scripts/calibration_autohint_diag.py:333` 使用 `mode=ro&immutable=1`；`:339`、`:343` 設定兩項 PRAGMA；`:348`、`:380` 執行 BEGIN／ROLLBACK。本次以真實連線加 SQL trace，觀察到一條連線及各一次 BEGIN／ROLLBACK。 |
| 預設 calibration、拒絕 holdout 掃描 | 符合。`:313` 篩選 calibration，`:472` 設定預設分割，`:487` 拒絕其他分割。本次執行 CLI 加 `--partition holdout --sweep-thresholds`，exit 2。 |
| 拒絕凍結目錄內輸出 | **部分符合，存在阻塞。** `:73`、`:504` 可拒絕一般路徑與符號連結；本次指定凍結目錄內輸出，exit 2。但未涵蓋硬連結，見問題 B1。 |
| 漏失正例診斷與啟用缺口 | 有實作。`:133` 輸出切詞、coverage 分母與拒絕原因；`:246` 輸出啟用缺口。本次真實資料重算為 16 案、6 個正例、2 個命中，漏失分類為 coverage 3 案、CJK 未檢索 1 案，與既有報告一致。 |
| 凍結集雜湊與權限不變 | 正常診斷路徑符合。`:310`、`:384` 驗證凍結檔，`:311`、`:385` 比較完整目錄樹。本次一般診斷及 20 組 calibration 掃描後，雜湊與權限一致；目錄均為 `0700`、檔案均為 `0600`。輸出寫入後的保證仍有 B1 缺口。 |
| 報告隱私與重複執行 | `:186` 僅輸出診斷摘要，`:47` 清理來源標籤。本次報告未含 `/Users/`、`/home/`、`/private/`；排除 `generated_at` 後與既有報告完全相同。語料原文排除斷言見 `tests/evalkit/test_calibration_diag.py:225`。 |
| 測試與變更邊界 | 新增測試走真實 CLI、合成凍結集，未 mock 核心檢索，見測試檔 `:61`、`:89`、`:150`。既有驗收 log `../tw-p3-p5-token-reliability/logs/m6-r1-verify.log:2` 記錄 15 passed。本次 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/pytest -s -p no:cacheprovider tests/evalkit/test_gates.py -q -W error` exit 0，9 passed。 |

`raise SystemExit(main())`（腳本 `:543`）是正常 CLI 結束處理，不構成問題。診斷報告中的正例命中率未達啟用門檻，也不是本里程碑的測試失敗。

## 3. 問題清單

- **[阻塞] B1：外部輸出檔若為凍結檔的硬連結，會覆寫凍結內容，且仍可能回報成功。**  
  證據：`scripts/calibration_autohint_diag.py:73` 只比較路徑與解析後的父目錄；硬連結位於外部時不會被拒絕。`:519` 的 `write_text()` 會直接截斷既有檔案，因此也會修改共享同一 inode 的凍結檔。凍結集最後檢查在 `:384`，早於輸出寫入，之後 `:539` 直接回傳成功。測試 `tests/evalkit/test_calibration_diag.py:255` 起僅涵蓋直接路徑與符號連結。  
  這違反 AC-5 的凍結檔不變要求，屬第一層資料損毀阻塞。應採用不會覆寫既有 inode 的輸出方式，並新增硬連結回歸測試。本次未執行破壞性重現。

- **[建議] 區分 CJK 未檢索的觀察與原因判定。**  
  `scripts/calibration_autohint_diag.py:176` 只要查詢包含 CJK 且預期文件未出現在結果，就分類為 `cjk_phrase_unretrieved`，尚未排除範圍、排序或候選上限。建議標示為待確認原因，避免將分類直接當成切詞缺陷證據。

- **[領域提醒] shadow 負例可用數目前是固定值。**  
  `scripts/calibration_autohint_diag.py:292` 固定回報 `reviewed_shadow_negatives_available: 0`，沒有讀取人工確認紀錄。應說明是「本次未提供／未量測」，避免被解讀為已確認本機完全沒有合格負例。

第二層發現未達重大三條件，未另列阻塞。

## 4. 未驗證項目與原因

- 完整 15 項測試未能在本次獨立重跑：pytest 的輸出擷取需要建立暫存檔，被唯讀沙盒攔下，exit 1；尚未進入測試執行，不能算產品測試失敗。既有 15 passed 紀錄與本次 9 passed 已分開列示。
- CLI 成功寫出報告、輸出權限及符號連結情境，依既有測試與 log 核對；本次沒有重新寫檔。
- B1 的硬連結破壞性重現未執行；判定依實際程式資料流與檔案寫入語意。
- 全庫回歸、嚴格延遲及 MVP 總驗收屬 M7，本輪未執行。

審計結論：需修正
