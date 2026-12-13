M4 第 1 輪需修正：一般選取情境的產出通過唯讀解析查證，但發現 YAML 路徑編碼缺陷，且 approved memory 預設路徑尚未完成規劃要求的確認。

1. **審查範圍與依據**

工作目錄為本次指定的 `subagent-M4-Sources-Config-Builder-self-76f37350`；以下相對路徑均以該目錄為準。

- 受審 SHA：`b828a0f36391b2697cf1ec10e6d79f461d76a183`。
- 比對基準：`9987df6`（M1 整合驗證提交）。
- 已完整閱讀指定的 `request.md`、`milestones.md`、`audit-checklist.md`、`slice-m4.md`、`review-pack-m4.md`。
- 已完整閱讀三個變更檔案，另查閱 adapter、共用測試工具、設定載入器、既有設計及出貨範例。
- diff 僅包含允許的三個檔案，共新增 731 行；未發現修改 `src/**`、`config/**` 或既有測試。工作樹狀態無列出變更。
- 全程未修改檔案或執行 git 寫入。

本次只判定 M4 產生器；`install.sh` 整合屬 M7，不以尚未完成的後續里程碑否決 M4。

2. **驗收標準逐項核對**

| 核對項目 | 證據與結果 |
|---|---|
| stdlib 文字模板產生 YAML | `lib/ac_sources_config.py:5–14、90–178`，僅使用標準函式庫；但特殊字元處理有缺陷，見阻塞 B1。 |
| 確認 approved memory 預設路徑 | `lib/ac_sources_config.py:298–306` 直接採用暫定路徑，未見與既有來源定位相容的確認依據，見 B2。 |
| 已選來源 required、未選來源非 required | `lib/ac_sources_config.py:101–124` 依傳入 source kinds 設定。唯讀記憶體驗證涵蓋 agy-only、codex-only、全選，三者均符合預期。實際 adapter 到 installer 的傳遞留待 M7。 |
| 安全預設 | `lib/ac_sources_config.py:169–171` 固定 `"off"` 與 `false`；上述三情境解析後亦符合。 |
| 產出通過 `load_config` | 三個一般情境以真正的 `load_config` 及 repo policies 通過；僅將 local YAML 的檔案讀取替換為記憶體文字。特殊路徑反例未達標，見 B1。 |
| approved memory 恰有一個 canonical root | `lib/ac_sources_config.py:102–103`；三情境實測符合。既有測試亦於 `tests/test_installer_sources.py:100–104` 明確斷言。 |
| 衝突未授權不得覆寫 | `lib/ac_sources_config.py:364–369` 回傳 4；測試於 `tests/test_installer_sources.py:137–148` 比對原始位元組及無備份。此寫檔測試本次未能重跑。 |
| 備份、原子替換、冪等 | `lib/ac_sources_config.py:203–254、360–375`；測試核對備份內容與重跑結果，位於 `tests/test_installer_sources.py:150–202`。本次僅靜態核對及閱讀既有成功紀錄。 |
| 測試真實性與案例數 | 實際收集到 11 案，與紀錄一致；測試包含產出檔、解析結果、備份內容及副作用斷言，未發現核心邏輯 mock、skip 或空泛成功斷言。 |
| 修改範圍與路徑洩漏 | diff 僅限允許檔案；變更檔未找到真實家目錄字串。完整 `verify_mvp.py` 未執行。 |

反偷懶檢查中的機械紅旗 `sys.exit(main())` 已核實為正常 CLI 入口（`lib/ac_sources_config.py:380–381`），不構成問題。既有「無硬阻塞」判定則被下列反例推翻。

3. **問題清單**

**[阻塞] B1：預檢接受的路徑可能被 YAML 改寫，或產生無法載入的設定。**

證據：`lib/ac_sources_config.py:48、81–83、133`。

預檢只排除部分控制字元，接著使用 `json.dumps(..., ensure_ascii=False)` 當作 YAML 字串編碼。唯讀實測將產出的文字交給真正的 `load_config`：

- 路徑含 `U+0085`：預檢接受，但 `/Users/example/a\u0085b` 解析成 `/Users/example/a b`。
- 路徑含 `U+FFFE`：預檢接受，但 `load_config` 回報 `invalid YAML: unacceptable character #xfffe`。

查證使用真正的 renderer、預檢函式與 loader；僅替換檔案讀取，未 mock 驗證邏輯。這直接違反「產出必須通過 `load_config`」及路徑資料正確性，屬第一層硬阻塞。應修正 YAML 編碼或在寫入前拒絕不支援字元，並補上往返解析測試。

**[阻塞] B2：approved memory 預設路徑仍停留在待驗證假設。**

證據：`lib/ac_sources_config.py:298–306`；規劃 `milestones.md:14–18` 明確將該路徑列為暫定，M4 要求完成確認。

目前預設寫成 `<home>/.config/agent-context/memories/approved`，並在 `lib/ac_sources_config.py:102` 設為 canonical、required。相對地：

- `config/sources.local.example.yaml:4–9` 指向 `ai-agent-config/memories/approved`、`review`。
- `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md:323–324` 同樣指定該來源。
- 測試檢查 canonical 數量與自訂路徑，未核對預設路徑（`tests/test_installer_sources.py:100–104、319–322`）。

既有範例不足以單獨證明新預設必錯，但足以證明尚有需要解決的來源定位差異；`load_config` 通過也不能證明該位置是正確的記憶來源。這是 M4 明列完成條件未達，屬第一層硬阻塞。需補齊預設位置的依據及測試；若刻意改變來源定位，須明確處理既有配置的相容性。

**[建議] 更新審查包的本機記憶引用。**

指定的唯讀 `workflow auditor --report …/review-pack-m4.md --local-config …/sources.local.yaml` 實測 exit 1，兩個引用均回報 `DOC_NOT_FOUND`。應修復來源識別或補足可驗證引用；本次未將索引缺失推論為程式碼違反裁示。

4. **未驗證項目與原因**

- **完整 pytest 重跑未完成。** 加上 `-p no:cacheprovider --basetemp=.scratch/auditor-m4-r1 -x` 後仍於 pytest 啟動階段因無可寫暫存目錄而 exit 1，尚未執行案例。此為沙盒限制，不算產品測試失敗。
- **測試收集成功。** 使用 `-s -p no:cacheprovider --collect-only`，exit 0，確認 11 案；不能代替執行通過。
- **既有成功紀錄已閱讀。** `logs/m4-r1-verify.log` 記載 `11 passed in 1.19s`，僅視為提交方執行證據。
- **實際備份、檔案權限、原子替換及故障時零寫入**未獨立重跑；未執行會寫檔的故障注入或磁碟變異測試。
- **RAG 查核**沒有相關 approved 命中，索引僅列出 `gas`；因此不能宣稱已驗證本專案全部裁示或來源雜湊。
- **全套測試、`verify_mvp.py`、BDD 完整驗收鏈及真實 Agent 載入**未執行，屬後續整合驗證範圍。

雙層判定結果：B1、B2 均屬第一層完成條件或正確性缺陷，無須以第二層重大三條件提升為阻塞。

審計結論：需修正