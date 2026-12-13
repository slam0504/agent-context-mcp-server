M4 第 2 輪仍需修正：前輪 YAML 字元缺陷已排除，但 approved memory 預設來源的確認依據仍不足。

## 1. 審查範圍與依據

目標為使用者指定的工作目錄；以下程式碼路徑均相對於該目錄。

- 受審 SHA：`d7c4bbd7bc94e5365a4690d3df49d7a0e47d5db7`
- 比對基準：`9987df6bca9d9ae62715af214f1cf954654228f0`
- 完整閱讀指定的需求、352 行規劃、檢查清單、M4 切片、R2 審查包及前輪報告。
- 完整閱讀三個變更檔，另核對 adapter、測試工具、設定載入器、出貨範例與原始設計。
- diff 僅含允許的三個檔案，共新增 925 行；工作樹狀態無列出變更，`git diff --check` exit 0。
- 全程未修改檔案或執行 git 寫入。

本次判定限於 M4 產生器；`install.sh` 整合與真實 Agent 載入不列為本里程碑完成條件。

## 2. 驗收標準逐項核對

| 項目 | 證據與結果 |
|---|---|
| stdlib 文字模板產生 YAML | `lib/ac_sources_config.py:14–22、135–223`，未引入第三方生成套件。符合。 |
| 確認 approved memory 預設來源 | `lib/ac_sources_config.py:4–10、30–31、343–351` 新增理由、常數與覆寫方式，但尚未解決既有來源規範差異，見 B1。 |
| 已選來源 required、未選來源非 required | `lib/ac_sources_config.py:146–169`；測試於 `tests/test_installer_sources.py:51–118`。本輪 agy-only、codex-only、全選均通過唯讀解析查證。 |
| 安全預設 | `lib/ac_sources_config.py:214–216` 固定 `"off"` 與 `false`；本輪五種產出情境解析後均符合。 |
| 產出通過真正的 `load_config` | 本輪一般三情境、特殊字元路徑及舊來源覆寫共五情境通過。僅替換虛擬 local YAML 的檔案讀取，未替換 renderer、YAML parser 或驗證邏輯。 |
| 恰有一個 canonical approved root | `lib/ac_sources_config.py:147–148`；`tests/test_installer_sources.py:110–114`。五情境實測符合。 |
| 前輪 YAML 反例 | `lib/ac_sources_config.py:53–79、111–128` 已拒絕不安全字元並正確編碼。七種路徑旗標 × 九種字元共 63 組，均在預檢回傳 3；含原反例 U+0085、U+FFFE。前輪問題已解除。 |
| 衝突不得未經授權覆寫 | `lib/ac_sources_config.py:409–414`；本輪對既有範例檔實測回傳 4，原始位元組不變。 |
| check／dry-run 不寫檔 | `lib/ac_sources_config.py:390–420`；本輪四種既有檔情境的狀態碼符合預期，原始位元組均不變。 |
| 備份、原子替換與冪等 | 實作位於 `lib/ac_sources_config.py:248–299、399–420`；測試於 `tests/test_installer_sources.py:134–212` 核對備份內容、權限與重跑結果。本輪未執行寫檔部分。 |
| 測試真實性 | 測試包含真實子程序、真正 loader、內容與副作用斷言；未發現核心邏輯 mock、skip、stub 或刪減既有案例。獨立收集到 22 案，與提交紀錄一致。 |
| 修改範圍與洩漏 | diff 僅限允許檔案；三檔未找到真實家目錄字串、skip 或 TODO 佔位符。完整洩漏掃描未執行。 |

審查包標示的 `sys.exit(main())`（`lib/ac_sources_config.py:425–426`）是正常 CLI 入口，不構成問題。

## 3. 問題清單

**[阻塞] B1：預設 canonical 記憶來源仍缺乏確認依據，前輪 B2 尚未解除。**

證據：

- `lib/ac_sources_config.py:4–10、30–31、343–351`：仍預設使用 `<home>/.config/agent-context/memories/approved`。
- `lib/ac_sources_config.py:147`：該位置直接成為 required、canonical 的 approved memory。
- `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md:323–324`：既有設計明定來源為 `ai-agent-config/memories/{approved,review}`，並排除安裝副本作為來源。
- `tests/test_installer_sources.py:455–497`：新增測試證明新預設與手動覆寫可正確產出，但不能證明新預設是已確認的權威來源。
- 指定 `milestones.md:174`：M4 明列須完成預設路徑確認。

「獨立安裝不能假設特定 repo 存在」是合理的設計理由，但不足以單獨解決 canonical 來源變更與既有規範的差異。提供覆寫能力也不能證明預設執行會讀取正確來源。

需補齊來源定位的確認依據；若刻意採用新預設，應取得該決策並說明與既有來源的相容方式。此項屬第一層完成條件未達，不以第二層重大三條件另行提升。

**[建議] 修復審查包的記憶引用。**

指定的唯讀 `agent_context.cli workflow auditor --report …/review-pack-m4-r2.md --local-config …/sources.local.yaml` 實測 exit 1，兩個引用均回報 `DOC_NOT_FOUND`。其中設計文件引用也未出現在 `context-map.md:42–45` 的記憶脈絡清單。

此為引用可驗證性問題；本輪已直接閱讀相關本機原文，不將索引缺失視為程式碼違規。

## 4. 未驗證項目與原因

- **未完整重跑 pytest**：22 案會建立暫存目錄及產出檔案，與本輪嚴格唯讀限制不符。獨立執行 `--collect-only -s -p no:cacheprovider -W error`，exit 0，收集 22 案；收集成功不等於測試通過。
- **提交方執行紀錄已閱讀**：指定 `logs/m4-r2-verify.log:1–2` 記載 `22 passed in 1.74s`，僅視為提交方證據。
- **實際備份、原子替換、檔案權限及寫入故障處理**未獨立重跑；僅完成實作與測試斷言核對。
- **RAG 來源雜湊無法完成專案查證**：查詢無命中，索引僅列 `gas`；`rag_verify` 回傳空文件集合，不能據此宣稱本專案裁示全部通過。
- **全套測試、`verify_mvp.py`、BDD 完整驗收鏈及真實 Agent 載入**未執行，留待後續整合驗證。

雙層判定：仍有一項第一層阻塞；未發現其他符合第二層重大三條件的阻塞。

審計結論：需修正