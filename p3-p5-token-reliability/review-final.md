## 1. 審查範圍與依據

本次功能核對未發現已確認的程式缺陷，但 **M7 必要的核准鏈驗證證據尚未齊備，不能核定結案**。

- 基準：`ee05b57`；受審 HEAD：`db49fd5cda8237b8d3428fe1f21ad0fd4c6b797a`。
- 已讀指定需求、160 行規劃、反偷懶檢查清單及審查包，並核對實作、測試差異與保存結果。
- 工作樹乾淨；全程未修改檔案、未執行 git 寫入。
- 以下程式路徑相對於目標工作目錄；`R` 代表本次提供的 `scratch/tw-p3-p5-token-reliability/` 完整路徑。

## 2. 驗收標準逐項核對

| 項目 | 核對結果與證據 |
|---|---|
| AC-1：掃描等價性、描述元關閉及錯誤處理 | 實作符合。`src/agent_context/ownership/slug.py:219` 使用 `scandir`，`:225` 明確禁止追蹤符號連結，`:241` 離開 iterator 後才排序及遞迴。`tests/ownership/test_slug_scandir.py:257` 驗證未使用 `Path.iterdir`、同時開啟數為 1，`:273` 驗證錯誤及 `ownership_complete=False`。跨模組測試差異僅遷移錯誤注入位置，未移除原斷言。保存通過證據：`R/acceptance-run-final.md:48`。 |
| AC-2：受限平行解析及整組撤銷信任 | 實作符合。`src/agent_context/ownership/resolver.py:301` 保留單層直接執行，`:306` 限制最多 3 workers，`:314` 在 pool 完整結束後處理錯誤，`:325` 回傳空集合及不可信狀態。測試 `tests/ownership/test_resolver.py:961`、`:1085` 驗證併發、執行緒收斂及首／中／末層失敗。保存證據：`R/acceptance-run-final.md:51`。 |
| AC-3：主鍵先查、單群組排序及安全語意 | 符合。`src/agent_context/query/engine.py:531` 先檢查目標可見性，`:547` 限定內容群組，再判定代表文件。本次實測 `PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -s -p no:cacheprovider tests/query/test_get.py::test_run_get_in_memory_cross_matrix_matches_full_table_reference_oracle -q -W error` exit **0**，1 passed；測試逐欄比較原全表查詢語意，見 `tests/query/test_get.py:826`。 |
| AC-4：Shadow 瘦身、截斷前統計及匯出相容性 | 實作與保存測試符合。`src/agent_context/hooks/prompt.py:201` 原樣保留入選評分，`:210` 精簡未入選資料；`:114` 保存截斷前統計。`src/agent_context/hooks/shadowlog.py:64` 保留裁切順序；`src/agent_context/evalkit/shadow.py:227` 優先讀取完整統計，`:518` 補齊布林 `truncated`。20 筆候選及非 clean 狀態斷言見 `tests/hooks/test_prompt.py:664`、`:726`；新舊格式及匯出權限見 `tests/evalkit/test_shadow_report_cli.py:364`。保存證據：`R/acceptance-run-final.md:60`。 |
| AC-5：唯讀校準診斷及保留集隔離 | 符合本次可驗證部分。`scripts/calibration_autohint_diag.py:374` 使用唯讀 immutable URI，`:380`、`:384` 設定 PRAGMA，`:389`、`:421` 執行單一 BEGIN／ROLLBACK；`:522` 拒絕非 calibration，`:539`、`:545` 拒絕凍結目錄及共享 inode 輸出。本次以 `python -B -c` 在記憶體直接執行 `_run_diagnostics`，exit **0**：16 筆 auto 案例、4 筆漏失；245 個檔案前後雜湊及權限一致，目錄均為 `0700`、檔案均為 `0600`。 |
| AC-6：全庫回歸及嚴格延遲 | 保存結果符合：`R/logs/m7-r2-verify.log:1` 為 **3073 passed、0 skipped**；`:5` 為 p95 **150.151ms**，deadline 技術性略過率 **0/100**；`:10` 為 8/8 PASS、exit 0。本次獨立收集為 **3073 tests**，數量吻合；另重跑契約、文件契約、匯入及評估門檻共 **20 passed，exit 0**。路徑掃描及預設 off 亦直接重算通過：306 檔、0 命中。 |
| 修改邊界及既有契約 | 原生 git 比較基準與 HEAD，`config/`、schema、三方契約及指定匯入測試無差異，exit **0**；`git diff --check ee05b57 HEAD` exit **0**。 |
| BDD 完整驗收 | `R/acceptance-run-final.md:7` 記錄 7/7 案例通過，`:12` 綁定目前 HEAD。本次解析保存的 `.scratch/ac-runs/f2b90338/junit.xml`：163 項、0 failures／errors／skipped，其中 7 項為 ACP35 案例。 |
| 本機記憶引用 | 授權的 `agent_context.cli workflow auditor --report …/context-map.md --local-config …` 實測 exit **0**，6 個引用有效，無 failures／warnings。 |
| 最終核准鏈驗證 | **尚未核定。** `R/milestones.md:135` 要求完整 `--verify-chain`；目前提供的最終報告只有核准版本標示，未附該指令結果。 |

## 3. 問題清單

- **[阻塞] 結案所需的完整核准鏈驗證證據未齊備。**  
  依據：`R/milestones.md:135` 明列 `ac_trace.py --verify-chain`；`R/acceptance-run-final.md:15` 僅標示核准版本 v2，不能替代核准鏈驗證。已提供的執行腳本只列出 v1 驗證，見 `R/setup_p3_p5_base.sh:13`。請補交包含 v1、v2 的完整指令、輸出與結束碼，放在允許讀取的審查目錄。這是必要完成條件的證據缺口，並非已確認的程式缺陷。

- **[建議] 將 SQLite URI、PRAGMA 與交易次數追蹤納入自動化測試。**  
  `tests/evalkit/test_calibration_diag.py:188` 主要檢查報告旗標；直接觀察真實連線可提高回歸偵測能力。

- **[領域提醒] 本次通過功能檢查不代表可開啟 auto_hint。**  
  真實校準集仍只有 2/6 正例命中，缺少人工確認 shadow 負例及過期配對，見 `R/diag/calibration-report.json:11`、`:24`、`:27`。依非目標決策，不將這些啟用缺口列為阻塞。

已依雙層規則判定；未另發現符合重大三條件的設計缺陷。審查包標示的 `raise SystemExit(main())` 是正常 CLI 入口，不構成阻塞。

## 4. 未驗證項目與原因

- 未重新執行全庫回歸、完整 Hook／匯出 CLI 與嚴格延遲流程，因其會建立測試資料及輸出；上述完整結果引用保存證據。
- 首次 pytest 因輸出擷取需要暫存檔而 exit 1；停用擷取後，11 項通過，另 6 項因 `tmp_path` 無法建立而在準備階段失敗。這些屬沙盒限制，未認定為產品測試失敗。
- 未重跑 `--verify-chain`：核准紀錄位於 `request.md:21` 禁止讀取的 records 目錄，未越界存取。
- 未執行修改實作的變異測試；也未將標示「事後回放」的紀錄當成歷史 TDD 執行順序證明。

審計結論：需修正