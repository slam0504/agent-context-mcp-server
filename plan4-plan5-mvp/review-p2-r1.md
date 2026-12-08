M2 第 1 輪審計發現兩項阻塞問題：負例樣本不足仍可通過門檻，以及不合法的 baseline recall 可被接受並產生通過結果。

## 1. 審查範圍與依據

- 工作目錄：`/Users/eason/playground/project/agent-context-mcp-server-p2`
- 基準 SHA：`3c515260fc119f20c06bc49fc28531894d36b2a8`
- 受審 SHA：`2a6d600e52248910a00f644a4e90b1f58c39e011`
- 依據：指定的 `request.md`、`milestones.md`（M2、C1–C3）、`audit-checklist.md`，以及專案 spec 8.5／8.6。
- 補充證據：紀錄工作樹的 `plan4-plan5-mvp/handoff-p2.md`、`evidence/p2/pytest-m2.log` 與兩份 JUnit XML。

本次僅審查 M2；未修改檔案、未執行 git 寫入，未讀取禁止範圍內的 `.remember/`、`.scratch/` 或真實語料。

## 2. 驗收標準逐項核對

以下程式路徑均相對於目標工作目錄。

| 核對項目 | 結果與證據 |
|---|---|
| `must_not_inject` 路徑轉換與存在性驗證 | 靜態符合。`freeze.py:120–164、222–225` 將路徑轉為 group ID，未知項目會拒絕凍結；`test_freeze.py:256–279` 涵蓋路徑、ID、未知項目及失敗清理。 |
| 凍結 `auto-hint.yaml` | 靜態符合。`freeze.py:28、188–189、233–259` 納入設定驗證、複製與 manifest 雜湊；`test_run.py:471–477` 納入竄改拒絕測試。 |
| Auto 搜尋、資格檢查與提示挑選 | 靜態符合。`autoeval.py:28–100` 使用正式 `run_search`、`eligible_hints`、`render_hint`，挑選上限與 `hooks/prompt.py:164–195` 一致，採新 session 無去重。 |
| 正例命中率、負例錯誤注入、乾淨注入比例 | 計算已實作。`autoeval.py:102–163`；`test_autoeval.py:35–79` 對實際索引結果檢查分子、分母及逐案結果。但負例門檻的樣本前置條件未符合，見 B1。 |
| `rank_constraints` 與排序門檻 | 已實作。`autoeval.py:110–113`、`gates.py:101–111、155–157`；`test_autoeval.py:162–194` 包含正反約束及失敗門檻。 |
| C1 統一 gate 格式、邊界值與 `n/a` 說明 | 主要符合。`gates.py:23–158`；本次重跑 `test_gates.py`：**8 passed**，包含 80%、99% precision、5 個百分點邊界。仍有 B1、B2。 |
| C2 manual 預設相容與 `not_evaluated` | 核心行為保留。`run.py:239–246、327–358`；`test_run.py:732–736` 保留預設 manual、auto 未評分契約。輸出格式有新增欄位，見 S2。 |
| JSON／Markdown 報告 | 已實作。`run.py:65–71、121–208、345–368`；包含逐案注入結果、彙總與 gate。完整端到端產出本次未能重跑。 |
| C3 CLI 參數與 exit code | 已實作。`scripts/eval.py:29–35、66–96`；`test_run.py:713` 起涵蓋 modes、baseline、exit 0／1／2。但 baseline 驗證不足，見 B2。 |
| 修改邊界與反偷懶檢查 | 12 個變更檔案均在 M2 允許清單內，禁止修改區域無變更；`git diff --check` 無輸出。未發現新增 skip、刪除核心斷言或以 mock 取代主要 auto 評分流程的情形。 |

## 3. 問題清單

### [阻塞] B1：不足初始 10 個負例，仍標示 spec 8.6 門檻通過

位置：[gates.py:64](/Users/eason/playground/project/agent-context-mcp-server-p2/src/agent_context/evalkit/gates.py:64)

Spec `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md:1246` 要求「初始 10 例必須為 0」。目前只在負例數為零時回傳 `n/a`；有任意一個負例且沒有錯誤注入，就回傳 `pass`。

本次直接執行：

```python
evaluate_negative_false_injection(0, negative_cases=1)
```

實際結果：

```text
status='pass', detail='0/1 個負例發生錯誤注入'
```

`test_run.py:724–744` 也將只有一個 auto 負例的資料集斷言為所有 gate 通過，未檢出此缺口。

應保留錯誤注入數的統計，但在不足 10 例且零錯誤時，將樣本不足明確表達為 `n/a`，或另設樣本充足性 gate；補測 1、9、10 例邊界。M2 不需執行開啟前的 60 個人工 shadow 負例驗收。

### [阻塞] B2：baseline recall 未驗證合法範圍，可造成錯誤通過

位置：[run.py:218](/Users/eason/playground/project/agent-context-mcp-server-p2/src/agent_context/evalkit/run.py:218)

`_load_baseline_recall` 只驗證數值型別，未驗證 recall 必須是有限值且介於 0 與 1。負值會被接受，接著造成下降門檻誤判。

本次以標準輸入提供 JSON，直接經過正式 loader 與 gate，未建立檔案：

```json
{"partition":"holdout","metrics":{"new_search":{"group_recall@5":-1}}}
```

實際結果：

```text
loaded_baseline: -1.0
current=0.0000, drop=-1.0000, status='pass'
```

應在載入階段拒絕負值、超過 1、NaN 與 Infinity，讓 CLI 依 C3 回傳輸入錯誤 exit 1，並補充對應測試。

### [建議] S1：保存 baseline 證據識別資訊

`run.py:218–236` 載入後僅留下 recall 數值；報告未保存 baseline 雜湊或來源報告識別資訊。建議記錄 baseline SHA-256、partition 與所用指標，讓門檻結果能追溯及重現。

### [建議] S2：釐清「manual 輸出完全一致」的相容範圍

C2 要求預設輸出與現行完全一致，但 `run.py:65–71、348–360` 現在即使只跑 manual，也會新增 `auto`、`gates` JSON 欄位及 Markdown gate 區段。原有評分與 `not_evaluated` 行為保留，惟輸出格式已有差異。

建議明確記錄這是允許的新增欄位相容性，或依原契約保留舊格式。

## 4. 執行結果與未驗證項目

**本次獨立執行：**

- `test_gates.py`：**8 passed**。
- `test_import_boundary.py`：**2 passed**。
- query import boundary 與 hook settings 合併執行：**10 passed 後發生 fixture setup error**，原因是唯讀沙盒無可寫暫存目錄。
- `tests/evalkit`：第一項測試即因 `tmp_path` 無法建立暫存目錄而發生 setup error，未完成評分測試。
- B1、B2：均以不寫檔的直接呼叫重現。

上述 pytest 使用 `PYTHONDONTWRITEBYTECODE=1`、`-s`、`-p no:cacheprovider`；最初未加 `-s` 的執行也因 pytest 輸出擷取需要暫存檔而失敗，並出現擷取初始化的 ResourceWarning。這些是本次沙盒限制，不判為產品測試失敗。

**已讀取並核對的 Builder 保存證據：**

- `pytest-m2.log` 記錄同一受審 SHA，evalkit **75 passed**、boundary/settings/config **171 passed**。
- 兩份 JUnit XML 均為零 failures、零 errors、零 skipped。
- log 與 XML 的三個 SHA-256 均符合交接紀錄。

這些屬於已核對的保存測試證據，不能稱為本次完整重跑。

**仍未驗證：**

- 完整 M2 驗收指令、CLI 端到端與 hook import 全套：需要建立隔離測試檔案，受唯讀限制。
- Python 3.14：交接紀錄僅提供 Python 3.13.15 的 M2 證據。
- BDD → TDD 的先失敗、後通過順序：現有交接證據未提供該歷程。
- 真實語料、真實 baseline 與使用者驗收：不在本次 M2 範圍。

審計結論：需修正