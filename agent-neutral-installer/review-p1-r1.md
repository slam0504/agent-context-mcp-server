M1 需修正：載入器的必要函式驗證會受先前載入狀態影響，不完整的 adapter 可能被誤判為有效。

**1. 審查範圍與依據**

目標目錄：`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-Registry-Builder-self-c7d5ef73`

受審 SHA：`d6c02d8628be9e77fc42e36783ec7d037a37ea34`  
差異基準：`fe2194a2c25bd3977fc62eba17e6529e43e10244`

已讀完指定的 request（41 行）、milestones（352 行）、audit-checklist（46 行）、slice（105 行）、review-pack（57 行），以及七個變更檔案全文；另查閱 context-map、workflow 參考 adapter、測試紀錄與 teamwork-workflow、git-branch-workflow 審查規則。

以下程式路徑均相對於目標目錄。完整 MCP 註冊、安裝與卸載依規劃留待後續里程碑，本次不將 AC-1 全案視為已完成。全程未修改檔案、未執行 git 寫入。

**2. 驗收標準逐項核對**

| 核對項目 | 證據與結果 |
|---|---|
| 三個內建 adapter 與六個契約欄位 | `agents.d/{agy,claude,codex}.sh:4–26`；本次以 `/bin/bash` 實際列舉及載入三者，欄位值與切片規格一致，exit 0。 |
| Registry 列舉與目錄覆寫 | `lib/installer-lib.sh:25–63` 實作 `AC_AGENTS_DIR`、ID 篩選及排序；內建列舉實測為 `agy,claude,codex`。自訂 adapter 測試見 `tests/test_installer_registry.py:79–125`，本次受沙盒限制未能重跑。 |
| 缺必要函式時拒絕 | `lib/installer-lib.sh:81–93` 有檢查，但可沿用先前函式而錯誤通過，詳見 B1，**未達標**。既有測試 `tests/test_installer_registry.py:128–174` 僅涵蓋全新 shell。 |
| 共用測試工具與隔離 | `tests/installer_support.py:14–44` 提供 bash 執行及隔離 HOME；五個測試均使用 `tmp_path`。核心 registry 直接執行實際 shell，未將受測邏輯 mock 掉。 |
| Bash 3.2 相容檢查 | 本機 `/bin/bash` 為 3.2.57。逐檔執行 `bash -n` 全部 exit 0；規劃指定的禁用語法 grep 檢查 exit 0，無命中。 |
| 修改範圍 | `git diff fe2194a HEAD --name-status` 僅列出審查包中的七個允許檔案，未改既有測試、`src/**` 或 hooks 腳本。`git diff --check` exit 0；工作樹狀態無列出變更。 |
| 測試數量與既有執行結果 | `logs/m1-r1-verify.log:1–2` 記錄 5 passed；`.scratch/ac-runs/20758d3a/junit.xml:1` 記錄 tests=5、failures=0、errors=0、skipped=0，與五個測試函式吻合。這是既有證據，並非本次獨立重跑通過。 |

審查包標示的 `lib/installer-lib.sh:188` 紅旗是 helper 的 Python ≥3.9 偵測。規劃明確將安裝流程的 ≥3.13 檢查留給 M6，因此此處不列缺陷。

**3. 問題清單**

**[阻塞] B1：必要函式驗證接受先前殘留函式，載入失敗後也未阻止 getter 使用部分結果。**

定位：`lib/installer-lib.sh:81`、`:87–93`、`:131–135`。

`source` 直接將函式加入目前 shell，驗證只確認函式目前存在，無法確認它來自本次 adapter。getter 又以單一欄位函式是否存在，決定是否略過完整驗證。

本次使用實際存在的 workflow adapter 作為缺函式輸入，未修改或 mock 實作：

```bash
/bin/bash -c '
source lib/installer-lib.sh
ac_load_agent claude || exit 90
export AC_AGENTS_DIR=/Users/eason/playground/workflow/agents.d
ac_load_agent claude
printf "incomplete_reload_status=%s\n" "$?"
ac_agent_hooks_support claude
ac_agent_source_kinds claude
'
```

證據：上述命令 exit 0，輸出：

```text
incomplete_reload_status=0
yes
claude_auto_memory
```

該 workflow adapter 未定義本案要求的 `hooks_support`、`source_kinds`；後兩個值來自先前載入的內建 adapter。反向查證：全新 shell 直接載入同一份不完整 adapter，確實回報缺少 `agent_claude_hooks_support`、載入狀態為 1；但接著呼叫 `ac_agent_label claude`，仍輸出 `Claude Code` 並回傳 0。

這直接違反 M1「缺必要函式的 adapter 被拒絕」完成條件，依第一層規則列為硬阻塞，不以第二層重大三條件降級。應隔離本次載入的驗證狀態，並補上同 ID 重載、失敗後 getter 的回歸案例。

**[建議] S1：修復約束引用的可驗證性。**

對審查包執行指定的唯讀 `agent_context.cli workflow auditor`，exit 1，回報六個引用全部 `DOC_NOT_FOUND`、`checked: []`。此外，context-map 的本機記憶章節未列齊審查包的六個來源。

目前只能確認引用查驗失敗，不能推論程式違反這些來源；建議修正來源識別或補齊索引存取後重新查驗。本項不列程式硬阻塞。

**4. 未驗證項目與原因**

- **本次完整 pytest 重跑未完成。** 加上 `-s -p no:cacheprovider --basetemp=.scratch/auditor-m1-readonly` 後，命令 exit 1，五個案例皆因建立暫存目錄遭 `PermissionError` 而停在 fixture 階段，尚未執行目標斷言。依清單規定列為沙盒限制，不當成產品測試失敗。
- **自訂 adapter 正向案例、完整錯誤案例及變異測試未獨立重跑。** 已讀測試及既有結果；本次僅完成不寫檔的內建載入與 B1 對抗實測。
- **六個本機記憶來源有效性未確認。** CLI 回報 `DOC_NOT_FOUND`；MCP 補查因互動核准不可用而取消。未取得可驗證來源內容。
- **RAG 未找到相關 approved 裁示。** 查詢回傳 `NO_HITS`，索引僅列 `gas` 專案；不能據此宣稱本案沒有其他適用裁示。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入未執行。** 屬後續整合驗收範圍，亦未以既有五個測試取代。

審計結論：需修正