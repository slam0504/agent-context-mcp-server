M1 第 2 輪未發現阻塞問題；前輪 B1 已經獨立實測確認修正。完整 pytest 本次受唯讀沙盒限制未能重跑，以下明確區分本次實測與既有執行紀錄。

**1. 審查範圍與依據**

目標目錄：

`/Users/eason/.gemini/antigravity-cli/worktrees/c7ec1682-8ba5-4a24-84d2-04bb308993ef/subagent-M1-R2-Fix-Builder-self-b991c0cb`

- 受審 SHA：`ae404bfcc666638d2008a9830764f8e194d88235`
- M1 差異基準：`fe2194a2c25bd3977fc62eba17e6529e43e10244`
- 前輪版本：`d6c02d8628be9e77fc42e36783ec7d037a37ea34`

已讀完指定的 request、milestones、audit-checklist、slice、review-pack、前輪報告，以及七個變更檔案全文；另核對 workflow 參考 adapter、context-map、測試 log、JUnit 與本輪修正差異。

以下程式路徑皆相對於目標目錄。切片漏列測試清單文件，但完整規劃 `milestones.md:114` 與本輪審查包均明確允許，因此該文件修改不判越界。全程未修改檔案、未執行 git 寫入。

**2. 驗收標準逐項核對**

| 項目 | 證據與判定 |
|---|---|
| 三個內建 adapter、六個契約欄位 | `agents.d/agy.sh:4–26`、`agents.d/claude.sh:4–26`、`agents.d/codex.sh:4–26`。本次以 Bash 3.2 實際載入並讀取全部欄位，值與規劃一致，exit 0。 |
| 列舉與目錄覆寫 | `lib/installer-lib.sh:25–63` 提供 `AC_AGENTS_DIR`、ID 篩選與排序。本次實測列出 `agy`、`claude`、`codex`。 |
| 自訂 adapter 擴充 | `tests/test_installer_registry.py:79–125` 在隔離目錄建立完整 custom adapter，直接呼叫實際 registry 並比對六個欄位，未修改或 mock 核心。既有 JUnit 記錄此案例通過；本次未獨立重跑成功。 |
| 缺必要函式時拒絕 | `lib/installer-lib.sh:101–109` 檢查全部六個函式，缺漏時回報名稱並清除部分結果。原有缺漏案例見 `tests/test_installer_registry.py:128–174`；本次另用 workflow adapter 實測拒絕成功。 |
| 前輪 B1：同 ID 重載與失敗後 getter | `lib/installer-lib.sh:66–80` 在載入前清除舊函式；`:95–138` 在失敗時清除部分結果；`:143–151` 讓 getter 重新驗證。新增回歸案例位於 `tests/test_installer_registry.py:283–411`。本次對抗實測確認修正，詳下文。 |
| 共用工具與測試隔離 | `tests/installer_support.py:14–44` 提供 shell 執行與隔離 HOME。七個測試均使用 `tmp_path`；核心 registry 直接執行實際 shell，沒有以 mock 取代受測邏輯。 |
| Bash 3.2 相容 | 本機 `/bin/bash` 為 3.2.57；本次逐檔執行 `bash -n` 全部成功，禁用語法掃描無命中。逐檔檢查亦避免單次 `bash -n 多個檔案` 實際只解析第一個檔案的限制。 |
| 修改範圍與工作樹 | `git diff fe2194a HEAD --name-status` 僅列七個允許檔案；相較前輪只修改函式庫與新增兩個回歸測試，未削弱原有五個測試。`git diff --check fe2194a HEAD` exit 0；工作樹狀態無列出變更。 |
| 測試數量與結果 | `logs/m1-r2-verify.log:1–2` 記錄 `7 passed`；`.scratch/ac-runs/775e2d78/junit.xml:1` 記錄 tests=7、failures=0、errors=0、skipped=0，名稱與七個測試函式吻合。這些是既有執行證據。 |
| 其餘約束 | 七個變更檔案未新增核心依賴、未修改 hooks helper 或出貨設定；未發現本機家目錄硬編碼、除錯碼或未實作佔位。AGY 的空來源函式是規劃要求，並非 stub。 |

前輪 B1 的獨立重現使用同一份實際 workflow adapter：

```bash
/bin/bash -c '
source lib/installer-lib.sh
ac_load_agent claude || exit 90
export AC_AGENTS_DIR=/Users/eason/playground/workflow/agents.d
if ac_load_agent claude; then exit 91; fi
if type -t agent_claude_label; then exit 92; fi
for field in label hooks_support source_kinds; do
    if "ac_agent_${field}" claude; then exit 93; fi
done
'
```

本次實際執行包含上述檢查的命令，exit 0：重載及三個 getter 均回報缺少 `agent_claude_hooks_support`，未回傳先前殘留值。因此不沿用前輪阻塞判定。

假綠檢查方面，測試有精確欄位、錯誤狀態與函式清除斷言；案例數與 JUnit 相符，也檢查失敗後的 getter 終點行為。未發現承重邏輯被 mock、skip 或提前略過。變異測試本次未執行。

本次僅核定 AC-1 的 **M1 registry 部分**；完整 MCP 註冊與 custom adapter 安裝流程依規劃留待後續里程碑。

**3. 問題清單**

**[阻塞] 無。**

依雙層判定，未發現第一層規格、越界、假測試或安全缺陷；以下來源問題也不足以證明主流程必然出錯，不升級為第二層阻塞。

**[建議] S1：修復約束來源的可驗證性。**

- `review-pack-m1-r2.md:49–50` 的兩個本機記憶來源，經指定唯讀 auditor CLI 查驗，exit 1，均回報 `DOC_NOT_FOUND`，`checked: []`。
- `slice-m1.md:98–103` 仍保留六個本機記憶引用，而 `context-map.md:42–45` 未完整列齊。
- RAG 的 approved 查詢回傳 `NO_HITS`，索引僅列 `gas`。auditor CLI 雖 exit 0，但只驗證到 `gas` 的 `acceptance` draft，不能當成本案 approved 裁示已查驗。

這些結果代表來源查驗不足，不能據此推論程式違反來源規則。建議修正引用及 context-map 後重新查驗。

審查包標示的 Python ≥3.9 紅旗不列問題：`lib/installer-lib.sh:200–211` 是 helper 偵測；安裝流程的 Python ≥3.13 檢查明確屬於 `milestones.md:209–228` 的 M6。

**4. 未驗證項目與原因**

- **完整 pytest 未獨立重跑成功。** 執行：

  ```bash
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
  /Users/eason/.cache/agent-context-py314-venv/bin/python \
  -m pytest -q -W error -s -p no:cacheprovider \
  --basetemp=.scratch/auditor-m1-r2-readonly \
  tests/test_installer_registry.py
  ```

  exit 1，七個案例均因建立暫存目錄遭 `PermissionError`，停在 fixture 階段。依檢查清單列為沙盒限制，不當成產品斷言失敗，也不宣稱本次七項重跑通過。

- **自訂 adapter 正向案例、完整錯誤案例及變異測試**未獨立重跑；已讀實作、測試及既有七項通過紀錄。
- **本機記憶來源及相關 approved 裁示**未完成有效性確認，原因如 S1。
- **全套 pytest、`verify_mvp.py`、BDD 完整鏈及真實 Agent 載入**未執行，屬後續整合及使用者驗收範圍。
- Git 唯讀命令出現系統工具無法建立 `/tmp/xcrun_db-*` 快取的警告，但仍取得差異、SHA 與狀態輸出；未為此放寬唯讀權限。

審計結論：通過