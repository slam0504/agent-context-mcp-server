M3 第 3 輪仍有 1 項阻塞：符號連結預檢已修正，但復原失敗後仍會刪除快照，可能遺失原始設定的最後一份副本。

**1. 審查範圍與依據**

- 工作目錄：指定的 `subagent-M3-R3-Fix-Builder-self-3eb04795`。
- 受審 HEAD：`1d02579eb34562d50ee7947da003e593e33fc494`。
- M3 基準：`2066af4`；另核對前輪 `7a528ff` 至受審 HEAD 的修正。
- 已讀完指定的需求規格、352 行規劃、反偷懶清單、M3 切片、第三輪審查包與前輪報告，以及三個變更檔案全文；另查閱 adapter、共用測試工具及 Python helper 的相關執行路徑。
- 基準至 HEAD 僅變更允許的三個檔案；禁止修改的 helper、共用函式庫未變動。審查前後工作樹均無變更項目。

以下程式路徑均相對於目標工作目錄。全程未修改檔案或執行 git 寫入。

**2. 驗收標準逐項核對**

| 項目 | 核對結果與證據 |
|---|---|
| 依 adapter 解析路徑及格式 | wrapper `lib/ac-mcp-config.sh:242–295`、`:413–430`；custom adapter 測試 `tests/test_installer_mcp_wrapper.py:484–520`。 |
| check／status 與輸出格式 | wrapper `:272–331`、`:445–449`；測試 `:359–409` 核對狀態、錯誤回傳及檔案不變。 |
| dry-run 零寫入 | wrapper `:405–408` 略過快照，`:433–434` 傳入 `--dry-run`；測試 `:300–319` 同時比對檔案雜湊及目錄清單。 |
| 全部 Agent 先 check，無 backup 的衝突整體失敗 | wrapper `:334–370`、`:396`；測試 `:88–173` 涵蓋損毀 JSON／TOML、後順位衝突及既有前順位設定。 |
| 三種 Agent 寫入、保留其他設定及冪等 | 測試 `:223–297` 解析實際 JSON／TOML，核對其他 server、註解及重跑雜湊。 |
| backup 保留原文 | 測試 `:322–356` 核對備份數量、完整原文及更新後 entry。 |
| MCP 安全參數 | helper `lib/ac_mcp_config.py:258–277`；測試 `:44–60` 核對完整 entry、明確設定路徑及禁止字串。 |
| 前輪符號連結問題 | wrapper `:83–100` 現在額外檢查 `realpath`；測試 `:644–727` 涵蓋懸空連結指向不可寫目錄、一般檔案祖先及 remove 路徑。前輪特定缺陷已有對應修正。 |
| 寫入失敗後復原 | wrapper `:116–240`、`:440–443` 已加入快照及復原；測試 `:750–818` 涵蓋建立、更新、備份及 remove。但復原本身失敗仍有 B1。 |
| Bash 3.2 | 本機為 Bash `3.2.57`；`/bin/bash -n lib/ac-mcp-config.sh && ! grep -nE 'declare -A\|mapfile\|readarray' lib/ac-mcp-config.sh` exit `0`。 |
| 修改邊界與路徑資訊 | `git diff --numstat 2066af4 HEAD` 與審查包一致：三檔、1361 行新增。變更檔案中的家目錄範例均為 `/Users/example/...`。 |

執行證據分開認定：

- 已讀取 `logs/m3-r3-verify.log:1–2`，記載 **12 passed in 13.69s**；這是既有執行紀錄。
- 本次獨立 `--collect-only` exit `0`，取得 **12 tests collected**，數量一致。
- 本次完整 pytest 在啟動階段受唯讀限制中止，未執行測試斷言，不能宣稱獨立重跑通過。

反偷懶核對：修正 diff 保留前輪測試並新增兩項測試，未發現 skip、xfail、未實作 stub 或硬編碼測試結果。新增故障注入只改變後順位格式取得結果，實際寫入與復原仍走產品程式；但沒有涵蓋復原本身失敗。未執行變異測試，因此不宣稱已動態證明每項斷言的錯誤偵測能力。

**3. 問題清單**

**[阻塞] B1：復原失敗仍刪除快照，可能遺失原始設定**

證據：

- `lib/ac-mcp-config.sh:195–199` 在確認原檔復原成功前，先刪除本輪產生的備份。
- `:207–212` 的暫存檔建立、複製或替換可能失敗，並回傳 `1`。
- `:235` 以 `|| true` 忽略復原失敗；`:238` 隨後仍遞迴刪除快照目錄。
- apply 呼叫端 `:440–443` 只回傳原始寫入錯誤，沒有揭露復原失敗或保留救援資料。

具體失敗路徑：前順位 Agent 已更新既有設定，後順位寫入失敗；復原前順位時，若 `mktemp`、`cp` 或 `mv` 再失敗，更新後的設定會留下，而快照仍被刪除。未使用 backup 時，快照可能是原始內容的唯一副本；使用 backup 時，本輪備份亦可能已先被刪除。

本次以不寫檔的故障注入驗證外層控制流程：

```bash
/bin/bash -c 'source lib/ac-mcp-config.sh
_ac_mcp_restore_snapshot() { printf "restore-failed: %s\n" "$1"; return 1; }
rm() { printf "cleanup-requested: %s\n" "$*"; return 0; }
_ac_mcp_finish_rollback "/nonexistent-audit-rollback" 1
printf "finish_rc=%s\n" "$?"'
```

結果為兩次 `restore-failed`、接著要求清除快照，最後 `finish_rc=0`。其中 `rm` 已替換成只輸出的函式，沒有刪除檔案。此實測證明錯誤處理流程；完整檔案系統故障情境未動態執行。

這違反 `milestones.md:52` 的非零結束零變更契約，且涉及復原資料遺失，屬第一層硬阻塞，不套用第二層重大三條件。應在復原成功後才移除相應備份；復原失敗須保留快照、明確回報未復原路徑，並補上對應測試。

**[建議] S1：修正約束來源引用**

本次唯讀 `workflow auditor --report …/review-pack-m3-r3.md --local-config …` exit `1`，審查包 `:41–42` 的兩筆來源均回傳 `DOC_NOT_FOUND`。其中 design spec 也未列在 `context-map.md:42–45`。

這是來源追溯缺口，未據此推定產品程式錯誤。依第二層標準列為建議。

**4. 未驗證項目與原因**

- **12 項測試的獨立完整重跑**：指定 pytest 命令 exit `1`，原因為輸出擷取初始化找不到可寫暫存目錄，尚未進入測試。此為沙盒限制，不算產品測試失敗；未提升權限。
- **B1 的真實磁碟／權限故障及資料復原結果**：嚴格唯讀下未建立測試檔案；已完成靜態路徑查證及不寫檔的控制流程故障注入。
- **RAG 裁示完整性與來源雜湊**：approved 查詢回傳 `NO_HITS`，索引只列 `gas`。adapter 查核雖回傳成功，但命中的是 `gas` 的 draft `acceptance` 文件，不能作為本專案約束已驗證的證據。
- **Git 暫存快取**：唯讀查詢取得正常結果，但系統提示 xcrun 快取寫入遭拒；未繞過限制。
- **全套 pytest、MVP、BDD 驗收鏈及真實 Agent 載入**：本次未執行；本報告僅涵蓋 M3，不代表完整 AC-4 或使用者驗收通過。

審計結論：需修正