# agent-context Plan 3：查詢、MCP 與最小評估 Implementation Plan（r3，2026-11-17 實作前複審通過）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Plan 2 的唯讀 index 上提供共用 query library（`search`／`get`）、`search`／`get` CLI、stdio MCP server（`search_context`／`get_context`），並建立最小評估：凍結資料集、小型案例、rg 基線，比較 manual 查詢結果。

**Architecture:** 新增 `agent_context.query` 套件，分四層：(1) 純函式：query parser、ranker（不碰 DB）；(2) `snapshot`：以 `schema.open_reader` 開啟唯讀連線、在單一 read transaction 內讀 `meta` 與執行查詢；(3) `engine`：`search()`／`get()`，依 7.3 的順序過濾 → 挑代表文件 → 排序，並附 freshness；(4) host adapter：`context.py` 把 `cwd`／`project` 轉成 `ProjectContext`（spec 7.5 v3.8），由 CLI 與 MCP server 呼叫。library 本身不接收 `cwd`、`project`。`engine` 分成不碰狀態目錄、設定檔與時鐘的查詢核心（`run_search`／`run_get`，接收連線與固定參數）和線上入口（`search`／`get`）。評估工具放在 `agent_context.evalkit`，直接呼叫查詢核心，只讀凍結資料，不讀即時 index、狀態目錄、alias 或檔案系統狀態。

**Tech Stack:** Python ≥ 3.13、標準函式庫（`sqlite3`、`unicodedata`、`hashlib`、`subprocess`）、PyYAML；MCP server 另需 Python MCP SDK（optional extra `mcp`，Task 0 探測、Task 8 固定版本）；評估的 rg 基線需要本機 `rg`。開發依賴 pytest、hypothesis。

**Spec:** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.8，2026-11-17 已寫回 7.1／7.5）。實作 4.3 第 1、3 項的 reader 端、5.3、5.4 的 reader 端、5.7 的 reader 端、7.1–7.5、8.1 的 query parser／ranker、8.2 的「並行：writer 寫入期間 reader 的 snapshot」「存取控制」「Schema」三項，以及 8.5 的最小子集（見 Part C）。

## 計畫系列與交付切分

| 計畫／交付 | 範圍 | 產出 |
|---|---|---|
| Plan 1、2a、2b（已合併） | metadata、index、跨程序同步、`doctor` | 唯讀 index 與 observed state |
| 實作前置 | Task 0：第一批 calibration 問題（使用者撰寫）、MCP SDK 探測 | 本機草稿與探測紀錄（不 commit） |
| **Plan 3 Part A（PR 1）** | Task 1–7：parser、ranker、project context、snapshot 與 freshness、`search`、`get`、CLI | `agent-context search`／`get` |
| **Plan 3 Part B（PR 2）** | Task 8–9：MCP SDK 驗證、MCP server | `agent-context mcp`（stdio） |
| **Plan 3 Part C（PR 3）** | Task 10–11：凍結資料集、案例與 rg 基線比較 | `scripts/eval.py`；本機 baseline 報告 |
| Plan 4 | hooks、7.6 注入、8.4 host 驗證（含第 8 項 MCP cwd） | 呼叫本計畫的 `search(mode=auto)` |
| Plan 5 | 完整評估工具、shadow log 分析、auto hint 門檻、延遲 benchmark | 依 spec 8.5／8.6 |

拆分理由：Part A 是純查詢語意，可完全用暫存 index 驗收；Part B 引入新的外部依賴與 stdio 協定，審查重點不同；Part C 是評估工具與人工標註流程，含等待使用者標註的日曆時間（混合 scope 拆票規則）。三個 Part 依序合併。

## 本計畫採用的決定

| 編號 | 決定 | 依據 |
|---|---|---|
| D1 | `cwd` 與 `project` 互斥；同時提供回傳 `conflicting_project_arguments`；`cwd` 解析失敗只查 global，不退回 process cwd | 使用者 2026-11-17 決定；spec 7.5 v3.8 |
| D2 | MCP 兩者都未提供時，`ProjectContext` 一律為 `none`（只查 global），直到 8.4 第 8 項通過；本計畫不實作「信任 process cwd」的路徑 | spec 7.5 v3.8「驗證通過前，兩者都未提供時一律只搜尋 global」 |
| D3 | CLI `search`／`get` 只在 `--cwd` 與 `--project` **都沒提供**時補入 shell 的 `os.getcwd()`（CLI 由使用者或 agent 在實際工作目錄執行，不是共用 process）；提供 `--project` 時不補 cwd；兩者為 argparse 互斥群組 | 7.5 的表格只約束 MCP；CLI 沿用相同的解析與互斥規則 |
| D4 | 每次 `search`／`get` 呼叫都重新開啟 reader 連線，因此每次都經過 `open_reader` 的 schema version 檢查 | 5.4「長時間存活的 MCP reader 在每次 tool call 開始時驗證」，最簡單的滿足方式 |
| D5 | 前提是 DB 本身可讀。`observe()` 或第二次 `pending_summary()` 拋出 `OSError` 時，freshness 回報 `failed`／`state_unreadable`、`pending_work=None`：manual 查詢照常回傳並標示 stale，auto 不回傳結果 | `doctor` 已用同名 reason（Plan 2b Part C）；reader 不得因狀態目錄讀取失敗而無法查詢 |
| D6 | 評估案例保存當時解析出的 `project_context`（來源與 `project_id` 集合），重播時直接使用；文件歸屬直接使用快照內 `documents` 的 `project_id`／`ownership_status`／`ownership_evidence`（即當時的 `OwnershipResult`）。評估不涵蓋 ownership resolver | 2026-11-17 審查收斂結論 |
| D7 | 原始 bytes（`raw/`）、索引快照（`index.sqlite3`）、評估設定（`config/`）分開保存；每次執行結果寫明涵蓋與未涵蓋的層 | 同上 |
| D8 | 不新增 spec 7.5 以外的回應欄位；全 index 錯誤數列為延後項目。approved 信任說明屬於文件契約，不做成回應欄位 | 使用者限定的寫回範圍；2026-11-17 r1 審查 |
| D9 | 代表文件在候選截斷之前於 SQL 內決定；候選截斷以 `(bm25, chunk_pk)` 或 `chunk_pk` 固定排序 | r1 審查 P1 |
| D10 | 評估的查詢方法比較：兩個系統搜尋同一份索引文字（逐 chunk，不重組原文）與同一組合格代表文件；rg 基線使用案例中獨立凍結的 `baseline_terms`，不經過 parser | r1 審查 P1 |

## Global Constraints

- 沿用 Plan 2a／2b 的 Global Constraints：`PYTHONPATH=src .venv/bin/pytest -q -W error` 在 3.14 `.venv` 與 3.13 `~/.cache/agent-context-py313-venv` 都要通過；測試只用 `tmp_path`；commit subject 為英文祈使句、不加 `feat:` 前綴；中文文件使用台灣慣用語。
- 核心套件執行期依賴維持只有 PyYAML；MCP SDK 只能出現在 optional extra `mcp`，且只有 `agent_context.mcp_server` 可以 import 它（spec 4.4）。
- 查詢路徑（`agent_context.query`、`agent_context.mcp_server`、CLI `search`／`get`）不得寫 DB、不得取得 writer lock 或 guard lock、不得改寫任何狀態檔（spec 4.3 第 3 項、6.7）；DB 一律經 `schema.open_reader` 開啟（`mode=ro`、`query_only=ON`）。
- `agent_context.query` 不得 import `agent_context.store.sync`、`agent_context.store.writer`、`agent_context.pipeline`、`agent_context.adapters`、`agent_context.runtime.coordinator`；以子程序檢查 `sys.modules` 的測試固定（比照 Plan 2b `runtime` 的 import 邊界測試）。
- 所有 SQL 一律參數綁定（`MATCH ?`、`LIKE ? ESCAPE '\'`）；FTS phrase 內的 `"` 以 `""` escape（spec 7.2 第 7 項）。
- MCP 回應不得含絕對路徑：不回傳 `canonical_path`；錯誤訊息中的路徑一律以 `source_root_id` + `relative_path` 表示（spec 7.5）。CLI 可以有 `--show-paths` 顯示 `canonical_path`。
- `search` 的 `limit` 預設 10、上限 20；超過上限回傳 `invalid_arguments`，不默默截斷。
- 評估資料只放 `eval/local/`（已 gitignore）；目錄 `0700`、檔案 `0600`（spec 8.5）。`eval/schema/`、`eval/synthetic/` 只放合成資料。

## Review Focus

1. **`cwd` 與 `project` 同時提供、或 `cwd` 無法解析**：同時提供時不查詢、回傳 `conflicting_project_arguments`，CLI exit 2；`cwd` 為相對路徑、不存在、或上層目錄無權限時只查 global，回應的 `project_context.source` 為 `cwd`、`trusted` 為 `false`、`project_ids` 為空，絕不退回 process cwd 或 `all`。（Task 3、Task 7、Task 9）
2. **以已知 id 繞過存取規則**：`get` 指定 `excluded` 文件、在 `auto` 模式指定 `manual-only` 文件、指定 scope 外的文件、指定同 content group 但不是代表文件的副本，都不得回傳內容；錯誤不得洩漏 scope 外文件是否存在（scope 外與不存在回傳同一個錯誤碼 `not_found`）。（Task 6、Task 9）
3. **writer 在查詢期間 commit**：回傳的 `index_generation` 必須與結果屬於同一個 snapshot；以 barrier 卡在「reader 已讀 generation、尚未執行查詢」時讓 writer commit 一次新增文件，結果不得含新文件、generation 為舊值。（Task 4、Task 7）
4. **惡意或奇怪的 query 字串**：引號、`AND`／`OR`／`NEAR`、`*`、`^`、控制字元、lone surrogate、超長 prompt、全部是 1–2 字片段。不得拋出例外、不得執行空 MATCH、不得把 FTS 運算子當語法；輸出片段數與字元數有固定上限。（Task 1、Task 5）
5. **index 不可用或 schema 在 MCP server 存活期間被升級**：`unavailable` 回傳結構化錯誤（不是 stack trace）；同一個 MCP process 在 DB schema version 改變後的下一次 tool call 明確失敗為 `schema_mismatch`／`schema_newer`，不沿用舊連線。（Task 4、Task 9）
6. **同一 content group 的副本多過候選池**：canonical 代表文件仍必須出現，結果不得整組消失（Task 5，D9）。

---

## 檔案結構（新增／修改）

| 檔案 | 責任 |
|---|---|
| `src/agent_context/query/__init__.py` | 匯出 `search`、`get` 與回應型別 |
| `src/agent_context/query/parser.py` | 7.2 query 解析：正規化、片段、FTS／LIKE 分流、coverage gram 取樣 |
| `src/agent_context/query/ranker.py` | 7.4 特徵、分數、tie-breaker、`ranker_version`；`RankerConfig` 與載入 |
| `src/agent_context/query/context.py` | host adapter 用：`cwd`／`project` → `ProjectContext`（7.5 v3.8） |
| `src/agent_context/query/snapshot.py` | 唯讀連線與 read transaction；freshness |
| `src/agent_context/query/engine.py` | 查詢核心 `run_search`／`run_get`／`document_segments` 與線上入口 `search`／`get`；代表文件（5.3）、snippet、`broader_scope_matches` |
| `src/agent_context/query/errors.py` | `QueryError(code, message)` 與錯誤碼常數 |
| `src/agent_context/mcp_server.py` | stdio MCP server，兩個 tool，只呼叫 `query` |
| `src/agent_context/cli.py` | 新增 `search`、`get`、`mcp` 子命令 |
| `src/agent_context/evalkit/{__init__,freeze,cases,baseline,run}.py` | 凍結資料集、案例、rg 基線、執行與報告 |
| `scripts/eval.py` | `freeze`／`run` 子命令的薄入口 |
| `config/ranker.yaml` | 權重、正規化、中性值、候選池大小、deadline |
| `eval/schema/cases.schema.md`、`eval/synthetic/` | 案例欄位說明與合成資料集 |
| `pyproject.toml` | optional extra `mcp` |
| `tests/query/conftest.py` | `indexed_project` fixture：以真實 sync 建出含多 project／global／各 policy 文件的 index |
| `tests/query/test_*.py`、`tests/test_mcp_server.py`、`tests/evalkit/test_*.py` | 對應各 Task |

---

## 實作前置（Part A 開始前）

### Task 0：凍結第一批 calibration 問題與 MCP SDK 探測

這個 Task 不寫產品程式，目的是讓案例在 parser、ranker 定案前就存在，並提早暴露 SDK 風險。

**Files（都在 `eval/local/`，不 commit）：**
- Create: `eval/local/drafts/2026-11-calibration/cases.yaml`（使用者撰寫）
- Create: `eval/local/drafts/2026-11-calibration/FROZEN.sha256`
- Create: `eval/local/plan3-mcp-sdk-check.md`

- [ ] **Step 1（人工，需使用者）：** 使用者寫下 8–12 個 calibration 問題，欄位依 Task 11 的案例格式，但預期結果用路徑表示（DB 尚不存在，無法寫 `content_group_id`）：`id`、`prompt`、`cwd`、`mode: manual`、`expected_paths`（canonical 絕對路徑，任一命中即算）、`must_not_return_paths`、`rank_constraints`（以路徑表示）、`baseline_terms`（使用者獨立寫下、自己會拿去搜尋的詞，可以含 `CI`、`Go` 這類 1–2 字詞；**不得**由 parser 產生）。至少 3 題包含 1–2 字的 CJK 或 ASCII 詞。
- [ ] **Step 2：** 計算 `cases.yaml` 的 sha256 寫入 `FROZEN.sha256`。之後這份檔案不再修改；要補案例就另開新檔。Part C 的 `freeze` 會檢查 hash。
- [ ] **Step 3：** SDK 探測。**不得複製正式 venv**：`.venv/bin/pip` 的 shebang 是原環境的絕對路徑，複製後執行仍可能裝進正式環境。改為以固定 interpreter 新建暫存 venv：先以 `.venv/bin/python -c 'import sys; print(sys._base_executable)'` 與 3.13 venv 的同一指令取得兩個 base interpreter 的絕對路徑，再以 `<base> -m venv <mktemp -d>/v314`（與 `v313`）建立，之後所有安裝與執行一律用 `<暫存 venv>/bin/python -m pip …`、`<暫存 venv>/bin/python …`，不呼叫任何 `pip` 執行檔。探測前後各記錄一次兩個正式 venv 的 `python -m pip freeze`，確認沒有變動。分開記錄三個層級：
  - (a) 安裝與 import：`pip install mcp` 的版本、`sys.executable`、`import mcp.server.fastmcp` 是否成功。
  - (b) stdio 往返：一個只有 `echo` tool 的 FastMCP server，以 SDK 的 stdio client 啟動、`list_tools`、呼叫一次，記錄結果。
  - (c) 真實 host 註冊與呼叫：**不在本計畫執行**，紀錄中寫「未驗證，Plan 4（spec 8.4 第 1、9 項的 host 部分）」。
  任一 venv 在 (a) 或 (b) 失敗 → 停止並回報使用者，Part B 不開始；Part A 不受影響。
- [ ] **Step 4：** 不 commit（`eval/local/` 已 gitignore）。

**Task 1 的附加驗收**：Task 1 的 Step 4 之後，以 `parse_query(prompt, "manual")` 跑過 Task 0 的每個 prompt，把每題的片段路由（`fts`／`like`／`skipped`）寫進 `eval/local/plan3-parser-routing.md`。任何題目的 `baseline_terms` 中有詞被 parser 全部略過（例如 `CI`），在報告中列出，並在 Task 1 commit 前告知使用者；這是已知的設計限制（spec 7.2 第 5 項），不在本計畫修改 parser 規則，但要讓使用者在 ranker 定案前知道。

---

## Part A（PR 1）

### Task 1：query parser

**Files:**
- Create: `src/agent_context/query/__init__.py`、`src/agent_context/query/parser.py`
- Test: `tests/query/test_parser.py`

**Interfaces:**
- Produces:
  - `PARSER_VERSION: str = "p1"`；`MAX_QUERY_CHARS = 1000`；`MAX_FRAGMENTS = 16`；`MAX_COVERAGE_GRAMS = 64`
  - `@dataclass(frozen=True) class Fragment: text: str; kind: Literal["cjk", "word"]; route: Literal["fts", "like", "skipped"]`
  - `@dataclass(frozen=True) class ParsedQuery: normalized: str; fragments: tuple[Fragment, ...]; fts_match: str | None; like_patterns: tuple[str, ...]; coverage_grams: tuple[str, ...]; truncated: bool`
  - `parse_query(text: str, mode: Literal["auto", "manual"]) -> ParsedQuery`

切分規則（spec 沒有定死，本計畫固定）：
- 正規化：NFKC → 移除 Unicode category `C*` 字元（含 lone surrogate）→ 連續空白合成一個空白 → strip；再截到 `MAX_QUERY_CHARS`（截斷時 `truncated=True`）。
- 片段：`cjk` = 連續的 Han／Hiragana／Katakana／Hangul 字元；`word` = 連續的非 CJK `str.isalnum()` 字元與 `_`。其他字元（標點、引號、`*`、`^`、空白）只作分隔。依出現順序去重，保留前 `MAX_FRAGMENTS` 個。
- 路由：長度 ≥ 3 → `fts`；`cjk` 長度 1–2 → `manual` 為 `like`、`auto` 為 `skipped`；`word` 長度 1–2 → 一律 `skipped`。
- `fts_match`：各 `fts` 片段以 `"` 包起（內部 `"` 改 `""`）後用 ` OR ` 串接；沒有 `fts` 片段時為 `None`。
- `like_patterns`：`%` + 片段（`\`、`%`、`_` 以 `\` escape）+ `%`。
- `coverage_grams`：每個非 `skipped` 片段的 gram 清單（長度 ≥ 3 取所有 trigram，否則取片段本身），全部 `casefold`。取樣：第 r 輪（r = 0, 1, …）依片段順序，從每個尚有剩餘的片段取第 `r` 個 gram（片段內依出現順序），已取過的相同 gram 略過，直到 `MAX_COVERAGE_GRAMS` 或全部取完。這讓每個片段在前幾輪就都有代表，不會只取前 64 個。

- [ ] **Step 1: Write the failing tests**

```python
def test_cjk_three_chars_is_one_fts_phrase():
    q = parse_query("資料同步", "manual")
    assert q.fts_match == '"資料同步"' and q.like_patterns == ()

def test_cjk_two_chars_uses_like_only_in_manual():
    assert parse_query("資料", "manual").like_patterns == ("%資料%",)
    assert parse_query("資料", "auto").like_patterns == ()
    assert parse_query("資料", "auto").fts_match is None

def test_short_ascii_is_skipped_in_both_modes():
    for mode in ("auto", "manual"):
        q = parse_query("Go CI", mode)
        assert q.fts_match is None and q.like_patterns == ()
        assert all(f.route == "skipped" for f in q.fragments)

def test_fragments_are_ored_but_each_keeps_phrase_order():
    assert parse_query("sync 資料同步", "manual").fts_match == '"sync" OR "資料同步"'

def test_fts_operators_and_quotes_are_not_syntax():
    q = parse_query('a" OR "b NEAR(x) ab*c ^head', "manual")
    assert "NEAR(" not in (q.fts_match or "") and "*" not in (q.fts_match or "")
    assert q.fts_match == '"NEAR" OR "head"'  # "OR" is a 2-char word → skipped

def test_like_pattern_escapes_wildcards():
    assert parse_query("_%", "manual").like_patterns == ()   # "_" is a 1-char word → skipped
    assert parse_query("資%料", "manual").like_patterns == ("%資%", "%料%")  # split, each 1 char

def test_long_prompt_sampling_is_stable_and_spread():
    words = [hashlib.sha1(str(i).encode()).hexdigest()[:8] for i in range(40)]
    a, b = parse_query(" ".join(words), "manual"), parse_query(" ".join(words), "manual")
    assert a.coverage_grams == b.coverage_grams
    assert len(a.fragments) == 16 and len(a.coverage_grams) == 64
    # round 0 takes the first trigram of every kept fragment, in fragment order
    firsts = tuple(dict.fromkeys(w[:3] for w in words[:16]))  # duplicates are skipped
    assert a.coverage_grams[:len(firsts)] == firsts
    assert words[15][:3] in a.coverage_grams  # the last kept fragment is represented

@given(st.text())
def test_any_unicode_never_raises_and_is_bounded(text):
    for mode in ("auto", "manual"):
        q = parse_query(text, mode)
        assert len(q.normalized) <= 1000 and len(q.fragments) <= 16
        assert len(q.coverage_grams) <= 64
        q.normalized.encode("utf-8")  # no lone surrogate survives
```

- [ ] **Step 2:** Run `PYTHONPATH=src .venv/bin/pytest tests/query/test_parser.py -q`；Expected: FAIL（`ModuleNotFoundError: agent_context.query`）。
- [ ] **Step 3:** 依上方規則實作 `parse_query`。
- [ ] **Step 4:** 同一指令 PASS。
- [ ] **Step 5:** Commit：`Parse search queries into FTS phrases, LIKE fragments and coverage grams`

### Task 2：ranker 與 `config/ranker.yaml`

**Files:**
- Create: `src/agent_context/query/ranker.py`、`config/ranker.yaml`
- Test: `tests/query/test_ranker.py`

**Interfaces:**
- Consumes: `PARSER_VERSION`（Task 1）；`AUTHORITY_TRUST`（`metadata/enums.py:16`）；`load_yaml_strict`、`ConfigError`（`config/loader.py`）
- Produces:
  - `@dataclass(frozen=True) class RankerConfig: weights: Mapping[str, float]; bm25_like_only_neutral: float; recency_neutral: float; recency_half_life_days: float; candidate_pool: int; manual_deadline_ms: int`
  - `load_ranker_config(repo_config_dir: Path) -> RankerConfig`（未知 key、缺 key、負權重、非數值 → `ConfigError`）
  - `ranker_version(cfg: RankerConfig) -> str`：`"r1-" + sha256(canonical JSON of {cfg 全部欄位, "parser": PARSER_VERSION, "normalization": "minmax-neg-bm25.v1"})[:12]`
  - `@dataclass(frozen=True) class Candidate: chunk_pk: int; source_root_id: str; relative_path: str; bm25_raw: float | None; chunk_text: str; authority: str; lifecycle: str; project_id: str | None; doc_timestamp: str | None; rank_signals: tuple[tuple[str, str], ...]`
  - `@dataclass(frozen=True) class Feature: raw: float | str | None; normalized: float; weight: float`
  - `@dataclass(frozen=True) class Scored: candidate: Candidate; score: float; breakdown: Mapping[str, Feature]`
  - `score_documents(candidates: Sequence[Candidate], *, coverage_grams: Sequence[str], project_ids: frozenset[str], now: datetime, cfg: RankerConfig) -> list[Scored]`：每份文件只留分數最高的 chunk，回傳已排序清單。

特徵（名稱即 `weights` 的 key 與 `score_breakdown` 的 key）：
- `bm25`：候選池內 `-bm25_raw` 做 min-max 到 [0,1]（全部相等時為 1.0）；`bm25_raw is None` → `bm25_like_only_neutral`。
- `coverage`：`coverage_grams` 中出現在 `chunk_text.casefold()` 的比例；沒有 gram 時 0。
- `authority`：`AUTHORITY_TRUST[authority] / 3`。
- `current_project`：`project_id in project_ids` 為 1，否則 0。
- `weak_signal`：扣分特徵，值為 `lifecycle == "superseded"` 1.0、`"completed"` 0.5、其他 0。設定檔中的權重為非負數，計分時減去 `weight × normalized`；`breakdown` 中的 `weight` 記為負數，讓 raw、normalized、weight 相乘即為對分數的實際貢獻。
- `recency`：`doc_timestamp` 距 `now` 的天數 d → `0.5 ** (d / recency_half_life_days)`；缺失或無法解析 → `recency_neutral`；未來時間 → 1.0。
- `checkbox_progress`（`rank` effect 的 derived signal）只放進 `breakdown` 的 raw，權重固定 0，不影響分數（spec 沒有指定方向，留給 calibration）。

驗證規則（載入時檢查）：`weights["recency"] < weights["authority"] / 3`，否則 `ConfigError`（「recency 的影響設上限，不得壓過 authority」：recency 最多 1.0，小於相鄰 authority 層級的差）。

`config/ranker.yaml` 初始值（calibration 前的起始值，Part C 以後只能依 calibration 案例調整）：

```yaml
weights: {bm25: 1.0, coverage: 1.0, authority: 0.9, current_project: 0.3, weak_signal: 0.4, recency: 0.2, checkbox_progress: 0.0}
bm25_like_only_neutral: 0.5
recency_neutral: 0.5
recency_half_life_days: 90
candidate_pool: 200
manual_deadline_ms: 1000
```

- [ ] **Step 1: Write the failing tests**

```python
def test_lower_bm25_raw_ranks_higher():  # FTS5 bm25: lower is better
    s = score_documents([cand("a", bm25=-9.0), cand("b", bm25=-1.0)], **base())
    assert [x.candidate.relative_path for x in s] == ["a", "b"]
    assert s[0].breakdown["bm25"].normalized == 1.0 and s[1].breakdown["bm25"].normalized == 0.0

def test_like_only_candidate_gets_neutral_bm25():
    s = score_documents([cand("a", bm25=None)], **base())
    assert s[0].breakdown["bm25"].raw is None and s[0].breakdown["bm25"].normalized == 0.5

def test_missing_timestamp_gets_neutral_recency():
    assert score_documents([cand("a", ts=None)], **base())[0].breakdown["recency"].normalized == 0.5

def test_recency_cannot_overturn_one_authority_level():
    old_approved = cand("a", authority="approved", ts="2000-01-01T00:00:00+00:00")
    new_auto = cand("b", authority="auto-memory", ts=NOW_ISO)
    assert [x.candidate.relative_path for x in score_documents([old_approved, new_auto], **base())] == ["a", "b"]

def test_config_rejects_recency_weight_that_overpowers_authority(tmp_path):
    write_ranker_yaml(tmp_path, recency=0.3, authority=0.9)
    with pytest.raises(ConfigError): load_ranker_config(tmp_path)

def test_superseded_ranks_below_active_with_identical_text():
    s = score_documents([cand("old", lifecycle="superseded"), cand("new", lifecycle="active")], **base())
    assert s[0].candidate.relative_path == "new"

def test_ties_break_by_authority_then_root_then_path():
    s = score_documents([cand("b", root="r2"), cand("a", root="r2"), cand("z", root="r1")], **base())
    assert [(x.candidate.source_root_id, x.candidate.relative_path) for x in s] == [("r1", "z"), ("r2", "a"), ("r2", "b")]

def test_document_score_is_its_best_chunk():
    s = score_documents([cand("a", pk=1, bm25=-1.0), cand("a", pk=2, bm25=-9.0)], **base())
    assert len(s) == 1 and s[0].candidate.chunk_pk == 2

def test_ranker_version_changes_with_any_setting():
    cfg = load_ranker_config(REPO_CONFIG)
    assert ranker_version(cfg) != ranker_version(replace(cfg, candidate_pool=201))
```

`cand(...)` 與 `base()` 是測試檔內的 helper：`base()` 回傳 `coverage_grams=()`, `project_ids=frozenset()`, 固定 `now`, 由 `config/ranker.yaml` 載入的設定。

- [ ] **Step 2:** Run `PYTHONPATH=src .venv/bin/pytest tests/query/test_ranker.py -q`；Expected: FAIL（import error）。
- [ ] **Step 3:** 實作 `ranker.py` 與 `config/ranker.yaml`。
- [ ] **Step 4:** PASS。
- [ ] **Step 5:** Commit：`Rank search candidates with a deterministic, versioned linear score`

### Task 3：project context（host adapter）

**Files:**
- Create: `src/agent_context/query/context.py`、`src/agent_context/query/errors.py`
- Test: `tests/query/test_context.py`

**Interfaces:**
- Consumes: `ProjectResolver(overrides)`、`ProjectResolver.session_context(cwd) -> SessionContext`（`ownership/resolver.py:129`、`:288`；不需要 slug index）
- Produces:
  - `errors.py`：`class QueryError(Exception): code: str; message: str`；常數 `CONFLICTING_PROJECT_ARGUMENTS = "conflicting_project_arguments"`、`INVALID_ARGUMENTS = "invalid_arguments"`、`NOT_FOUND = "not_found"`、`NOT_REPRESENTATIVE = "not_representative"`、`INDEX_UNAVAILABLE = "index_unavailable"`
  - `@dataclass(frozen=True) class ProjectContext: source: Literal["cwd", "project", "process_cwd", "none"]; project_ids: frozenset[str]; trusted: bool`
    - `NONE = ProjectContext("none", frozenset(), False)`
  - `resolve_project_context(*, cwd: str | None, project: str | None, overrides: Overrides) -> ProjectContext`
    - 兩者皆給 → `QueryError(CONFLICTING_PROJECT_ARGUMENTS, "cwd and project are mutually exclusive; pass only one")`
    - `project`：空字串 → `INVALID_ARGUMENTS`；否則 `ProjectContext("project", frozenset({project}), True)`（不驗證 id 是否存在）
    - `cwd`：非絕對路徑 → `ProjectContext("cwd", frozenset(), False)`；否則 `session_context(Path(cwd))`，`trusted=False` → 同上
    - 兩者皆無 → `ProjectContext.NONE`（D2；CLI 自己把 `os.getcwd()` 當 `cwd` 傳入，D3）

- [ ] **Step 1: Write the failing tests**（用 `gitutil` fixture 建 repo）

```python
def test_cwd_inside_repo_resolves_repo_and_ancestors(tmp_path, gitutil): ...
    # ctx.source == "cwd", ctx.trusted, repo_project_id(...) in ctx.project_ids

def test_relative_cwd_is_untrusted_and_empty():
    assert resolve_project_context(cwd="rel/x", project=None, overrides=EMPTY) == ProjectContext("cwd", frozenset(), False)

def test_missing_cwd_is_untrusted_and_empty(tmp_path):
    ctx = resolve_project_context(cwd=str(tmp_path / "nope"), project=None, overrides=EMPTY)
    assert ctx.trusted is False and ctx.project_ids == frozenset()

def test_cwd_and_project_together_are_rejected(tmp_path):
    with pytest.raises(QueryError) as e:
        resolve_project_context(cwd=str(tmp_path), project="dir:0123456789abcdef", overrides=EMPTY)
    assert e.value.code == "conflicting_project_arguments"

def test_project_alone_is_exactly_that_project():
    ctx = resolve_project_context(cwd=None, project="repo-local:0123456789abcdef", overrides=EMPTY)
    assert ctx == ProjectContext("project", frozenset({"repo-local:0123456789abcdef"}), True)

def test_neither_is_none_never_process_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert resolve_project_context(cwd=None, project=None, overrides=EMPTY) is ProjectContext.NONE

def test_slug_alias_is_added(tmp_path): ...  # overrides.claude_slug_aliases → alias id in project_ids
```

- [ ] **Step 2–4:** 跑 `tests/query/test_context.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** Commit：`Turn a cwd or an explicit project into the project context a query uses`

### Task 4：snapshot 與 freshness

**Files:**
- Create: `src/agent_context/query/snapshot.py`
- Create: `tests/query/conftest.py`（`indexed_project` fixture，供 Task 4–7、9 使用）
- Test: `tests/query/test_snapshot.py`、`tests/query/test_import_boundary.py`

**Interfaces:**
- Consumes: `schema.open_reader`、`schema.read_meta`、`SchemaMismatchError`、`JournalModeError`（`store/schema.py:211`、`:455`）；`observe(config, layout, clock=...)`（`runtime/observe.py:144`）；`pending_summary(layout)`（`runtime/pending.py:458`）
- Produces:
  - `@dataclass(frozen=True) class Freshness: observed_state: str; reason: str | None; index_generation: int; last_clean_generation: int | None; last_reconcile_completed_at: str | None; pending_work: int | None; stale: bool`
  - `@contextmanager def read_snapshot(db_path: Path) -> Iterator[tuple[sqlite3.Connection, Mapping[str, object]]]`：`open_reader` → `BEGIN` → `read_meta` → yield（conn, meta）→ `ROLLBACK` → close。`SchemaMismatchError`／`JournalModeError`／DB 不存在 → `QueryError(INDEX_UNAVAILABLE, ...)`，訊息含 reason（`no_index`、`schema_mismatch`、`schema_newer`），不含絕對路徑。
  - `observe_freshness(config: AppConfig, layout: StateLayout, meta: Mapping[str, object], *, clock: Clock) -> Freshness`：
    - `observe()` 或本模組自己呼叫的 `pending_summary()` 任一拋 `OSError` → `observed_state="failed"`, `reason="state_unreadable"`, `pending_work=None`（D5）
    - `pending_work` = `pending_summary(layout).full_sync_work + incremental_work`（`pending.py:458` 把每個符合協定的檔案恰好計入其中一項，損壞與 `processing/` 檔案也已含在內；與 `observe.py:168` 判定第 7 列用的是同一組欄位）
    - `stale = observed_state != "clean"`
    - `observed_state == "unavailable"` 由呼叫端轉成 `QueryError(INDEX_UNAVAILABLE)`

`indexed_project` fixture：以 `tests/runtime/conftest.py` 的 `build_project` 模式（真實 YAML、真實 `reconcile`）建立一個 index，內容至少有：approved global（`auto-body`）、兩個不同 repo 的 project 文件（`auto-hint`）、一份 `manual-only`、一份 `excluded`、一對內容完全相同但位於不同 root 的文件（其中一個 root `canonical: true`）、一對 `active`／`superseded` 同主題文件、一份含「資料同步」的 CJK 文件。回傳物件提供 `config`、`layout`、`db_path`、`project_ids: dict[str, str]`（repo 名稱 → `project_id`）、`repo_dirs`。

- [ ] **Step 1: Write the failing tests**

```python
def test_snapshot_meta_and_query_share_one_transaction(indexed_project):
    # barrier: inside read_snapshot, after meta is read, run a real writer reconcile in a
    # thread that adds a new document and commits; then query documents in the same conn.
    # expected: new document absent, meta["index_generation"] unchanged.

def test_missing_db_is_index_unavailable(tmp_path):
    with pytest.raises(QueryError) as e, read_snapshot(tmp_path / "none.sqlite3"): pass
    assert e.value.code == "index_unavailable" and "no_index" in e.value.message
    assert not (tmp_path / "none.sqlite3").exists()

def test_newer_schema_is_index_unavailable(indexed_project): ...  # bump meta.schema_version → schema_newer

def test_clean_index_is_not_stale(indexed_project):
    f = observe_freshness(..., meta, clock=...)
    assert f.observed_state == "clean" and f.stale is False and f.pending_work == 0

def test_dirty_marker_makes_it_requested_and_counts(indexed_project):
    # write one marker via pending.write_marker → observed_state "requested", pending_work == 1, stale

def test_unreadable_state_dir_is_failed_state_unreadable(indexed_project, monkeypatch):
    monkeypatch.setattr(observe_mod, "pending_summary", raise_permission_error)
    f = observe_freshness(...)
    assert (f.observed_state, f.reason, f.pending_work, f.stale) == ("failed", "state_unreadable", None, True)

def test_second_pending_census_failure_is_also_state_unreadable(indexed_project, monkeypatch):
    # observe() succeeds; only snapshot's own pending_summary() call raises PermissionError
    monkeypatch.setattr(snapshot_mod, "pending_summary", raise_permission_error)
    f = observe_freshness(...)
    assert (f.observed_state, f.reason, f.pending_work) == ("failed", "state_unreadable", None)

def test_reader_leaves_state_dir_untouched(indexed_project, dir_snapshot): ...  # spec 6.7 side-effect contract

def test_query_package_does_not_import_writer_modules():
    # subprocess: import agent_context.query; assert none of store.sync, store.writer,
    # pipeline, adapters, runtime.coordinator in sys.modules
```

- [ ] **Step 2–4:** 跑 `tests/query/test_snapshot.py tests/query/test_import_boundary.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** Commit：`Read query results and the index generation from one read-only snapshot`

### Task 5：`search()`

**Files:**
- Create: `src/agent_context/query/engine.py`
- Test: `tests/query/test_search.py`

**Interfaces:**
- Consumes: Task 1–4 全部；`RetrievalPolicy`、`AUTHORITY_TRUST`；`config.local.roots[].canonical`；`repos` 資料表
- Produces:
  - `@dataclass(frozen=True) class SearchFilters: source_kinds: frozenset[str] | None = None`
  - `@dataclass(frozen=True) class SearchResult: source_root_id; relative_path; source_kind; authority; lifecycle; scope; project_id; ownership_status; configured_retrieval_policy; effective_retrieval_policy; metadata_basis: object; policy_adjustments: list[dict]; derived_signals: list[dict]; content_group_id: str; duplicate_count: int; score: float; score_breakdown: dict[str, dict]; snippet: str; heading_path: list[str]; start_line: int; end_line: int; canonical_path: str`（`canonical_path` 只給 CLI 用；MCP 序列化時移除）
  - `@dataclass(frozen=True) class SearchResponse: results: list[SearchResult]; freshness: Freshness; project_context: ProjectContext; scope: str; ranker_version: str; query: ParsedQuery; like_truncated: bool; broader_scope_matches: int | None; scored_at: str`
  - 查詢核心（不讀狀態目錄、設定檔、時鐘或路徑；Part C 的離線評估直接呼叫它）：
    `run_search(conn: sqlite3.Connection, *, query: str, project_context: ProjectContext, scope: Literal["default", "all"], filters: SearchFilters, limit: int, mode: Literal["auto", "manual"], freshness: Freshness, canonical_root_ids: frozenset[str], ranker: RankerConfig, now: datetime) -> SearchResponse`
  - 線上入口：`search(query, project_context, scope, filters, limit, mode, *, config: AppConfig, layout: StateLayout, ranker: RankerConfig, clock: Clock) -> SearchResponse` = `read_snapshot(config.local.db_path)` → `observe_freshness` → `unavailable` 時 `QueryError(INDEX_UNAVAILABLE)` → `run_search(..., canonical_root_ids={r.source_root_id for r in config.local.roots if r.canonical}, now=clock.now())`。

`run_search` 流程（spec 7.3 的順序：過濾 → 代表文件 → 候選 → 排序）：
1. `limit` 不在 1–20 → `QueryError(INVALID_ARGUMENTS)`。parse；沒有 `fts_match` 也沒有 `like_patterns` → 回傳空結果（不執行 MATCH），仍附 freshness。
2. `mode == "auto"` 且 `freshness.stale` → 回傳空結果（7.6 只在 clean 注入；hook 由 Plan 4 使用）。
3. **合格代表文件**先在 SQL 內決定（CTE，候選截斷之前）：
   - `eligible`：policy 不是 `excluded`；`auto` 只允許 `auto-body`、`auto-hint`，`manual` 再加 `manual-only`；scope `default` → `documents.scope = 'global' OR project_id IN (SELECT value FROM json_each(?))`，`all` → 不限 project；`source_kinds` 過濾。
   - `rep`：`eligible` 以 `ROW_NUMBER() OVER (PARTITION BY content_group_id ORDER BY is_canonical DESC, is_main_checkout DESC, authority_trust DESC, source_root_id, relative_path) = 1`；`duplicate_count = COUNT(*) OVER (PARTITION BY content_group_id)`。`is_canonical` = `source_root_id IN (SELECT value FROM json_each(?))`（`canonical_root_ids`）；`is_main_checkout` = `source_root_id` 等於某個 `repos.status = 'ok'` 列的 `{kind}:repo:{repo_identity}`；`authority_trust` 以 `CASE` 對應 `AUTHORITY_TRUST`。集合參數一律以 JSON 陣列綁定給 `json_each(?)`（reader 為 `query_only`，不能建暫存表）。
4. 候選只從 `rep` 的 chunk 取，截斷有固定排序：FTS `chunks_fts MATCH ? … ORDER BY bm25(chunks_fts), chunks.chunk_pk LIMIT candidate_pool`；LIKE（只在 `manual`）各 pattern `chunks.text LIKE ? ESCAPE '\'` `ORDER BY chunks.chunk_pk`，合計上限 `candidate_pool`，以 `conn.set_progress_handler` 套 `manual_deadline_ms`；逾時中止 LIKE、保留 FTS 候選、`like_truncated=True`。以 `chunk_pk` 聯集，重複時保留 FTS 的 `bm25_raw`。
5. `score_documents(..., now=now)`，取前 `limit`；snippet = 最佳 chunk 中第一個命中片段前後各 120 字元（無命中時取開頭 240 字元）。`scored_at = now.isoformat()`。
6. `broader_scope_matches`：只在 `scope == "default"` 且結果為 0 時執行：以**相同的 query 命中條件**（同一個 `fts_match` 與 `like_patterns`）、相同 policy 與 `source_kinds`、`scope = all` 的 `rep`，計算至少有一個命中 chunk 的 content group 數；受同一個 deadline，逾時為 `None`；其他情況為 `None`。完全沒有命中的字串得到 0。

- [ ] **Step 1: Write the failing tests**（全部用 `indexed_project`；需要大量副本的測試在 fixture 之外另建小型 index）

```python
def test_excluded_never_returned_even_with_scope_all(...)
def test_auto_mode_ignores_manual_only_but_manual_returns_it(...)
def test_default_scope_is_project_plus_global(...)          # other repo's doc absent
def test_none_context_returns_global_only(...)
def test_scope_all_returns_other_projects(...)
def test_two_char_cjk_matches_only_in_manual(...)            # "資料" → manual hit, auto empty
def test_all_fragments_skipped_returns_empty_without_match(...)  # "Go CI"; conn trace callback sees no MATCH
def test_identical_content_returns_canonical_root_copy_with_duplicate_count(...)  # duplicate_count == 2
def test_duplicate_outside_scope_is_not_counted(...)
def test_copies_beyond_candidate_pool_do_not_hide_the_group(...)
    # candidate_pool=5; 8 non-canonical copies whose roots sort before the canonical copy,
    # plus one canonical copy → exactly one result, it is the canonical copy, duplicate_count == 9
def test_candidate_truncation_is_stable(...)                 # pool=3 over 10 equal-bm25 chunks → same set twice, lowest chunk_pk
def test_current_ranks_above_superseded(...)
def test_fts_and_like_union_keeps_fts_bm25(...)
def test_like_deadline_truncates_but_keeps_fts_results(...)  # manual_deadline_ms=0 → like_truncated True
def test_auto_mode_on_stale_index_returns_nothing(...)        # marker present → results == []
def test_manual_mode_on_stale_index_returns_results_marked_stale(...)
def test_broader_scope_matches_counts_only_matching_hidden_groups(...)  # term only in repo B, context A → 1
def test_broader_scope_matches_is_zero_for_a_string_matching_nothing(...)
def test_broader_scope_matches_is_none_when_results_exist(...)
def test_limit_over_20_is_invalid_arguments(...)
def test_same_query_twice_gives_identical_order(...)
def test_run_search_reads_no_state_dir_or_config(...)        # called with a bare open_reader conn; state_dir removed
def test_every_result_carries_provenance_and_breakdown(...)  # metadata_basis, policy_adjustments, derived_signals, score_breakdown raw/normalized/weight
```

- [ ] **Step 2–4:** 跑 `tests/query/test_search.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** Commit：`Search the index with policy and scope filters, content-group representatives and provenance`

### Task 6：`get()`

**Files:**
- Modify: `src/agent_context/query/engine.py`
- Test: `tests/query/test_get.py`

**Interfaces:**
- Consumes: Task 5 的 `eligible`／`rep` CTE（engine 內部共用函式，不另開模組）
- Produces:
  - `@dataclass(frozen=True) class Segment: ordinal: int; start_line: int; end_line: int; heading_path: list[str]; text: str`
  - `@dataclass(frozen=True) class GetResponse: document: SearchResult; segments: list[Segment]; requested_range: tuple[int, int] | None; covered_range: tuple[int, int] | None; truncated: bool; freshness: Freshness; project_context: ProjectContext; scope: str`（`document.score`／`score_breakdown`／`snippet` 為 `0.0`／`{}`／`""`）
  - `document_segments(conn, source_root_id: str, relative_path: str) -> list[Segment]`：依 `ordinal` 讀出該文件的 chunks，原樣轉成 `Segment`（Part C 的 rg 基線也用它）
  - `run_get(conn, source_root_id, relative_path, line_range, max_chars, *, project_context, scope, mode, freshness, canonical_root_ids) -> GetResponse`；線上入口 `get(...)` 與 `search()` 相同模式包裝。

存取規則（先過濾、再挑代表）：
- `max_chars` 1–50,000，預設 20,000（CLI／MCP 預設值）；`line_range` 須 `1 <= a <= b`；否則 `INVALID_ARGUMENTS`。
- 先依 Task 5 的 `eligible` 條件檢查**被要求的文件**：不存在、`excluded`、policy 不符 mode、不在 scope → 一律 `QueryError(NOT_FOUND)`，訊息相同（不洩漏存在與否）。
- 通過後，在**同一個合格集合**的 `rep` 中找它所屬 content group 的代表文件；不是代表 → `QueryError(NOT_REPRESENTATIVE)`，訊息附代表文件的 `source_root_id` 與 `relative_path`。

回傳內容契約：**回傳帶有原始行號的索引片段，不宣稱能還原原文。**
- 理由：現有 chunks 無法保證精確重組原文。`chunker.py:107` 略過全空白的切段，`:116` 去掉結尾換行；超過 1,500 字元的單行被切成多段時，各段行號相同，DB 沒有保存遺失切段的位置。例如 1,500 個 `A`＋1,500 個空白＋1,000 個 `B` 的單行只存成兩段（1,500 與 1,000 字元，都標為第 1 行）。要精確行文字需要另行設計 schema，不在本計畫範圍。
- `segments` 是與 `line_range` 有重疊（`start_line <= b` 且 `end_line >= a`）的 chunk，依 `ordinal` 排序，每段的 `text` 原樣回傳、不串接、不補字；`line_range=None` 時回傳全部 chunk。`covered_range` 是回傳片段的 `(最小 start_line, 最大 end_line)`，可能大於 `requested_range`；沒有任何重疊時 `segments=[]`、`covered_range=None`（不是錯誤）。
- `max_chars` 依序累計各段 `text` 長度；超過時最後一段在字元邊界截斷，之後的片段不回傳，`truncated=True`。
- MCP 與 CLI 的說明文字明寫「片段為索引內容，可能缺少全空白的切段與結尾換行；需要原文請開啟來源檔」。不讀原始檔。

- [ ] **Step 1: Write the failing tests**

```python
def test_get_excluded_is_not_found(...)
def test_get_manual_only_in_auto_mode_is_not_found(...)
def test_get_other_project_doc_with_default_scope_is_not_found(...)
def test_not_found_messages_are_identical_for_hidden_and_missing(...)
def test_get_non_representative_copy_points_to_representative(...)
def test_out_of_scope_copy_is_not_found_even_if_in_scope_copy_exists(...)  # scope check before representative
def test_line_range_returns_overlapping_segments_with_their_line_numbers(...)
    # doc whose first chunk spans lines 1-80; range (50, 50) → that one segment, covered_range (1, 80)
def test_long_line_segments_are_returned_separately_not_joined(...)
    # one line of 4,000 non-blank chars → 3 segments, each start_line == end_line == that line,
    # texts unchanged and their concatenation equals the line
def test_blank_middle_piece_is_absent_and_not_reconstructed(...)
    # "A"*1500 + " "*1500 + "B"*1000 on one line → exactly 2 segments of 1,500 and 1,000 chars,
    # both on the same line; no segment and no text contains the 1,500 spaces
def test_range_with_no_overlap_returns_no_segments(...)
def test_truncation_cuts_the_last_segment_and_marks_truncated(...)
def test_get_carries_same_provenance_as_search(...)
```

- [ ] **Step 2–4:** 跑 `tests/query/test_get.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** Commit：`Return indexed segments with their source line numbers after policy, scope and representative checks`

### Task 7：`search`／`get` CLI 與 Part A 整合測試

**Files:**
- Modify: `src/agent_context/cli.py`（`build_parser` 新增兩個 subparser、`_run_search_command`／`_run_get_command`、`main` 的命令名稱 tuple 與 dispatch）
- Test: `tests/test_cli_query.py`

**Interfaces:**
- Consumes: Task 3 `resolve_project_context`、Task 5 `search`、Task 6 `get`
- Produces（CLI 介面）：
  - `agent-context search QUERY [--cwd PATH | --project ID] [--scope default|all] [--source-kind K ...] [--limit N] [--mode manual|auto] [--json] [--show-paths]`
  - `agent-context get SOURCE_ROOT_ID RELATIVE_PATH [--cwd PATH | --project ID] [--scope default|all] [--lines A:B] [--max-chars N] [--json] [--show-paths]`
  - 只有 `--cwd` 與 `--project` 都未給時才傳入 `os.getcwd()`（D3）；給了 `--project` 就以 `cwd=None` 呼叫。
  - exit：成功 0；`QueryError` 1（stderr `agent-context: <code>: <message>`；`--json` 時 stdout 一行 `{"error": {"code", "message"}}`）；argparse 互斥衝突與 `ConfigError` 2。
  - `--json` 輸出一行 `json.dumps(..., sort_keys=True, ensure_ascii=False)`；沒有 `--show-paths` 時不含 `canonical_path`。
  - 純文字輸出：每筆一行 `score  source_root_id/relative_path  [authority/lifecycle/policy]`，下一行縮排 snippet；最後一行 freshness 摘要（`state=… generation=… stale=…`）。`get` 的純文字輸出：每個片段先印一行 `--- lines <start>-<end> (segment <ordinal>) ---`，再原樣印出 `text`，片段之間不補字；`truncated` 時最後印 `--- truncated ---`。

- [ ] **Step 1: Write the failing tests**

```python
def test_search_json_round_trip(indexed_project, capsys)
def test_search_cwd_and_project_together_exit_2(...)
def test_search_defaults_to_process_cwd(monkeypatch, indexed_project)   # chdir into repo A → A's doc found, B's not
def test_search_with_project_does_not_add_process_cwd(monkeypatch, indexed_project)  # chdir into A, --project B → A's doc absent
def test_search_without_show_paths_has_no_absolute_path(...)            # no str(tmp_path) in stdout
def test_get_hidden_document_exit_1_with_not_found(...)
def test_search_on_missing_index_exit_1_index_unavailable(...)
def test_concurrent_writer_snapshot_via_cli(...)   # spec 8.2 並行第一項：reconcile 迴圈 + 多次 search，每次輸出的 generation 與結果一致
```

- [ ] **Step 2–4:** 跑 `tests/test_cli_query.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** 跑完整測試：`PYTHONPATH=src .venv/bin/pytest -q -W error` 與 3.13 venv 同一指令；Expected：全部通過（基準 1970 項加上本 Part 新增）。
- [ ] **Step 6:** Commit：`Add search and get commands on top of the shared query library`

---

## Part B（PR 2）

前提：Task 0 Step 3 的 (a)、(b) 兩層在兩個 venv 都通過。Part B 完成後只能宣稱「SDK client 的 stdio 協定整合通過」；真實 host 的註冊與呼叫（spec 8.4 第 1、9 項的 host 部分，以及第 8 項）屬於 Plan 4，維持未驗證。

### Task 8：MCP SDK optional extra

**Files:**
- Modify: `pyproject.toml`（`[project.optional-dependencies] mcp = ["mcp>=2.3,<3"]`；Task 0 實測為 mcp 2.3.0，見 `eval/local/plan3-mcp-sdk-check.md`）
- Test: `tests/test_mcp_sdk_available.py`

- [ ] **Step 1:** 寫測試 `test_mcp_extra_is_importable`（`pytest.importorskip("mcp")` 之後 `from mcp.server.mcpserver import MCPServer`；mcp 2.x 已把 v1 的 `FastMCP` 改名為 `MCPServer`）與 `test_core_import_does_not_load_mcp`（子程序 import `agent_context.cli`、`agent_context.query`，`"mcp"` 不在 `sys.modules`）。
- [ ] **Step 2:** 修改 `pyproject.toml`，加入上述 extra。
- [ ] **Step 3:** 兩個正式 venv 以 `<venv>/bin/python -m pip install -e '.[mcp]'` 安裝（這一步才改動正式環境）後跑上述測試 PASS。
- [ ] **Step 4:** Commit：`Add the MCP SDK as an optional extra pinned to the version checked on 3.13 and 3.14`

### Task 9：MCP server

**Files:**
- Create: `src/agent_context/mcp_server.py`
- Modify: `src/agent_context/cli.py`（`mcp` 子命令：`agent-context mcp [--config-dir] [--local-config]`，lazy import `mcp_server`）
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: Task 3、5、6；`load_config`、`load_ranker_config`
- Produces:
  - `build_server(config: AppConfig, ranker: RankerConfig, *, clock: Clock) -> MCPServer`（`mcp.server.mcpserver`；2.x 的 tool 結果欄位為 snake_case，例如 `is_error`；回傳 `dict` 時內容以 JSON 文字放在 `content`，測試以此解析）
  - Tool `search_context(query: str, scope: Literal["default","all"] = "default", cwd: str | None = None, project: str | None = None, source_kinds: list[str] | None = None, limit: int = 10) -> dict`（`mode="manual"`）
  - Tool `get_context(source_root_id: str, relative_path: str, start_line: int | None = None, end_line: int | None = None, max_chars: int = 20000, scope: Literal["default","all"] = "default", cwd: str | None = None, project: str | None = None) -> dict`（`mode="manual"`）
  - 成功回應：`results`（search）或 `document`＋`segments`＋`requested_range`＋`covered_range`＋`truncated`（get）、`freshness`（7.5 的六個欄位加 `stale`）、`project_context`（`source`、`project_ids` 排序後的 list、`trusted`）、`scope`、`ranker_version`、`like_truncated`、`broader_scope_matches`；不含 `canonical_path`。
  - 錯誤回應：`{"error": {"code": ..., "message": ...}}`，以 tool error 回傳（`isError: true`）；未預期例外轉成 `internal_error`，訊息不含 stack trace 與絕對路徑（stack trace 寫到 stderr）。
  - 設定在 server 啟動時載入一次；每次 tool call 由 `read_snapshot` 重新開連線（D4）。

- [ ] **Step 1: Write the failing tests**（以 SDK 的 stdio client 啟動 `python -m agent_context.cli mcp` 子程序，`pytest.importorskip("mcp")`；這些測試證明的是 SDK client 的協定整合，不是真實 host）

```python
def test_lists_exactly_two_tools(...)
def test_search_context_with_cwd_returns_project_and_global(...)
def test_search_context_without_cwd_or_project_is_global_only(...)   # D2
def test_cwd_and_project_together_is_tool_error(...)                  # code conflicting_project_arguments
def test_response_contains_no_absolute_path(...)                      # str(tmp_path) not in json.dumps(result)
def test_get_context_cannot_bypass_scope_with_known_ids(...)
def test_schema_upgrade_during_server_life_fails_next_call(...)       # bump schema_version between calls → index_unavailable/schema_newer
def test_missing_index_is_structured_error_not_traceback(...)
```

- [ ] **Step 2–4:** 跑 `tests/test_mcp_server.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** 完整測試（兩個 venv，皆已裝 `.[mcp]`）通過。
- [ ] **Step 6:** Commit：`Serve search_context and get_context over stdio MCP`

---

## Part C（PR 3）：最小評估

範圍：查詢方法比較——新查詢與 rg 基線在**同一份索引文字**、**同一組合格文件**上比較 manual 結果，搜尋詞各自獨立凍結。**不含**：實際工作方式比較（新工具與現行 MEMORY.md／原檔搜尋的人工流程）、auto hint、shadow、8.6 門檻判定、延遲 benchmark（皆屬 Plan 4／5）。

每次執行的結果固定寫明涵蓋的層：

| 層 | 本 Part 是否驗證 |
|---|---|
| query parser、policy／scope 過濾、代表文件、ranker | 是（在索引快照上，以 `run_search` 直接查詢） |
| ingest／frontmatter／chunker | 否（原始 bytes 已保存，供日後重新 ingest 比對；本 Part 的比較不使用 raw） |
| ownership resolver | 否（使用快照內的 `OwnershipResult` 與案例保存的 `project_context`，D6） |
| freshness、狀態目錄、MCP 傳輸 | 否（離線執行使用固定的 `Freshness`，見 Task 11） |

**指標定義**（報告只使用這些名稱，分母寫在報告中）：
- `hit@5`（逐案例）：任一 `expected_content_groups` 出現在 top-5。
- `hit_rate@5` = `hit@5` 為真的正例數 ÷ 該 partition 中計分的正例數。
- `group_recall@5` = 所有正例在 top-5 找到的預期 group 數總和 ÷ 所有正例的預期 group 數總和。
- `must_not_return_violations`：top-5 中出現 `must_not_return` 的案例數（正例與負例都計）。
- spec 8.6 的「manual recall@5」對應哪一個，本計畫不自行決定；報告兩者並列，待 Plan 5 或 spec 修訂時定義。

### Task 10：凍結資料集

**Files:**
- Create: `src/agent_context/evalkit/__init__.py`、`src/agent_context/evalkit/freeze.py`、`src/agent_context/evalkit/cases.py`、`scripts/eval.py`
- Create: `eval/schema/cases.schema.md`
- Test: `tests/evalkit/test_freeze.py`、`tests/evalkit/test_cases.py`

**Interfaces:**
- Consumes: `read_snapshot`（Task 4）、`resolve_project_context`（Task 3）、`load_config`、`load_ranker_config`
- Produces:
  - 案例格式（`cases.schema.md` 說明）：spec 8.5 表格的欄位，另加 `baseline_terms: list[str]`（獨立撰寫，見 Task 0）與 `project_context: {source, project_ids, trusted}`（freeze 時填入，D6）。草稿可用 `expected_paths`／`must_not_return_paths`／以路徑表示的 `rank_constraints`，freeze 時轉成 `content_group_id`。
  - `load_cases(path) -> list[Case]`：未知欄位、重複 `id`、`partition` 不是 `calibration`／`holdout`、缺 `baseline_terms` → `ValueError`。
  - `freeze_dataset(config, repo_config_dir, local_config_path, cases_draft: Path, out_dir: Path, *, clock) -> Manifest`；`scripts/eval.py freeze --cases <草稿路徑> --out eval/local/<name>`。
    - `out_dir` 必須不存在（由 freeze 建立）；案例草稿放在 `eval/local/drafts/`，不在資料集目錄內。草稿旁有 `FROZEN.sha256` 時，hash 不符 → 拒絕。
    - `index.sqlite3`：以 `sqlite3.Connection.backup` 從 reader 連線複製（同一個 snapshot）。
    - `raw/<sha256(source_root_id)[:16]>/<relative_path>`：每份文件依 `canonical_path` 讀取的原始 bytes；與 `content_hash` 不符者不複製，列入 `manifest.raw_mismatches`。
    - `config/`：`source-policies.yaml`、`metadata-overrides.yaml`、`ranker.yaml`、local config 的副本。
    - `cases.yaml`：草稿的路徑以快照中的 `canonical_path` 對應成 `content_group_id`；對應不到 → 拒絕並列出；缺 `project_context` 的案例以 `cwd` 呼叫一次 `resolve_project_context` 填入（這是唯一一次讀即時檔案系統的時間點）。
    - `manifest.yaml`：`dataset_version`、`created_at`、`scored_at`（= `created_at`，所有執行的 recency 以此為準）、`git_commit`、`schema_version`、`index_generation`、`last_clean_generation`、`ranker_version`、`canonical_root_ids`（來自當時的 config）、`source_snapshot_hash`、`documents`、`raw_mismatches`、各檔 sha256、`case_count`、`cases_draft_sha256`。
    - 權限：目錄 `0700`、檔案 `0600`。

- [ ] **Step 1: Write the failing tests**

```python
def test_freeze_writes_three_separate_layers_and_cases(indexed_project, tmp_path)
def test_snapshot_matches_index_generation(...)
def test_raw_bytes_keep_frontmatter_and_match_content_hash(...)
def test_changed_source_is_listed_not_copied(...)
def test_permissions_are_0700_and_0600(...)
def test_refuses_existing_out_dir(...)
def test_refuses_draft_whose_hash_changed(...)
def test_draft_paths_become_content_groups_and_unknown_paths_are_rejected(...)
def test_project_context_is_resolved_once_at_freeze(...)
def test_cases_reject_unknown_fields_duplicate_ids_and_missing_baseline_terms(...)
```

- [ ] **Step 2–4:** 跑 `tests/evalkit/test_freeze.py tests/evalkit/test_cases.py`，先 FAIL 後 PASS。
- [ ] **Step 5:** Commit：`Freeze raw bytes, an index snapshot, the evaluation settings and the cases as separate layers`

### Task 11：離線執行、rg 基線與比較報告

**Files:**
- Create: `src/agent_context/evalkit/baseline.py`、`src/agent_context/evalkit/run.py`；`eval/synthetic/`（合成語料與草稿案例，供測試建 index 與 freeze）
- Modify: `scripts/eval.py`（`run`）
- Test: `tests/evalkit/test_run.py`

**Interfaces:**
- Consumes: `run_search`、`document_segments`（Task 5、6）；`schema.open_reader`；Task 10 的 manifest 與案例
- Produces:
  - 離線查詢：`run_eval` 以 `open_reader(dataset/index.sqlite3)` 開連線並 `BEGIN`，對每個案例呼叫 `run_search(conn, ..., project_context=<案例保存的值>, freshness=Freshness(observed_state="frozen_snapshot", reason=None, index_generation=<manifest>, last_clean_generation=<manifest>, last_reconcile_completed_at=None, pending_work=None, stale=False), canonical_root_ids=<manifest>, ranker=load_ranker_config(dataset/config), now=<manifest.scored_at>)`。`frozen_snapshot` 只由 evalkit 產生，`search()` 永遠不會回傳它。
  - `rg_baseline(conn, case, workdir: Path, limit: int) -> list[str]`（回傳 content_group_id）：
    - 語料：以 Task 5 相同的 `eligible`／`rep` 條件（同一個 `project_context`、scope、manual policy）取代表文件，以 `document_segments` 把**每個 chunk** 輸出成 `workdir/<文件序號>/<ordinal>.txt`——與新查詢搜尋的是同一份索引文字、同樣以 chunk 為單位（跨 chunk 的字串兩邊都找不到），不使用 raw，也不重組原文。
    - 搜尋詞：案例的 `baseline_terms`，逐詞 `rg --count-matches --fixed-strings --ignore-case -- <term> <workdir>`；不經過 parser，1–2 字詞照樣搜尋。
    - 聚合：逐 chunk 的命中數加總到所屬文件；文件依總命中數降序、再依 `(source_root_id, relative_path)` 升序排序；取前 `limit`。
  - `run_eval(dataset_dir: Path, *, partition: Literal["calibration", "holdout"], workdir: Path) -> RunReport`：只計分 `manual` 案例（`auto` 案例列為未評估）。每案例兩個系統各記 top-5、`hit@5`、`must_not_return` 違規、`rank_constraints` 是否成立；彙總為上方定義的指標。報告寫到 `dataset_dir/results/<執行時間>-<partition>.{json,md}`，含 manifest hash、`ranker_version`、`scored_at`、「涵蓋的層」表與逐案差異。執行時間只出現在檔名與報告標頭，不影響分數。

- [ ] **Step 1: Write the failing tests**

```python
def test_run_reports_both_systems_metrics_and_layers(...)          # synthetic dataset
def test_hit_rate_and_group_recall_use_stated_denominators(...)    # 2 positives: one with 2 expected groups (1 found), one miss
def test_baseline_searches_short_terms_the_parser_skips(...)       # baseline_terms ["CI"] → rg finds it; new search skips it
def test_baseline_and_search_see_the_same_eligible_documents(...)  # excluded / out-of-scope doc absent from both
def test_baseline_reads_index_text_not_raw(...)                    # frontmatter-only term: absent from both systems
def test_baseline_counts_per_chunk_and_aggregates_per_document(...) # term in 2 chunks of doc X, 1 chunk of doc Y → X first
def test_baseline_does_not_match_across_chunk_boundaries(...)      # term split by a chunk boundary: neither system finds it
def test_scores_are_identical_across_runs_at_different_times(...)  # FakeClock advanced 400 days between runs → same top-5 and scores
def test_run_touches_nothing_outside_dataset_and_workdir(...)
    # subprocess with sys.addaudithook: every "open" / "sqlite3.connect" / "os.listdir" /
    # "os.scandir" path must be under dataset_dir, workdir, sys.prefix, sys.base_prefix or
    # the repo's src/; every "subprocess.Popen" must be rg; the original project dir and
    # state_dir are deleted before the run as a second guard
def test_holdout_and_calibration_are_reported_separately(...)
def test_must_not_return_violation_is_counted(...)
```

- [ ] **Step 2–4:** 跑 `tests/evalkit/`，先 FAIL 後 PASS。
- [ ] **Step 5:** 完整測試兩個 venv 通過。
- [ ] **Step 6:** Commit：`Compare manual search with an rg baseline offline on a frozen dataset`
- [x] **Step 7：** 以 Task 0 的草稿對真實 index 執行 `scripts/eval.py freeze` 與 `run --partition calibration`，結果交使用者驗收。holdout 只在 calibration 調參結束後建立並執行一次。
  - 歷史前提（撰寫計畫時）：本機預設的 `state_dir`（`~/.local/state/agent-context`）當時不存在，首次建置（`reconcile`／`rebuild`）尚未授權，因此本步驟原列為「待驗證：等待 DB」。此前提已由下方結果取代。
  - 結果（2026-11-19，dac32b9，使用者驗收通過）：經授權執行首次 `reconcile`（未執行 `rebuild`），結果為 `completed_with_errors`、`clean=true`、generation 1、989 份文件，含 1 筆預期內的 `too_large`（Plan 2b 計畫超過 1 MiB）。草稿 `FROZEN.sha256` 核對通過，freeze 到 `eval/local/2026-11-calibration-20261119/`，`raw_mismatches=[]`。calibration 指標：new_search hit_rate@5 0.600（6/10）、group_recall@5 0.529（9/17）；rg baseline 1.000（10/10）、1.000（17/17）；兩邊 must_not_return 違規皆 0/12，`like_truncated` 0 案。new_search 落後 rg 的案例為 cal-004、005、006、010。驗收範圍只到「取得真實資料評估結果」，new_search 檢索品質**未**通過驗收；首次驗收當時，短詞規則、中文解析、同分排序與案例結構的影響尚未建立因果證據。報告在 `results/20261119T041702846298Z-calibration.{md,json}`，執行證據在 `eval/local/step7-2026-11-19/`。
  - 後續診斷（2026-11-19，唯讀，正式 ranker 未修改）：cal-004（`DB`）、cal-005（`PR`）的短詞片段依規則略過，沒有任何候選；cal-010 兩個中文片語在 FTS 都是 0 筆命中，也沒有候選；cal-006（`同步`）只走 LIKE，所有候選的 BM25 分數相同、沒有鑑別力；預期文件屬於 artifact，權威度低於 memory 類文件，名次落在第 18、20 名。依事先登記的反事實實驗，候選方案 A1 只改善 cal-006（hit@5 6/10→7/10、group_recall@5 9/17→10/17）；另以 10 題新增開發案例做擴充驗證，A1 與基線同為 hit@5 8/9、group_recall@5 13/14，只有名次有升有降。審查結論：**A1 已擱置**，正式規格與 ranker 維持不變；A2 不採用。擱置不代表已證明 A1 無效，重啟驗證須另行核定。證據在 `eval/local/step7-2026-11-19/`（`cf1-summary.md`、`a1-ext/summary.md`）。

---

## 驗證策略

| 層級 | 內容 | 何時 |
|---|---|---|
| 程式檢查 | 各 Task 的單元與整合測試；完整測試在 3.14 `.venv` 與 3.13 venv 以 `-W error` 通過 | 每個 Task 與每個 Part 合併前 |
| 審查 | 每個 Task 由獨立 reviewer 審查；**另外**每個 PR 合併前對整個 Part 的 diff 做一次整體審查（逐 Task 審查不取代 PR 審查） | 每個 Task、每個 PR |
| SDK 整合 | Task 0 的 (a) 安裝與 import、(b) SDK client stdio 往返分開記錄；Part B 的測試只證明 (b) 層級 | Task 0、Part B |
| 真實 host | MCP 在 Claude Code／Codex 的註冊、呼叫與 cwd 行為（spec 8.4 第 1、8、9 項的 host 部分） | 未驗證，Plan 4 |
| 真實資料 | Part C Step 7 已於 2026-11-19 完成 calibration（見 Step 7 結果）；new_search 品質未通過，後續診斷已完成，A1 已擱置、正式 ranker 不變。對真實 index 的 `search`／`get`／`mcp` 手動檢查仍未執行 | Step 7 已驗收；其餘待驗證 |
| 使用者驗收 | Task 0 的草稿案例；Part C Step 7 的 calibration 報告 | Task 0、Part C |
| 未涵蓋 | 延遲門檻（Plan 5）；ingest 與 ownership resolver 在評估中的重現；全 index 錯誤數等延後的回應欄位（D8） | 列為待驗證或延後 |

## 修訂紀錄

- r3.1（2026-11-17）：依 Task 0 SDK 探測結果，把 Task 8、9 的 `FastMCP` 改為 mcp 2.x 的 `MCPServer`，extra 固定為 `mcp>=2.3,<3`。Task 0 Step 3 的 (a)、(b) 描述保留原文，作為當時的探測指示。
- r3（2026-11-17）：依 r2 審查修正。
  - P1：`get` 契約改為回傳帶原始行號的索引片段（`segments`），不宣稱能還原原文；新增全空白中段被略過的反例測試。rg 基線改為逐 chunk 搜尋再聚合到文件（Task 6、Task 11、D10）。
  - SDK 探測改以固定 interpreter 新建暫存 venv、一律用 `python -m pip`，並以前後 `pip freeze` 確認正式 venv 未變動（Task 0、Task 8）。
- r2（2026-11-17）：依 r1 審查修正。
  - P1：代表文件改在候選截斷前於 SQL 內決定，截斷排序固定，新增副本多過候選池的測試（Task 5，D9）。
  - P1：rg 基線改為搜尋與新查詢相同的索引文字與合格文件，搜尋詞改用案例中獨立凍結的 `baseline_terms`；指標改為明確定義分母的 `hit_rate@5` 與 `group_recall@5`（Part C，D10）。
  - P1：engine 拆出不讀狀態目錄、設定檔與時鐘的查詢核心 `run_search`／`run_get`；離線評估以固定的 `Freshness` 與 `scored_at` 呼叫；以 audit hook 攔截外部存取（Task 5、Task 11）。
  - P2：案例草稿改放 `eval/local/drafts/`，freeze 建立新目錄並帶入案例；本機 DB 不存在，真實資料評估列為等待 DB 與授權（Task 10、Task 11 Step 7）。
  - P2：新增 Task 0，在 parser／ranker 實作前由使用者凍結第一批 calibration 問題，Task 1 完成後回報路由結果。
  - P2：`get` 改為回傳精確行範圍，明定長行切段的重組方式（Task 6）。
  - P2：`broader_scope_matches` 改為套用相同的 query 命中條件（Task 5）。
  - 其他：D3 明定給 `--project` 時不補 cwd；D5 補第二次 `pending_summary()` 失敗的測試；SDK 探測提前到 Task 0，(a)、(b)、(c) 三層分開記錄；驗證策略新增每個 PR 的整體審查。
- r1（2026-11-17）：初版。依使用者 2026-11-17 的三項決定：`cwd`／`project` 互斥、spec 7.1／7.5 小範圍寫回（v3.8，已完成）、Plan 3 附帶最小評估。
