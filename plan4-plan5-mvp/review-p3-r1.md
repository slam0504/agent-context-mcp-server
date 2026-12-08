M3 第 1 輪需修正：主要功能已有實作，但「以測試鎖定 D14 無法偵測的遺失邊界」尚未達成。完整測試受唯讀沙盒限制，未能獨立重現通過結果。

**1. 審查範圍與依據**

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p3`
- 基準 SHA：`3c515260fc119f20c06bc49fc28531894d36b2a8`
- 受審 SHA：`f7bf44ee7a6e7021176d05c5d757d5654d9d1a37`
- 依據：指定的 `request.md` AC-3、`milestones.md` 契約 C4 與 M3，以及 `audit-checklist.md`。
- 另核對正式 hook 的 `shadowlog.py`、`prompt.py` 與 D14 文件。

差異僅新增 M3 允許的四個檔案，共 968 行；未修改既有測試、hook、設定或依賴。審查前後 `git status --short` 均無輸出，全程未修改檔案或執行 git 寫入。

以下路徑均相對於工作目錄。

**2. 驗收標準逐項核對**

| 驗收項目 | 證據與判定 |
|---|---|
| 分析 API 與每日檔案解析 | `src/agent_context/evalkit/shadow.py:87–130、292–334` 實作目錄掃描、解析及 `ShadowReport`。靜態符合。 |
| 決策、候選與延遲 p50／p95 | `shadow.py:144–245`；`tests/evalkit/test_shadow.py:216–267` 對統計值有明確斷言。尚未完成磁碟實測。 |
| overflow 標記 | `shadow.py:87–110、248–289`；測試 `test_shadow.py:197–213` 涵蓋只有 `.overflow`、沒有 JSONL 的日期。 |
| 壞行與未配對 begin | `shadow.py:113–130、297–308`；測試 `test_shadow.py:136–194` 涵蓋缺漏、無效 JSON、非物件 JSON 與缺少 ID。 |
| 跨 UTC 午夜配對 | `shadow.py:299–308` 全目錄依 ID 配對；`test_shadow.py:118–133` 明確涵蓋跨檔情境。正式 hook 固定將同次呼叫寫入 begin 當日檔案，分析器的跨檔支援亦符合本次契約。 |
| 空目錄與裁切紀錄 | `test_shadow.py:79–106、163–194` 涵蓋空目錄及 `truncated: true` 計數。 |
| D14 邊界揭露與文字鎖定 | `shadow.py:24–28、403–405` 目前確有揭露；但測試未獨立鎖定內容，詳見阻塞項 B1。 |
| CLI、格式與 exit code | `scripts/shadow_report.py:18–59` 實作 JSON／Markdown、輸出檔及遺失時 exit 2；`test_shadow_report_cli.py:55–125` 有入口測試。尚未完成磁碟實測。 |
| 負例審查匯出與權限 | `shadow.py:66–77、410–444` 設定 `0600`，僅在原紀錄已有 `prompt_text` 時保留；`test_shadow.py:287–336` 有內容及權限斷言。尚未實測權限。 |
| 範圍與反偷懶檢查 | 未見既有測試被刪除、修改或 skip；新增 CLI 測試使用真實 subprocess，核心統計測試有具體預期值。`git diff --check` 無差異格式錯誤。 |

**3. 問題清單**

**[阻塞] B1：D14 警語測試與實作共用預期值，無法防止警語被刪改**

位置：`tests/evalkit/test_shadow.py:270–284`，另見 `:104–105`。

測試從實作匯入 `UNDETECTABLE_BOUNDARIES`，再驗證報告包含同一常數；其餘只檢查 `begin`、`14`、`呼叫`、`紀錄` 等零散字詞。這不足以達成 `milestones.md:171` 明定的「以測試鎖定文字」。

本次以記憶體變異檢查，將三條警語替換成相反主張：

- begin 呼叫與紀錄均保證完整。
- 14 天保留期以外的遺失也保證可以偵測。
- 紀錄數可以直接當作實際 hook 呼叫數。

空目錄測試與警語鎖定測試仍全部通過。此檢查只替換記憶體常數及檔案系統接點，未修改檔案；它證明斷言缺口，不代表完整整合測試。

修正要求：在測試中保存獨立的預期警語，核對 JSON 與 Markdown；移除或反轉任一 D14 邊界時，測試必須失敗。

**[建議] S1：異常 invocation_id 會使分析器拋出未處理例外**

位置：`shadow.py:299–307`、`scripts/shadow_report.py:53`。

記憶體輸入 `{"record_type":"decision","invocation_id":{}}`，實測產生 `TypeError: unhashable type: 'dict'`。CLI 僅攔截 `OSError`／`ValueError`，此情境會顯示 traceback。建議驗證 ID 型別並明確回報資料錯誤。

此輸入不符合正式 hook 格式，因此列為穩健性建議，不作本輪阻塞。

**4. 執行結果、未驗證項目與原因**

- 使用工作目錄 `.venv`，Python 為 **3.13.15**。
- M3 三個指定測試檔成功收集 **29 項測試**；收集成功不等於測試通過。
- 嘗試執行 M3 驗收測試，已停用 bytecode 與 pytest cache；仍在 pytest 輸出擷取初始化時因無可寫暫存目錄而中止。
- 改用 `-s` 執行 hook import 邊界測試，仍有 **6 項 fixture setup error**，原因同為暫存目錄不可寫，未進入行為斷言。
- `progress.md` 記錄 Builder「35 passed」，但本次未能獨立重現；不將該摘要視為已驗證通過。
- JSON／Markdown 的實際檔案輸出、`0600` 權限、CLI exit code 與完整 hook import 邊界仍待可寫隔離測試環境驗證。
- 未執行完整回歸、Python 3.14 或真實使用者 shadow log 分析；本輪未讀取受排除的資料目錄或本機設定。
- 單一提交無法證明 BDD／TDD 的先測試後實作順序，本次未確認該歷史流程。

審計結論：需修正