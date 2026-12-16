## 1. 審查範圍與依據

已讀完需求規格 41 行、里程碑規劃 221 行、檢查清單 48 行、M5 切片 86 行及審查包 72 行，並完整閱讀本次三個變更檔案、53 行驗收紀錄與相關相依實作。

審查基準：`77df5572b06bca8743cab3451ea2d1af7b762e58`  
受審版本：`68d7d220fde5e342bec8d95e5963488a923d677d`

實測 `git diff 77df557 HEAD --stat` exit 0，僅變更允許的三個檔案；`git status --porcelain` exit 0，無輸出。Git 同時出現沙盒禁止建立系統快取的警告。

全程未修改檔案、未執行 Git 寫入；未觸碰 G4 r7 受保護資料。

以下相對路徑以目標工作目錄為根；`../tw-p0-p2-token-reliability/` 為本次規格與證據目錄。

## 2. 驗收標準逐項核對

| 核對項目 | 結果與證據 |
|---|---|
| 凍結索引唯讀開啟 | 符合。`scripts/replay_token_eval.py:147` 使用 `mode=ro&immutable=1`；`:151` 開啟 `query_only`，`:156` 建立單一交易。 |
| 凍結資料前後不變 | 本次直接呼叫 `_run_replay` 重播成功，前後檔案雜湊、權限與清單比對未拋出錯誤；實作見 `scripts/replay_token_eval.py:111`、`:344`。 |
| AC-4：12/12 命中、零截斷、holdout 不退步 | **目前真實資料結果符合**。本次唯讀重播得到 12/12、零截斷、holdout recall 1.0→1.0；與 `../tw-p0-p2-token-reliability/logs/m5-r1-verify.log:6` 至 `:23` 一致。但驗收失敗的攔截不完整，見問題 1。 |
| `limit=5` 與按行號取文 | 已實作，見 `scripts/replay_token_eval.py:186`、`:250`。但協定檢查只涵蓋預期命中的候選，見問題 3。 |
| AC-5：字元下降 | 已重現：403,462→119,860，下降 70.29%；啟用 compact 後為 92,220，下降 77.14%。這是相對**本次重算基準**的結果。 |
| AC-5：指定基準與 token 量測 | **未完成**。指定基準為 157,247 tokens／402,358 chars；現有報告 token 為 `null`，字元比較基準則為 403,462。見問題 2。 |
| JSON 反序列化等價 | 重播中的搜尋與取文等價檢查已執行且未失敗，見 `scripts/replay_token_eval.py:284`。 |
| 三方契約 | 實測：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -B -m pytest -s -p no:cacheprovider tests/query/test_workflow_contract.py tests/query/test_workflow_contract_doc.py -q -W error` exit 0，**9 passed**。 |
| 合成測試與反偷懶檢查 | 測試使用真實索引建立、凍結與 CLI 子程序，未以 mock 取代核心流程，也無 skip。見 `tests/evalkit/test_replay_token_eval.py:117`、`:140`、`:165`。既有紀錄為 50 passed，但仍有反例未被覆蓋。 |
| 輸出與隱私邊界 | 現有產出位於被忽略的 `.scratch/`；程式拒絕輸出至當次凍結目錄，見 `scripts/replay_token_eval.py:437`。新增程式與測試未發現真實家目錄字串。 |

審查包標記的 `raise SystemExit(main())` 是正常 CLI 入口，**不構成問題**。

## 3. 問題清單

### [阻塞] 1：未達全部正例命中，或缺少 recall 基準時，仍可回報成功

證據：`scripts/replay_token_eval.py:225`、`:232`、`:351`、`:477`。

未命中的正例不進入取文檢查；最終退出條件也未要求全部正例命中，且只拒絕 recall 狀態 `"fail"`，會放行 `"n/a"`。

本次以記憶體中的案例副本，將一個 calibration 正例改成無匹配查詢，保留真實搜尋、取文及計分流程，得到：

- 命中 **11/12**。
- holdout 判定仍為 `pass`。
- `protocol_checks.all_passed=True`。
- 依第 477 行退出條件，會回傳 0；此退出碼為程式推導，未執行報告寫入。

另直接以 `baseline_path=None` 重播，得到 recall `"n/a"`，同樣會被退出條件放行。

這屬第一層驗收判定缺陷。應要求全部正例命中，且缺少可比較基準時明確回報未完成驗證，並補上對應失敗測試。

### [阻塞] 2：M5 指定的 token 量測與固定基準比較尚未交付

證據：`../tw-p0-p2-token-reliability/milestones.md:168`、`scripts/replay_token_eval.py:65`、`:386`、`tests/evalkit/test_replay_token_eval.py:236`。

本次實測與既有紀錄均為 `tokens_available=False`、`tokens=null`；測試會略過 token 下降斷言。報告也未提供相對指定 157,247 tokens／402,358 chars 的比較，而是使用本次重算值作為分母。

字元下降已有證據，但不能據此宣稱指定 token 量測已完成。這屬第一層交付缺項；應完成離線 tokenizer 量測，並交代固定基準與重算基準的差異及各自比較結果。

### [阻塞] 3：已取回所有候選，但只檢查預期命中的那一筆

證據：`scripts/replay_token_eval.py:250`、`:265`、`:270`、`:367`；要求見 `../tw-p0-p2-token-reliability/slice-m5.md:57`。

程式對五個候選取文後：

- 只檢查 `target_part` 的 stale、空段落及 generation。
- 非目標候選的截斷只累計至 `candidate_range5_truncations`。
- `all_passed` 未納入該累計值。

因此候選取文發生異常時，整體仍可能宣稱協定檢查通過。這屬第一層協定落實缺項。應逐筆檢查實際取回的候選，並讓異常影響整體結果；測試須涵蓋非目標候選異常。

**[建議]** 無其他獨立建議。  
**[領域提醒]** 無新增未決策領域盲點；未將非目標事項列為阻塞。

## 4. 未驗證項目與原因

- 未重跑需建立合成語料、索引及報告的 50 項完整驗收。這些操作需要寫入，與本次嚴格唯讀限制衝突；50 passed 僅引用已讀紀錄。
- 未執行 CLI 報告寫入；改直接呼叫 `_run_replay`，完成真實凍結集重播及記憶體反例查證。
- 契約測試首次因 pytest 預設輸出擷取需建立暫存檔而 exit 1；改用 `-s` 後 9 項通過。首次失敗屬環境限制，未列為產品缺陷。
- 本機記憶 MCP 查驗回傳「interactive approval is unavailable in exec mode」，未能確認索引來源目前有效性；已確認引用列於 `context-map.md:42`、`:43`，並閱讀本機 approved 文件。
- 未獨立重現 TDD 歷史紅燈；提交名稱本身不足以證明失敗發生於目標斷言。
- 全庫回歸與 MVP／延遲驗收屬 M6，本輪未執行。

目前真實凍結集的命中與字元節省結果已重現，但仍有上述第一層驗收缺項，因此不能依審查包的「無硬阻塞」放行。

審計結論：需修正
