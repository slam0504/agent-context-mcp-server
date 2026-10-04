# agent-context Plan 1：核心 metadata 與 source adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立 agent-context 的純核心：metadata 型別與 `PolicyResolver`、設定載入與驗證、project 歸屬、7 個 source adapter 與 chunker，並以唯讀的 `agent-context inventory` 指令輸出盤點報告。

**Architecture:** 本計畫不建立 DB、不寫任何狀態檔。adapter 只做 `enumerate → read_snapshot → parse`；`parse` 是純函式，輸出 metadata candidates；只有 `PolicyResolver.resolve()` 產生最終 metadata 與 policy。`inventory` 組合以上元件，對真實來源產生 JSON 與 markdown 報告。

**Tech Stack:** Python ≥ 3.11（本機以 `python3` 3.14.5 建 venv）、PyYAML（唯一執行期依賴）、pytest 與 hypothesis（開發依賴）、git CLI（repo 探索）。

**Spec:** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.1，設計審查已通過）。本計畫實作 spec 第 2、3 章，以及第 8.1 節中屬於這兩章的單元測試。

## 計畫系列（依序執行，每份各自產出可測試的軟體）

| 計畫 | 範圍（spec 章節） | 產出 |
|---|---|---|
| **Plan 1（本文件）** | 2、3、8.1 的對應部分 | `agent-context inventory`（唯讀） |
| Plan 2 | 4.3、5、6（含 6.4 wake token 與兩項審查注意事項）、8.2、8.3 | `index`／`reconcile`／`rebuild`／`doctor`，SQLite index 與狀態檔協定 |
| Plan 3 | 7.1–7.5、8.1 的 query／ranker 部分 | 共用 query library、`search`／`get` CLI、MCP server |
| Plan 4 | 6.2、6.9、7.6、8.4 | Claude Code hook（PostToolUse、SessionStart、UserPromptSubmit 含 shadow）、Codex MCP 註冊、環境驗證紀錄 |
| Plan 5 | 8.5、8.6 | 評估集工具、benchmark、shadow log 分析 |

v3.1 審查的兩項非阻擋注意事項的歸屬：
- 「token 持有者的必要清理涵蓋 detached worker 與 spawn 失敗後仍持有 token 的 launcher；`token_id` 是唯一權威，`owner_pid` 只作診斷」→ Plan 2 的 wake token task。
- 「`stale_seconds` 設定邊界：等於 45 秒拒絕、大於 45 秒才接受；`spawn_timeout` 超標只是診斷，不中止 worker」→ 設定驗證在本計畫 Task 4 實作與測試；執行期行為在 Plan 2。

## Global Constraints

- 執行期依賴只有 PyYAML；不得引入 fastembed、MCP SDK 或其他套件（MCP SDK 屬於 Plan 3）。
- 開發依賴：pytest、hypothesis。
- `requires-python = ">=3.11"`（需要 `enum.StrEnum`）。
- adapter 不得寫入任何檔案；`parse` 不得做 I/O。
- 不得在 ingest 階段用模型生成 title 或 summary；title／summary 只取明確欄位或 deterministic excerpt。
- 只有 `PolicyResolver.resolve()` 能產生 `authority`、`lifecycle`、`scope`、`configured_retrieval_policy`、`effective_retrieval_policy`、`metadata_basis`、`policy_adjustments`。
- `most_restrictive()` 依 enum 對應比較：`auto-body`=0、`auto-hint`=1、`manual-only`=2、`excluded`=3，回傳數值最大者。
- derived signal 最多只能把 policy 降到 `manual-only`，不能設為 `excluded`，也不能改寫 lifecycle。
- 祖先 slug 只做正向精確比對；不做反向還原、模糊比對或 suffix matching。
- 探索時 `follow_symlinks` 必須為 `false`。
- 讀檔一律 `read_bytes()`，以 UTF-8 strict 解碼；同一份 bytes 同時用於 hash 與 parse。
- commit message：subject 加 1–2 行意圖，不列檔案細節，**不加** `Co-Authored-By` 尾註。
- 本專案為個人專案：spec 與 plan 與程式碼一起 commit（公司專案才以 `.git/info/exclude` 在本機排除）。
- 執行前置條件：本計畫每個 task 的 `git init`／`git commit` 都是在真實的專案目錄（而非暫時的驗證沙箱）執行，且 Task 11 最後一個真實資料 step 會接觸使用者家目錄（`~/.config/agent-context/`、`~/.claude/`、`~/.codex/`、`~/playground`）。執行者只能在使用者於當下明確要求「開始執行」之後才跑這些會動到真實 repo 或家目錄的指令；先前對這份 plan 文件本身的核准，不等於對實際執行每個 git 操作與家目錄寫入的同意。
- 使用者可見的文件與報告文字使用台灣慣用語。

## Review Focus

1. **CRLF 換行與 UTF-8 BOM**：frontmatter 偵測、heading 比對與行號都要正確；預期 CRLF 檔案與 LF 檔案得到相同的 metadata 與相同的行號。（Task 2、Task 3）
2. **YAML 型別陷阱**：`verified_on: 2026-10-01` 會被 PyYAML 解析成 `datetime.date`；`description` 可能是多行字串；frontmatter 可能有重複 key 或不是 mapping。預期 date 視為有效、多行字串完整比對、重複 key 與非 mapping 記成資料品質問題而不是例外。（Task 2）
3. **root 內的 symlink 與跳出 root 的路徑**：symlink 檔案、symlink 目錄、`..` 正規化後落在 root 外的路徑。預期一律不列舉、不讀取。（Task 7、Task 9）
4. **空檔、只有 frontmatter 的檔案、單行超長檔案**：預期 chunker 產生 0 或 1 個 chunk 且不超過字元上限，不拋出例外。（Task 7）
5. **非 UTF-8 內容與特殊檔名**：含無效位元組的檔案、檔名含空白或中文。預期前者產生 `ingest_error`（`utf8_decode`）而不是中斷整個盤點，後者正常處理。（Task 7、Task 11）

---

## 檔案結構

```
agent-context-mcp-server/
├── .gitignore
├── pyproject.toml
├── config/
│   ├── source-policies.yaml        # 進 repo：各 source kind 的上限、預設值、白名單、status 對照
│   ├── metadata-overrides.yaml     # 進 repo：documents 與 project_aliases 兩個 namespace
│   └── sources.local.example.yaml  # 範本；實際檔案在 ~/.config/agent-context/sources.local.yaml
├── src/agent_context/
│   ├── __init__.py
│   ├── cli.py                      # argparse 入口；本計畫只有 inventory 子命令
│   ├── inventory.py                # 盤點計數與報告
│   ├── metadata/
│   │   ├── __init__.py
│   │   ├── enums.py                # 四個維度 enum、MetadataLayer、most_restrictive
│   │   ├── frontmatter.py          # frontmatter 切分、YAML 解析、資料品質問題
│   │   ├── signals.py              # DerivedSignal 與各規則
│   │   └── resolver.py             # MetadataCandidates、ResolveInput、ResolvedMetadata、PolicyResolver
│   ├── config/
│   │   ├── __init__.py
│   │   ├── models.py               # 設定 dataclass
│   │   └── loader.py               # YAML 載入（拒絕重複 key）與交叉驗證
│   ├── ownership/
│   │   ├── __init__.py
│   │   ├── slug.py                 # claude_slug、ancestor_slugs、SlugDirectoryIndex、build_slug_index
│   │   ├── git.py                  # GitInfo、git_info()、normalize_remote()
│   │   └── resolver.py             # OwnershipClaim、OwnershipHint、OwnershipResult、ProjectResolver（含 resolve_hints）
│   └── adapters/
│       ├── __init__.py             # ADAPTERS registry
│       ├── base.py                 # SourceFile、SourceSnapshot、ParsedDocument、IngestError、Adapter protocol、read_snapshot、safe_walk
│       ├── chunker.py              # Chunk、chunk_markdown
│       ├── discovery.py            # RepoRecord、discover_repos
│       ├── memory.py               # approved_memory、review_memory、claude_auto_memory
│       ├── artifacts.py            # superpowers_docs、remember_notes
│       └── codex.py                # codex_rollout_summaries、codex_raw_memories
└── tests/
    ├── conftest.py                 # 共用 fixture：暫存目錄建檔工具、git repo 建立工具
    ├── metadata/…、config/…、ownership/…、adapters/…
    └── test_inventory.py
```

---

## 實作期補測清單

與 reviewer 達成的收斂規則：round 7 之後，同主題下的新邊界情況，只要不改變 Plan 2 依賴的契約（列舉失敗不得視為刪除；`project_id` 規則；`PolicyResolver` 不變量；config 驗證語意），就記錄在這裡作為實作期補測項目，不再視為本計畫的阻擋項目。

- `ProjectResolver.for_path` 第一步仍用 `Path.exists()` 判斷路徑是否存在；這一步本身不會 raise（`.exists()` 在 Python 3.14 對任何 stat 錯誤都回傳 `False`），所以一個「路徑存在但權限被拒」的情況會被 `.exists()` 吞掉、直接判為「不存在」而回傳 `status="unknown"`（沒有 `resolution_error` claim 可供診斷）；round 8 新增的 `OSError` 攔截只覆蓋了 `git_info()` 內部（已改 `strict=True`）會 raise 的部分。這一項仍然成立，未隨 round 8 變動：實作時若要讓 `.exists()` 這一步的權限錯誤也變成可診斷的 `resolution_error` claim，改用 `lstat()` 並補測試。

---

## Tasks

### Task 0：專案骨架

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `src/agent_context/__init__.py`
- Create: `src/agent_context/cli.py`
- Create: `tests/conftest.py`
- Test: `tests/test_smoke.py`

**Interfaces:**
- Consumes: （無，本 task 為起點）
- Produces: `agent_context` 套件可 import；`agent_context.cli.main(argv: Sequence[str] | None = None) -> int`（console script `agent-context`）；`tests/conftest.py` 的 `write_bytes_file` pytest fixture（回傳一個 `(path: Path, data: bytes) -> Path` callable，後續多個 task 用來寫入精確位元組內容，例如 CRLF／BOM／非 UTF-8 fixture）

- [ ] **Step 1: 建立專案骨架與失敗測試**

先建立目錄與設定檔：

`pyproject.toml`：
```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "agent-context"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "PyYAML>=6",
]

[project.optional-dependencies]
dev = [
    "pytest>=8",
    "hypothesis>=6",
]

[project.scripts]
agent-context = "agent_context.cli:main"

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
addopts = "--import-mode=importlib"
```

`.gitignore`：
```
.venv/
__pycache__/
*.egg-info/
.pytest_cache/
.hypothesis/
eval/local/
*.sqlite3*
```

`src/agent_context/__init__.py`：
```python
"""agent-context: retrieval layer over agent memory, plans and specs."""
```

`tests/conftest.py`：
```python
"""Shared pytest fixtures for agent-context tests."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def write_bytes_file() -> Callable[[Path, bytes], Path]:
    """Return a callable that writes exact bytes to a path, creating parent dirs as needed.

    Tests use this instead of `Path.write_text()` so that CRLF, BOM and
    non-UTF-8 byte sequences reach disk unmodified. Exposed as a fixture
    (not a plain importable function) because the project has no
    `tests/__init__.py`, so cross-file `from conftest import ...` is not
    reliable under pytest's rootless test collection.
    """

    def _write(path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    return _write
```

`tests/test_smoke.py`（寫在 `cli.py` 存在之前，驗證匯入失敗）：
```python
from agent_context.cli import main


def test_main_with_no_args_returns_zero():
    assert main([]) == 0


def test_package_is_importable():
    import agent_context

    assert agent_context.__name__ == "agent_context"
```

接著初始化 git 與 venv：
```bash
git init
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `.venv/bin/pytest tests/test_smoke.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.cli'`

- [ ] **Step 3: 寫最小實作**

`src/agent_context/cli.py`：
```python
"""agent-context command-line entry point."""
from __future__ import annotations

import argparse
from collections.abc import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-context")
    parser.add_subparsers(dest="command")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: 執行測試確認通過**

Run: `.venv/bin/pytest tests/test_smoke.py -v`
Expected: PASS（2 passed）

- [ ] **Step 5: Commit**

本專案為個人專案，spec 與 plan 與程式碼一起進 git（見 Global Constraints），因此第一次 commit 一併加入 `docs/superpowers/specs/`、`docs/superpowers/plans/`：

```bash
git add pyproject.toml .gitignore src/agent_context/__init__.py src/agent_context/cli.py tests/conftest.py tests/test_smoke.py docs/superpowers/specs/ docs/superpowers/plans/
git commit -m "Add project skeleton with empty CLI entry point" -m "Sets up src layout, venv-installable package and a shared byte-exact file fixture used by later metadata/adapter tests; commits the approved spec and this plan alongside the code."
```

> 註：skeleton 未指定 Task 0 是否建立 `tests/__init__.py` 或各子目錄的 `__init__.py`；本 task 不建立，後續 task 的測試目錄以 pytest 的 rootdir 自動探索（不需要 `__init__.py`），採最簡讀法。

---

### Task 1：metadata enums 與 `most_restrictive`

**Files:**
- Create: `src/agent_context/metadata/__init__.py`
- Create: `src/agent_context/metadata/enums.py`
- Test: `tests/metadata/test_enums.py`

**Interfaces:**
- Consumes: （無）
- Produces:
  ```python
  class Authority(StrEnum): APPROVED="approved"; AUTO_MEMORY="auto-memory"; ARTIFACT="artifact"; UNKNOWN="unknown"
  AUTHORITY_TRUST: dict[Authority, int]  # APPROVED=3, AUTO_MEMORY=2, ARTIFACT=1, UNKNOWN=0
  def least_trusted(a: Authority, b: Authority) -> Authority
  class Lifecycle(StrEnum): ACTIVE="active"; COMPLETED="completed"; SUPERSEDED="superseded"; UNKNOWN="unknown"
  class Scope(StrEnum): GLOBAL="global"; PROJECT="project"
  class RetrievalPolicy(StrEnum): AUTO_BODY="auto-body"; AUTO_HINT="auto-hint"; MANUAL_ONLY="manual-only"; EXCLUDED="excluded"
  RESTRICTIVENESS: dict[RetrievalPolicy, int]  # 0,1,2,3
  def most_restrictive(*policies: RetrievalPolicy | None) -> RetrievalPolicy  # 忽略 None；全為 None 時 raise ValueError
  class MetadataLayer(StrEnum): FRONTMATTER="frontmatter"; OVERRIDE="override"; ADAPTER_RULE="adapter_rule"
  def classify_enum_value(raw: Any, enum_cls: type, aliases: Mapping[str, Any] | None = None) -> tuple[Any | None, str | None]
  ```
  這些名稱被 Task 2–11 的所有模組直接 import 使用。`classify_enum_value` 被 Task 6（`_resolve_dimension`／`_frontmatter_lifecycle`）與 Task 11（`inventory._classify_field`）共用，確保兩邊對同一個 enum 欄位的「型別錯誤」與「值不在允許範圍內」分類規則不會各自為政而分歧——曾經 `_frontmatter_lifecycle()` 對任何原始值一律先 `str()` 轉型才判斷，而 inventory 自己的檢查有先判斷型別，導致 `lifecycle: [active]` 這種非字串值在兩層各自產生不同的 `QualityKind`（一邊 `type_error`、一邊 `enum_invalid`）。

- [ ] **Step 1: Write the failing test**

`tests/metadata/test_enums.py`：
```python
import pytest
from hypothesis import given, strategies as st

from agent_context.metadata.enums import (
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    classify_enum_value,
    least_trusted,
    most_restrictive,
)

POLICIES = [
    RetrievalPolicy.AUTO_BODY,
    RetrievalPolicy.AUTO_HINT,
    RetrievalPolicy.MANUAL_ONLY,
    RetrievalPolicy.EXCLUDED,
]


def test_authority_values():
    assert Authority.APPROVED == "approved"
    assert Authority.AUTO_MEMORY == "auto-memory"
    assert Authority.ARTIFACT == "artifact"
    assert Authority.UNKNOWN == "unknown"


def test_lifecycle_and_scope_values():
    assert Lifecycle.ACTIVE == "active"
    assert Lifecycle.COMPLETED == "completed"
    assert Lifecycle.SUPERSEDED == "superseded"
    assert Lifecycle.UNKNOWN == "unknown"


def test_retrieval_policy_values():
    assert RetrievalPolicy.AUTO_BODY == "auto-body"
    assert RetrievalPolicy.AUTO_HINT == "auto-hint"
    assert RetrievalPolicy.MANUAL_ONLY == "manual-only"
    assert RetrievalPolicy.EXCLUDED == "excluded"


def test_metadata_layer_values():
    assert MetadataLayer.FRONTMATTER == "frontmatter"
    assert MetadataLayer.OVERRIDE == "override"
    assert MetadataLayer.ADAPTER_RULE == "adapter_rule"


def test_least_trusted_picks_lower_trust_authority():
    assert least_trusted(Authority.APPROVED, Authority.AUTO_MEMORY) == Authority.AUTO_MEMORY
    assert least_trusted(Authority.ARTIFACT, Authority.UNKNOWN) == Authority.UNKNOWN
    assert least_trusted(Authority.APPROVED, Authority.APPROVED) == Authority.APPROVED


def test_most_restrictive_picks_highest_restrictiveness():
    assert most_restrictive(RetrievalPolicy.AUTO_BODY, RetrievalPolicy.MANUAL_ONLY) == RetrievalPolicy.MANUAL_ONLY
    assert most_restrictive(RetrievalPolicy.EXCLUDED, RetrievalPolicy.AUTO_HINT) == RetrievalPolicy.EXCLUDED


def test_most_restrictive_ignores_none():
    assert most_restrictive(None, RetrievalPolicy.AUTO_HINT, None) == RetrievalPolicy.AUTO_HINT


def test_most_restrictive_all_none_raises():
    with pytest.raises(ValueError):
        most_restrictive(None, None)


@given(st.permutations(POLICIES))
def test_most_restrictive_is_order_independent(perm):
    assert most_restrictive(*perm) == RetrievalPolicy.EXCLUDED


@given(
    st.lists(st.sampled_from(POLICIES), min_size=1, max_size=5),
    st.sampled_from(POLICIES),
)
def test_most_restrictive_adding_a_policy_never_decreases_restrictiveness(base, extra):
    from agent_context.metadata.enums import RESTRICTIVENESS

    before = most_restrictive(*base)
    after = most_restrictive(*base, extra)
    assert RESTRICTIVENESS[after] >= RESTRICTIVENESS[before]


def test_classify_enum_value_accepts_an_already_valid_enum_instance():
    assert classify_enum_value(Authority.APPROVED, Authority) == (Authority.APPROVED, None)


def test_classify_enum_value_accepts_a_matching_string_case_and_whitespace_insensitively():
    assert classify_enum_value("  Approved \n", Authority) == (Authority.APPROVED, None)


def test_classify_enum_value_rejects_a_non_string_non_enum_raw_value_as_type_error():
    assert classify_enum_value(["active"], Lifecycle) == (None, "type_error")
    assert classify_enum_value(5, Lifecycle) == (None, "type_error")
    assert classify_enum_value({"a": 1}, Lifecycle) == (None, "type_error")


def test_classify_enum_value_rejects_an_unmatched_string_as_enum_invalid():
    assert classify_enum_value("not-a-real-value", Lifecycle) == (None, "enum_invalid")


def test_classify_enum_value_applies_alias_before_enum_lookup():
    # "deprecated" is not itself a Lifecycle member — it's a synonym for SUPERSEDED.
    assert classify_enum_value("deprecated", Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED}) == (Lifecycle.SUPERSEDED, None)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/metadata/test_enums.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.metadata'`

- [ ] **Step 3: Write minimal implementation**

`src/agent_context/metadata/__init__.py`：
```python
"""Metadata dimensions, parsing and policy resolution."""
```

`src/agent_context/metadata/enums.py`：
```python
"""The four metadata dimensions (spec 2.2) and the most_restrictive() comparator (spec 2.6)."""
from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any


class Authority(StrEnum):
    APPROVED = "approved"
    AUTO_MEMORY = "auto-memory"
    ARTIFACT = "artifact"
    UNKNOWN = "unknown"


AUTHORITY_TRUST: dict[Authority, int] = {
    Authority.APPROVED: 3,
    Authority.AUTO_MEMORY: 2,
    Authority.ARTIFACT: 1,
    Authority.UNKNOWN: 0,
}


def least_trusted(a: Authority, b: Authority) -> Authority:
    return a if AUTHORITY_TRUST[a] <= AUTHORITY_TRUST[b] else b


class Lifecycle(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    SUPERSEDED = "superseded"
    UNKNOWN = "unknown"


class Scope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"


class RetrievalPolicy(StrEnum):
    AUTO_BODY = "auto-body"
    AUTO_HINT = "auto-hint"
    MANUAL_ONLY = "manual-only"
    EXCLUDED = "excluded"


RESTRICTIVENESS: dict[RetrievalPolicy, int] = {
    RetrievalPolicy.AUTO_BODY: 0,
    RetrievalPolicy.AUTO_HINT: 1,
    RetrievalPolicy.MANUAL_ONLY: 2,
    RetrievalPolicy.EXCLUDED: 3,
}


def most_restrictive(*policies: RetrievalPolicy | None) -> RetrievalPolicy:
    present = [p for p in policies if p is not None]
    if not present:
        raise ValueError("most_restrictive() requires at least one non-None policy")
    return max(present, key=lambda p: RESTRICTIVENESS[p])


class MetadataLayer(StrEnum):
    FRONTMATTER = "frontmatter"
    OVERRIDE = "override"
    ADAPTER_RULE = "adapter_rule"


def classify_enum_value(
    raw: Any, enum_cls: type, aliases: Mapping[str, Any] | None = None
) -> tuple[Any | None, str | None]:
    """Shared classification rule for a frontmatter-or-override enum-valued field (spec
    2.5, 2.8). Used by BOTH `PolicyResolver` (`_resolve_dimension` / `_frontmatter_lifecycle`,
    Task 6) and `inventory._classify_field` (Task 11) so the two layers can never
    independently disagree about whether a bad raw value is "the wrong type entirely" vs
    "the right type but not a valid enum member" for the same field — before this helper
    existed, `_frontmatter_lifecycle()` did `str(raw)` unconditionally (never checking
    `isinstance(raw, str)` first) while inventory's own check DID check the type first, so
    e.g. `lifecycle: [active]` produced `type_error` from one layer and `enum_invalid` from
    the other for the same document.

    `aliases` maps a lowercased/stripped string to either an enum member or another string
    to retry classification with — used by "lifecycle": `{"deprecated": Lifecycle.SUPERSEDED}`
    (a synonym that is not itself a `Lifecycle` member).

    Returns `(parsed_value, None)` when `raw` is already an `enum_cls` instance or a
    matching string; `(None, "type_error")` when `raw` is neither a `str` nor an `enum_cls`
    instance (e.g. a list, dict, int); `(None, "enum_invalid")` when `raw` is a string that
    does not match any enum member after alias substitution.
    """
    if isinstance(raw, enum_cls):
        return raw, None
    if not isinstance(raw, str):
        return None, "type_error"
    text = raw.strip().lower()
    if aliases and text in aliases:
        aliased = aliases[text]
        if isinstance(aliased, enum_cls):
            return aliased, None
        text = aliased
    try:
        return enum_cls(text), None
    except ValueError:
        return None, "enum_invalid"
```

`tests/metadata/__init__.py` 不需要建立（pytest 以 rootdir 自動探索）。

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/metadata/test_enums.py -v`
Expected: PASS（全部通過，含 2 個 hypothesis property test）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/metadata/__init__.py src/agent_context/metadata/enums.py tests/metadata/test_enums.py
git commit -m "Add metadata dimension enums and most_restrictive()" -m "Defines Authority/Lifecycle/Scope/RetrievalPolicy per spec 2.2 and the enum-based most_restrictive comparator per spec 2.6, with order-independence and monotonicity property tests."
```

---

### Task 2：frontmatter 解析與資料品質問題

**Files:**
- Create: `src/agent_context/metadata/frontmatter.py`
- Test: `tests/metadata/test_frontmatter.py`

**Interfaces:**
- Consumes: （無）
- Produces:
  ```python
  QualityKind = Literal["yaml_parse_error", "type_error", "enum_invalid", "duplicate_key", "ceiling_clamped", "unknown_policy_signal", "invalid_date"]
  @dataclass(frozen=True)
  class QualityIssue: field: str | None; kind: QualityKind; detail: str
  @dataclass(frozen=True)
  class Frontmatter:
      present: bool
      data: Mapping[str, Any]
      raw_lines: tuple[str, ...]
      start_line: int
      body: str
      body_start_line: int
      issues: tuple[QualityIssue, ...]
  def normalize_text(text: str) -> str
  def split_frontmatter(text: str) -> Frontmatter
  def field_line_span(fm: Frontmatter, key: str) -> tuple[int, int] | None
  ```
  `QualityIssue`／`QualityKind` 被 Task 6（resolver 的 `enum_invalid`／`ceiling_clamped`）與 Task 11（inventory 的 quality 計數）重用；`Frontmatter` 被 Task 3、6、8、10 直接消費。`field_line_span()` 被 Task 3 的 `explicit_stale_marker_v1` 消費，作為 evidence 的行號來源。

> 註：`field_line_span()` 回傳「key 行到值的最後一行」，不是「只有值的內容行」。曾嘗試另外寫一個只涵蓋值內容的 `value_line_span()`（排除 `key: |` 這一行）給 `explicit_stale_marker_v1` 的 evidence 用，但實測 PyYAML 的 `compose()` 對 block literal scalar（`|`）回傳的 `value_node.start_mark.line` 與 `key_node.start_mark.line` 是**同一行**（`|` 視為 value node 語法上的起點，不是第一個內容行），導致兩個函式在這個情境下算出完全相同的結果——這個嘗試沒有達到預期效果，因此捨棄，改為直接重用 `field_line_span()`。結論：evidence 的行號範圍就是「key 行到值的最後一行」，`explicit_stale_marker_v1` 的多行 `description` 測試（Task 3）據此預期 `start_line` 等於 `description:` 所在行，不是第一個內容行。

> 註：`enum_invalid`、`ceiling_clamped`、`unknown_policy_signal` 三種 `QualityKind` 不在本 task 產生（它們屬於 Task 6 的 resolver 判斷），`invalid_date` 也不在本 task 產生（屬於 Task 11 的 inventory 欄位值驗證：`verified_on` 不是合法 ISO 日期時使用），本 task 只產生 `yaml_parse_error`、`type_error`、`duplicate_key`；型別仍在本檔案集中定義，供全專案重用同一個 `Literal`。
>
> 註：frontmatter 區塊為空（例如 `---\n---\n`）時，`start_line` 固定為 2（緊接開頭 `---` 之後那一行的行號），即使該行實際上屬於 body 的開頭；這是「frontmatter 內容若存在時會從哪一行開始」的定義，不代表該行真的有內容。

- [ ] **Step 1: Write the failing test**

```python
# tests/metadata/test_frontmatter.py
import datetime

from agent_context.metadata.frontmatter import (
    Frontmatter,
    field_line_span,
    normalize_text,
    split_frontmatter,
)


def test_normalize_text_strips_bom():
    assert normalize_text("﻿hello") == "hello"


def test_normalize_text_converts_crlf_and_cr_to_lf():
    assert normalize_text("a\r\nb\rc\n") == "a\nb\nc\n"


def test_no_frontmatter_when_first_line_is_not_dashes():
    text = "# Just a heading\n\nbody text\n"
    fm = split_frontmatter(text)
    assert fm.present is False
    assert fm.data == {}
    assert fm.start_line == 0
    assert fm.body == text
    assert fm.body_start_line == 1


def test_no_frontmatter_when_opening_dashes_never_close():
    text = "---\nname: x\nno closing delimiter\n"
    fm = split_frontmatter(text)
    assert fm.present is False
    assert fm.body == text


def test_simple_frontmatter_is_parsed():
    text = "---\nname: feedback_example\ndescription: short\n---\nBody line one.\n"
    fm = split_frontmatter(text)
    assert fm.present is True
    assert fm.data == {"name": "feedback_example", "description": "short"}
    assert fm.start_line == 2
    assert fm.body == "Body line one.\n"
    assert fm.body_start_line == 5
    assert fm.issues == ()


def test_crlf_file_produces_same_metadata_and_line_numbers_as_lf_file():
    lf_text = "---\nname: x\ndescription: one\n---\nBody.\n"
    crlf_text = lf_text.replace("\n", "\r\n")
    fm_lf = split_frontmatter(lf_text)
    fm_crlf = split_frontmatter(crlf_text)
    assert fm_crlf.data == fm_lf.data
    assert fm_crlf.start_line == fm_lf.start_line
    assert fm_crlf.body_start_line == fm_lf.body_start_line
    assert fm_crlf.body == fm_lf.body


def test_bom_prefixed_file_is_parsed_like_plain_file():
    plain = "---\nname: x\n---\nBody.\n"
    bom = "﻿" + plain
    assert split_frontmatter(bom) == split_frontmatter(plain)


def test_verified_on_date_is_parsed_as_date_not_string():
    text = "---\nverified_on: 2026-10-01\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data["verified_on"] == datetime.date(2026, 10, 1)


def test_multiline_folded_description_is_fully_captured():
    text = (
        "---\n"
        "description: >-\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert fm.data["description"] == "line one line two"


def test_multiline_literal_description_preserves_newlines():
    text = (
        "---\n"
        "description: |\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert fm.data["description"] == "line one\nline two\n"


def test_duplicate_top_level_key_is_reported_and_data_is_empty():
    text = "---\nname: a\nname: b\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "duplicate_key"
    assert fm.issues[0].field == "name"


def test_non_mapping_frontmatter_is_type_error():
    text = "---\n- a\n- b\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "type_error"


def test_invalid_yaml_syntax_is_yaml_parse_error():
    text = "---\nname: [unclosed\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "yaml_parse_error"


def test_empty_file_has_no_frontmatter():
    fm = split_frontmatter("")
    assert fm.present is False
    assert fm.body == ""
    assert fm.body_start_line == 1


def test_frontmatter_only_file_has_empty_body():
    text = "---\nname: x\n---\n"
    fm = split_frontmatter(text)
    assert fm.present is True
    assert fm.body == ""


def test_field_line_span_for_single_line_field():
    text = "---\nname: x\ndescription: one line\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") == (3, 3)


def test_field_line_span_for_multiline_field():
    text = (
        "---\n"
        "name: x\n"
        "description: |\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") == (3, 5)


def test_field_line_span_missing_key_returns_none():
    text = "---\nname: x\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") is None


def test_field_line_span_without_frontmatter_returns_none():
    fm = split_frontmatter("no frontmatter here\n")
    assert field_line_span(fm, "description") is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/metadata/test_frontmatter.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.metadata.frontmatter'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/metadata/frontmatter.py
"""Frontmatter detection, strict YAML parsing and data-quality issue capture (spec 2.3, 2.8)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import yaml

QualityKind = Literal["yaml_parse_error", "type_error", "enum_invalid", "duplicate_key", "ceiling_clamped", "unknown_policy_signal", "invalid_date"]


@dataclass(frozen=True)
class QualityIssue:
    field: str | None
    kind: QualityKind
    detail: str


@dataclass(frozen=True)
class Frontmatter:
    present: bool
    data: Mapping[str, Any]
    raw_lines: tuple[str, ...]
    start_line: int
    body: str
    body_start_line: int
    issues: tuple[QualityIssue, ...]


def normalize_text(text: str) -> str:
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate key: {key!r}")


class _StrictUniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping_no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise _DuplicateKeyError(str(key))
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_StrictUniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


def split_frontmatter(text: str) -> Frontmatter:
    text = normalize_text(text)
    lines = text.split("\n")

    if not lines or lines[0] != "---":
        return Frontmatter(
            present=False, data={}, raw_lines=(), start_line=0,
            body=text, body_start_line=1, issues=(),
        )

    closing_index = None
    for i in range(1, len(lines)):
        if lines[i] == "---":
            closing_index = i
            break

    if closing_index is None:
        return Frontmatter(
            present=False, data={}, raw_lines=(), start_line=0,
            body=text, body_start_line=1, issues=(),
        )

    raw_lines = tuple(lines[1:closing_index])
    raw_text = "\n".join(raw_lines)
    issues: list[QualityIssue] = []
    data: Any = {}

    try:
        # YAML block literals (`description: |`) need a trailing newline to terminate
        # correctly; raw_lines was joined without one (the real closing "---" line was
        # dropped), which silently ate the literal block's final "\n".
        loaded = yaml.load(raw_text + "\n", Loader=_StrictUniqueKeyLoader)
    except _DuplicateKeyError as exc:
        issues.append(QualityIssue(field=exc.key, kind="duplicate_key", detail=str(exc)))
        loaded = {}
    except yaml.YAMLError as exc:
        issues.append(QualityIssue(field=None, kind="yaml_parse_error", detail=str(exc)))
        loaded = {}

    if loaded is None:
        loaded = {}
    if not isinstance(loaded, Mapping):
        issues.append(
            QualityIssue(
                field=None, kind="type_error",
                detail=f"frontmatter is {type(loaded).__name__}, not a mapping",
            )
        )
        loaded = {}

    data = loaded

    body = "\n".join(lines[closing_index + 1 :])
    start_line = 2
    body_start_line = closing_index + 2

    return Frontmatter(
        present=True, data=data, raw_lines=raw_lines, start_line=start_line,
        body=body, body_start_line=body_start_line, issues=tuple(issues),
    )


def field_line_span(fm: Frontmatter, key: str) -> tuple[int, int] | None:
    if not fm.present or not fm.raw_lines:
        return None
    raw_text = "\n".join(fm.raw_lines)
    try:
        node = yaml.compose(raw_text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return None
    if node is None or not isinstance(node, yaml.MappingNode):
        return None
    for key_node, value_node in node.value:
        if key_node.value != key:
            continue
        start = min(key_node.start_mark.line, value_node.start_mark.line)
        end_line = value_node.end_mark.line
        if value_node.end_mark.column == 0 and end_line > start:
            end_line -= 1
        end = max(key_node.end_mark.line, end_line)
        return (fm.start_line + start, fm.start_line + end)
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/metadata/test_frontmatter.py -v`
Expected: PASS（19 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/metadata/frontmatter.py tests/metadata/test_frontmatter.py
git commit -m "Add strict frontmatter parsing with data-quality capture" -m "Detects YAML frontmatter, normalizes BOM/CRLF, rejects duplicate keys and non-mapping bodies as quality issues instead of exceptions, per spec 2.3 and 2.8."
```

---

### Task 3：derived signals

**Files:**
- Create: `src/agent_context/metadata/signals.py`
- Test: `tests/metadata/test_signals.py`

**Interfaces:**
- Consumes: `Frontmatter`, `field_line_span` from `agent_context.metadata.frontmatter`（Task 2）
- Produces:
  ```python
  SignalEffect = Literal["policy", "rank", "quality"]
  @dataclass(frozen=True)
  class Evidence: start_line: int; end_line: int; matched_text: str
  @dataclass(frozen=True)
  class DerivedSignal: signal: str; value: str; rule_version: str; effect: SignalEffect; evidence: Evidence | None
  STALE_MARKER = "【已失效】"
  def atx_headings(body: str, body_start_line: int) -> list[tuple[int, str]]
  def explicit_stale_marker_v1(fm: Frontmatter) -> DerivedSignal | None
  def checkbox_progress_v1(body: str) -> DerivedSignal | None
  def lifecycle_words_v1(body: str) -> DerivedSignal | None
  ```
  `DerivedSignal`、`Evidence`、`atx_headings` 被 Task 6（resolver 的 `derived_signal_cap`）、Task 8（memory adapters）、Task 9（`checkbox_progress_v1`）、Task 11（quality 報告）直接消費。

> 註：`checkbox_progress_v1` 與 `lifecycle_words_v1` 只接收 `body`（不含 `body_start_line`），因此兩者的 `DerivedSignal.evidence` 固定為 `None`——skeleton 沒有為這兩個 rank／quality 訊號定義行號語意，而 spec 2.7 的 `policy_adjustments` 證據格式只在 `effect="policy"`（即 `explicit_stale_marker_v1`）時有明確範例，採最簡讀法：只有 `explicit_stale_marker_v1`（接收完整 `Frontmatter`，含 `body_start_line`）計算具體 `Evidence`。

- [ ] **Step 1: Write the failing test**

```python
# tests/metadata/test_signals.py
from agent_context.metadata.frontmatter import split_frontmatter
from agent_context.metadata.signals import (
    STALE_MARKER,
    atx_headings,
    checkbox_progress_v1,
    explicit_stale_marker_v1,
    lifecycle_words_v1,
)


def test_atx_headings_normalizes_hashes_and_whitespace():
    body = "#   Title One\n\n## Title Two\n\n###### Title Six ######\n"
    headings = atx_headings(body, body_start_line=1)
    assert headings == [
        (1, "Title One"),
        (3, "Title Two"),
        (5, "Title Six"),
    ]


def test_atx_headings_skips_code_fences():
    body = "# Real Heading\n\n```\n# Not A Heading\n```\n\n## Also Real\n"
    headings = atx_headings(body, body_start_line=10)
    assert headings == [(10, "Real Heading"), (16, "Also Real")]


def test_explicit_stale_marker_matches_frontmatter_description():
    text = f"---\ndescription: {STALE_MARKER} old note\n---\nBody.\n"
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    assert signal.signal == "explicit_stale_marker"
    assert signal.rule_version == "v1"
    assert signal.effect == "policy"
    assert signal.evidence is not None
    assert signal.evidence.matched_text == STALE_MARKER
    assert signal.evidence.start_line == 2


def test_explicit_stale_marker_matches_multiline_description():
    text = (
        "---\n"
        "description: |\n"
        f"  first line\n"
        f"  {STALE_MARKER} second line\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    # Evidence reuses field_line_span()'s span: the key line ("description: |") through the
    # value's last line. PyYAML's compose() does not give the value node's start_mark a
    # different line than the key node's for a block literal scalar (the "|" is the node's
    # syntactic start), so there is no clean way to exclude the key line without fragile
    # raw-text line searching; the full field span is simpler, still correct context, and
    # matches field_line_span's own tested semantics.
    assert signal.evidence.start_line == 2
    assert signal.evidence.end_line == 4


def test_explicit_stale_marker_matches_heading():
    text = f"---\nname: x\n---\nIntro.\n\n## {STALE_MARKER} Old Section\n"
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    assert signal.evidence.start_line == 6


def test_explicit_stale_marker_ignores_body_paragraph():
    text = f"---\nname: x\n---\nThis paragraph mentions {STALE_MARKER} but is not a heading.\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_explicit_stale_marker_ignores_marker_inside_code_fence_heading():
    text = f"---\nname: x\n---\n```\n# {STALE_MARKER}\n```\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_explicit_stale_marker_absent_returns_none():
    text = "---\nname: x\ndescription: still valid\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_checkbox_progress_counts_checked_and_total():
    body = "- [x] done one\n- [ ] todo one\n- [X] done two\n"
    signal = checkbox_progress_v1(body)
    assert signal is not None
    assert signal.value == "2/3"
    assert signal.effect == "rank"
    assert signal.rule_version == "v1"


def test_checkbox_progress_returns_none_without_checkboxes():
    assert checkbox_progress_v1("just a plain paragraph\n") is None


def test_lifecycle_words_detects_chinese_completion_word():
    signal = lifecycle_words_v1("這個功能已完成，可以關閉。\n")
    assert signal is not None
    assert signal.value == "已完成"
    assert signal.effect == "quality"


def test_lifecycle_words_detects_deprecated():
    signal = lifecycle_words_v1("This approach is deprecated now.\n")
    assert signal is not None
    assert signal.value == "deprecated"


def test_lifecycle_words_returns_none_when_absent():
    assert lifecycle_words_v1("still an active plan\n") is None


def test_crlf_file_produces_same_heading_and_stale_marker_result_as_lf_file():
    lf_text = f"---\nname: x\n---\n## {STALE_MARKER} Old Section\n\nBody.\n"
    crlf_text = lf_text.replace("\n", "\r\n")
    fm_lf = split_frontmatter(lf_text)
    fm_crlf = split_frontmatter(crlf_text)

    headings_lf = atx_headings(fm_lf.body, fm_lf.body_start_line)
    headings_crlf = atx_headings(fm_crlf.body, fm_crlf.body_start_line)
    assert headings_crlf == headings_lf

    signal_lf = explicit_stale_marker_v1(fm_lf)
    signal_crlf = explicit_stale_marker_v1(fm_crlf)
    assert signal_crlf == signal_lf
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/metadata/test_signals.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.metadata.signals'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/metadata/signals.py
"""Derived signals: version-pinned deterministic rules over frontmatter and body text (spec 2.7)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from agent_context.metadata.frontmatter import Frontmatter, field_line_span

SignalEffect = Literal["policy", "rank", "quality"]

STALE_MARKER = "【已失效】"

_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.*))?$")
_FENCE_RE = re.compile(r"^(```|~~~)")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s", re.MULTILINE)
_LIFECYCLE_WORDS = ("已完成", "deprecated", "superseded")


@dataclass(frozen=True)
class Evidence:
    start_line: int
    end_line: int
    matched_text: str


@dataclass(frozen=True)
class DerivedSignal:
    signal: str
    value: str
    rule_version: str
    effect: SignalEffect
    evidence: Evidence | None


def atx_headings(body: str, body_start_line: int) -> list[tuple[int, str]]:
    headings: list[tuple[int, str]] = []
    in_fence = False
    for offset, line in enumerate(body.split("\n")):
        stripped = line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _ATX_RE.match(line)
        if not match:
            continue
        text = (match.group(2) or "").strip()
        text = re.sub(r"\s+#+$", "", text).strip()
        headings.append((body_start_line + offset, text))
    return headings


def explicit_stale_marker_v1(fm: Frontmatter) -> DerivedSignal | None:
    for field in ("description", "name"):
        value = fm.data.get(field)
        if isinstance(value, str) and STALE_MARKER in value:
            span = field_line_span(fm, field) or (fm.start_line, fm.start_line)
            return DerivedSignal(
                signal="explicit_stale_marker", value="true", rule_version="v1",
                effect="policy",
                evidence=Evidence(start_line=span[0], end_line=span[1], matched_text=STALE_MARKER),
            )
    for line_no, heading_text in atx_headings(fm.body, fm.body_start_line):
        if STALE_MARKER in heading_text:
            return DerivedSignal(
                signal="explicit_stale_marker", value="true", rule_version="v1",
                effect="policy",
                evidence=Evidence(start_line=line_no, end_line=line_no, matched_text=STALE_MARKER),
            )
    return None


def checkbox_progress_v1(body: str) -> DerivedSignal | None:
    matches = _CHECKBOX_RE.findall(body)
    if not matches:
        return None
    total = len(matches)
    checked = sum(1 for m in matches if m.lower() == "x")
    return DerivedSignal(
        signal="checkbox_progress", value=f"{checked}/{total}", rule_version="v1",
        effect="rank", evidence=None,
    )


def lifecycle_words_v1(body: str) -> DerivedSignal | None:
    lowered = body.lower()
    for word in _LIFECYCLE_WORDS:
        if word.lower() in lowered:
            return DerivedSignal(
                signal="lifecycle_words", value=word, rule_version="v1",
                effect="quality", evidence=None,
            )
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/metadata/test_signals.py -v`
Expected: PASS（14 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/metadata/signals.py tests/metadata/test_signals.py
git commit -m "Add derived signal rules: stale marker, checkbox progress, lifecycle words" -m "Implements the three MVP derived signals from spec 2.7 with ATX heading parsing that skips fenced code blocks, matching spec 2.6's stale-marker scope exactly."
```

---

### Task 4：設定 models、載入與驗證

**Files:**
- Create: `src/agent_context/config/__init__.py`
- Create: `src/agent_context/config/models.py`
- Create: `src/agent_context/config/loader.py`
- Create: `config/source-policies.yaml`
- Create: `config/metadata-overrides.yaml`
- Create: `config/sources.local.example.yaml`
- Test: `tests/config/test_models.py`
- Test: `tests/config/test_loader.py`
- Test: `tests/config/test_shipped_config.py`

**Interfaces:**
- Consumes: `Authority`, `Lifecycle`, `Scope`, `RetrievalPolicy`, `AUTHORITY_TRUST` from `agent_context.metadata.enums`（Task 1）
- Produces:
  ```python
  KNOWN_KINDS: frozenset[str]  # the 7 source kinds; shared with Task 11's ADAPTERS registry
  @dataclass(frozen=True)
  class StatusMapping: review_state: str | None; lifecycle: Lifecycle | None
  @dataclass(frozen=True)
  class SourceKindPolicy:
      source_kind: str
      authority_ceiling: Authority
      default_authority: Authority
      default_scope: Scope
      default_policy: RetrievalPolicy
      include_globs: tuple[str, ...]
      exclude_globs: tuple[str, ...]
      status_map: Mapping[str, StatusMapping]
      max_file_bytes: int
      chunked: bool
  @dataclass(frozen=True)
  class DocumentOverride:
      source_root_id: str; relative_path: str
      authority: Authority | None; lifecycle: Lifecycle | None; scope: Scope | None; retrieval_policy: RetrievalPolicy | None
  @dataclass(frozen=True)
  class Overrides:
      documents: Mapping[tuple[str, str], DocumentOverride]
      claude_slug_aliases: Mapping[str, str]
      repo_identity_aliases: Mapping[str, str]
  @dataclass(frozen=True)
  class SourceRoot: source_root_id: str; kind: str; path: Path; canonical: bool = False; required: bool = True
  @dataclass(frozen=True)
  class ScanRoot: scan_root_id: str; path: Path; max_depth: int; exclude_dirs: tuple[str, ...]; follow_symlinks: bool = False
  @dataclass(frozen=True)
  class DiscoveredSource: kind: str; scan_root_id: str
  @dataclass(frozen=True)
  class WakeSettings:
      lock_wait_seconds: int = 10; stale_seconds: int = 60; guard_wait_ms: int = 50
      spawn_timeout_seconds: int = 5; safety_margin_seconds: int = 30
  @dataclass(frozen=True)
  class LocalConfig:
      roots: tuple[SourceRoot, ...]; scan_roots: tuple[ScanRoot, ...]; discovered_sources: tuple[DiscoveredSource, ...]
      wake: WakeSettings; state_dir: Path; db_path: Path
  @dataclass(frozen=True)
  class AppConfig:
      policies: Mapping[str, SourceKindPolicy]; overrides: Overrides; local: LocalConfig
      def policy_hash(self, source_kind: str) -> str
      def override_hash(self, source_root_id: str, relative_path: str) -> str

  class ConfigError(Exception): ...
  def load_yaml_strict(path: Path) -> Any
  def load_config(repo_config_dir: Path, local_config_path: Path) -> AppConfig
  ```
  這些名稱被 Task 5–11 的所有模組直接 import（`AppConfig`、`SourceKindPolicy`、`Overrides`、`SourceRoot`、`ScanRoot`、`DiscoveredSource` 尤其是 `AdapterContext`、`inventory.run_inventory` 的輸入）。

> 註：`metadata-overrides.yaml` 的 `documents:` namespace 在 YAML 中以巢狀兩層 mapping 表示 `(source_root_id, relative_path)`（`documents: { <source_root_id>: { <relative_path>: {authority, lifecycle, scope, retrieval_policy} } }`），而不是扁平的複合鍵字串；skeleton 只定義了 Python 端 `Mapping[tuple[str, str], DocumentOverride]` 的型別，未規定 YAML 檔的巢狀形狀，採最簡讀法。
>
> 註：`authority_ceiling` 對 `review_memory` 與 `codex_raw_memories` 兩種 kind 設為 `unknown`（而非 `artifact`）：這兩種來源在 spec 2.1／3.5 中 authority 預設都是 `unknown`，且不屬於 spec 2.4 明列的三種上限類別（Claude auto memory→`auto-memory`、artifact 類→`artifact`、canonical approved root→`approved`），採最保守讀法，使其完全不可被 frontmatter 或 override 升級。
>
> 註：loader 對所有純量欄位一律嚴格檢查型別，不依賴 Python 的寬鬆隱式轉換（`tuple("*.md")` 會逐字元拆開、`bool("false")` 為 `True`、`isinstance(True, int)` 為 `True`，三者都會把設定錯誤悄悄吃掉）：`include_globs`／`exclude_globs`／`exclude_dirs` 必須是字串 list；`canonical`／`required`／`chunked`／`follow_symlinks` 必須是真正的 YAML boolean；`max_depth`（0–32）、`max_file_bytes`（>0）、`wake.*`（>0）必須是非 bool 的整數且落在範圍內。`default_policy` 的不變式檢查比對對象是 `default_authority`（文件實際會拿到的 authority），不是 `authority_ceiling`（只是上限）——否則 `default_authority=artifact` 搭配 `default_policy=auto-body` 會因為 ceiling 設 `approved` 而被誤判為合法。另外驗證 `source_root_id`／`scan_root_id` 不重複、`discovered_sources` 必須指向已存在的 `scan_root_id`、override 的 `relative_path` 不得是絕對路徑或含 `..`。
>
> 註：`max_file_bytes` 一般來源設為 1 MiB（`1048576`），`codex_raw_memories`（`chunked: true`）設為 4 MiB（`4194304`）；spec 未指定精確數字，僅要求「挑一個合理值並說明」。

- [ ] **Step 1: Write the failing test（config dataclasses 與 hash）**

```python
# tests/config/test_models.py
import hashlib
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DocumentOverride,
    LocalConfig,
    Overrides,
    SourceKindPolicy,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory",
        authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*.md",),
        exclude_globs=(),
        status_map={},
        max_file_bytes=1048576,
        chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _app_config(policy, documents=None):
    local = LocalConfig(
        roots=(), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=Path("/tmp/agent-context-state"), db_path=Path("/tmp/agent-context-state/index.db"),
    )
    overrides = Overrides(documents=documents or {}, claude_slug_aliases={}, repo_identity_aliases={})
    return AppConfig(policies={"claude_auto_memory": policy}, overrides=overrides, local=local)


def test_policy_hash_is_stable_across_calls():
    config = _app_config(_policy())
    assert config.policy_hash("claude_auto_memory") == config.policy_hash("claude_auto_memory")


def test_policy_hash_changes_when_policy_field_changes():
    config_a = _app_config(_policy())
    config_b = _app_config(_policy(max_file_bytes=2048))
    assert config_a.policy_hash("claude_auto_memory") != config_b.policy_hash("claude_auto_memory")


def test_override_hash_for_absent_override_is_hash_of_literal_none():
    config = _app_config(_policy())
    expected = hashlib.sha256(b"none").hexdigest()
    assert config.override_hash("claude_auto_memory", "slug/memory/a.md") == expected


def test_override_hash_differs_when_an_override_exists():
    override = DocumentOverride(
        source_root_id="claude_auto_memory", relative_path="slug/memory/a.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    config = _app_config(_policy(), documents={("claude_auto_memory", "slug/memory/a.md"): override})
    absent_hash = hashlib.sha256(b"none").hexdigest()
    assert config.override_hash("claude_auto_memory", "slug/memory/a.md") != absent_hash
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/config/test_models.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.config'`

- [ ] **Step 3: Write minimal implementation（models.py）**

```python
# src/agent_context/config/__init__.py
"""Configuration dataclasses, YAML loading and cross-validation."""
```

```python
# src/agent_context/config/models.py
"""Configuration dataclasses: source policies, overrides and local machine config (spec 3.2)."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_context.metadata.enums import Authority, Lifecycle, RetrievalPolicy, Scope

# The 7 source kinds this project knows about. Shared by config/loader.py (Task 4, which
# cannot import agent_context.adapters without creating a Task-ordering problem — the
# adapters do not exist until Tasks 7-10) and adapters/__init__.py's ADAPTERS registry
# (Task 11, which asserts ADAPTERS.keys() == KNOWN_KINDS so the two can never drift apart).
KNOWN_KINDS: frozenset[str] = frozenset({
    "approved_memory",
    "review_memory",
    "claude_auto_memory",
    "superpowers_docs",
    "remember_notes",
    "codex_rollout_summaries",
    "codex_raw_memories",
})


@dataclass(frozen=True)
class StatusMapping:
    review_state: str | None
    lifecycle: Lifecycle | None


@dataclass(frozen=True)
class SourceKindPolicy:
    source_kind: str
    authority_ceiling: Authority
    default_authority: Authority
    default_scope: Scope
    default_policy: RetrievalPolicy
    include_globs: tuple[str, ...]
    exclude_globs: tuple[str, ...]
    status_map: Mapping[str, StatusMapping]
    max_file_bytes: int
    chunked: bool


@dataclass(frozen=True)
class DocumentOverride:
    source_root_id: str
    relative_path: str
    authority: Authority | None
    lifecycle: Lifecycle | None
    scope: Scope | None
    retrieval_policy: RetrievalPolicy | None


@dataclass(frozen=True)
class Overrides:
    documents: Mapping[tuple[str, str], DocumentOverride]
    claude_slug_aliases: Mapping[str, str]
    repo_identity_aliases: Mapping[str, str]


@dataclass(frozen=True)
class SourceRoot:
    source_root_id: str
    kind: str
    path: Path
    canonical: bool = False
    required: bool = True


@dataclass(frozen=True)
class ScanRoot:
    scan_root_id: str
    path: Path
    max_depth: int
    exclude_dirs: tuple[str, ...]
    follow_symlinks: bool = False


@dataclass(frozen=True)
class DiscoveredSource:
    kind: str
    scan_root_id: str


@dataclass(frozen=True)
class WakeSettings:
    lock_wait_seconds: int = 10
    stale_seconds: int = 60
    guard_wait_ms: int = 50
    spawn_timeout_seconds: int = 5
    safety_margin_seconds: int = 30


@dataclass(frozen=True)
class LocalConfig:
    roots: tuple[SourceRoot, ...]
    scan_roots: tuple[ScanRoot, ...]
    discovered_sources: tuple[DiscoveredSource, ...]
    wake: WakeSettings
    state_dir: Path
    db_path: Path


def _to_jsonable(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    return value


@dataclass(frozen=True)
class AppConfig:
    policies: Mapping[str, SourceKindPolicy]
    overrides: Overrides
    local: LocalConfig

    def policy_hash(self, source_kind: str) -> str:
        policy = self.policies[source_kind]
        canonical = json.dumps(asdict(policy), sort_keys=True, default=_to_jsonable)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def override_hash(self, source_root_id: str, relative_path: str) -> str:
        override = self.overrides.documents.get((source_root_id, relative_path))
        if override is None:
            canonical = "none"
        else:
            canonical = json.dumps(asdict(override), sort_keys=True, default=_to_jsonable)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/config/test_models.py -v`
Expected: PASS（4 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/config/__init__.py src/agent_context/config/models.py tests/config/test_models.py
git commit -m "Add configuration dataclasses with deterministic policy/override hashing" -m "Defines the spec 3.2 config model and the two hash functions ingest_fingerprint (spec 3.7) will depend on in Plan 2."
```

- [ ] **Step 6: Write the failing test（loader 驗證規則，含 YAML 檔案）**

```python
# tests/config/test_loader.py
import pytest
import yaml

from agent_context.config.loader import ConfigError, load_config, load_yaml_strict


def _write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _minimal_policy(**overrides):
    base = {
        "authority_ceiling": "auto-memory",
        "default_authority": "auto-memory",
        "default_scope": "project",
        "default_policy": "auto-hint",
        "include_globs": ["*.md"],
        "exclude_globs": [],
        "status_map": {},
        "max_file_bytes": 1048576,
        "chunked": False,
    }
    base.update(overrides)
    return base


def _approved_policy(**overrides):
    return _minimal_policy(
        authority_ceiling="approved", default_authority="approved",
        default_scope="global", default_policy="auto-body", **overrides,
    )


def _minimal_local(tmp_path, **overrides):
    base = {
        "roots": [],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(tmp_path / "state"),
        "db_path": str(tmp_path / "state" / "index.db"),
    }
    base.update(overrides)
    return base


def _write_config(tmp_path, *, policies=None, overrides=None, local=None):
    config_dir = tmp_path / "config"
    policies = policies if policies is not None else {"claude_auto_memory": _minimal_policy()}
    overrides = (
        overrides
        if overrides is not None
        else {"documents": {}, "project_aliases": {"claude_project_slug": {}, "repo_identity": {}}}
    )
    local = local if local is not None else _minimal_local(tmp_path)
    _write_yaml(config_dir / "source-policies.yaml", policies)
    _write_yaml(config_dir / "metadata-overrides.yaml", overrides)
    local_path = tmp_path / "sources.local.yaml"
    _write_yaml(local_path, local)
    return config_dir, local_path


def test_load_yaml_strict_rejects_duplicate_keys(tmp_path):
    path = tmp_path / "dup.yaml"
    path.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_yaml_strict(path)


def test_load_yaml_strict_parses_valid_yaml(tmp_path):
    path = tmp_path / "ok.yaml"
    path.write_text("a: 1\nb: two\n", encoding="utf-8")
    assert load_yaml_strict(path) == {"a": 1, "b": "two"}


def test_load_config_minimal_succeeds(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    config = load_config(config_dir, local_path)
    assert config.policies["claude_auto_memory"].authority_ceiling.value == "auto-memory"
    assert config.local.wake.stale_seconds == 60


def test_policy_missing_required_field_raises(tmp_path):
    policy = _minimal_policy()
    del policy["max_file_bytes"]
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_policy_invalid_enum_value_raises(tmp_path):
    policy = _minimal_policy(authority_ceiling="super-admin")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_authority_exceeding_ceiling_raises(tmp_path):
    policy = _minimal_policy(authority_ceiling="artifact", default_authority="approved")
    config_dir, local_path = _write_config(tmp_path, policies={"superpowers_docs": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_policy_violating_invariant_raises(tmp_path):
    policy = _minimal_policy(default_policy="auto-body")  # auto-body requires authority=approved
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_project_aliases_duplicate_key_raises(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    overrides_text = (
        "documents: {}\n"
        "project_aliases:\n"
        "  claude_project_slug:\n"
        '    "-Users-x-asurada": asurada\n'
        '    "-Users-x-asurada": asurada-dup\n'
        "  repo_identity: {}\n"
    )
    (config_dir / "metadata-overrides.yaml").write_text(overrides_text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_unknown_source_root_id_raises(tmp_path):
    overrides = {
        "documents": {"nonexistent-root": {"some/file.md": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_authority_exceeding_ceiling_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"authority": "approved"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_scope_to_global_on_project_kind_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"scope": "global"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_retrieval_policy_violating_invariant_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"retrieval_policy": "auto-body"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_approved_memory_root_without_canonical_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "approved", "kind": "approved_memory", "path": "/tmp/approved", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_multiple_canonical_approved_memory_roots_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[
            {"source_root_id": "approved-a", "kind": "approved_memory", "path": "/tmp/a", "canonical": True, "required": True},
            {"source_root_id": "approved-b", "kind": "approved_memory", "path": "/tmp/b", "canonical": True, "required": True},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_single_canonical_approved_memory_root_succeeds(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "approved", "kind": "approved_memory", "path": "/tmp/approved", "canonical": True, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    config = load_config(config_dir, local_path)
    assert config.local.roots[0].canonical is True


def test_scan_root_follow_symlinks_true_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_stale_seconds_equal_to_sum_is_rejected(tmp_path):
    local = _minimal_local(
        tmp_path,
        wake={"spawn_timeout_seconds": 5, "lock_wait_seconds": 10, "safety_margin_seconds": 30, "stale_seconds": 45},
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_stale_seconds_one_above_sum_is_accepted(tmp_path):
    local = _minimal_local(
        tmp_path,
        wake={"spawn_timeout_seconds": 5, "lock_wait_seconds": 10, "safety_margin_seconds": 30, "stale_seconds": 46},
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    config = load_config(config_dir, local_path)
    assert config.local.wake.stale_seconds == 46


def test_default_wake_settings_satisfy_stale_seconds_minimum(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    config = load_config(config_dir, local_path)
    w = config.local.wake
    assert w.stale_seconds > w.spawn_timeout_seconds + w.lock_wait_seconds + w.safety_margin_seconds


def test_include_globs_bare_string_raises(tmp_path):
    # YAML "*.md" is a string; tuple("*.md") would silently iterate its characters
    # instead of erroring, which is exactly the bug this check exists to catch.
    policy = _minimal_policy(include_globs="*.md")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_exclude_globs_bare_string_raises(tmp_path):
    policy = _minimal_policy(exclude_globs="*.md")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_chunked_string_false_raises(tmp_path):
    # bool("false") is True in Python; a YAML string must not be silently accepted.
    policy = _minimal_policy(chunked="false")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_canonical_string_false_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": "false", "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_follow_symlinks_string_false_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": "false"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_max_depth_negative_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": -1, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_max_depth_above_32_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 33, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_exclude_dirs_bare_string_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": "node_modules", "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_max_file_bytes_zero_raises(tmp_path):
    policy = _minimal_policy(max_file_bytes=0)
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_wake_value_zero_raises(tmp_path):
    local = _minimal_local(tmp_path, wake={"lock_wait_seconds": 0})
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_policy_validated_against_default_authority_not_ceiling(tmp_path):
    # ceiling=approved would itself allow auto-body, but default_authority=artifact means
    # documents of this kind default to artifact authority, which auto-body does not allow.
    policy = _minimal_policy(authority_ceiling="approved", default_authority="artifact", default_policy="auto-body")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_duplicate_source_root_id_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[
            {"source_root_id": "dup", "kind": "claude_auto_memory", "path": "/tmp/a", "canonical": False, "required": True},
            {"source_root_id": "dup", "kind": "claude_auto_memory", "path": "/tmp/b", "canonical": False, "required": True},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_duplicate_scan_root_id_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[
            {"scan_root_id": "dup", "path": str(tmp_path / "a"), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
            {"scan_root_id": "dup", "path": str(tmp_path / "b"), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_sources_unknown_scan_root_id_raises(tmp_path):
    local = _minimal_local(tmp_path, discovered_sources=[{"kind": "superpowers_docs", "scan_root_id": "does-not-exist"}])
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_relative_path_absolute_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"/etc/passwd": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_relative_path_with_dot_dot_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"../../etc/passwd": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_sources_unknown_kind_raises(tmp_path):
    # Must fail at load time, not three calls later with a bare KeyError out of
    # run_inventory()'s ADAPTERS[kind]/config.policies[kind] lookups.
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": "unknown_kind", "scan_root_id": "pg"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_relative_path_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "relative/path", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_relative_path_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": "relative/path", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_state_dir_relative_path_raises(tmp_path):
    local = _minimal_local(tmp_path, state_dir="relative/state")
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_db_path_relative_path_raises(tmp_path):
    local = _minimal_local(tmp_path, db_path="relative/index.db")
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_claude_project_slug_aliases_bare_string_raises(tmp_path):
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": "not-a-mapping", "repo_identity": {}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_repo_identity_aliases_bare_string_raises(tmp_path):
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}, "repo_identity": "not-a-mapping"}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_status_map_bare_string_raises(tmp_path):
    policy = _minimal_policy(status_map="not-a-mapping")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_namespace_bare_string_raises(tmp_path):
    overrides = {"documents": "not-a-mapping", "project_aliases": {"claude_project_slug": {}, "repo_identity": {}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_entry_value_bare_string_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"a.md": "not-a-mapping"}},
        "project_aliases": {"claude_project_slug": {}, "repo_identity": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_status_map_empty_string_falsey_wrong_type_raises(tmp_path):
    # "" is falsey, same as the {} default — a naive `value or {}` would silently treat it
    # as "not provided" instead of validating its actual (wrong) type.
    policy = _minimal_policy(status_map="")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_empty_list_falsey_wrong_type_raises(tmp_path):
    overrides = {"documents": [], "project_aliases": {"claude_project_slug": {}, "repo_identity": {}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_project_aliases_empty_list_falsey_wrong_type_raises(tmp_path):
    overrides = {"documents": {}, "project_aliases": []}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_source_policies_top_level_list_raises(tmp_path):
    config_dir, local_path = _write_config(tmp_path, policies=["not", "a", "mapping"])
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_roots_top_level_mapping_raises(tmp_path):
    local = _minimal_local(tmp_path, roots={"not": "a-list"})
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_roots_entry_bare_string_raises(tmp_path):
    local = _minimal_local(tmp_path, roots=["just-a-string"])
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_source_root_id_numeric_raises(tmp_path):
    # Previously ACCEPTED: `entry["source_root_id"]` was used as-is with no type check, so
    # a YAML integer flowed straight into SourceRoot.source_root_id (typed as str).
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": 123, "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_scan_root_id_numeric_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": 123, "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_missing_source_root_id_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_missing_scan_root_id_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_missing_state_dir_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(tmp_path)
    del local["state_dir"]
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_missing_db_path_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(tmp_path)
    del local["db_path"]
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_kind_unhashable_list_raises_config_error_not_bare_typeerror(tmp_path):
    # Previously: `kind not in KNOWN_KINDS` with kind=[] raised a bare
    # `TypeError: unhashable type: 'list'` (membership-testing a list against a frozenset),
    # instead of a ConfigError naming the field.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "r", "kind": [], "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_source_kind_unhashable_list_raises_config_error_not_bare_typeerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": [], "scan_root_id": "pg"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_config_error_message_includes_filename_and_indexed_location(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[
            {"scan_root_id": "a", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
            {"scan_root_id": "b", "path": "relative/path", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError) as exc_info:
        load_config(config_dir, local_path)
    message = str(exc_info.value)
    assert "sources.local.yaml" in message
    assert "scan_roots[1]" in message
    assert "path" in message
```

```python
# tests/config/test_shipped_config.py
from pathlib import Path

import yaml

from agent_context.config.loader import load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


def test_shipped_source_policies_defines_all_seven_kinds():
    data = yaml.safe_load((CONFIG_DIR / "source-policies.yaml").read_text(encoding="utf-8"))
    assert set(data.keys()) == {
        "approved_memory", "review_memory", "claude_auto_memory", "superpowers_docs",
        "remember_notes", "codex_rollout_summaries", "codex_raw_memories",
    }


def test_shipped_metadata_overrides_has_asurada_alias_example():
    data = yaml.safe_load((CONFIG_DIR / "metadata-overrides.yaml").read_text(encoding="utf-8"))
    aliases = data["project_aliases"]["claude_project_slug"]
    assert aliases["-Users-eason-tseng-playground-asurada"] == "asurada"
    assert aliases["-Users-eason-tseng-playground-project-asurada"] == "asurada"


def test_shipped_config_loads_with_a_minimal_local_config(tmp_path):
    local_config = {
        "roots": [
            {
                "source_root_id": "approved-memory",
                "kind": "approved_memory",
                "path": str(tmp_path / "approved"),
                "canonical": True,
                "required": True,
            },
        ],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(tmp_path / "state"),
        "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local_config, sort_keys=False), encoding="utf-8")

    config = load_config(CONFIG_DIR, local_path)

    assert len(config.policies) == 7
    assert config.local.roots[0].kind == "approved_memory"


def test_shipped_sources_local_example_is_valid_yaml_with_expected_top_level_keys():
    data = yaml.safe_load((CONFIG_DIR / "sources.local.example.yaml").read_text(encoding="utf-8"))
    assert {"roots", "scan_roots", "discovered_sources", "wake", "state_dir", "db_path"} <= data.keys()
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/config/test_loader.py tests/config/test_shipped_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.config.loader'`（`test_shipped_config.py` 的集合檔案也還不存在，會先在 collection 階段因 `FileNotFoundError` 失敗）

- [ ] **Step 8: Write minimal implementation（loader.py 與三份設定檔）**

```python
# src/agent_context/config/loader.py
"""Strict YAML loading and cross-validation for AppConfig (spec 3.2, Task 4 validation rules)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from agent_context.config.models import (
    KNOWN_KINDS,
    AppConfig,
    DiscoveredSource,
    DocumentOverride,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    StatusMapping,
    WakeSettings,
)
from agent_context.metadata.enums import AUTHORITY_TRUST, Authority, Lifecycle, RetrievalPolicy, Scope


class ConfigError(Exception):
    pass


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate key: {key!r}")


class _StrictUniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping_no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise _DuplicateKeyError(str(key))
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_StrictUniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


def load_yaml_strict(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        return yaml.load(text, Loader=_StrictUniqueKeyLoader)
    except _DuplicateKeyError as exc:
        raise ConfigError(f"{path}: duplicate key {exc.key!r}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc


def _require_enum(value: Any, enum_cls: type, context: str) -> Any:
    if value is None:
        raise ConfigError(f"{context}: required field is missing")
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ConfigError(f"{context}: invalid {enum_cls.__name__} value {value!r}") from exc


def _optional_enum(value: Any, enum_cls: type, context: str) -> Any:
    if value is None:
        return None
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ConfigError(f"{context}: invalid {enum_cls.__name__} value {value!r}") from exc


def _require_string_list(value: Any, context: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{context}: must be a list of strings, got {value!r}")
    return tuple(value)


def _require_bool(value: Any, context: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{context}: must be a boolean, got {value!r}")
    return value


def _require_int(value: Any, context: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    # isinstance(True, int) is True in Python, so bool must be excluded explicitly or a
    # YAML "true"/"false" would silently pass as 1/0.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{context}: must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{context}: must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{context}: must be <= {maximum}, got {value}")
    return value


def _validate_relative_path(relative_path: Any, context: str) -> None:
    if not isinstance(relative_path, str):
        raise ConfigError(f"{context}: relative_path must be a string, got {relative_path!r}")
    if relative_path.startswith("/"):
        raise ConfigError(f"{context}: relative_path must not be absolute: {relative_path!r}")
    if ".." in relative_path.split("/"):
        raise ConfigError(f"{context}: relative_path must not contain '..': {relative_path!r}")


def _require_absolute_path(value: Any, context: str) -> Path:
    if not isinstance(value, str):
        raise ConfigError(f"{context}: must be a string path, got {value!r}")
    expanded = Path(value).expanduser()
    if not expanded.is_absolute():
        raise ConfigError(f"{context}: must be absolute, got {value!r}")
    return expanded


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{context}: must be a mapping, got {value!r}")
    for key in value:
        if not isinstance(key, str):
            raise ConfigError(f"{context}: keys must be strings, got {key!r}")
    return value


def _require_string_mapping(value: Any, context: str) -> Mapping[str, str]:
    mapping = _require_mapping(value, context)
    for key, val in mapping.items():
        if not isinstance(val, str):
            raise ConfigError(f"{context}: value for key {key!r} must be a string, got {val!r}")
    return mapping


def _require_list(value: Any, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError(f"{context}: must be a list, got {value!r}")
    return value


# These three apply the {}/[] default ONLY when a value is genuinely absent (missing key,
# or an explicit YAML `null`) — never for a falsey-but-wrong-type value like "" or [] where
# a mapping is expected, or "" where a list is expected. A naive `value or {}` treats any
# falsey value as "not provided", which silently turns a wrong-type config value into an
# empty, "valid-looking" default instead of raising; these helpers validate the value's
# actual type whenever one was actually provided.
def _optional_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    return _require_mapping(value, context)


def _optional_string_mapping(value: Any, context: str) -> Mapping[str, str]:
    if value is None:
        return {}
    return _require_string_mapping(value, context)


def _optional_list(value: Any, context: str) -> list[Any]:
    if value is None:
        return []
    return _require_list(value, context)


def _required_field(mapping: Mapping[str, Any], key: str, location: str) -> Any:
    # `location` is the field's OWN location string (e.g. f"{context}.{key}"), already
    # including the field name — consistent with every other _require_* helper here, which
    # all take a pre-composed location/context string rather than building one internally.
    # This is the ONLY way a required scalar/mapping field should ever be read off a parsed
    # YAML mapping in this module: a raw `mapping[key]` raises a bare, location-less
    # KeyError on a missing field instead of a ConfigError that says where the problem is.
    if key not in mapping:
        raise ConfigError(f"{location}: required field is missing")
    return mapping[key]


def _require_string(value: Any, location: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{location}: must be a string, got {value!r}")
    return value


def _validate_policy_against_authority(context: str, policy_value: RetrievalPolicy, authority: Authority) -> None:
    if policy_value == RetrievalPolicy.AUTO_BODY and authority != Authority.APPROVED:
        raise ConfigError(f"{context}: auto-body is only allowed for authority=approved")
    if policy_value == RetrievalPolicy.AUTO_HINT and authority not in (Authority.APPROVED, Authority.AUTO_MEMORY):
        raise ConfigError(f"{context}: auto-hint is only allowed for authority approved or auto-memory")


_REQUIRED_POLICY_FIELDS = (
    "authority_ceiling", "default_authority", "default_scope", "default_policy",
    "include_globs", "exclude_globs", "max_file_bytes", "chunked",
)


def _parse_policies(data: Mapping[str, Any]) -> dict[str, SourceKindPolicy]:
    policies: dict[str, SourceKindPolicy] = {}
    for source_kind, fields in data.items():
        if not isinstance(fields, Mapping):
            raise ConfigError(f"source-policies.yaml: {source_kind} must be a mapping")
        missing = [f for f in _REQUIRED_POLICY_FIELDS if f not in fields]
        if missing:
            raise ConfigError(f"source-policies.yaml: {source_kind} missing fields {missing}")

        status_map: dict[str, StatusMapping] = {}
        status_map_raw = _optional_mapping(fields.get("status_map"), f"source-policies.yaml: {source_kind}.status_map")
        for key, mapping_fields in status_map_raw.items():
            mapping_fields = _optional_mapping(mapping_fields, f"source-policies.yaml: {source_kind}.status_map.{key}")
            review_state = mapping_fields.get("review_state")
            if review_state is not None and not isinstance(review_state, str):
                raise ConfigError(
                    f"source-policies.yaml: {source_kind}.status_map.{key}.review_state: must be a string, got {review_state!r}"
                )
            status_map[key] = StatusMapping(
                review_state=review_state,
                lifecycle=_optional_enum(mapping_fields.get("lifecycle"), Lifecycle, f"{source_kind}.status_map.{key}"),
            )

        policy = SourceKindPolicy(
            source_kind=source_kind,
            authority_ceiling=_require_enum(
                _required_field(fields, "authority_ceiling", f"{source_kind}.authority_ceiling"), Authority, f"{source_kind}.authority_ceiling"
            ),
            default_authority=_require_enum(
                _required_field(fields, "default_authority", f"{source_kind}.default_authority"), Authority, f"{source_kind}.default_authority"
            ),
            default_scope=_require_enum(
                _required_field(fields, "default_scope", f"{source_kind}.default_scope"), Scope, f"{source_kind}.default_scope"
            ),
            default_policy=_require_enum(
                _required_field(fields, "default_policy", f"{source_kind}.default_policy"), RetrievalPolicy, f"{source_kind}.default_policy"
            ),
            include_globs=_require_string_list(
                _required_field(fields, "include_globs", f"{source_kind}.include_globs"), f"{source_kind}.include_globs"
            ),
            exclude_globs=_require_string_list(
                _required_field(fields, "exclude_globs", f"{source_kind}.exclude_globs"), f"{source_kind}.exclude_globs"
            ),
            status_map=status_map,
            max_file_bytes=_require_int(
                _required_field(fields, "max_file_bytes", f"{source_kind}.max_file_bytes"), f"{source_kind}.max_file_bytes", minimum=1
            ),
            chunked=_require_bool(_required_field(fields, "chunked", f"{source_kind}.chunked"), f"{source_kind}.chunked"),
        )
        if AUTHORITY_TRUST[policy.default_authority] > AUTHORITY_TRUST[policy.authority_ceiling]:
            raise ConfigError(
                f"{source_kind}: default_authority {policy.default_authority} exceeds authority_ceiling {policy.authority_ceiling}"
            )
        # Validated against default_authority (the value a document actually gets when
        # nothing overrides it), not authority_ceiling (only the upper bound a frontmatter
        # or override could reach). A kind whose default_authority is artifact but whose
        # ceiling is approved must still not default to auto-body.
        _validate_policy_against_authority(f"{source_kind}.default_policy", policy.default_policy, policy.default_authority)
        policies[source_kind] = policy
    return policies


def _parse_overrides(data: Mapping[str, Any]) -> Overrides:
    documents_raw = _optional_mapping(data.get("documents"), "metadata-overrides.yaml: documents")
    documents: dict[tuple[str, str], DocumentOverride] = {}
    for source_root_id, by_path in documents_raw.items():
        by_path = _require_mapping(by_path, f"metadata-overrides.yaml: documents.{source_root_id}")
        for relative_path, override_fields in by_path.items():
            _validate_relative_path(relative_path, f"metadata-overrides.yaml: documents.{source_root_id}")
            override_fields = _optional_mapping(
                override_fields, f"metadata-overrides.yaml: documents.{source_root_id}.{relative_path}"
            )
            documents[(source_root_id, relative_path)] = DocumentOverride(
                source_root_id=source_root_id,
                relative_path=relative_path,
                authority=_optional_enum(override_fields.get("authority"), Authority, "documents"),
                lifecycle=_optional_enum(override_fields.get("lifecycle"), Lifecycle, "documents"),
                scope=_optional_enum(override_fields.get("scope"), Scope, "documents"),
                retrieval_policy=_optional_enum(override_fields.get("retrieval_policy"), RetrievalPolicy, "documents"),
            )

    aliases_raw = _optional_mapping(data.get("project_aliases"), "metadata-overrides.yaml: project_aliases")
    claude_slug_aliases = _optional_string_mapping(
        aliases_raw.get("claude_project_slug"), "metadata-overrides.yaml: project_aliases.claude_project_slug"
    )
    repo_identity_aliases = _optional_string_mapping(
        aliases_raw.get("repo_identity"), "metadata-overrides.yaml: project_aliases.repo_identity"
    )
    return Overrides(
        documents=documents,
        claude_slug_aliases=dict(claude_slug_aliases),
        repo_identity_aliases=dict(repo_identity_aliases),
    )


def _validate_overrides(overrides: Overrides, policies: Mapping[str, SourceKindPolicy], roots: Sequence[SourceRoot]) -> None:
    roots_by_id = {r.source_root_id: r for r in roots}
    for (source_root_id, relative_path), override in overrides.documents.items():
        root = roots_by_id.get(source_root_id)
        if root is None:
            raise ConfigError(f"documents override references unknown source_root_id {source_root_id!r}")
        policy = policies[root.kind]
        context = f"documents[{source_root_id}][{relative_path}]"

        if override.authority is not None and AUTHORITY_TRUST[override.authority] > AUTHORITY_TRUST[policy.authority_ceiling]:
            raise ConfigError(f"{context}: authority override exceeds ceiling for kind {root.kind}")

        if override.scope == Scope.GLOBAL and policy.default_scope == Scope.PROJECT:
            raise ConfigError(f"{context}: cannot override a project-scoped kind to global")

        if override.retrieval_policy is not None:
            effective_authority = override.authority or policy.default_authority
            _validate_policy_against_authority(context, override.retrieval_policy, effective_authority)


def _wake_int(wake_raw: Mapping[str, Any], key: str, default: int) -> int:
    if key not in wake_raw:
        return default
    return _require_int(_required_field(wake_raw, key, f"wake.{key}"), f"wake.{key}", minimum=1)


def _parse_local_config(data: Mapping[str, Any], policies: Mapping[str, SourceKindPolicy], source_name: str) -> LocalConfig:
    roots: list[SourceRoot] = []
    seen_source_root_ids: set[str] = set()
    for i, entry in enumerate(_optional_list(data.get("roots"), f"{source_name}: roots")):
        context = f"{source_name}: roots[{i}]"
        entry = _require_mapping(entry, context)
        # _require_string BEFORE the `in KNOWN_KINDS`/`in policies` membership checks: both
        # are set/dict membership tests, which raise a bare TypeError ("unhashable type")
        # instead of a ConfigError if kind is e.g. a list — it must be proven to be a
        # string first.
        kind = _require_string(_required_field(entry, "kind", f"{context}.kind"), f"{context}.kind")
        # Both checks matter: KNOWN_KINDS catches a kind this codebase has never heard of
        # (e.g. a typo); the policies check catches a real kind that THIS config simply
        # didn't define a source-policies.yaml entry for. Checking only `kind in policies`
        # (the old behavior) let an unknown kind that also has no policy entry raise here
        # correctly, but gave no separate signal for "known kind, forgot the adapter is
        # even registered" — and discovered_sources.kind had no check at all, so an unknown
        # kind there loaded fine and only blew up later as a bare KeyError inside
        # run_inventory()'s ADAPTERS[kind] / config.policies[kind] lookups.
        if kind not in KNOWN_KINDS:
            raise ConfigError(f"{context}.kind: unknown kind {kind!r}")
        if kind not in policies:
            raise ConfigError(f"{context}.kind: {kind!r} has no source-policies.yaml entry")
        source_root_id = _require_string(
            _required_field(entry, "source_root_id", f"{context}.source_root_id"), f"{context}.source_root_id"
        )
        if source_root_id in seen_source_root_ids:
            raise ConfigError(f"{context}.source_root_id: duplicate source_root_id {source_root_id!r}")
        seen_source_root_ids.add(source_root_id)
        roots.append(
            SourceRoot(
                source_root_id=source_root_id,
                kind=kind,
                path=_require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
                canonical=_require_bool(entry.get("canonical", False), f"{context}.canonical"),
                required=_require_bool(entry.get("required", True), f"{context}.required"),
            )
        )

    approved_roots = [r for r in roots if r.kind == "approved_memory"]
    canonical_approved_roots = [r for r in approved_roots if r.canonical]
    if approved_roots and not canonical_approved_roots:
        raise ConfigError(f"{source_name}: an approved_memory root must have canonical: true")
    if len(canonical_approved_roots) > 1:
        raise ConfigError(f"{source_name}: at most one canonical approved_memory root is allowed")

    scan_roots: list[ScanRoot] = []
    seen_scan_root_ids: set[str] = set()
    for i, entry in enumerate(_optional_list(data.get("scan_roots"), f"{source_name}: scan_roots")):
        context = f"{source_name}: scan_roots[{i}]"
        entry = _require_mapping(entry, context)
        scan_root_id = _require_string(
            _required_field(entry, "scan_root_id", f"{context}.scan_root_id"), f"{context}.scan_root_id"
        )
        if scan_root_id in seen_scan_root_ids:
            raise ConfigError(f"{context}.scan_root_id: duplicate scan_root_id {scan_root_id!r}")
        seen_scan_root_ids.add(scan_root_id)
        if _require_bool(entry.get("follow_symlinks", False), f"{context}.follow_symlinks"):
            raise ConfigError(f"{context}.follow_symlinks: must be false")
        scan_roots.append(
            ScanRoot(
                scan_root_id=scan_root_id,
                path=_require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
                max_depth=_require_int(
                    _required_field(entry, "max_depth", f"{context}.max_depth"), f"{context}.max_depth", minimum=0, maximum=32
                ),
                exclude_dirs=_require_string_list(entry.get("exclude_dirs", []), f"{context}.exclude_dirs"),
                follow_symlinks=False,
            )
        )

    discovered_sources: list[DiscoveredSource] = []
    for i, entry in enumerate(_optional_list(data.get("discovered_sources"), f"{source_name}: discovered_sources")):
        context = f"{source_name}: discovered_sources[{i}]"
        entry = _require_mapping(entry, context)
        kind = _require_string(_required_field(entry, "kind", f"{context}.kind"), f"{context}.kind")
        if kind not in KNOWN_KINDS:
            raise ConfigError(f"{context}.kind: unknown kind {kind!r}")
        if kind not in policies:
            raise ConfigError(f"{context}.kind: {kind!r} has no source-policies.yaml entry")
        scan_root_id = _require_string(
            _required_field(entry, "scan_root_id", f"{context}.scan_root_id"), f"{context}.scan_root_id"
        )
        if scan_root_id not in seen_scan_root_ids:
            raise ConfigError(f"{context}.scan_root_id: unknown scan_root_id {scan_root_id!r}")
        discovered_sources.append(DiscoveredSource(kind=kind, scan_root_id=scan_root_id))

    wake_raw = _optional_mapping(data.get("wake"), f"{source_name}: wake")
    wake = WakeSettings(
        lock_wait_seconds=_wake_int(wake_raw, "lock_wait_seconds", 10),
        stale_seconds=_wake_int(wake_raw, "stale_seconds", 60),
        guard_wait_ms=_wake_int(wake_raw, "guard_wait_ms", 50),
        spawn_timeout_seconds=_wake_int(wake_raw, "spawn_timeout_seconds", 5),
        safety_margin_seconds=_wake_int(wake_raw, "safety_margin_seconds", 30),
    )
    required_minimum = wake.spawn_timeout_seconds + wake.lock_wait_seconds + wake.safety_margin_seconds
    if wake.stale_seconds <= required_minimum:
        raise ConfigError(
            f"{source_name}: wake.stale_seconds ({wake.stale_seconds}) must be strictly greater than "
            f"spawn_timeout_seconds + lock_wait_seconds + safety_margin_seconds ({required_minimum})"
        )

    return LocalConfig(
        roots=tuple(roots),
        scan_roots=tuple(scan_roots),
        discovered_sources=tuple(discovered_sources),
        wake=wake,
        state_dir=_require_absolute_path(
            _required_field(data, "state_dir", f"{source_name}: state_dir"), f"{source_name}: state_dir"
        ),
        db_path=_require_absolute_path(
            _required_field(data, "db_path", f"{source_name}: db_path"), f"{source_name}: db_path"
        ),
    )


def load_config(repo_config_dir: Path, local_config_path: Path) -> AppConfig:
    policies_raw = _optional_mapping(load_yaml_strict(repo_config_dir / "source-policies.yaml"), "source-policies.yaml")
    overrides_raw = _optional_mapping(load_yaml_strict(repo_config_dir / "metadata-overrides.yaml"), "metadata-overrides.yaml")
    local_raw = _optional_mapping(load_yaml_strict(local_config_path), local_config_path.name)

    policies = _parse_policies(policies_raw)
    overrides = _parse_overrides(overrides_raw)
    local = _parse_local_config(local_raw, policies, local_config_path.name)
    _validate_overrides(overrides, policies, local.roots)

    return AppConfig(policies=policies, overrides=overrides, local=local)
```

`config/source-policies.yaml`：
```yaml
approved_memory:
  authority_ceiling: approved
  default_authority: approved
  default_scope: global
  default_policy: auto-body
  include_globs:
    - "*.md"
  exclude_globs: []
  max_file_bytes: 1048576
  chunked: false
  status_map:
    approved:
      review_state: approved
      lifecycle: null
    review:
      review_state: review
      lifecycle: null
    rejected:
      review_state: rejected
      lifecycle: null
    active:
      review_state: null
      lifecycle: active
    superseded:
      review_state: null
      lifecycle: superseded
    deprecated:
      review_state: null
      lifecycle: superseded

review_memory:
  authority_ceiling: unknown
  default_authority: unknown
  default_scope: global
  default_policy: manual-only
  include_globs:
    - "*.md"
  exclude_globs: []
  max_file_bytes: 1048576
  chunked: false
  status_map:
    approved:
      review_state: approved
      lifecycle: null
    review:
      review_state: review
      lifecycle: null
    rejected:
      review_state: rejected
      lifecycle: null

claude_auto_memory:
  authority_ceiling: auto-memory
  default_authority: auto-memory
  default_scope: project
  default_policy: auto-hint
  include_globs:
    - "*/memory/*.md"
  exclude_globs:
    - "*/memory/MEMORY.md"
  max_file_bytes: 1048576
  chunked: false
  status_map:
    approved:
      review_state: approved
      lifecycle: null
    active:
      review_state: null
      lifecycle: active
    superseded:
      review_state: null
      lifecycle: superseded
    deprecated:
      review_state: null
      lifecycle: superseded

superpowers_docs:
  authority_ceiling: artifact
  default_authority: artifact
  default_scope: project
  default_policy: manual-only
  include_globs:
    - "docs/superpowers/plans/*.md"
    - "docs/superpowers/specs/*.md"
  exclude_globs: []
  max_file_bytes: 1048576
  chunked: false
  status_map: {}

remember_notes:
  authority_ceiling: artifact
  default_authority: artifact
  default_scope: project
  default_policy: manual-only
  include_globs:
    - ".remember/now.md"
    - ".remember/recent.md"
    - ".remember/archive*.md"
    - ".remember/today-*.md"
    - ".remember/core-memories.md"
  exclude_globs: []
  max_file_bytes: 1048576
  chunked: false
  status_map: {}

codex_rollout_summaries:
  authority_ceiling: artifact
  default_authority: artifact
  default_scope: project
  default_policy: manual-only
  include_globs:
    - "*.md"
  exclude_globs: []
  max_file_bytes: 1048576
  chunked: false
  status_map: {}

codex_raw_memories:
  authority_ceiling: unknown
  default_authority: unknown
  default_scope: global
  default_policy: manual-only
  include_globs:
    - "*"
  exclude_globs: []
  max_file_bytes: 4194304
  chunked: true
  status_map: {}
```

`config/metadata-overrides.yaml`：
```yaml
documents: {}

project_aliases:
  claude_project_slug:
    "-Users-eason-tseng-playground-asurada": asurada
    "-Users-eason-tseng-playground-project-asurada": asurada
  repo_identity: {}
```

`config/sources.local.example.yaml`：
```yaml
roots:
  - source_root_id: approved-memory
    kind: approved_memory
    path: /ABSOLUTE/PATH/TO/ai-agent-config/memories/approved
    canonical: true
    required: true
  - source_root_id: review-memory
    kind: review_memory
    path: /ABSOLUTE/PATH/TO/ai-agent-config/memories/review
    canonical: false
    required: true
  - source_root_id: claude-auto-memory
    kind: claude_auto_memory
    path: /ABSOLUTE/PATH/TO/.claude/projects
    canonical: false
    required: true
  - source_root_id: codex-rollout-summaries
    kind: codex_rollout_summaries
    path: /ABSOLUTE/PATH/TO/.codex/memories/rollout_summaries
    canonical: false
    required: true
  - source_root_id: codex-raw-memories
    kind: codex_raw_memories
    path: /ABSOLUTE/PATH/TO/.codex/memories/raw_memories.md
    canonical: false
    required: true

scan_roots:
  - scan_root_id: playground
    path: /ABSOLUTE/PATH/TO/playground
    max_depth: 5
    exclude_dirs:
      - node_modules
      - .git
      - .venv
      - vendor
      - dist
      - build
    follow_symlinks: false

discovered_sources:
  - kind: superpowers_docs
    scan_root_id: playground
  - kind: remember_notes
    scan_root_id: playground

wake:
  lock_wait_seconds: 10
  stale_seconds: 60
  guard_wait_ms: 50
  spawn_timeout_seconds: 5
  safety_margin_seconds: 30

state_dir: /ABSOLUTE/PATH/TO/.local/state/agent-context
db_path: /ABSOLUTE/PATH/TO/.local/state/agent-context/index.db
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/config/ -v`
Expected: PASS（全部通過，含 Step 1 的 4 個 hash 測試）

- [ ] **Step 10: Commit**
```bash
git add src/agent_context/config/loader.py config/source-policies.yaml config/metadata-overrides.yaml config/sources.local.example.yaml tests/config/test_loader.py tests/config/test_shipped_config.py
git commit -m "Add strict config loader with cross-validation and ship concrete YAML config" -m "Implements all Task 4 validation rules (trust ceiling, policy invariants, approved-memory canonical root, follow_symlinks, stale_seconds boundary) and ships the 7-kind source-policies.yaml plus the asurada alias example from spec 3.4."
```

---

### Task 5：project 歸屬

**Files:**
- Create: `src/agent_context/ownership/__init__.py`
- Create: `src/agent_context/ownership/slug.py`
- Create: `src/agent_context/ownership/git.py`
- Create: `src/agent_context/ownership/resolver.py`
- Modify: `tests/conftest.py`（新增 git repo 測試 fixture）
- Test: `tests/ownership/test_slug.py`
- Test: `tests/ownership/test_git.py`
- Test: `tests/ownership/test_resolver.py`

**Interfaces:**
- Consumes: `Overrides` from `agent_context.config.models`（Task 4）; `ScanRoot` from `agent_context.config.models`（Task 4，`build_slug_index` 用）
- Produces:
  ```python
  def canonical_path(p: Path, *, strict: bool = False) -> Path
  def claude_slug(path: Path) -> str
  def ancestor_slugs(cwd: Path) -> tuple[str, ...]

  @dataclass(frozen=True)
  class SlugIndexError: scan_root_id: str; path: Path; message: str
  @dataclass(frozen=True)
  class SlugDirectoryIndex: dirs_by_slug: Mapping[str, tuple[Path, ...]]; errors: tuple[SlugIndexError, ...] = ()
  def build_slug_index(scan_roots: Sequence[ScanRoot]) -> SlugDirectoryIndex

  @dataclass(frozen=True)
  class GitInfo: toplevel: Path; common_dir: Path; is_main_checkout: bool; remote: str | None
  def normalize_remote(url: str) -> str
  def git_info(path: Path) -> GitInfo | None

  @dataclass(frozen=True)
  class OwnershipClaim: rule: str; project_id: str | None; evidence: str
  @dataclass(frozen=True)
  class OwnershipHint: kind: Literal["claude_slug", "path", "repo_identity"]; value: str; evidence: str
  @dataclass(frozen=True)
  class OwnershipResult: status: Literal["resolved", "unknown", "conflict"]; project_id: str | None; claims: tuple[OwnershipClaim, ...]
  @dataclass(frozen=True)
  class SessionContext: project_ids: frozenset[str]; trusted: bool; error: str | None
  def repo_project_id(info: GitInfo, overrides: Overrides) -> str
  def directory_project_id(d: Path, overrides: Overrides) -> str  # strict canonicalization; may raise OSError
  class ProjectResolver:
      def __init__(self, overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> None
      def for_claude_slug(self, slug: str) -> OwnershipResult
      def for_path(self, path: Path) -> OwnershipResult
      def for_repo_identity(self, repo_identity: str) -> OwnershipResult
      def resolve_hints(self, hints: Sequence[OwnershipHint]) -> OwnershipResult | None
      def merge(self, claims: Sequence[OwnershipClaim]) -> OwnershipResult
      def session_context(self, cwd: Path) -> SessionContext
  ```
  `GitInfo`、`git_info()` 被 Task 9（`discover_repos`）與 `ProjectResolver.for_path()`／`directory_project_id()` 本身消費。`OwnershipHint` 是 Task 7 的 `ParsedDocument.ownership_hints` 欄位型別，由 Task 8、9、10 的 `parse()` **產生**（純函式，只組字串，不呼叫 `ProjectResolver`）；`OwnershipClaim`／`OwnershipResult`／`ProjectResolver.resolve_hints()` 則由 Task 11 的 `inventory`（以及未來 Plan 2 的 `reconcile`）在 `parse()` 之後、屬於 orchestrator 層呼叫，可以做 I/O。`for_repo_identity()`（純查表）供 `resolve_hints()` 處理 `kind="repo_identity"` 的 hint；`for_claude_slug()` 現在依賴 `slug_index`（由 `build_slug_index()` 對 `config.local.scan_roots` 掃描產生），同樣在 `resolve_hints()`／orchestrator 層呼叫，不在 `parse()` 內。`tests/conftest.py` 新增的 `gitutil` fixture 被 Task 9 重用。`directory_project_id()` 內部的 `canonical_path()` 改為 `strict=True`，可能 raise `OSError`；`ProjectResolver` 的每個 public method（`for_path`、`for_claude_slug`、`session_context`，以及經由它們間接呼叫的 `resolve_hints`）都在內部攔截，依 spec 3.4／7.5 轉成 fail-closed 的 `unknown`／`SessionContext(trusted=False)`，絕不讓 `OSError` 逸出；唯一的例外是 Task 9 的 `discover_repos()`，它直接呼叫 `git_info()`（不經過 `ProjectResolver`），仍維持既有「整個 source 失敗」的行為。

> 註：`SessionContext.trusted=False` 時，`project_ids` 保證是空集合，不是「少算幾個」的部分結果——Plan 3（session-aware 檢索）必須把 `trusted=False` 當成「沒有可信的 project context」，等同 spec 7.5「退回只搜尋 global」，不得把 `project_ids`（即使剛好是空集合）跟「這個 cwd 底下真的沒有任何 project」混為一談去做其他推論。

> 註：`merge()` 判斷優先序（spec 3.4「無法解析 → unknown」）：只要 `claims` 中有任何一個 `rule == "resolution_error"`，一律回傳 `status="unknown"`，優先於「多個 claim 都有 project_id 且彼此一致」的 `resolved`、也優先於「id 互相衝突」的 `conflict`——resolution_error 代表「有一部分證據根本沒辦法取得」，不能讓其他剛好湊出一致 id 的 claim（例如一個 alias）把這個不確定性直接投票蓋過去，這正是先前「fail-open」的成因。`conflict` 與 `resolution_error` 都已經對應到 `PolicyResolver` 的 `ownership_cap` manual-only，所以「resolution_error 優先於 conflict、一律收斂成 unknown」不會漏掉任何有效政策訊號，只是在兩種同樣被 cap 的結果裡選保守的一種，讓優先序維持單一規則，不需要再對「是否有 error」╳「id 一致或衝突」做二維判斷表。`session_context()` 現在也把 alias 比對（`claude_slug(d)` 查表）移進與 `directory_project_id()` 同一個 `try` 區塊、並直接用已經 strict 解析過的路徑算 slug（不再呼叫 `ancestor_slugs(cwd)`，避免在 fail-closed 邊界外又重新、非 strict 地 resolve 一次 cwd）；`ancestor_slugs()` 本身仍是 `ownership/slug.py` 的公開函式，供其他呼叫端使用，只是 `session_context()` 不再呼叫它。

> 註：`tests/conftest.py` 的 git 輔助函式以 pytest fixture（`gitutil`）的形式暴露，而不是讓各測試檔案直接 `from tests.conftest import ...`——專案未建立 `tests/__init__.py`（見 Task 0 的註），plain cross-module import 在 rootless pytest 收集下不可靠；fixture 是 pytest 官方建議的共用測試邏輯方式，語意與「共用 helper」相同。

- [ ] **Step 1: Write the failing test（`claude_slug`／`ancestor_slugs`）**

```python
# tests/ownership/test_slug.py
from pathlib import Path

from agent_context.ownership.slug import ancestor_slugs, claude_slug


def test_claude_slug_replaces_slashes_and_underscores():
    assert claude_slug(Path("/Users/eason_tseng/playground")) == "-Users-eason-tseng-playground"


def test_claude_slug_keeps_alphanumerics_and_hyphens():
    assert claude_slug(Path("/a/b-c/D9")) == "-a-b-c-D9"


def test_ancestor_slugs_orders_from_near_to_far_and_excludes_root():
    slugs = ancestor_slugs(Path("/Users/eason_tseng/playground/asurada"))
    assert slugs == (
        "-Users-eason-tseng-playground-asurada",
        "-Users-eason-tseng-playground",
        "-Users-eason-tseng",
        "-Users",
    )


def test_ancestor_slugs_only_does_forward_exact_matching_no_suffix_matching():
    slugs = ancestor_slugs(Path("/Users/eason_tseng/playground/asurada-worker"))
    assert "-Users-eason-tseng-playground-asurada" not in slugs
    assert slugs[0] == "-Users-eason-tseng-playground-asurada-worker"


def test_ancestor_slugs_resolves_a_symlinked_ancestor_component_consistently(tmp_path):
    # Reproduces the macOS /var -> /private/var shape locally instead of touching the real
    # filesystem: a path reached THROUGH a symlinked ancestor and the same logical location
    # already in resolved form must canonicalize to the identical slug chain.
    real_target = tmp_path / "private" / "var"
    real_target.mkdir(parents=True)
    logical_link = tmp_path / "var"
    logical_link.symlink_to(real_target)

    logical_cwd = logical_link / "project"
    real_cwd = real_target / "project"

    assert ancestor_slugs(logical_cwd) == ancestor_slugs(real_cwd)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/ownership/test_slug.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.ownership'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/ownership/__init__.py
"""Project ownership resolution: Claude slug ancestry and git repo identity (spec 3.4)."""
```

```python
# src/agent_context/ownership/slug.py
"""Claude Code project slug derivation (spec 2.1, 3.4). Forward-only, exact matching."""
from __future__ import annotations

import re
import stat
from pathlib import Path

_SLUG_INVALID_RE = re.compile(r"[^A-Za-z0-9-]")


def canonical_path(p: Path, *, strict: bool = False) -> Path:
    """The single, shared notion of "the real path" used by every path -> slug entry point
    (ancestor_slugs, build_slug_index, session_context, directory_project_id). A path reached
    through a symlink (e.g. macOS's /var, itself a symlink to /private/var) and the same path
    already in resolved form must converge to one identity — never index or hash both forms.

    `strict` defaults to False to match ancestor_slugs()'s tolerance for a path that
    doesn't (yet, or ever) fully exist — it resolves ancestor directories of an arbitrary
    cwd purely to derive slug STRINGS, with no claim that those directories are readable or
    even present. session_context() is NOT in that category despite also walking cwd's
    ancestors: it calls directory_project_id() for cwd and every ancestor (producing real
    dir:/repo: project identities, not just strings) and folds in alias matches — a wrong
    silently-swallowed identity there would corrupt ownership resolution, not just a slug
    string, so session_context() canonicalizes with strict=True (see its own docstring) and
    fails closed on OSError instead of inheriting this default. Pass `strict=True` wherever
    the caller needs a TRUSTWORTHY identity for an enumeration/indexing/ownership decision:
    Path.resolve()'s own default (`strict=False`) sets `ignored_error = OSError` internally
    (see posixpath.realpath) and silently swallows ANY OSError — including PermissionError,
    not just "path doesn't exist" — from the underlying lstat() of any path component,
    falling back to a best-effort (and possibly WRONG) resolved path instead of raising.
    `strict=True` raises that OSError instead, so callers like build_slug_index()/
    _descendant_dirs() can convert it into a visible SlugIndexError, and directory_project_id()
    callers (ProjectResolver's public methods) into a fail-closed "unknown"/global-only
    result, instead of indexing or attributing a path whose true identity was never
    actually confirmed.
    """
    return p.resolve(strict=strict)


def claude_slug(path: Path) -> str:
    return _SLUG_INVALID_RE.sub("-", str(path))


def ancestor_slugs(cwd: Path) -> tuple[str, ...]:
    current = canonical_path(cwd)
    result: list[str] = []
    path = current
    while path.parent != path:
        result.append(claude_slug(path))
        path = path.parent
    return tuple(result)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/ownership/test_slug.py -v`
Expected: PASS（5 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/ownership/__init__.py src/agent_context/ownership/slug.py tests/ownership/test_slug.py
git commit -m "Add Claude slug derivation and ancestor slug chain" -m "Implements forward-only exact slug matching per spec 3.4, with no reverse reconstruction or suffix matching."
```

- [ ] **Step 6: Write the failing test（`GitInfo`／`normalize_remote`／`git_info`，需要真實 git repo）**

先在 `tests/conftest.py` 新增 git 測試 fixture（附加在 Task 0 既有內容之後）：

```python
# tests/conftest.py（追加內容）
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

import pytest


def git_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Agent Context Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Agent Context Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    return env


def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=git_env(),
        capture_output=True, text=True, check=True,
    )


def init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    run_git(["init", "--initial-branch=main"], cwd=path)
    run_git(["commit", "--allow-empty", "-m", "init"], cwd=path)


def add_worktree(repo_path: Path, worktree_path: Path, branch: str) -> None:
    run_git(["worktree", "add", "-b", branch, str(worktree_path)], cwd=repo_path)


def set_remote(repo_path: Path, url: str) -> None:
    run_git(["remote", "add", "origin", url], cwd=repo_path)


@dataclass(frozen=True)
class GitTestHelpers:
    init_repo: Callable[[Path], None]
    add_worktree: Callable[[Path, Path, str], None]
    set_remote: Callable[[Path, str], None]


@pytest.fixture
def gitutil() -> GitTestHelpers:
    return GitTestHelpers(init_repo=init_git_repo, add_worktree=add_worktree, set_remote=set_remote)
```

```python
# tests/ownership/test_git.py
from pathlib import Path

import pytest

from agent_context.ownership.git import git_info, normalize_remote


def test_normalize_remote_strips_protocol_and_git_suffix():
    assert normalize_remote("https://github.com/acme/repo.git") == "github.com/acme/repo"


def test_normalize_remote_converts_scp_form():
    assert normalize_remote("git@github.com:acme/repo.git") == "github.com/acme/repo"


def test_normalize_remote_lowercases_host_only():
    assert normalize_remote("https://GitHub.com/Acme/Repo.git") == "github.com/Acme/Repo"


def test_normalize_remote_handles_ssh_scheme_with_user():
    assert normalize_remote("ssh://git@github.com/acme/repo.git") == "github.com/acme/repo"


def test_git_info_none_for_non_repo(tmp_path):
    non_repo = tmp_path / "not-a-repo"
    non_repo.mkdir()
    assert git_info(non_repo) is None


def test_git_info_for_main_checkout(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    info = git_info(repo)
    assert info is not None
    assert info.is_main_checkout is True
    assert info.toplevel == repo.resolve()
    assert info.remote is None


def test_git_info_for_worktree_is_not_main_checkout(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    main_info = git_info(repo)
    wt_info = git_info(worktree)
    assert wt_info is not None
    assert wt_info.is_main_checkout is False
    assert wt_info.common_dir == main_info.common_dir


def test_git_info_common_dir_correct_when_invoked_from_a_nested_dir_of_main_checkout(tmp_path, gitutil):
    # Regression test for the common_dir join bug: a relative `--git-common-dir` is
    # relative to the INVOCATION directory, not toplevel — invoking from two levels under
    # toplevel yields "../../.git". The old code joined against `toplevel` instead of the
    # invocation `path`, silently producing a wrong (and, once .resolve() became strict,
    # nonexistent) common_dir whenever git_info() was called on anything but toplevel
    # itself.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    nested = repo / "src" / "nested"
    nested.mkdir(parents=True)

    info = git_info(nested)

    assert info is not None
    assert info.toplevel == repo.resolve()
    assert info.common_dir == (repo / ".git").resolve()
    assert info.is_main_checkout is True


def test_git_info_common_dir_correct_when_invoked_from_a_nested_dir_inside_a_worktree(tmp_path, gitutil):
    # Companion to the main-checkout test above, for a worktree instead. Empirically (git
    # 2.55.0), `--git-common-dir` for a worktree is always reported as an ABSOLUTE path
    # regardless of invocation depth — so this specific scenario does not, in practice,
    # exercise the relative-join bug (the is_absolute() branch is taken either way) — but
    # it is still real, valuable coverage that a nested invocation inside a worktree
    # resolves to the correct common_dir (the MAIN checkout's .git, not the worktree's own
    # .git file) and the correct (worktree) toplevel.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    nested = worktree / "src" / "nested"
    nested.mkdir(parents=True)

    info = git_info(nested)

    assert info is not None
    assert info.toplevel == worktree.resolve()
    assert info.common_dir == (repo / ".git").resolve()
    assert info.is_main_checkout is False


def test_git_info_reads_remote_url(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    info = git_info(repo)
    assert info is not None
    assert info.remote == "https://github.com/acme/repo.git"


def test_git_info_propagates_oserror_from_dot_git_lstat(tmp_path, gitutil, monkeypatch):
    # dot_git.is_dir() is NOT used (see git_info()'s own comment): on Python 3.14 it
    # catches OSError internally and returns False, so a PermissionError while stat'ing
    # .git would silently misclassify a genuine main checkout as is_main_checkout=False —
    # discover_repos() uses that flag to decide which repo in a common_dir group is the
    # enumerable one, so a wrong False here would silently skip real files with no error.
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    dot_git = (repo / ".git").resolve()

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == dot_git:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        git_info(repo)


def test_git_info_propagates_oserror_from_toplevel_realpath_lstat(tmp_path, gitutil, monkeypatch):
    # Path.resolve()'s own default (strict=False) silently swallows a PermissionError from
    # the underlying os.lstat() of a path component (posixpath.realpath's
    # ignored_error = OSError) and returns a best-effort path instead of raising — this is
    # distinct from the dot_git.lstat() test above (a direct Path.lstat() call this module
    # already controls) and proves the toplevel/common_dir .resolve(strict=True) calls
    # actually propagate a real syscall-layer failure, not just a Path.resolve mock.
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        git_info(repo)
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/ownership/test_git.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.ownership.git'`

- [ ] **Step 8: Write minimal implementation**

```python
# src/agent_context/ownership/git.py
"""Git repo identity: toplevel, common-dir (for worktree grouping) and normalized remote (spec 3.3, 3.4)."""
from __future__ import annotations

import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SCP_RE = re.compile(r"^(?:[^@/]+@)?([^:/]+):(.+)$")
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^@/]+@)?([^/]+)/(.+)$")


def normalize_remote(url: str) -> str:
    url = url.strip()
    match = _URL_RE.match(url)
    if match:
        host, path = match.group(1), match.group(2)
    else:
        scp_match = _SCP_RE.match(url)
        if scp_match:
            host, path = scp_match.group(1), scp_match.group(2)
        elif "/" in url:
            host, _, path = url.partition("/")
        else:
            host, path = url, ""
    host = host.lower()
    path = path[: -len(".git")] if path.endswith(".git") else path
    path = path.strip("/")
    return f"{host}/{path}" if path else host


@dataclass(frozen=True)
class GitInfo:
    toplevel: Path
    common_dir: Path
    is_main_checkout: bool
    remote: str | None


def git_info(path: Path) -> GitInfo | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    lines = result.stdout.strip().split("\n")
    if len(lines) < 2:
        return None

    # strict=True on all three .resolve() calls in this function (here and below): git
    # already confirmed these paths exist (they came from `git rev-parse`), so this is
    # purely about not silently swallowing a PermissionError from an intermediate path
    # component — Path.resolve()'s non-strict default does exactly that (see
    # agent_context.ownership.slug.canonical_path()'s docstring for the underlying pathlib
    # behavior) and would return a best-effort, possibly wrong, toplevel/common_dir instead
    # of raising. Any OSError here propagates uncaught out of git_info(), to
    # discover_repos()'s existing whole-source-failure contract (no try/except wraps
    # git_info() calls there).
    toplevel = Path(lines[0]).resolve(strict=True)
    common_dir_raw = Path(lines[1])
    # A relative --git-common-dir is relative to the INVOCATION directory (`path`, the `-C`
    # argument above) — NOT to `toplevel` — e.g. invoking from a directory two levels under
    # toplevel yields "../../.git". Making .resolve() strict=True surfaced this: joining
    # against `toplevel` instead of `path` previously produced a nonexistent-but-silently-
    # accepted path (wrong common_dir, and therefore a wrong repo-local identity hash
    # whenever a document lives in a subdirectory of its repo), which strict=True now
    # correctly raises FileNotFoundError on instead of tolerating.
    common_dir = (common_dir_raw if common_dir_raw.is_absolute() else path / common_dir_raw).resolve(strict=True)

    dot_git = toplevel / ".git"
    # dot_git.is_dir() is deliberately NOT used: on Python 3.14 it catches OSError
    # internally and returns False, so a PermissionError while stat'ing .git would silently
    # misclassify a genuine main checkout as a non-main one — this function's caller
    # (discover_repos()) uses is_main_checkout to decide which repo in a common_dir group is
    # "the" enumerable checkout, so a wrong False here would silently skip real files with
    # no error, not just misreport a flag. FileNotFoundError (dot_git missing, e.g. a race)
    # falls back to is_main_checkout=False, same as the old is_dir()'s result for a missing
    # path; any other OSError propagates, matching discover_repos()'s whole-source-failure
    # contract for every other stat call in its enumeration path.
    try:
        dot_git_mode = dot_git.lstat().st_mode
    except FileNotFoundError:
        is_main_checkout = False
    else:
        is_main_checkout = stat.S_ISDIR(dot_git_mode) and dot_git.resolve(strict=True) == common_dir

    remote_result = subprocess.run(
        ["git", "-C", str(toplevel), "remote", "get-url", "origin"],
        capture_output=True, text=True,
    )
    remote = remote_result.stdout.strip() if remote_result.returncode == 0 and remote_result.stdout.strip() else None

    return GitInfo(toplevel=toplevel, common_dir=common_dir, is_main_checkout=is_main_checkout, remote=remote)
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/ownership/test_git.py -v`
Expected: PASS（8 passed）

- [ ] **Step 10: Commit**
```bash
git add tests/conftest.py src/agent_context/ownership/git.py tests/ownership/test_git.py
git commit -m "Add git repo identity resolution with worktree-aware common-dir grouping" -m "Adds normalize_remote() and git_info() per spec 3.3/3.4, plus a shared gitutil pytest fixture for building real repos and worktrees in tmp_path."
```

- [ ] **Step 11: Write the failing test（`SlugDirectoryIndex`／`build_slug_index`，追加到 `tests/ownership/test_slug.py`）**

```python
# tests/ownership/test_slug.py（追加內容）
from agent_context.config.models import ScanRoot
from agent_context.ownership.slug import SlugDirectoryIndex, build_slug_index


def test_build_slug_index_includes_scan_root_itself_and_descendants(tmp_path):
    (tmp_path / "proj-a").mkdir()
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert index.dirs_by_slug[claude_slug(tmp_path.resolve())] == (tmp_path.resolve(),)
    assert index.dirs_by_slug[claude_slug((tmp_path / "proj-a").resolve())] == ((tmp_path / "proj-a").resolve(),)


def test_build_slug_index_includes_ancestors_of_scan_root_excluding_filesystem_root(tmp_path):
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=nested, max_depth=0, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "a").resolve()) in index.dirs_by_slug
    assert claude_slug(tmp_path.resolve()) in index.dirs_by_slug
    assert claude_slug(Path("/")) not in index.dirs_by_slug


def test_build_slug_index_respects_max_depth(tmp_path):
    (tmp_path / "level1" / "level2").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=0, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "level1").resolve()) in index.dirs_by_slug
    assert claude_slug((tmp_path / "level1" / "level2").resolve()) not in index.dirs_by_slug


def test_build_slug_index_records_error_for_nested_unreadable_directory_instead_of_silently_dropping_it(tmp_path, monkeypatch):
    (tmp_path / "good").mkdir()
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    # "good" was still discovered — one bad subtree does not blank out the whole index —
    # but the failure under "blocked" must be visible, not silently absent from both
    # dirs_by_slug AND errors (which is what "swallowed" means here).
    assert claude_slug((tmp_path / "good").resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_nested_resolve_failure(tmp_path, monkeypatch):
    nested = tmp_path / "nested"
    nested.mkdir()
    blocked_entry = nested / "blocked"
    blocked_entry.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_blocked_entry_lstat(tmp_path, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify descendant entries, same
    # reasoning as safe_walk()/discover_repos(): on Python 3.14 both catch OSError
    # internally and return False, so a PermissionError from the underlying lstat() while
    # classifying "blocked" would, under the old boolean-query code, be silently absorbed
    # as "not a directory" and the entry would just vanish from the index with no error.
    (tmp_path / "good").mkdir()
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert claude_slug((tmp_path / "good").resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_root_level_resolve_failure_with_scan_root_id(tmp_path, monkeypatch):
    # canonical_path(scan_root.path) — the ROOT itself, not a nested descendant — used to
    # be called completely unguarded: an OSError there would crash build_slug_index()
    # (and therefore run_inventory()) entirely for every source, not just fail this one
    # scan_root's contribution. It must become a visible, scan_root_id-tagged error instead.
    blocked_root = tmp_path / "blocked-root"
    blocked_root.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_root:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    clean_root = tmp_path / "clean-root"
    clean_root.mkdir()
    scan_roots = [
        ScanRoot(scan_root_id="blocked", path=blocked_root, max_depth=5, exclude_dirs=(), follow_symlinks=False),
        ScanRoot(scan_root_id="clean", path=clean_root, max_depth=5, exclude_dirs=(), follow_symlinks=False),
    ]

    index = build_slug_index(scan_roots)

    # The blocked scan_root's failure must not prevent the clean one from being indexed.
    assert claude_slug(clean_root.resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "blocked"
    assert index.errors[0].path == blocked_root
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_propagates_oserror_from_nested_entry_realpath_lstat(tmp_path, monkeypatch):
    # Path.resolve()'s own default (strict=False) silently swallows a PermissionError from
    # the underlying os.lstat() of a path component (posixpath.realpath's
    # ignored_error = OSError) and returns a best-effort path instead of raising —
    # Path.resolve-patching tests (above) bypass this real behavior.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved, so a child directly
    # under tmp_path has the SAME raw and canonical path string — a patch keyed on that
    # string would also intercept the round-6 entry.lstat() classification call (a
    # different, already-unguarded call this test isn't meant to exercise), making the test
    # pass for the wrong reason. An explicit symlinked scan_root (mirroring macOS's real
    # /tmp -> /private/tmp shape) reconstructs a genuine raw-vs-canonical discrepancy:
    # entries are enumerated through `link` (raw path), but canonical_path(entry,
    # strict=True)'s internal realpath only reaches the blocked canonical path after
    # resolving the `link` -> `real_target` symlink.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_target)
    child = real_target / "child"
    child.mkdir()
    child_canonical = child.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(child_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    scan_root = ScanRoot(scan_root_id="pg", path=link, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert claude_slug(child_canonical) not in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_propagates_oserror_from_scan_root_realpath_lstat(tmp_path, monkeypatch):
    # Same reasoning as the nested-entry test above, but for the scan_root.path's OWN
    # canonicalization (build_slug_index's canonical_path(scan_root.path, strict=True)),
    # not a descendant entry.
    import os

    blocked_root = tmp_path / "blocked-root"
    blocked_root.mkdir()
    blocked_root_canonical = blocked_root.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(blocked_root_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    scan_root = ScanRoot(scan_root_id="blocked", path=blocked_root, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "blocked"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_skips_excluded_directory_names(tmp_path):
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=("node_modules",), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "node_modules").resolve()) not in index.dirs_by_slug


def test_build_slug_index_does_not_follow_symlinked_directories(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    # The symlink's own logical path must never be indexed — we skip it outright, we
    # never walk through it. (Asserting against link.resolve() here would be wrong: that
    # resolves to real_dir, which IS legitimately indexed on its own, independent of the
    # symlink's existence — that was the reviewer-caught bug in this test.)
    assert claude_slug(link) not in index.dirs_by_slug
    # The real target is indexed on its own merits, because it's a genuine directory
    # discovered directly during the walk.
    assert claude_slug(real_dir.resolve()) in index.dirs_by_slug
    assert real_dir.resolve() in index.dirs_by_slug[claude_slug(real_dir.resolve())]


def test_build_slug_index_groups_distinct_dirs_sharing_the_same_slug(tmp_path):
    (tmp_path / "a_b").mkdir()
    (tmp_path / "a-b").mkdir()
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    shared_slug = claude_slug((tmp_path / "a_b").resolve())
    assert shared_slug == claude_slug((tmp_path / "a-b").resolve())
    assert set(index.dirs_by_slug[shared_slug]) == {(tmp_path / "a_b").resolve(), (tmp_path / "a-b").resolve()}
```

- [ ] **Step 12: Run test to verify it fails**

Run: `.venv/bin/pytest tests/ownership/test_slug.py -v`
Expected: FAIL with `ImportError: cannot import name 'SlugDirectoryIndex' from 'agent_context.ownership.slug'`

- [ ] **Step 13: Write minimal implementation（追加到 `src/agent_context/ownership/slug.py`）**

```python
# src/agent_context/ownership/slug.py（追加內容，接在既有 claude_slug/ancestor_slugs 之後）
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_context.config.models import ScanRoot


@dataclass(frozen=True)
class SlugIndexError:
    scan_root_id: str
    path: Path
    message: str


@dataclass(frozen=True)
class SlugDirectoryIndex:
    dirs_by_slug: Mapping[str, tuple[Path, ...]]
    errors: tuple[SlugIndexError, ...] = ()


def _descendant_dirs(root_path: Path, max_depth: int, exclude_dirs: Sequence[str]) -> tuple[set[Path], list[tuple[Path, str]]]:
    # Unlike safe_walk() (which fails its WHOLE source on any nested enumeration error, per
    # spec 3.8), a single unreadable subdirectory here must not blank out the entire
    # cross-source slug index — scan_roots are merged together, so one bad directory under
    # one scan_root would otherwise erase ownership resolution for every OTHER directory
    # too. Instead, record the failure visibly (both iterdir() and lstat()/resolve() errors)
    # and keep walking the rest of the tree; build_slug_index() wraps these (path, message)
    # pairs into SlugIndexError with the owning scan_root_id, collected into
    # SlugDirectoryIndex.errors, which inventory surfaces at the report level.
    #
    # entry.is_symlink()/entry.is_dir() are deliberately NOT used here: on Python 3.14 both
    # catch OSError internally and return False, so a PermissionError on stat() while
    # classifying an entry would silently look identical to "this entry doesn't exist" or
    # "this isn't a directory" — the entry would just vanish from the index with no error.
    # entry.lstat() + stat.S_ISLNK/S_ISDIR classify from one explicit stat() call whose
    # OSError we control directly.
    found: set[Path] = set()
    errors: list[tuple[Path, str]] = []

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(current.iterdir())
        except OSError as exc:
            errors.append((current, str(exc)))
            return
        for entry in entries:
            if entry.name in exclude_dirs:
                continue
            try:
                st = entry.lstat()
            except FileNotFoundError:
                # Race: entry was listed by iterdir() but is gone by the time we stat it.
                # Not an enumeration failure — the entry simply no longer exists.
                continue
            except OSError as exc:
                errors.append((entry, str(exc)))
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            try:
                # strict=True: Path.resolve()'s own default silently swallows a
                # PermissionError (or any other OSError) from an intermediate path
                # component — see canonical_path()'s own docstring — which would index
                # this entry under a best-effort, possibly-wrong resolved identity instead
                # of surfacing the failure.
                resolved = canonical_path(entry, strict=True)
            except OSError as exc:
                errors.append((entry, str(exc)))
                continue
            found.add(resolved)
            _walk(entry, depth + 1)

    _walk(root_path, 0)
    return found, errors


def build_slug_index(scan_roots: Sequence[ScanRoot]) -> SlugDirectoryIndex:
    all_dirs: set[Path] = set()
    errors: list[SlugIndexError] = []
    for scan_root in scan_roots:
        try:
            # strict=True for the same reason as _descendant_dirs(): the non-strict default
            # would silently swallow a PermissionError walking up to scan_root.path and
            # return a best-effort (possibly wrong) resolved path instead of raising.
            root_path = canonical_path(scan_root.path, strict=True)
        except OSError as exc:
            # A scan_root.path that can't even be resolve()d (e.g. permission denied
            # walking up to it) would otherwise crash run_inventory() entirely for every
            # source, not just fail this one scan_root's contribution to the slug index.
            errors.append(SlugIndexError(scan_root_id=scan_root.scan_root_id, path=scan_root.path, message=str(exc)))
            continue
        # Reuses the same "append then step to parent, stop before root" walk as
        # ancestor_slugs() above, just over Path objects instead of slug strings.
        current = root_path
        while current.parent != current:
            all_dirs.add(current)
            current = current.parent
        descendants, descendant_errors = _descendant_dirs(scan_root.path, scan_root.max_depth, scan_root.exclude_dirs)
        all_dirs.update(descendants)
        errors.extend(
            SlugIndexError(scan_root_id=scan_root.scan_root_id, path=path, message=message)
            for path, message in descendant_errors
        )

    grouped: dict[str, list[Path]] = {}
    for d in all_dirs:
        grouped.setdefault(claude_slug(d), []).append(d)

    dirs_by_slug = {slug: tuple(sorted(set(dirs), key=str)) for slug, dirs in grouped.items()}
    return SlugDirectoryIndex(dirs_by_slug=dirs_by_slug, errors=tuple(errors))
```

- [ ] **Step 14: Run test to verify it passes**

Run: `.venv/bin/pytest tests/ownership/test_slug.py -v`
Expected: PASS（11 passed：5 個既有 + 6 個新增）

- [ ] **Step 15: Commit**
```bash
git add src/agent_context/ownership/slug.py tests/ownership/test_slug.py
git commit -m "Add forward-only slug-to-directory index for auto-memory ownership" -m "build_slug_index() scans configured roots (self, ancestors, bounded descendants) and groups by claude_slug(); never reverses a slug into a path, per the user's forward-match-only decision."
```

- [ ] **Step 16: Write the failing test（`ProjectResolver` 全面改寫：`OwnershipHint`、`directory_project_id`、forward-match `for_claude_slug`、`resolve_hints`）**

```python
# tests/ownership/test_resolver.py（整份改寫）
import hashlib
from pathlib import Path

from agent_context.config.models import Overrides
from agent_context.ownership.git import git_info
from agent_context.ownership.resolver import (
    OwnershipClaim,
    OwnershipHint,
    ProjectResolver,
    directory_project_id,
    repo_project_id,
)
from agent_context.ownership.slug import SlugDirectoryIndex, claude_slug


def _overrides(claude_slug_aliases=None, repo_identity_aliases=None):
    return Overrides(
        documents={},
        claude_slug_aliases=claude_slug_aliases or {},
        repo_identity_aliases=repo_identity_aliases or {},
    )


def test_for_claude_slug_resolves_to_the_single_matching_directory(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "resolved"
    assert result.project_id == directory_project_id(project_dir.resolve(), _overrides())


def test_for_claude_slug_orphan_slug_with_no_matching_directory_is_unknown():
    resolver = ProjectResolver(_overrides(), slug_index=SlugDirectoryIndex(dirs_by_slug={}))
    result = resolver.for_claude_slug("-Users-eason-tseng-playground-gone")
    assert result.status == "unknown"
    assert result.project_id is None


def test_for_claude_slug_alias_wins_even_when_no_directory_exists():
    resolver = ProjectResolver(
        _overrides(claude_slug_aliases={"-Users-eason-tseng-playground-moved": "asurada"}),
        slug_index=SlugDirectoryIndex(dirs_by_slug={}),
    )
    result = resolver.for_claude_slug("-Users-eason-tseng-playground-moved")
    assert result.status == "resolved"
    assert result.project_id == "asurada"


def test_for_claude_slug_two_directories_sharing_a_slug_is_conflict(tmp_path):
    dir_a = tmp_path / "a_b"
    dir_b = tmp_path / "a-b"
    dir_a.mkdir()
    dir_b.mkdir()
    shared_slug = claude_slug(dir_a.resolve())
    assert shared_slug == claude_slug(dir_b.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={shared_slug: (dir_a.resolve(), dir_b.resolve())})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    result = resolver.for_claude_slug(shared_slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 2


def test_for_claude_slug_alias_and_single_matching_dir_agree_is_resolved(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    expected_id = directory_project_id(project_dir.resolve(), _overrides())
    # The alias intentionally points at the SAME project_id the forward match would produce.
    overrides = _overrides(claude_slug_aliases={slug: expected_id})
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "resolved"
    assert result.project_id == expected_id
    assert len(result.claims) == 2


def test_for_claude_slug_alias_and_single_matching_dir_disagree_is_conflict(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    overrides = _overrides(claude_slug_aliases={slug: "some-other-project"})
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 2


def test_for_claude_slug_alias_with_multiple_dirs_is_conflict_regardless(tmp_path):
    dir_a = tmp_path / "a_b"
    dir_b = tmp_path / "a-b"
    dir_a.mkdir()
    dir_b.mkdir()
    shared_slug = claude_slug(dir_a.resolve())
    # Even though the alias happens to match ONE of the two directories' project id, the
    # other directory's forward-match evidence still disagrees, so this must stay a conflict.
    alias_target = directory_project_id(dir_a.resolve(), _overrides())
    overrides = _overrides(claude_slug_aliases={shared_slug: alias_target})
    index = SlugDirectoryIndex(dirs_by_slug={shared_slug: (dir_a.resolve(), dir_b.resolve())})
    resolver = ProjectResolver(overrides, slug_index=index)

    result = resolver.for_claude_slug(shared_slug)

    assert result.status == "conflict"
    assert result.project_id is None
    assert len(result.claims) == 3


def test_for_path_unknown_when_not_a_git_repo(tmp_path):
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(tmp_path)
    assert result.status == "unknown"
    assert result.project_id is None


def test_for_path_resolves_hashed_repo_local_id_without_remote(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(repo)
    assert result.status == "resolved"
    assert result.project_id is not None
    assert result.project_id.startswith("repo-local:")
    assert "/" not in result.project_id.removeprefix("repo-local:")


def test_for_path_resolves_repo_id_from_remote(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    resolver = ProjectResolver(_overrides())
    result = resolver.for_path(repo)
    assert result.project_id == "repo:github.com/acme/repo"


def test_for_path_uses_repo_identity_alias(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    resolver = ProjectResolver(_overrides(repo_identity_aliases={"github.com/acme/repo": "acme-canonical"}))
    result = resolver.for_path(repo)
    assert result.project_id == "acme-canonical"


def test_repo_project_id_without_remote_is_a_sha256_hash_not_a_path(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    info = git_info(repo)
    project_id = repo_project_id(info, _overrides())
    expected_digest = hashlib.sha256(str(info.common_dir).encode("utf-8")).hexdigest()[:16]
    assert project_id == f"repo-local:{expected_digest}"
    assert str(info.common_dir) not in project_id


def test_directory_project_id_uses_git_identity_inside_a_repo(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    project_id = directory_project_id(repo, _overrides())
    assert project_id == "repo:github.com/acme/repo"


def test_directory_project_id_hashes_plain_directories(tmp_path):
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    project_id = directory_project_id(plain_dir, _overrides())
    expected_digest = hashlib.sha256(str(plain_dir.resolve()).encode("utf-8")).hexdigest()[:16]
    assert project_id == f"dir:{expected_digest}"


def test_for_repo_identity_without_alias_uses_repo_prefixed_id():
    resolver = ProjectResolver(_overrides())
    result = resolver.for_repo_identity("github.com/acme/repo")
    assert result.status == "resolved"
    assert result.project_id == "repo:github.com/acme/repo"


def test_for_repo_identity_does_not_double_prefix_repo_local_identity():
    resolver = ProjectResolver(_overrides())
    result = resolver.for_repo_identity("repo-local:abcdef0123456789")
    assert result.status == "resolved"
    assert result.project_id == "repo-local:abcdef0123456789"


def test_for_repo_identity_with_alias_resolves_to_alias():
    resolver = ProjectResolver(_overrides(repo_identity_aliases={"github.com/acme/repo": "acme-canonical"}))
    result = resolver.for_repo_identity("github.com/acme/repo")
    assert result.status == "resolved"
    assert result.project_id == "acme-canonical"


def test_several_repo_identities_converging_to_the_same_project_id_is_allowed():
    overrides = _overrides(
        repo_identity_aliases={
            "github.com/acme/repo-a": "monorepo",
            "github.com/acme/repo-b": "monorepo",
        }
    )
    resolver = ProjectResolver(overrides)
    result_a = resolver.for_repo_identity("github.com/acme/repo-a")
    result_b = resolver.for_repo_identity("github.com/acme/repo-b")
    assert result_a.status == "resolved"
    assert result_b.status == "resolved"
    assert result_a.project_id == result_b.project_id == "monorepo"


def test_merge_resolves_when_all_claims_agree():
    resolver = ProjectResolver(_overrides())
    claims = (
        OwnershipClaim(rule="a", project_id="asurada", evidence="x"),
        OwnershipClaim(rule="b", project_id="asurada", evidence="y"),
    )
    result = resolver.merge(claims)
    assert result.status == "resolved"
    assert result.project_id == "asurada"


def test_merge_conflict_when_claims_disagree():
    resolver = ProjectResolver(_overrides())
    claims = (
        OwnershipClaim(rule="a", project_id="asurada", evidence="x"),
        OwnershipClaim(rule="b", project_id="other-project", evidence="y"),
    )
    result = resolver.merge(claims)
    assert result.status == "conflict"
    assert result.project_id is None


def test_merge_unknown_when_all_claims_are_none():
    resolver = ProjectResolver(_overrides())
    claims = (OwnershipClaim(rule="a", project_id=None, evidence="x"),)
    result = resolver.merge(claims)
    assert result.status == "unknown"
    assert result.project_id is None


def test_resolve_hints_returns_none_for_empty_hints():
    resolver = ProjectResolver(_overrides())
    assert resolver.resolve_hints(()) is None


def test_resolve_hints_dispatches_path_hint_through_for_path(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    resolver = ProjectResolver(_overrides())
    hint = OwnershipHint(kind="path", value=str(repo), evidence="header cwd")
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.status == "resolved"
    assert result.project_id == "repo:github.com/acme/repo"


def test_resolve_hints_dispatches_repo_identity_hint():
    resolver = ProjectResolver(_overrides(repo_identity_aliases={"github.com/acme/repo": "acme-canonical"}))
    hint = OwnershipHint(kind="repo_identity", value="github.com/acme/repo", evidence="github.com/acme/repo")
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.project_id == "acme-canonical"


def test_resolve_hints_dispatches_claude_slug_hint(tmp_path):
    project_dir = tmp_path / "asurada"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_dir.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)
    hint = OwnershipHint(kind="claude_slug", value=slug, evidence=slug)
    result = resolver.resolve_hints((hint,))
    assert result is not None
    assert result.status == "resolved"
    assert result.project_id == directory_project_id(project_dir.resolve(), _overrides())


def test_session_context_includes_ancestor_dir_ids_and_matches_a_slug_anchored_directory(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    sub_dir = repo / "src"
    sub_dir.mkdir()
    resolver = ProjectResolver(_overrides())

    context = resolver.session_context(sub_dir)

    assert context.trusted is True
    assert context.error is None
    assert directory_project_id(repo, _overrides()) in context.project_ids


def test_session_context_includes_slug_alias_target(tmp_path):
    cwd = tmp_path / "playground" / "asurada"
    cwd.mkdir(parents=True)
    slug = claude_slug(cwd.resolve())
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "asurada"}))

    context = resolver.session_context(cwd)

    assert context.trusted is True
    assert "asurada" in context.project_ids


def test_session_context_for_unrelated_cwd_excludes_other_projects_id(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    unrelated_cwd = tmp_path / "playground" / "unrelated-project"
    unrelated_cwd.mkdir(parents=True)
    resolver = ProjectResolver(_overrides())

    context = resolver.session_context(unrelated_cwd)

    assert context.trusted is True
    assert directory_project_id(repo, _overrides()) not in context.project_ids


def test_memory_slug_dir_as_git_repo_matches_cwd_in_a_subdirectory(tmp_path, gitutil):
    repo = tmp_path / "playground" / "asurada"
    gitutil.init_repo(repo)
    sub_dir = repo / "src" / "nested"
    sub_dir.mkdir(parents=True)
    slug = claude_slug(repo.resolve())
    index = SlugDirectoryIndex(dirs_by_slug={slug: (repo.resolve(),)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    memory_ownership = resolver.for_claude_slug(slug)
    session = resolver.session_context(sub_dir)

    assert memory_ownership.status == "resolved"
    assert session.trusted is True
    assert memory_ownership.project_id in session.project_ids


def test_session_context_fails_closed_when_cwd_canonical_lstat_denied(tmp_path, monkeypatch):
    # pytest's tmp_path is already fully symlink-resolved, so a cwd placed directly under
    # it has the SAME raw and canonical path string — a patch keyed on that string could
    # also intercept an unrelated, already-unguarded call. An explicit symlinked ancestor
    # (mirroring macOS's real /tmp -> /private/tmp shape) reconstructs a genuine
    # raw(cwd_raw)-vs-canonical(cwd_real) discrepancy: _self_and_ancestor_dirs(cwd_raw)'s
    # strict canonical_path() only reaches the blocked canonical path after resolving the
    # `link` -> `real` symlink, matching the reviewer's probe exactly.
    import os

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    cwd_real = real / "project"
    cwd_real.mkdir()
    canonical = cwd_real.resolve()
    slug = claude_slug(canonical)
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "expected-project"}))

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    context = resolver.session_context(link / "project")

    assert context.trusted is False
    assert context.project_ids == frozenset()
    assert context.error is not None
    assert "expected-project" not in context.project_ids


def test_for_path_returns_unknown_with_resolution_error_claim_when_git_toplevel_lstat_denied(tmp_path, gitutil, monkeypatch):
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()
    resolver = ProjectResolver(_overrides())

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_path(repo)

    assert result.status == "unknown"
    assert result.project_id is None
    assert len(result.claims) == 1
    assert result.claims[0].rule == "resolution_error"


def test_for_claude_slug_returns_unknown_when_the_single_indexed_dir_becomes_unreadable(tmp_path, monkeypatch):
    import os

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_canonical,)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_for_claude_slug_resolution_error_takes_precedence_over_a_resolved_alias(tmp_path, monkeypatch):
    # The fail-open bug this guards: merge() used to only look at claims WITH a project_id,
    # so a resolution_error claim (project_id=None) never voted — the alias claim alone
    # would win and the whole call would look "resolved", hiding that the forward-match
    # directory's identity could never actually be confirmed.
    import os

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)
    index = SlugDirectoryIndex(dirs_by_slug={slug: (project_canonical,)})
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "alias-project"}), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "claude_slug_alias" and c.project_id == "alias-project" for c in result.claims)
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_for_claude_slug_resolution_error_takes_precedence_when_one_of_two_matching_dirs_fails(tmp_path, monkeypatch):
    # Same precedence rule, but the competing valid claim is another matching directory
    # (not an alias) — merge() must not let the directory that DID resolve outvote the
    # sibling that didn't.
    import os

    ok_dir = tmp_path / "ok"
    ok_dir.mkdir()
    error_dir = tmp_path / "error"
    error_dir.mkdir()
    ok_canonical = ok_dir.resolve()
    error_canonical = error_dir.resolve()
    slug = "shared-slug"
    index = SlugDirectoryIndex(dirs_by_slug={slug: (ok_canonical, error_canonical)})
    resolver = ProjectResolver(_overrides(), slug_index=index)

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(error_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = resolver.for_claude_slug(slug)

    assert result.status == "unknown"
    assert result.project_id is None
    assert any(c.rule == "claude_slug_forward_match" for c in result.claims)
    assert any(c.rule == "resolution_error" for c in result.claims)


def test_resolve_hints_resolution_error_from_path_hint_takes_precedence_over_a_resolved_repo_identity_hint(tmp_path, gitutil, monkeypatch):
    # repo must be a REAL git checkout: for_path() on a non-repo directory returns
    # "unknown" with NO claims at all (not a resolution_error claim), since git_info()
    # returns None via the subprocess "not a git repository" path long before ever reaching
    # the .resolve(strict=True) calls this test means to block.
    import os

    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    repo_canonical = repo.resolve()
    resolver = ProjectResolver(_overrides())

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    hints = (
        OwnershipHint(kind="path", value=str(repo), evidence="path hint"),
        OwnershipHint(kind="repo_identity", value="repo-local:deadbeefdeadbeef", evidence="repo identity hint"),
    )
    result = resolver.resolve_hints(hints)

    assert result is not None
    assert result.status == "unknown"
    assert result.project_id is None


def test_session_context_alias_lookup_does_not_perform_a_further_filesystem_resolve(tmp_path, monkeypatch):
    # Regression test for the "alias re-resolved outside the fail-closed boundary" bug:
    # canonicalizing cwd (inside _self_and_ancestor_dirs) and directory_project_id()'s own
    # re-resolution of that SAME already-canonical path are the only two filesystem touches
    # for this target — the alias lookup (claude_slug(d) on the already-resolved `d`) must
    # never trigger a THIRD, separate resolve. A symlinked ancestor is needed (pytest's
    # tmp_path is already fully resolved) so the canonical form is distinguishable from the
    # raw cwd_raw path passed in.
    import os

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    cwd_real = real_dir / "project"
    cwd_real.mkdir()
    cwd_raw = link / "project"
    canonical = cwd_real.resolve()
    slug = claude_slug(canonical)
    resolver = ProjectResolver(_overrides(claude_slug_aliases={slug: "alias-project"}))

    real_lstat = os.lstat
    hits = {"count": 0}

    def _counting_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(canonical):
            hits["count"] += 1
            if hits["count"] >= 3:
                raise PermissionError("simulated permission error on the 3rd touch")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _counting_lstat)
    context = resolver.session_context(cwd_raw)

    assert hits["count"] <= 2
    assert context.trusted is True
    assert context.error is None
    assert "alias-project" in context.project_ids


def test_session_context_fails_closed_when_a_later_ancestor_project_id_lookup_fails(tmp_path, monkeypatch):
    # The previous version of this test injected the fault directly into
    # canonical_path(cwd, strict=True)'s own lstat walk — before ANY directory_project_id()
    # call happens — so it never actually proved "partial context accumulated, then the
    # NEXT ancestor's lookup fails -> everything cleared"; it only proved cwd's own
    # canonicalization fails closed, which a buggy per-ancestor-catch implementation would
    # also pass. This version injects at the directory_project_id() call boundary itself:
    # the nearest dir (cwd) succeeds, the next ancestor raises, and the whole context must
    # still collapse to empty/untrusted — not a partial set containing the first result.
    import agent_context.ownership.resolver as resolver_module

    cwd = tmp_path / "a" / "b"
    cwd.mkdir(parents=True)
    resolver = ProjectResolver(_overrides())

    real_directory_project_id = resolver_module.directory_project_id
    calls: list[Path] = []

    def _flaky_directory_project_id(d, overrides):
        calls.append(d)
        if len(calls) == 1:
            return real_directory_project_id(d, overrides)
        raise OSError("simulated ancestor resolution failure")

    monkeypatch.setattr(resolver_module, "directory_project_id", _flaky_directory_project_id)
    context = resolver.session_context(cwd)

    assert len(calls) >= 2
    assert context.trusted is False
    assert context.project_ids == frozenset()
    assert context.error is not None
```

- [ ] **Step 17: Run test to verify it fails**

Run: `.venv/bin/pytest tests/ownership/test_resolver.py -v`
Expected: FAIL with `ImportError: cannot import name 'OwnershipHint' from 'agent_context.ownership.resolver'`

- [ ] **Step 18: Write minimal implementation**

```python
# src/agent_context/ownership/resolver.py
"""Combine ownership hints/claims from adapters into a resolved, unknown or conflicting project id (spec 3.4).

Hint resolution (for_claude_slug, for_path, for_repo_identity, resolve_hints) may do I/O
(git_info, directory_project_id) and is only ever called by an orchestrator (Task 11's
inventory, later Plan 2's reconcile) *after* an adapter's parse() has already returned —
never from inside parse() itself, which must stay a pure function.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.config.models import Overrides
from agent_context.ownership.git import GitInfo, git_info, normalize_remote
from agent_context.ownership.slug import SlugDirectoryIndex, canonical_path, claude_slug


@dataclass(frozen=True)
class OwnershipClaim:
    rule: str
    project_id: str | None
    evidence: str


@dataclass(frozen=True)
class OwnershipHint:
    kind: Literal["claude_slug", "path", "repo_identity"]
    value: str
    evidence: str


@dataclass(frozen=True)
class OwnershipResult:
    status: Literal["resolved", "unknown", "conflict"]
    project_id: str | None
    claims: tuple[OwnershipClaim, ...]


@dataclass(frozen=True)
class SessionContext:
    # trusted=False means project_ids is ALWAYS frozenset() — never a partial set. Spec
    # 3.4 ("cannot resolve → unknown") / spec 7.5 ("no trustworthy project context → search
    # global only") require a caller to treat "some ancestors resolved, one didn't" exactly
    # like "none resolved" — a partial set would look like a complete, trustworthy answer
    # and silently narrow a search that should have stayed global.
    project_ids: frozenset[str]
    trusted: bool
    error: str | None


def repo_project_id(info: GitInfo, overrides: Overrides) -> str:
    if info.remote:
        normalized = normalize_remote(info.remote)
        alias = overrides.repo_identity_aliases.get(normalized)
        return alias if alias is not None else f"repo:{normalized}"
    digest = hashlib.sha256(str(info.common_dir).encode("utf-8")).hexdigest()[:16]
    return f"repo-local:{digest}"


def directory_project_id(d: Path, overrides: Overrides) -> str:
    # strict=True: ownership identity must be TRUSTWORTHY, not a best-effort guess — a
    # PermissionError on an intermediate path component must never silently produce a
    # (possibly wrong) "dir:<hash>" identity. May raise OSError; every public
    # ProjectResolver method that calls this (directly or via git_info) now catches it and
    # converts it into a fail-closed "unknown" OwnershipResult / global-only SessionContext
    # (spec 3.4 / 7.5) — see for_path(), for_claude_slug(), session_context() below.
    # discover_repos() is the one caller that does NOT go through ProjectResolver (it calls
    # git_info() directly) and keeps propagating, per its own whole-source-failure contract.
    #
    # Resolve once and use the SAME resolved path for both the git-identity branch and the
    # hash fallback — the two must never see different (raw vs resolved) forms of `d`.
    resolved = canonical_path(d, strict=True)
    info = git_info(resolved)
    if info is not None:
        return repo_project_id(info, overrides)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    return f"dir:{digest}"


def _self_and_ancestor_dirs(path: Path) -> list[Path]:
    # strict=True — see directory_project_id()'s docstring; session_context() (the only
    # caller) catches OSError here and treats it identically to a failure resolving any
    # individual ancestor's project id: fail closed to SessionContext(trusted=False).
    current = canonical_path(path, strict=True)
    result: list[Path] = []
    while current.parent != current:
        result.append(current)
        current = current.parent
    return result


class ProjectResolver:
    def __init__(self, overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> None:
        self._overrides = overrides
        self._slug_index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})

    def for_claude_slug(self, slug: str) -> OwnershipResult:
        # An alias must not silently override forward evidence: gather every applicable
        # claim (the alias, if any, plus one claim per matching directory) and let merge()
        # decide. This gives exactly the required behavior without special-casing it:
        #   - alias only (no directory)        -> 1 claim  -> resolved
        #   - alias + 1 matching dir, agree     -> 2 claims, 1 distinct id -> resolved
        #   - alias + 1 matching dir, disagree  -> 2 claims, 2 distinct ids -> conflict
        #   - 0 or >=2 matching dirs, no alias  -> unknown / conflict (unchanged)
        #   - alias + >=2 matching dirs         -> conflict regardless (dirs disagree with
        #     each other even if one happens to agree with the alias)
        claims: list[OwnershipClaim] = []
        alias = self._overrides.claude_slug_aliases.get(slug)
        if alias is not None:
            claims.append(OwnershipClaim(rule="claude_slug_alias", project_id=alias, evidence=slug))
        for d in self._slug_index.dirs_by_slug.get(slug, ()):
            # directory_project_id() is strict and may raise OSError — e.g. the race where
            # an indexed directory disappears or becomes unreadable between build_slug_index()
            # and this call. A resolution_error claim (project_id=None) is visible in the
            # result but never VOTES in merge()'s project_id computation, so one bad
            # directory degrades this claim to "no evidence" instead of crashing the whole
            # resolution — any OTHER valid claim (the alias, or another matching directory)
            # still resolves normally.
            try:
                project_id = directory_project_id(d, self._overrides)
            except OSError as exc:
                claims.append(OwnershipClaim(rule="resolution_error", project_id=None, evidence=str(exc)))
                continue
            claims.append(
                OwnershipClaim(rule="claude_slug_forward_match", project_id=project_id, evidence=f"forward slug match: {d}")
            )
        return self.merge(claims)

    def for_path(self, path: Path) -> OwnershipResult:
        try:
            if not path.exists():
                return OwnershipResult(status="unknown", project_id=None, claims=())
            info = git_info(path)
        except OSError as exc:
            # Fail closed (spec 3.4 "cannot resolve → unknown"): git_info()'s now-strict
            # .resolve() calls may raise here. A visible resolution_error claim, not a
            # crash — this result still flows through resolve_hints()/_accumulate_inventory
            # as an ordinary "unknown" ownership outcome.
            return OwnershipResult(
                status="unknown", project_id=None,
                claims=(OwnershipClaim(rule="resolution_error", project_id=None, evidence=str(exc)),),
            )
        if info is None:
            return OwnershipResult(status="unknown", project_id=None, claims=())
        project_id = repo_project_id(info, self._overrides)
        claim = OwnershipClaim(rule="git_repo", project_id=project_id, evidence=str(info.common_dir))
        return OwnershipResult(status="resolved", project_id=project_id, claims=(claim,))

    def for_repo_identity(self, repo_identity: str) -> OwnershipResult:
        if repo_identity.startswith("repo-local:"):
            # Already the final, canonical form produced by discover_repos()/repo_project_id()
            # for a no-remote repo — must not be wrapped in another "repo:" prefix, and
            # repo_identity_aliases keys are normalized remotes, not repo-local hashes, so no
            # alias lookup applies here.
            project_id = repo_identity
        else:
            alias = self._overrides.repo_identity_aliases.get(repo_identity)
            project_id = alias if alias is not None else f"repo:{repo_identity}"
        claim = OwnershipClaim(rule="repo_identity", project_id=project_id, evidence=repo_identity)
        return OwnershipResult(status="resolved", project_id=project_id, claims=(claim,))

    def resolve_hints(self, hints: Sequence[OwnershipHint]) -> OwnershipResult | None:
        if not hints:
            return None
        claims: list[OwnershipClaim] = []
        for hint in hints:
            if hint.kind == "claude_slug":
                claims.extend(self.for_claude_slug(hint.value).claims)
            elif hint.kind == "path":
                claims.extend(self.for_path(Path(hint.value)).claims)
            elif hint.kind == "repo_identity":
                claims.extend(self.for_repo_identity(hint.value).claims)
        return self.merge(claims)

    def merge(self, claims: Sequence[OwnershipClaim]) -> OwnershipResult:
        # Precedence (spec 3.4 "cannot resolve → unknown"): a "resolution_error" claim means
        # some evidence couldn't even be gathered — the claims that DID resolve are not
        # trustworthy enough to let that error be silently outvoted (that was exactly the
        # fail-open bug: an alias or another matching directory would win over a sibling
        # directory whose identity couldn't be confirmed). resolution_error -> unknown
        # takes precedence over EVERYTHING else, including a would-be conflict among the
        # OTHER claims: "two different ids disagree" and "one id might be wrong because a
        # sibling couldn't be checked" both already map to the SAME effective policy
        # (PolicyResolver's ownership_cap applies manual-only for both unknown and
        # conflict), so collapsing to unknown instead of conflict when resolution_error is
        # present loses no actionable signal — it's simply the more conservative of two
        # equally-capped outcomes, and keeps the rule a single, simple precedence check
        # instead of a 2D table of (error present?) x (ids agree/conflict?).
        if any(c.rule == "resolution_error" for c in claims):
            return OwnershipResult(status="unknown", project_id=None, claims=tuple(claims))
        project_ids = {c.project_id for c in claims if c.project_id is not None}
        if not project_ids:
            return OwnershipResult(status="unknown", project_id=None, claims=tuple(claims))
        if len(project_ids) > 1:
            return OwnershipResult(status="conflict", project_id=None, claims=tuple(claims))
        (project_id,) = project_ids
        return OwnershipResult(status="resolved", project_id=project_id, claims=tuple(claims))

    def session_context(self, cwd: Path) -> SessionContext:
        try:
            # Canonicalize cwd ONCE (strict, inside _self_and_ancestor_dirs) and derive
            # BOTH project ids and slug strings from that SAME verified list — never touch
            # the filesystem again afterward. The previous version built `context` inside
            # this try block but then called ancestor_slugs(cwd) OUTSIDE it for the alias
            # lookup, which re-resolves cwd non-strictly from scratch — a second,
            # unprotected resolution that could silently swallow a PermissionError and
            # still add an alias even though the (supposedly fail-closed) context was
            # otherwise untrustworthy. claude_slug() itself is pure (regex on a string, no
            # I/O), so computing it from each already-canonicalized `d` is free.
            dirs = _self_and_ancestor_dirs(cwd)
            project_ids = {directory_project_id(d, self._overrides) for d in dirs}
            for d in dirs:
                alias = self._overrides.claude_slug_aliases.get(claude_slug(d))
                if alias is not None:
                    project_ids.add(alias)
        except OSError as exc:
            # Fail closed, per spec 3.4 / 7.5 — see SessionContext's docstring. Deliberately
            # NOT a partial set: if cwd itself or ANY ancestor (including the alias lookup,
            # now inside this same boundary) can't be resolved, the whole context is
            # untrustworthy, not just the one broken link in the chain.
            return SessionContext(project_ids=frozenset(), trusted=False, error=str(exc))
        return SessionContext(project_ids=frozenset(project_ids), trusted=True, error=None)
```

> 註：`for_path()` 對非 git 目錄維持回傳 `status="unknown"`（不像 `directory_project_id()` 會退回 hash）。使用者的修訂指示只明確要求改寫 `for_claude_slug`／`session_context`／`repo_project_id` 並新增 `directory_project_id`，未提及改變 `for_path()` 既有行為，依「只改必須改的地方」原則保留不動；`resolve_hints()` 的 `kind="path"` 分支因此對非 git 的 `cwd` 一律回傳 `unknown`（不產生 claim）。

- [ ] **Step 19: Run test to verify it passes**

Run: `.venv/bin/pytest tests/ownership/test_resolver.py -v`
Expected: PASS（29 passed）

- [ ] **Step 20: Commit**
```bash
git add src/agent_context/ownership/resolver.py tests/ownership/test_resolver.py
git commit -m "Rework ProjectResolver to forward-match auto-memory slugs against real directories" -m "Replaces the synthetic claude-slug: project id with directory_project_id() (git identity, else a content hash of the resolved path); adds OwnershipHint and resolve_hints() so parse() stays I/O-free while ownership resolution still happens post-parse."
```

- [ ] **Step 21: 真實資料驗證步驟（唯讀，不修改任何檔案）**

對 `~/.claude/projects/` 下的 slug 目錄名稱與對應的真實工作目錄，驗證 `claude_slug(d) == slug`。以下 3 組路徑已於本機確認同時存在（`ls ~/.claude/projects/` 可見對應 slug、且目錄本身存在）：

| 真實目錄 `d` | 預期 slug |
|---|---|
| `/Users/eason_tseng/playground` | `-Users-eason-tseng-playground` |
| `/Users/eason_tseng/playground/ai-agent-config` | `-Users-eason-tseng-playground-ai-agent-config` |
| `/Users/eason_tseng/playground/project/game-management-platform` | `-Users-eason-tseng-playground-project-game-management-platform` |

執行：
```bash
.venv/bin/python -c "
from pathlib import Path
from agent_context.ownership.slug import claude_slug

cases = [
    Path('/Users/eason_tseng/playground'),
    Path('/Users/eason_tseng/playground/ai-agent-config'),
    Path('/Users/eason_tseng/playground/project/game-management-platform'),
]
claude_projects = Path.home() / '.claude' / 'projects'
for d in cases:
    slug = claude_slug(d)
    on_disk = (claude_projects / slug).is_dir()
    print(f'{d} -> {slug} (exists under ~/.claude/projects: {on_disk})')
"
```

Expected output（三行皆為 `True`）：
```
/Users/eason_tseng/playground -> -Users-eason-tseng-playground (exists under ~/.claude/projects: True)
/Users/eason_tseng/playground/ai-agent-config -> -Users-eason-tseng-playground-ai-agent-config (exists under ~/.claude/projects: True)
/Users/eason_tseng/playground/project/game-management-platform -> -Users-eason-tseng-playground-project-game-management-platform (exists under ~/.claude/projects: True)
```

此步驟只讀 `~/.claude/projects/` 目錄與呼叫純函式，不寫入任何檔案。執行者需在 task 回報中貼上實際輸出，若任一行不是 `True` 即代表 `claude_slug()` 的字元替換規則與實際 Claude Code 行為不一致，需回頭檢查 Step 3 的實作，不得略過此落差。

---

### Task 6：`PolicyResolver`

**Files:**
- Create: `src/agent_context/metadata/resolver.py`
- Test: `tests/metadata/test_resolver.py`

**Interfaces:**
- Consumes: `Authority`, `Lifecycle`, `Scope`, `RetrievalPolicy`, `AUTHORITY_TRUST`, `RESTRICTIVENESS`, `MetadataLayer`, `least_trusted`, `most_restrictive`, `classify_enum_value` from `agent_context.metadata.enums`（Task 1）; `Frontmatter`, `QualityIssue`, `QualityKind` from `agent_context.metadata.frontmatter`（Task 2）; `DerivedSignal` from `agent_context.metadata.signals`（Task 3）; `SourceKindPolicy`, `StatusMapping`, `DocumentOverride` from `agent_context.config.models`（Task 4）; `OwnershipResult` from `agent_context.ownership.resolver`（Task 5）
- Produces:
  ```python
  @dataclass(frozen=True)
  class MetadataCandidates:
      frontmatter: Frontmatter
  @dataclass(frozen=True)
  class ResolveInput:
      source_kind: str
      root_is_canonical: bool
      candidates: MetadataCandidates
      override: DocumentOverride | None
      ownership: OwnershipResult | None
      signals: tuple[DerivedSignal, ...]
  @dataclass(frozen=True)
  class PolicyAdjustment:
      rule_id: str; reason: str; evidence: Mapping[str, Any]; before: RetrievalPolicy; after: RetrievalPolicy
  @dataclass(frozen=True)
  class ResolvedMetadata:
      authority: Authority; lifecycle: Lifecycle; scope: Scope
      configured_retrieval_policy: RetrievalPolicy; effective_retrieval_policy: RetrievalPolicy
      metadata_basis: Mapping[str, MetadataLayer]
      policy_adjustments: tuple[PolicyAdjustment, ...]
      review_state: str | None
      quality_issues: tuple[QualityIssue, ...]
  class PolicyResolver:
      def __init__(self, policies: Mapping[str, SourceKindPolicy]) -> None
      def resolve(self, inp: ResolveInput) -> ResolvedMetadata
  ```
  `MetadataCandidates`、`ResolveInput`、`ResolvedMetadata`、`PolicyResolver` 被 Task 7（`ParsedDocument.candidates`）、Task 8、Task 9、Task 10（各 adapter 產生 `MetadataCandidates`）與 Task 11（`inventory` 呼叫 `PolicyResolver.resolve()` 彙總 `effective_policy_counts`）直接消費。

> 註：skeleton 的 `SourceKindPolicy` 沒有 `default_lifecycle` 欄位，因此 lifecycle 維度的 `adapter_rule` 層固定為 `Lifecycle.UNKNOWN`（spec 2.5「語意無法確定時 lifecycle: unknown」的字面讀法），不是從 policy 取值。
>
> 註：`authority`、`scope`、`retrieval_policy` 三個維度的 frontmatter 層一律嘗試讀取 `fm.data.get("authority")`／`fm.data.get("scope")`／`fm.data.get("retrieval_policy")`，即使目前已知的 7 種來源實際上很少在 frontmatter 直接寫這些欄位；保留這個通用機制是 spec 2.3「原始檔中明確的 frontmatter」優先序的字面實作，而非臆測某來源會用到它。

- [ ] **Step 1: Write the failing test**

```python
# tests/metadata/test_resolver.py
from hypothesis import given, strategies as st

from agent_context.config.models import DocumentOverride, SourceKindPolicy
from agent_context.metadata.enums import (
    AUTHORITY_TRUST,
    RESTRICTIVENESS,
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    Scope,
)
from agent_context.metadata.frontmatter import Frontmatter, QualityIssue
from agent_context.metadata.resolver import (
    MetadataCandidates,
    PolicyResolver,
    ResolveInput,
)
from agent_context.metadata.signals import DerivedSignal, Evidence
from agent_context.ownership.resolver import OwnershipResult


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory",
        authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=(), exclude_globs=(),
        status_map={},
        max_file_bytes=1_000_000,
        chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _empty_frontmatter(data=None, issues=()):
    return Frontmatter(present=bool(data), data=data or {}, raw_lines=(), start_line=2 if data else 0, body="", body_start_line=3 if data else 1, issues=issues)


def _input(policy_kind="claude_auto_memory", fm_data=None, override=None, ownership=None, signals=(), root_is_canonical=False, issues=()):
    return ResolveInput(
        source_kind=policy_kind,
        root_is_canonical=root_is_canonical,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter(fm_data, issues)),
        override=override,
        ownership=ownership if ownership is not None else OwnershipResult(status="resolved", project_id="p", claims=()),
        signals=signals,
    )


def test_adapter_rule_layer_used_when_no_frontmatter_or_override():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input())
    assert resolved.authority == Authority.AUTO_MEMORY
    assert resolved.scope == Scope.PROJECT
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.lifecycle == Lifecycle.UNKNOWN
    assert resolved.metadata_basis["authority"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["scope"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.ADAPTER_RULE


def test_override_layer_wins_over_adapter_rule():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.OVERRIDE


def test_frontmatter_layer_wins_over_override_and_adapter_rule():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    resolved = resolver.resolve(_input(fm_data={"retrieval_policy": "auto-hint"}, override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.FRONTMATTER


def test_invalid_frontmatter_enum_value_falls_through_with_quality_issue():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"scope": "worldwide"}))
    assert resolved.scope == Scope.PROJECT  # fell through to adapter_rule default
    assert resolved.metadata_basis["scope"] == MetadataLayer.ADAPTER_RULE
    assert any(i.kind == "enum_invalid" and i.field == "scope" for i in resolved.quality_issues)


def test_authority_is_clamped_to_kind_ceiling():
    policy = _policy(authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=Authority.ARTIFACT, lifecycle=None, scope=None, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(fm_data={"authority": "approved"}, override=override))
    assert resolved.authority == Authority.ARTIFACT
    assert any(i.kind == "ceiling_clamped" and i.field == "authority" for i in resolved.quality_issues)


def test_approved_authority_on_non_canonical_root_downgrades_to_unknown():
    policy = _policy(authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(_input(policy_kind="approved_memory", root_is_canonical=False))
    assert resolved.authority == Authority.UNKNOWN
    assert any(i.kind == "ceiling_clamped" and i.field == "authority" for i in resolved.quality_issues)


def test_approved_authority_on_canonical_root_is_kept():
    policy = _policy(authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(_input(policy_kind="approved_memory", root_is_canonical=True))
    assert resolved.authority == Authority.APPROVED


def test_override_cannot_promote_project_scope_to_global():
    policy = _policy(default_scope=Scope.PROJECT)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=Scope.GLOBAL, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.scope == Scope.PROJECT
    assert any(i.kind == "ceiling_clamped" and i.field == "scope" for i in resolved.quality_issues)


def test_explicit_lifecycle_field_deprecated_is_treated_as_superseded():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"lifecycle": "deprecated"}))
    assert resolved.lifecycle == Lifecycle.SUPERSEDED
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.FRONTMATTER


def test_status_maps_to_lifecycle_via_status_map():
    from agent_context.config.models import StatusMapping

    status_map = {"superseded": StatusMapping(review_state=None, lifecycle=Lifecycle.SUPERSEDED)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "superseded"}))
    assert resolved.lifecycle == Lifecycle.SUPERSEDED


def test_status_produces_review_state_but_not_lifecycle_by_itself():
    from agent_context.config.models import StatusMapping

    status_map = {"approved": StatusMapping(review_state="approved", lifecycle=None)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "approved"}))
    assert resolved.review_state == "approved"
    assert resolved.lifecycle == Lifecycle.UNKNOWN


def test_superseded_lifecycle_caps_effective_policy_to_manual_only():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=Lifecycle.SUPERSEDED, scope=None, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "lifecycle_cap.superseded" in rule_ids


def test_ownership_conflict_on_project_scope_caps_effective_policy():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    ownership = OwnershipResult(status="conflict", project_id=None, claims=())
    resolved = resolver.resolve(_input(ownership=ownership))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.conflict" in rule_ids


def test_ownership_unknown_on_project_scope_caps_effective_policy():
    # Unknown ownership now covers both "adapter never claimed ownership" and the
    # orphan-slug case from Task 5 (claude_auto_memory slug with no matching directory
    # and no alias): ProjectResolver.resolve_hints() returns OwnershipResult(status="unknown", ...).
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    ownership = OwnershipResult(status="unknown", project_id=None, claims=())
    resolved = resolver.resolve(_input(ownership=ownership))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.unknown" in rule_ids


def test_project_scope_with_ownership_none_is_fail_closed_to_manual_only():
    # Distinct from the "unknown" status case above: this is ownership=None itself (the
    # orchestrator never attempted resolution at all), which must be treated exactly like
    # an explicit "unknown" status — fail closed, not "no cap applies". Built directly
    # (not via _input()), since that helper treats ownership=None as "use the default
    # resolved ownership" and cannot express "really pass None through".
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    inp = ResolveInput(
        source_kind="claude_auto_memory", root_is_canonical=False,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter()),
        override=None, ownership=None, signals=(),
    )
    resolved = resolver.resolve(inp)
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.unknown" in rule_ids


def test_unknown_policy_signal_does_not_downgrade_and_records_quality_issue():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    signal = DerivedSignal(signal="suspicious_marker", value="true", rule_version="v1", effect="policy", evidence=None)
    resolved = resolver.resolve(_input(signals=(signal,)))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    # Not whitelisted -> must NOT be capped down, unlike explicit_stale_marker.v1.
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert not any(a.rule_id == "suspicious_marker.v1" for a in resolved.policy_adjustments)
    assert any(
        issue.kind == "unknown_policy_signal" and "suspicious_marker.v1" in issue.detail
        for issue in resolved.quality_issues
    )


def test_global_scope_ignores_ownership_cap_even_when_ownership_is_none():
    # Built directly (not via _input()): that helper's ownership=None sentinel actually
    # means "use the default resolved ownership", which would silently defeat this test's
    # own premise of checking a genuinely None ownership.
    policy = _policy(default_scope=Scope.GLOBAL, authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    inp = ResolveInput(
        source_kind="approved_memory", root_is_canonical=True,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter()),
        override=None, ownership=None, signals=(),
    )
    resolved = resolver.resolve(inp)
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY
    assert not any(a.rule_id.startswith("ownership_cap") for a in resolved.policy_adjustments)


def test_matches_spec_example_stale_marker_caps_auto_hint_to_manual_only():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    signal = DerivedSignal(
        signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy",
        evidence=Evidence(start_line=3, end_line=3, matched_text="【已失效】"),
    )
    resolved = resolver.resolve(_input(signals=(signal,)))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    adjustment = resolved.policy_adjustments[-1]
    assert adjustment.rule_id == "explicit_stale_marker.v1"
    assert adjustment.reason == "explicit stale marker"
    assert adjustment.evidence == {"start_line": 3, "end_line": 3, "matched_text": "【已失效】"}


def test_multiple_simultaneous_caps_converge_to_most_restrictive_result():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=Lifecycle.SUPERSEDED, scope=None, retrieval_policy=None,
    )
    ownership = OwnershipResult(status="conflict", project_id=None, claims=())
    signal = DerivedSignal(signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy", evidence=None)
    resolved = resolver.resolve(_input(override=override, ownership=ownership, signals=(signal,)))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    assert len(resolved.policy_adjustments) >= 1


_AUTHORITIES = list(Authority)
_SCOPES = list(Scope)
_POLICIES = list(RetrievalPolicy)
_OWNERSHIP_STATUSES = ["resolved", "unknown", "conflict"]


@st.composite
def _resolve_cases(draw):
    authority_ceiling = draw(st.sampled_from(_AUTHORITIES))
    default_authority = draw(st.sampled_from(_AUTHORITIES))
    default_scope = draw(st.sampled_from(_SCOPES))
    default_policy = draw(st.sampled_from(_POLICIES))
    policy = SourceKindPolicy(
        source_kind="synthetic", authority_ceiling=authority_ceiling, default_authority=default_authority,
        default_scope=default_scope, default_policy=default_policy,
        include_globs=(), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    root_is_canonical = draw(st.booleans())
    override_authority = draw(st.one_of(st.none(), st.sampled_from(_AUTHORITIES)))
    override_lifecycle = draw(st.one_of(st.none(), st.sampled_from(list(Lifecycle))))
    override_scope = draw(st.one_of(st.none(), st.sampled_from(_SCOPES)))
    override_policy = draw(st.one_of(st.none(), st.sampled_from(_POLICIES)))
    override = None
    if any(v is not None for v in (override_authority, override_lifecycle, override_scope, override_policy)):
        override = DocumentOverride(
            source_root_id="r", relative_path="d.md",
            authority=override_authority, lifecycle=override_lifecycle,
            scope=override_scope, retrieval_policy=override_policy,
        )
    ownership_status = draw(st.sampled_from(_OWNERSHIP_STATUSES))
    ownership = OwnershipResult(status=ownership_status, project_id=("p" if ownership_status == "resolved" else None), claims=())
    inp = ResolveInput(
        source_kind="synthetic", root_is_canonical=root_is_canonical,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter()),
        override=override, ownership=ownership, signals=(),
    )
    return policy, inp


@given(_resolve_cases())
def test_property_effective_authority_never_exceeds_kind_ceiling(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    assert AUTHORITY_TRUST[resolved.authority] <= AUTHORITY_TRUST[policy.authority_ceiling]


@given(_resolve_cases())
def test_property_auto_body_only_for_approved_authority(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY:
        assert resolved.authority == Authority.APPROVED


@given(_resolve_cases())
def test_property_auto_hint_only_for_approved_or_auto_memory(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_HINT:
        assert resolved.authority in (Authority.APPROVED, Authority.AUTO_MEMORY)


@given(_resolve_cases())
def test_property_superseded_lifecycle_caps_to_manual_only_or_stricter(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.lifecycle == Lifecycle.SUPERSEDED:
        assert RESTRICTIVENESS[resolved.effective_retrieval_policy] >= RESTRICTIVENESS[RetrievalPolicy.MANUAL_ONLY]


@given(_resolve_cases())
def test_property_adding_stale_marker_signal_never_loosens_effective_policy(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    without_signal = inp
    with_signal = ResolveInput(
        source_kind=inp.source_kind, root_is_canonical=inp.root_is_canonical,
        candidates=inp.candidates, override=inp.override, ownership=inp.ownership,
        signals=(DerivedSignal(signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy", evidence=None),),
    )
    base = resolver.resolve(without_signal)
    with_marker = resolver.resolve(with_signal)
    assert RESTRICTIVENESS[with_marker.effective_retrieval_policy] >= RESTRICTIVENESS[base.effective_retrieval_policy]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/metadata/test_resolver.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.metadata.resolver'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/metadata/resolver.py
"""PolicyResolver: the sole entry point producing authority/lifecycle/scope/retrieval policy (spec 2.3-2.6)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_context.config.models import DocumentOverride, SourceKindPolicy, StatusMapping
from agent_context.metadata.enums import (
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    Scope,
    classify_enum_value,
    least_trusted,
    most_restrictive,
)
from agent_context.metadata.frontmatter import Frontmatter, QualityIssue
from agent_context.metadata.signals import DerivedSignal
from agent_context.ownership.resolver import OwnershipResult


@dataclass(frozen=True)
class MetadataCandidates:
    frontmatter: Frontmatter


@dataclass(frozen=True)
class ResolveInput:
    source_kind: str
    root_is_canonical: bool
    candidates: MetadataCandidates
    override: DocumentOverride | None
    ownership: OwnershipResult | None
    signals: tuple[DerivedSignal, ...]


@dataclass(frozen=True)
class PolicyAdjustment:
    rule_id: str
    reason: str
    evidence: Mapping[str, Any]
    before: RetrievalPolicy
    after: RetrievalPolicy


@dataclass(frozen=True)
class ResolvedMetadata:
    authority: Authority
    lifecycle: Lifecycle
    scope: Scope
    configured_retrieval_policy: RetrievalPolicy
    effective_retrieval_policy: RetrievalPolicy
    metadata_basis: Mapping[str, MetadataLayer]
    policy_adjustments: tuple[PolicyAdjustment, ...]
    review_state: str | None
    quality_issues: tuple[QualityIssue, ...]


_SOURCE_AUTHORITY_CAP: dict[Authority, RetrievalPolicy] = {
    Authority.APPROVED: RetrievalPolicy.AUTO_BODY,
    Authority.AUTO_MEMORY: RetrievalPolicy.AUTO_HINT,
    Authority.ARTIFACT: RetrievalPolicy.MANUAL_ONLY,
    Authority.UNKNOWN: RetrievalPolicy.MANUAL_ONLY,
}

# Only a whitelisted, version-pinned derived signal may lower the effective policy. This
# must be extended deliberately (new entry + its own fixture/property test) whenever a new
# policy-effect signal is added — never implicitly, just because a signal claims effect="policy".
_ALLOWED_POLICY_SIGNALS: frozenset[str] = frozenset({"explicit_stale_marker.v1"})


def _resolve_dimension(
    frontmatter_raw: Any,
    override_value: Any,
    adapter_value: Any,
    enum_cls: type,
    field_name: str,
    quality_issues: list[QualityIssue],
) -> tuple[Any, MetadataLayer]:
    for layer, raw in ((MetadataLayer.FRONTMATTER, frontmatter_raw), (MetadataLayer.OVERRIDE, override_value)):
        if raw is None:
            continue
        value, kind = classify_enum_value(raw, enum_cls)
        if kind is None:
            return value, layer
        quality_issues.append(
            QualityIssue(field=field_name, kind=kind, detail=f"{field_name}={raw!r} is not a valid {enum_cls.__name__}")
        )
        continue
    return adapter_value, MetadataLayer.ADAPTER_RULE


def _frontmatter_lifecycle(
    fm_data: Mapping[str, Any], status_map: Mapping[str, StatusMapping], quality_issues: list[QualityIssue]
) -> Lifecycle | None:
    raw = fm_data.get("lifecycle")
    if raw is not None:
        value, kind = classify_enum_value(raw, Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED})
        if kind is None:
            return value
        quality_issues.append(QualityIssue(field="lifecycle", kind=kind, detail=f"lifecycle={raw!r} is not valid"))

    status_raw = fm_data.get("status")
    if status_raw is not None:
        mapping = status_map.get(str(status_raw).strip().lower())
        if mapping is not None and mapping.lifecycle is not None:
            return mapping.lifecycle
    return None


def _review_state(fm_data: Mapping[str, Any], status_map: Mapping[str, StatusMapping]) -> str | None:
    status_raw = fm_data.get("status")
    if status_raw is None:
        return None
    mapping = status_map.get(str(status_raw).strip().lower())
    if mapping is not None and mapping.review_state is not None:
        return mapping.review_state
    return None


def _apply_cap(
    running: RetrievalPolicy,
    cap: RetrievalPolicy | None,
    rule_id: str,
    reason: str,
    evidence: Mapping[str, Any],
    adjustments: list[PolicyAdjustment],
) -> RetrievalPolicy:
    if cap is None:
        return running
    new_running = most_restrictive(running, cap)
    if new_running != running:
        adjustments.append(PolicyAdjustment(rule_id=rule_id, reason=reason, evidence=evidence, before=running, after=new_running))
    return new_running


class PolicyResolver:
    def __init__(self, policies: Mapping[str, SourceKindPolicy]) -> None:
        self._policies = policies

    def resolve(self, inp: ResolveInput) -> ResolvedMetadata:
        policy = self._policies[inp.source_kind]
        fm = inp.candidates.frontmatter
        fm_data = fm.data
        quality_issues: list[QualityIssue] = list(fm.issues)
        metadata_basis: dict[str, MetadataLayer] = {}

        override_authority = inp.override.authority if inp.override else None
        authority, authority_basis = _resolve_dimension(
            fm_data.get("authority"), override_authority, policy.default_authority,
            Authority, "authority", quality_issues,
        )
        metadata_basis["authority"] = authority_basis
        clamped_authority = least_trusted(authority, policy.authority_ceiling)
        if clamped_authority != authority:
            quality_issues.append(
                QualityIssue(field="authority", kind="ceiling_clamped", detail=f"{authority} exceeds ceiling {policy.authority_ceiling} for kind {inp.source_kind}")
            )
            authority = clamped_authority
        if authority == Authority.APPROVED and not inp.root_is_canonical:
            quality_issues.append(
                QualityIssue(field="authority", kind="ceiling_clamped", detail="approved authority requires a canonical root")
            )
            authority = Authority.UNKNOWN

        fm_lifecycle = _frontmatter_lifecycle(fm_data, policy.status_map, quality_issues)
        override_lifecycle = inp.override.lifecycle if inp.override else None
        if fm_lifecycle is not None:
            lifecycle, lifecycle_basis = fm_lifecycle, MetadataLayer.FRONTMATTER
        elif override_lifecycle is not None:
            lifecycle, lifecycle_basis = override_lifecycle, MetadataLayer.OVERRIDE
        else:
            lifecycle, lifecycle_basis = Lifecycle.UNKNOWN, MetadataLayer.ADAPTER_RULE
        metadata_basis["lifecycle"] = lifecycle_basis

        override_scope = inp.override.scope if inp.override else None
        scope, scope_basis = _resolve_dimension(
            fm_data.get("scope"), override_scope, policy.default_scope,
            Scope, "scope", quality_issues,
        )
        metadata_basis["scope"] = scope_basis
        if policy.default_scope == Scope.PROJECT and scope == Scope.GLOBAL:
            quality_issues.append(
                QualityIssue(field="scope", kind="ceiling_clamped", detail=f"kind {inp.source_kind} cannot be promoted from project to global")
            )
            scope = Scope.PROJECT

        override_policy = inp.override.retrieval_policy if inp.override else None
        configured_policy, policy_basis = _resolve_dimension(
            fm_data.get("retrieval_policy"), override_policy, policy.default_policy,
            RetrievalPolicy, "retrieval_policy", quality_issues,
        )
        metadata_basis["retrieval_policy"] = policy_basis

        review_state = _review_state(fm_data, policy.status_map)

        running = configured_policy
        adjustments: list[PolicyAdjustment] = []

        source_authority_cap = _SOURCE_AUTHORITY_CAP[authority]
        running = _apply_cap(
            running, source_authority_cap, "source_authority_cap",
            f"authority is {authority.value}", {"authority": authority.value}, adjustments,
        )

        lifecycle_cap = RetrievalPolicy.MANUAL_ONLY if lifecycle == Lifecycle.SUPERSEDED else None
        running = _apply_cap(
            running, lifecycle_cap, "lifecycle_cap.superseded",
            "lifecycle is superseded", {"lifecycle": lifecycle.value}, adjustments,
        )

        # Fail-closed: a project-scoped document with no ownership information at all
        # (inp.ownership is None, e.g. the orchestrator never attempted resolution) is
        # treated the same as an explicit "unknown" status, not as "no cap applies".
        ownership_status: str | None = None
        if scope == Scope.PROJECT:
            if inp.ownership is None:
                ownership_status = "unknown"
            elif inp.ownership.status in ("unknown", "conflict"):
                ownership_status = inp.ownership.status
        if ownership_status is not None:
            running = _apply_cap(
                running, RetrievalPolicy.MANUAL_ONLY, f"ownership_cap.{ownership_status}",
                f"ownership status is {ownership_status}", {"ownership_status": ownership_status}, adjustments,
            )

        for signal in inp.signals:
            if signal.effect != "policy":
                continue
            signal_key = f"{signal.signal}.{signal.rule_version}"
            if signal_key not in _ALLOWED_POLICY_SIGNALS:
                # Only a whitelisted, version-pinned rule may ever lower the effective
                # policy; an unrecognized effect="policy" signal is a data-quality problem
                # to surface, not something that silently gets to downgrade retrieval.
                quality_issues.append(
                    QualityIssue(field=None, kind="unknown_policy_signal", detail=f"unrecognized policy-effect signal: {signal_key}")
                )
                continue
            evidence = (
                {"start_line": signal.evidence.start_line, "end_line": signal.evidence.end_line, "matched_text": signal.evidence.matched_text}
                if signal.evidence is not None
                else {}
            )
            reason = "explicit stale marker" if signal.signal == "explicit_stale_marker" else signal.signal
            running = _apply_cap(running, RetrievalPolicy.MANUAL_ONLY, signal_key, reason, evidence, adjustments)

        return ResolvedMetadata(
            authority=authority, lifecycle=lifecycle, scope=scope,
            configured_retrieval_policy=configured_policy, effective_retrieval_policy=running,
            metadata_basis=metadata_basis, policy_adjustments=tuple(adjustments),
            review_state=review_state, quality_issues=tuple(quality_issues),
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/metadata/test_resolver.py -v`
Expected: PASS（全部通過，含 5 個 hypothesis property test）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/metadata/resolver.py tests/metadata/test_resolver.py
git commit -m "Add PolicyResolver as the sole producer of authority/lifecycle/scope/policy" -m "Implements the layered frontmatter/override/adapter_rule resolution, trust ceiling clamps, and the fixed-order cap fold from spec 2.3-2.6, with property tests for ceiling and invariant preservation."
```

---

### Task 7：adapter 基礎與 chunker

**Files:**
- Create: `src/agent_context/adapters/__init__.py`
- Create: `src/agent_context/adapters/chunker.py`
- Create: `src/agent_context/adapters/base.py`
- Test: `tests/adapters/test_chunker.py`
- Test: `tests/adapters/test_base.py`

**Interfaces:**
- Consumes: `MetadataCandidates` from `agent_context.metadata.resolver`（Task 6）; `DerivedSignal` from `agent_context.metadata.signals`（Task 3）; `OwnershipHint` from `agent_context.ownership.resolver`（Task 5）; `SourceKindPolicy`, `SourceRoot` from `agent_context.config.models`（Task 4）
- Produces:
  ```python
  CHUNKER_VERSION = "v1"
  @dataclass(frozen=True)
  class Chunk: ordinal: int; heading_path: tuple[str, ...]; text: str; start_line: int; end_line: int
  def chunk_markdown(body: str, body_start_line: int, max_chars: int = 1500) -> tuple[Chunk, ...]

  @dataclass(frozen=True)
  class SourceFile: source_root_id: str; relative_path: str; canonical_path: Path; size: int; mtime_ns: int
  @dataclass(frozen=True)
  class SourceSnapshot: file: SourceFile; data: bytes; content_hash: str
  @dataclass(frozen=True)
  class IngestError: source_root_id: str; relative_path: str; error_kind: Literal["utf8_decode", "too_large", "parse_exception"]; message: str
  @dataclass(frozen=True)
  class ParsedDocument:
      file: SourceFile; content_hash: str
      title: str | None; summary: str | None
      chunks: tuple[Chunk, ...]
      candidates: MetadataCandidates
      ownership_hints: tuple[OwnershipHint, ...]
      signals: tuple[DerivedSignal, ...]
      doc_timestamp: str | None; doc_timestamp_source: str | None
      memory_type: str | None
  @dataclass(frozen=True)
  class AdapterContext: root: SourceRoot | None; repo: RepoRecord | None; policy: SourceKindPolicy
  class Adapter(Protocol):
      kind: str; version: str
      def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]
      def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument
  def safe_walk(root_path: Path, include_globs: Sequence[str], exclude_globs: Sequence[str], max_depth: int | None = None) -> Iterator[Path]
  def read_snapshot(f: SourceFile, root_path: Path, max_bytes: int, chunked: bool) -> SourceSnapshot | IngestError
  def decode_utf8(snap: SourceSnapshot) -> str | IngestError
  def parse_or_error(adapter: Adapter, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument | IngestError
  ```
  `Chunk`、`chunk_markdown` 被 Task 8、9、10（各 adapter 的 `parse()`）直接呼叫。`SourceFile`、`SourceSnapshot`、`IngestError`、`ParsedDocument`、`AdapterContext`、`Adapter`、`safe_walk`、`read_snapshot`、`parse_or_error` 被 Task 8、9、10、11 直接消費。`RepoRecord` 在 Task 9 才定義；`AdapterContext.repo` 的型別在本 task 以 `TYPE_CHECKING` 下的前向參照處理（見下方註）。`ParsedDocument.ownership_hints` 由 Task 8、9、10 的 `parse()` 產生（純字串組裝，不呼叫 `ProjectResolver`）；Task 11 的 `inventory`（與未來 Plan 2 的 `reconcile`）在 `parse()` 之後呼叫 `ProjectResolver.resolve_hints(doc.ownership_hints)` 才真正解析成 `OwnershipResult`。

> 註：`AdapterContext` 不再帶 `project_resolver` 欄位——改寫後的 ownership 流程（見 Task 5 修訂）要求 `parse()` 維持純函式，不得呼叫會做 I/O 的 `ProjectResolver` 方法；三個欄位 `root`／`repo`／`policy` 已足夠所有 adapter 的 `enumerate()`／`parse()` 使用。需要 `ProjectResolver` 的程式碼（`inventory`、未來的 `reconcile`）在 adapter 之外自行持有一份 `ProjectResolver` 實例。
>
> 註：`AdapterContext.repo` 的型別 `RepoRecord | None` 參照一個 Task 9（`adapters/discovery.py`）才會建立的類別。本檔案已套用 `from __future__ import annotations`（PEP 563，註解自動變成字串、不在定義當下求值），因此搭配 `if TYPE_CHECKING: from agent_context.adapters.discovery import RepoRecord` 可以讓本 task 的程式碼與測試在 `discovery.py` 尚不存在時依然正常執行；靜態型別檢查與日後 Task 9 完成後都能正確解析。
>
> 註：`parse_or_error` 在呼叫 `adapter.parse()` 之前先呼叫 `decode_utf8(snap)` 做一次驗證性解碼（結果只用來判斷是否失敗，不傳給 `adapter.parse()`）；失敗時直接回傳 `IngestError(error_kind="utf8_decode")`，不讓非法位元組以 `UnicodeDecodeError` 的形式被下層的例外防護誤判成 `parse_exception`。`adapter.parse()` 的簽章只接收 `SourceSnapshot`（原始 bytes），因此各 adapter 內部仍需自行 `snap.data.decode("utf-8")` 一次；這是配合既定介面簽章的最簡讀法，雙重解碼的額外成本可忽略。
>
> 註：`read_snapshot(f, root_path, max_bytes, chunked)` 比原本多一個 `root_path` 參數，用來在實際讀檔當下重新驗證（TOCTOU 防護）：`enumerate()` 階段的 `SourceFile.size`／`mtime_ns` 只是某次 `stat()` 的快照，檔案可能在那之後長大，或原路徑被換成 symlink。讀檔前重查 `is_symlink()` 與 `resolve()` 是否仍落在 `root_path` 內；非 chunked 來源只讀 `max_bytes + 1` bytes 來判斷是否超限，不會為了確認「沒超限」而載入整個可能持續長大的檔案。Task 8、9、10、11 所有呼叫 `read_snapshot()` 的地方都已更新為新簽章。

- [ ] **Step 1: Write the failing test（chunker，涵蓋 Review Focus 第 4 項）**

```python
# tests/adapters/test_chunker.py
from agent_context.adapters.chunker import CHUNKER_VERSION, chunk_markdown


def test_chunker_version_is_v1():
    assert CHUNKER_VERSION == "v1"


def test_empty_body_returns_no_chunks():
    assert chunk_markdown("", body_start_line=1) == ()


def test_whitespace_only_body_returns_no_chunks():
    assert chunk_markdown("   \n\n  \n", body_start_line=1) == ()


def test_small_body_without_headings_is_a_single_chunk():
    body = "Just one short paragraph.\n"
    chunks = chunk_markdown(body, body_start_line=5)
    assert len(chunks) == 1
    assert chunks[0].ordinal == 0
    assert chunks[0].heading_path == ()
    assert chunks[0].text == "Just one short paragraph."
    assert chunks[0].start_line == 5
    assert chunks[0].end_line == 6


def test_headings_split_into_separate_chunks_with_heading_path():
    body = "# Title\n\nIntro paragraph.\n\n## Section A\n\nContent A.\n\n## Section B\n\nContent B.\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=1500)
    heading_paths = [c.heading_path for c in chunks]
    assert ("Title",) in heading_paths
    assert ("Title", "Section A") in heading_paths
    assert ("Title", "Section B") in heading_paths
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_preamble_before_first_heading_gets_empty_heading_path():
    body = "Preamble text.\n\n# First Heading\n\nBody.\n"
    chunks = chunk_markdown(body, body_start_line=1)
    assert chunks[0].heading_path == ()
    assert "Preamble text." in chunks[0].text
    assert chunks[1].heading_path == ("First Heading",)


def test_oversized_segment_is_split_at_newlines_without_exceeding_max_chars():
    lines = [f"line number {i} with some padding text" for i in range(50)]
    body = "# Heading\n\n" + "\n".join(lines) + "\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=200)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk.text) <= 200
        assert chunk.heading_path == ("Heading",)


def test_single_overlong_line_is_hard_cut_without_raising():
    body = "x" * 5000 + "\n"
    chunks = chunk_markdown(body, body_start_line=1, max_chars=1000)
    assert len(chunks) == 5
    for chunk in chunks:
        assert len(chunk.text) <= 1000
    assert "".join(c.text for c in chunks) == "x" * 5000


def test_chunk_line_numbers_are_within_body_bounds():
    body = "# A\n\nFirst.\n\n# B\n\nSecond.\n"
    chunks = chunk_markdown(body, body_start_line=10)
    for chunk in chunks:
        assert chunk.start_line >= 10
        assert chunk.end_line >= chunk.start_line
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_chunker.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/adapters/__init__.py
"""Source adapters: enumerate -> read_snapshot -> parse (spec 3.1, 3.5)."""
```

```python
# src/agent_context/adapters/chunker.py
"""Markdown chunking by ATX heading, independent of metadata/signals.py (spec 3.6)."""
from __future__ import annotations

import re
from dataclasses import dataclass

CHUNKER_VERSION = "v1"

_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.*))?$")
_FENCE_RE = re.compile(r"^(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading_path: tuple[str, ...]
    text: str
    start_line: int
    end_line: int


def _headings_with_level(body: str, body_start_line: int) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    for offset, line in enumerate(body.split("\n")):
        stripped = line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _ATX_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        text = (match.group(2) or "").strip()
        text = re.sub(r"\s+#+$", "", text).strip()
        headings.append((body_start_line + offset, level, text))
    return headings


def _split_segment(segment_lines: list[str], max_chars: int) -> list[tuple[int, int, str]]:
    parts: list[tuple[int, int, str]] = []
    buffer: list[str] = []
    buffer_start = 0
    idx = 0

    while idx < len(segment_lines):
        line = segment_lines[idx]

        if len(line) > max_chars:
            if buffer:
                parts.append((buffer_start, idx, "\n".join(buffer)))
                buffer = []
            for cut in range(0, len(line), max_chars):
                parts.append((idx, idx + 1, line[cut : cut + max_chars]))
            buffer_start = idx + 1
            idx += 1
            continue

        candidate = buffer + [line]
        if buffer and len("\n".join(candidate)) > max_chars:
            parts.append((buffer_start, idx, "\n".join(buffer)))
            buffer = [line]
            buffer_start = idx
        else:
            buffer = candidate
        idx += 1

    if buffer:
        parts.append((buffer_start, len(segment_lines), "\n".join(buffer)))

    return parts


def chunk_markdown(body: str, body_start_line: int, max_chars: int = 1500) -> tuple[Chunk, ...]:
    if not body.strip():
        return ()

    lines = body.split("\n")
    headings = _headings_with_level(body, body_start_line)
    heading_offsets = [(line_no - body_start_line, level, text) for line_no, level, text in headings]

    boundaries: list[tuple[int, tuple[str, ...]]] = []
    stack: list[str] = []
    if not heading_offsets or heading_offsets[0][0] > 0:
        boundaries.append((0, ()))
    for offset, level, text in heading_offsets:
        stack = stack[: level - 1]
        stack.append(text)
        boundaries.append((offset, tuple(stack)))

    segments: list[tuple[tuple[str, ...], int, int]] = []
    for i, (start_offset, heading_path) in enumerate(boundaries):
        end_offset = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(lines)
        segments.append((heading_path, start_offset, end_offset))

    chunks: list[Chunk] = []
    ordinal = 0
    for heading_path, start_offset, end_offset in segments:
        segment_lines = lines[start_offset:end_offset]
        for sub_start, sub_end, sub_text in _split_segment(segment_lines, max_chars):
            if not sub_text.strip():
                continue
            # Trailing "\n" is an artifact of "\n".join()-ing a trailing blank line from
            # body.split("\n") (e.g. a body ending in "\n"); it carries no content, so chunk
            # text always has trailing newlines stripped. Internal newlines are untouched.
            chunks.append(
                Chunk(
                    ordinal=ordinal,
                    heading_path=heading_path,
                    text=sub_text.rstrip("\n"),
                    start_line=body_start_line + start_offset + sub_start,
                    # sub_end is an exclusive (Python-slice-style) index into segment_lines,
                    # so the inclusive 1-based end line is one less.
                    end_line=body_start_line + start_offset + sub_end - 1,
                )
            )
            ordinal += 1

    return tuple(chunks)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_chunker.py -v`
Expected: PASS（8 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/adapters/__init__.py src/agent_context/adapters/chunker.py tests/adapters/test_chunker.py
git commit -m "Add heading-aware markdown chunker" -m "Splits by ATX heading with heading_path breadcrumbs, hard-cuts single overlong lines, and never raises on empty or frontmatter-only bodies (Review Focus #4)."
```

- [ ] **Step 6: Write the failing test（`base.py`：`safe_walk`、`read_snapshot`、`decode_utf8`、`parse_or_error`，涵蓋 Review Focus 第 3、5 項）**

```python
# tests/adapters/test_base.py
from pathlib import Path

import pytest

from agent_context.adapters.base import (
    AdapterContext,
    IngestError,
    ParsedDocument,
    SourceFile,
    SourceSnapshot,
    decode_utf8,
    parse_or_error,
    read_snapshot,
    safe_walk,
)
from agent_context.config.models import SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.metadata.frontmatter import split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY, default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT, include_globs=(), exclude_globs=(),
        status_map={}, max_file_bytes=1000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _ctx(policy=None):
    return AdapterContext(root=None, repo=None, policy=policy or _policy())


def _source_file(path: Path, source_root_id: str = "root") -> SourceFile:
    stat = path.stat()
    return SourceFile(
        source_root_id=source_root_id, relative_path=path.name,
        canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
    )


# --- safe_walk ---

def test_safe_walk_returns_files_matching_include_glob(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "a.md", b"a")
    write_bytes_file(tmp_path / "b.txt", b"b")
    found = sorted(safe_walk(tmp_path, include_globs=["*.md"], exclude_globs=[]))
    assert found == [tmp_path / "a.md"]


def test_safe_walk_applies_exclude_glob(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "memory" / "MEMORY.md", b"index")
    write_bytes_file(tmp_path / "memory" / "note.md", b"note")
    found = sorted(safe_walk(tmp_path, include_globs=["memory/*.md"], exclude_globs=["memory/MEMORY.md"]))
    assert found == [tmp_path / "memory" / "note.md"]


def test_safe_walk_respects_max_depth(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "a" / "b" / "c" / "deep.md", b"deep")
    write_bytes_file(tmp_path / "shallow.md", b"shallow")
    found = sorted(safe_walk(tmp_path, include_globs=["**/*.md", "*.md"], exclude_globs=[], max_depth=1))
    names = [p.name for p in found]
    assert "shallow.md" in names
    assert "deep.md" not in names


def test_safe_walk_propagates_oserror_for_missing_root(tmp_path):
    # A missing or unreadable root must propagate so the caller can record an
    # enumeration_error instead of silently reporting zero files.
    missing_root = tmp_path / "does-not-exist"
    with pytest.raises(OSError):
        list(safe_walk(missing_root, include_globs=["*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_for_a_nested_unreadable_directory(tmp_path, write_bytes_file, monkeypatch):
    # Spec 3.8 treats "來源列舉錯誤" as a whole-source failure regardless of WHERE in the
    # tree the failure happens — a single unreadable nested directory must fail the entire
    # safe_walk() call (and therefore the whole source's enumeration), not be silently
    # skipped while everything else is reported as a clean, complete result.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner.md").write_text("x", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_a_nested_entry_resolve(tmp_path, write_bytes_file, monkeypatch):
    # Only the "resolved path landed outside root" ValueError (from relative_to) is a
    # legitimate reason to skip a single entry. An OSError from entry.resolve() itself
    # (permission denied, entry vanished mid-walk, etc.) is an enumeration failure like any
    # other and must propagate — same spec 3.8 reasoning as the iterdir() OSError case.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    nested_dir = tmp_path / "nested"
    nested_dir.mkdir()
    blocked_entry = nested_dir / "blocked"
    blocked_entry.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_a_blocked_entry_lstat(tmp_path, write_bytes_file, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify entries (see safe_walk's own
    # comment) specifically because on Python 3.14 both catch OSError internally and
    # return False — a PermissionError raised from the underlying lstat() while classifying
    # "blocked" would, under the old boolean-query code, be silently absorbed by
    # entry.is_symlink() returning False (treating the permission-denied entry as "not a
    # symlink") before ever reaching entry.resolve(), so that fix alone wasn't sufficient.
    # Monkeypatching Path.lstat (what entry.is_symlink() delegates to) directly exercises
    # that swallow path.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()
    (blocked_entry / "inner.md").write_text("x", encoding="utf-8")

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_entry_realpath_lstat(tmp_path, write_bytes_file, monkeypatch):
    # Path.resolve()'s own default (strict=False) sets posixpath.realpath's
    # ignored_error = OSError internally, so it silently swallows a PermissionError from
    # the underlying os.lstat() of a path component and returns a best-effort path instead
    # of raising. Patching Path.resolve directly (the test above) bypasses this real
    # swallowing entirely and does not prove actual behavior.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved (verified: str(tmp_path)
    # == str(tmp_path.resolve())), so a target placed directly under tmp_path has the SAME
    # raw and canonical path string — a patch keyed on that string would also intercept the
    # round-6 entry.lstat() classification call (a different, already-unguarded call this
    # test isn't meant to exercise), making the test pass for the wrong reason. An explicit
    # symlinked ANCESTOR directory (mirroring macOS's real /tmp -> /private/tmp shape)
    # reconstructs a genuine raw-vs-canonical discrepancy: entries are enumerated through
    # `link` (raw path), but entry.resolve()'s internal realpath only reaches the blocked
    # canonical path AFTER resolving the `link` -> `real_target` symlink.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_target)
    target = write_bytes_file(real_target / "target.md", b"x")
    target_canonical = target.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(target_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        list(safe_walk(link, include_globs=["*.md"], exclude_globs=[]))


def test_safe_walk_skips_symlinked_files(tmp_path, write_bytes_file):
    target = tmp_path / "outside.md"
    write_bytes_file(target, b"outside content")
    (tmp_path / "root").mkdir()
    link = tmp_path / "root" / "linked.md"
    link.symlink_to(target)
    found = list(safe_walk(tmp_path / "root", include_globs=["*.md"], exclude_globs=[]))
    assert found == []


def test_safe_walk_skips_symlinked_directories(tmp_path, write_bytes_file):
    outside_dir = tmp_path / "outside"
    write_bytes_file(outside_dir / "secret.md", b"secret")
    root = tmp_path / "root"
    root.mkdir()
    (root / "escape").symlink_to(outside_dir)
    found = list(safe_walk(root, include_globs=["**/*.md"], exclude_globs=[]))
    assert found == []


def test_safe_walk_skips_files_escaping_root_via_symlinked_ancestor(tmp_path, write_bytes_file):
    outside_dir = tmp_path / "outside"
    write_bytes_file(outside_dir / "secret.md", b"secret")
    root = tmp_path / "root"
    root.mkdir()
    linked = root / "linked_dir"
    linked.symlink_to(outside_dir)
    found = [p for p in safe_walk(root, include_globs=["**/*.md"], exclude_globs=[]) if "secret" in p.name]
    assert found == []


# --- read_snapshot ---

def test_read_snapshot_hashes_and_reads_normal_file(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"hello world")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(snap, SourceSnapshot)
    assert snap.data == b"hello world"
    assert len(snap.content_hash) == 64


def test_read_snapshot_too_large_when_not_chunked(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "big.md", b"x" * 2000)
    result = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "too_large"


def test_read_snapshot_allows_oversized_file_when_chunked(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "big.md", b"x" * 2000)
    result = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=True)
    assert isinstance(result, SourceSnapshot)
    assert len(result.data) == 2000


def test_read_snapshot_detects_file_grown_after_stat(tmp_path, write_bytes_file):
    # TOCTOU: SourceFile.size reflects a stat() taken at enumerate() time; read_snapshot()
    # must check the actual bytes at read time, not trust that stale size.
    path = write_bytes_file(tmp_path / "grows.md", b"small")
    source_file = _source_file(path)
    path.write_bytes(b"x" * 2000)
    result = read_snapshot(source_file, tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "too_large"


def test_read_snapshot_rejects_path_replaced_by_symlink_before_read(tmp_path, write_bytes_file):
    root = tmp_path / "root"
    outside = write_bytes_file(tmp_path / "outside.md", b"secret content")
    path = write_bytes_file(root / "doc.md", b"original content")
    source_file = _source_file(path)
    # TOCTOU: the real file is replaced by a symlink after SourceFile was built from the
    # original stat; read_snapshot() must refuse to read through it, not silently follow it.
    path.unlink()
    path.symlink_to(outside)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "parse_exception"


def test_read_snapshot_returns_ingest_error_when_symlink_check_lstat_denied(tmp_path, write_bytes_file, monkeypatch):
    # f.canonical_path.is_symlink() is deliberately NOT used: on Python 3.14 it catches
    # OSError internally and returns False, so a PermissionError while stat'ing the path
    # would silently be treated as "not a symlink" and the (unverifiable) path would then
    # be read anyway. Patches os.lstat for the RAW (not pre-resolved) canonical_path, since
    # f.canonical_path.lstat() is called directly on that exact path — no symlink-ancestor
    # trick needed here, unlike the resolve()-based test below.
    import os

    path = write_bytes_file(tmp_path / "doc.md", b"content")
    source_file = _source_file(path)

    real_lstat = os.lstat

    def _flaky_lstat(p, *args, **kwargs):
        if os.fspath(p) == str(path):
            raise PermissionError("simulated permission error")
        return real_lstat(p, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = read_snapshot(source_file, tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "parse_exception"


def test_read_snapshot_returns_ingest_error_when_realpath_lstat_denied(tmp_path, write_bytes_file, monkeypatch):
    # Distinct from the symlink-check test above: this must block the underlying os.lstat
    # ONLY for the CANONICAL (symlink-resolved) form of the path, so that the symlink-check
    # lstat() (f.canonical_path.lstat(), on the RAW path) succeeds cleanly and only
    # f.canonical_path.resolve(strict=True)'s internal lstat is exercised.
    #
    # pytest's tmp_path is already fully symlink-resolved, so a file placed directly under
    # it has the SAME raw and canonical path string — patching os.lstat keyed on that single
    # string would ALSO be hit by the earlier symlink-check call, never reaching
    # resolve(strict=True) at all. (Reviewer-confirmed: reverting both resolve() calls to
    # non-strict in that version left this test passing anyway, because the symlink-check
    # catch already returned an IngestError for an unrelated reason — the test wasn't
    # discriminating between the two code paths.) An explicit symlinked ancestor (mirroring
    # macOS's real /tmp -> /private/tmp shape) reconstructs a genuine raw(link)-vs-
    # canonical(real_dir) discrepancy, matching the technique already used for safe_walk/
    # build_slug_index/discover_repos/git_info in the P4 tests above.
    import os

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    path = write_bytes_file(real_dir / "doc.md", b"content")
    canonical = path.resolve()
    source_file = _source_file(link / "doc.md")

    real_lstat = os.lstat

    def _flaky_lstat(p, *args, **kwargs):
        if os.fspath(p) == str(canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(p, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = read_snapshot(source_file, link, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "parse_exception"


# --- decode_utf8 ---

def test_decode_utf8_succeeds_for_valid_utf8(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", "中文 content".encode("utf-8"))
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert decode_utf8(snap) == "中文 content"


def test_decode_utf8_returns_ingest_error_for_invalid_bytes(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "bad.md", b"\xff\xfe not valid utf-8")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = decode_utf8(snap)
    assert isinstance(result, IngestError)
    assert result.error_kind == "utf8_decode"


# --- parse_or_error ---

class _FakeAdapter:
    kind = "fake"
    version = "v1"

    def __init__(self, behavior):
        self._behavior = behavior

    def enumerate(self, ctx, root_path):
        return iter(())

    def parse(self, snap, ctx):
        if self._behavior == "raise":
            raise ValueError("boom")
        fm = split_frontmatter(snap.data.decode("utf-8"))
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=None, summary=None,
            chunks=(), candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=(), doc_timestamp=None, doc_timestamp_source=None, memory_type=None,
        )


def test_parse_or_error_returns_parsed_document_on_success(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"---\nname: x\n---\nBody.\n")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("ok"), snap, _ctx())
    assert isinstance(result, ParsedDocument)


def test_parse_or_error_returns_utf8_decode_error_without_calling_parse(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "bad.md", b"\xff\xfe broken")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("raise"), snap, _ctx())
    assert isinstance(result, IngestError)
    assert result.error_kind == "utf8_decode"


def test_parse_or_error_catches_parse_exceptions(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"valid utf-8 content\n")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("raise"), snap, _ctx())
    assert isinstance(result, IngestError)
    assert result.error_kind == "parse_exception"
    assert "boom" in result.message
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_base.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters.base'`

- [ ] **Step 8: Write minimal implementation**

```python
# src/agent_context/adapters/base.py
"""Adapter protocol, snapshot I/O and symlink/escape-safe directory walking (spec 3.1, 3.3, 3.8)."""
from __future__ import annotations

import fnmatch
import hashlib
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from agent_context.adapters.chunker import Chunk
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import DerivedSignal
from agent_context.ownership.resolver import OwnershipHint

if TYPE_CHECKING:
    from agent_context.adapters.discovery import RepoRecord


@dataclass(frozen=True)
class SourceFile:
    source_root_id: str
    relative_path: str
    canonical_path: Path
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class SourceSnapshot:
    file: SourceFile
    data: bytes
    content_hash: str


@dataclass(frozen=True)
class IngestError:
    source_root_id: str
    relative_path: str
    error_kind: Literal["utf8_decode", "too_large", "parse_exception"]
    message: str


@dataclass(frozen=True)
class ParsedDocument:
    file: SourceFile
    content_hash: str
    title: str | None
    summary: str | None
    chunks: tuple[Chunk, ...]
    candidates: MetadataCandidates
    ownership_hints: tuple[OwnershipHint, ...]
    signals: tuple[DerivedSignal, ...]
    doc_timestamp: str | None
    doc_timestamp_source: str | None
    memory_type: str | None


@dataclass(frozen=True)
class AdapterContext:
    root: SourceRoot | None
    repo: RepoRecord | None
    policy: SourceKindPolicy


class Adapter(Protocol):
    kind: str
    version: str

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]: ...
    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument: ...


def safe_walk(
    root_path: Path, include_globs: Sequence[str], exclude_globs: Sequence[str], max_depth: int | None = None
) -> Iterator[Path]:
    # Spec 3.8 classifies ANY enumeration failure for a source as a whole-source failure
    # ("該 source 的 reconciliation 失敗"), regardless of whether the failure happens at the
    # root or several directories deep. So iterdir() OSError is never swallowed here, at any
    # depth — it always propagates to the caller. A single unreadable nested directory must
    # fail the whole walk, not be silently skipped while everything else is reported as a
    # clean, complete result (that would look indistinguishable from "this directory really
    # has no more files"). The same applies to classifying each entry: entry.is_symlink()/
    # is_dir()/is_file() are deliberately NOT used — on Python 3.14 all three catch OSError
    # internally and return False, so a PermissionError while stat'ing an entry would
    # silently look identical to "this isn't a symlink/directory/file" and the entry would
    # just be skipped with no error, masquerading as a clean, complete walk. entry.lstat()
    # + stat.S_ISLNK/S_ISDIR/S_ISREG classify from one explicit stat() call whose OSError —
    # including FileNotFoundError from an entry vanishing between iterdir() and lstat() —
    # we let propagate uncaught, same as the iterdir() OSError above.
    #
    # Both .resolve() calls below pass strict=True deliberately: Path.resolve()'s own
    # default (strict=False) sets posixpath.realpath's ignored_error = OSError internally,
    # silently swallowing a PermissionError (or any other OSError) from ANY intermediate
    # path component and falling back to a best-effort — possibly wrong — resolved path,
    # instead of raising. That defeats this function's whole-source-failure contract: a
    # blocked entry would resolve "successfully" to a bogus path and keep walking. strict=True
    # makes the underlying lstat() failure propagate as an OSError like any other here.
    root_resolved = root_path.resolve(strict=True)

    def _walk(current: Path, depth: int) -> Iterator[Path]:
        if max_depth is not None and depth > max_depth:
            return
        entries = sorted(current.iterdir())
        for entry in entries:
            st = entry.lstat()
            if stat.S_ISLNK(st.st_mode):
                continue
            # Only ValueError (resolved path landed outside root_resolved, e.g. via a
            # symlinked ancestor directory) is a legitimate "skip this one entry" case.
            # OSError from entry.resolve() (permission denied, entry vanished mid-walk,
            # etc.) is an enumeration failure like any other and must propagate — the same
            # spec 3.8 reasoning as the iterdir() OSError above applies here too.
            resolved = entry.resolve(strict=True)
            try:
                resolved.relative_to(root_resolved)
            except ValueError:
                continue
            if stat.S_ISDIR(st.st_mode):
                yield from _walk(entry, depth + 1)
            elif stat.S_ISREG(st.st_mode):
                relative_posix = entry.relative_to(root_path).as_posix()
                if exclude_globs and any(fnmatch.fnmatch(relative_posix, pattern) for pattern in exclude_globs):
                    continue
                if include_globs and not any(fnmatch.fnmatch(relative_posix, pattern) for pattern in include_globs):
                    continue
                yield entry

    yield from _walk(root_path, 0)


def read_snapshot(f: SourceFile, root_path: Path, max_bytes: int, chunked: bool) -> SourceSnapshot | IngestError:
    # TOCTOU: f.size is from a stat() taken at enumerate() time and may be stale by the
    # time we actually read — a file can grow, or the path can be replaced by a symlink,
    # in between. Re-verify both at read time instead of trusting the earlier stat.
    #
    # f.canonical_path.is_symlink() is deliberately NOT used: on Python 3.14 it catches
    # OSError internally and returns False, so a PermissionError while stat'ing the path
    # would silently be treated as "not a symlink" and the (unverifiable) path would then
    # be read anyway. An explicit lstat() + stat.S_ISLNK lets any OSError become an
    # IngestError instead of a read of a path whose symlink status is actually unknown.
    try:
        st = f.canonical_path.lstat()
    except OSError as exc:
        return IngestError(
            source_root_id=f.source_root_id, relative_path=f.relative_path,
            error_kind="parse_exception", message=f"failed to stat path before read: {exc}",
        )
    if stat.S_ISLNK(st.st_mode):
        return IngestError(
            source_root_id=f.source_root_id, relative_path=f.relative_path,
            error_kind="parse_exception", message="path became a symlink before read",
        )
    try:
        # strict=True on both calls: the non-strict default would silently swallow a
        # PermissionError from an intermediate path component and return a best-effort
        # (possibly wrong) resolved path, defeating the whole point of this inside-root
        # check — see canonical_path()'s docstring for the same underlying pathlib behavior.
        resolved = f.canonical_path.resolve(strict=True)
        resolved.relative_to(root_path.resolve(strict=True))
    except (OSError, ValueError) as exc:
        return IngestError(
            source_root_id=f.source_root_id, relative_path=f.relative_path,
            error_kind="parse_exception", message=f"path no longer resolves inside root: {exc}",
        )

    try:
        if chunked:
            data = f.canonical_path.read_bytes()
        else:
            # Read at most max_bytes+1: enough to prove the file is oversized (or not)
            # without loading an unbounded amount of data for a file that keeps growing.
            with f.canonical_path.open("rb") as handle:
                data = handle.read(max_bytes + 1)
    except OSError as exc:
        return IngestError(
            source_root_id=f.source_root_id, relative_path=f.relative_path,
            error_kind="parse_exception", message=f"failed to read file: {exc}",
        )

    if not chunked and len(data) > max_bytes:
        return IngestError(
            source_root_id=f.source_root_id, relative_path=f.relative_path,
            error_kind="too_large", message=f"file exceeds max_file_bytes={max_bytes}",
        )

    content_hash = hashlib.sha256(data).hexdigest()
    return SourceSnapshot(file=f, data=data, content_hash=content_hash)


def decode_utf8(snap: SourceSnapshot) -> str | IngestError:
    try:
        return snap.data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return IngestError(
            source_root_id=snap.file.source_root_id, relative_path=snap.file.relative_path,
            error_kind="utf8_decode", message=str(exc),
        )


def parse_or_error(adapter: Adapter, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument | IngestError:
    decoded = decode_utf8(snap)
    if isinstance(decoded, IngestError):
        return decoded
    try:
        return adapter.parse(snap, ctx)
    except Exception as exc:
        return IngestError(
            source_root_id=snap.file.source_root_id, relative_path=snap.file.relative_path,
            error_kind="parse_exception", message=str(exc),
        )
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_base.py -v`
Expected: PASS（全部通過）

- [ ] **Step 10: Commit**
```bash
git add src/agent_context/adapters/base.py tests/adapters/test_base.py
git commit -m "Add Adapter protocol with symlink/escape-safe walking and snapshot I/O" -m "safe_walk() never follows symlinks and verifies the resolved path stays under root (Review Focus #3); parse_or_error() separates utf8_decode from parse_exception (Review Focus #5)."
```

---

### Task 8：memory adapters（`approved_memory`、`review_memory`、`claude_auto_memory`）

**Files:**
- Create: `src/agent_context/adapters/memory.py`
- Test: `tests/adapters/test_memory.py`

**Interfaces:**
- Consumes: `AdapterContext`, `ParsedDocument`, `SourceFile`, `SourceSnapshot`, `safe_walk` from `agent_context.adapters.base`（Task 7）; `chunk_markdown` from `agent_context.adapters.chunker`（Task 7）; `Frontmatter`, `split_frontmatter` from `agent_context.metadata.frontmatter`（Task 2）; `atx_headings`, `explicit_stale_marker_v1`, `lifecycle_words_v1` from `agent_context.metadata.signals`（Task 3）; `MetadataCandidates` from `agent_context.metadata.resolver`（Task 6）; `OwnershipHint` from `agent_context.ownership.resolver`（Task 5）
- Produces: `ApprovedMemoryAdapter`、`ReviewMemoryAdapter`、`ClaudeAutoMemoryAdapter`（皆為 `kind`/`version="v1"` 的 `Adapter`）被 Task 11（`ADAPTERS` registry、`inventory`）消費。

> 註：spec 3.5 的「時間戳記來源」欄位對 `approved_memory`／`review_memory` 只寫「frontmatter」，未指定確切欄位名稱；本 task 統一讀取 frontmatter 的 `verified_on`（spec 2.1 指出這是 approved memory 實際會出現的欄位），三種 memory adapter 共用同一個 `_doc_timestamp()` helper，欄位不存在時 `doc_timestamp`／`doc_timestamp_source` 皆為 `None`。
>
> 註：`memory_type` 只在 `claude_auto_memory` 設定（依 Task 8 skeleton 原文只對這個 adapter 描述此欄位）；`approved_memory`／`review_memory` 固定回傳 `memory_type=None`。
>
> 註：`claude_auto_memory.parse()` 只從 `relative_path` 的第一段切出 slug，組成 `OwnershipHint(kind="claude_slug", value=slug, ...)`，**不**呼叫 `ProjectResolver`（不論是舊版 `for_claude_slug` 直接解析、或新版 forward-match）——parse() 必須保持純函式；slug 要解析成哪個 `project_id`（alias、forward 比對唯一目錄、衝突或 orphan）全部交給 Task 11 的 orchestrator 在 `parse()` 之後呼叫 `ProjectResolver.resolve_hints()` 處理。

- [ ] **Step 1: Write the failing test**

```python
# tests/adapters/test_memory.py
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.memory import ApprovedMemoryAdapter, ClaudeAutoMemoryAdapter, ReviewMemoryAdapter
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, **overrides):
    base = dict(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _ctx(kind, root_path, **policy_overrides):
    root = SourceRoot(source_root_id=f"{kind}-root", kind=kind, path=root_path, canonical=(kind == "approved_memory"), required=True)
    return AdapterContext(root=root, repo=None, policy=_policy(kind, **policy_overrides))


def _parse_file(adapter, ctx, path: Path, root_path: Path) -> ParsedDocument:
    stat = path.stat()
    relative = path.relative_to(root_path).as_posix()
    source_file = SourceFile(
        source_root_id=ctx.root.source_root_id, relative_path=relative,
        canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
    )
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


def test_approved_memory_enumerate_finds_markdown_files(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "feedback_a.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "feedback_b.md", b"---\nname: b\n---\nBody.\n")
    ctx = _ctx("approved_memory", tmp_path)
    files = sorted(f.relative_path for f in ApprovedMemoryAdapter().enumerate(ctx, tmp_path))
    assert files == ["feedback_a.md", "feedback_b.md"]


def test_approved_memory_parse_extracts_title_and_summary_from_frontmatter(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "feedback_a.md", b"---\nname: feedback_a\ndescription: Short summary line.\n---\nBody text.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.title == "feedback_a"
    assert doc.summary == "Short summary line."
    assert doc.ownership_hints == ()
    assert doc.memory_type is None


def test_approved_memory_parse_falls_back_to_heading_and_body_line(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "note.md", b"# My Title\n\nFirst real line.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.title == "My Title"
    assert doc.summary == "First real line."


def test_approved_memory_parse_detects_stale_marker_signal(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "old.md", "---\nname: old\ndescription: 【已失效】 old note\n---\nBody.\n".encode("utf-8"))
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert any(s.signal == "explicit_stale_marker" for s in doc.signals)


def test_approved_memory_parse_reads_verified_on_as_doc_timestamp(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-01"
    assert doc.doc_timestamp_source == "frontmatter.verified_on"


def test_review_memory_parse_has_no_ownership_hints(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "pending.md", b"---\nname: pending\n---\nBody.\n")
    ctx = _ctx("review_memory", tmp_path)
    doc = _parse_file(ReviewMemoryAdapter(), ctx, path, tmp_path)
    assert doc.ownership_hints == ()


def _auto_memory_ctx(tmp_path):
    policy = _policy(
        "claude_auto_memory", include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",),
        authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path, canonical=False, required=True)
    return AdapterContext(root=root, repo=None, policy=policy)


def test_claude_auto_memory_enumerate_excludes_memory_index_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "slug-a" / "memory" / "MEMORY.md", b"index")
    write_bytes_file(tmp_path / "slug-a" / "memory" / "feedback.md", b"---\nname: x\n---\nBody.\n")
    ctx = _auto_memory_ctx(tmp_path)
    files = sorted(f.relative_path for f in ClaudeAutoMemoryAdapter().enumerate(ctx, tmp_path))
    assert files == ["slug-a/memory/feedback.md"]


def test_claude_auto_memory_parse_emits_a_pure_claude_slug_hint(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "-Users-eason-tseng-playground-asurada" / "memory" / "feedback.md", b"---\nname: x\n---\nBody.\n")
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "claude_slug"
    assert hint.value == "-Users-eason-tseng-playground-asurada"


def test_claude_auto_memory_parse_reads_nested_metadata_type(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "slug-a" / "memory" / "feedback.md",
        b"---\nname: x\nmetadata:\n  type: feedback\n---\nBody.\n",
    )
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert doc.memory_type == "feedback"


def test_claude_auto_memory_parse_falls_back_to_top_level_type(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "slug-a" / "memory" / "feedback.md",
        b"---\nname: x\ntype: project\n---\nBody.\n",
    )
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert doc.memory_type == "project"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_memory.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters.memory'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/adapters/memory.py
"""approved_memory, review_memory and claude_auto_memory adapters (spec 3.5)."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import DerivedSignal, atx_headings, explicit_stale_marker_v1, lifecycle_words_v1
from agent_context.ownership.resolver import OwnershipHint


def _enumerate_with_policy(ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
    assert ctx.root is not None
    for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
        stat = path.stat()
        relative = path.relative_to(root_path).as_posix()
        yield SourceFile(
            source_root_id=ctx.root.source_root_id, relative_path=relative,
            canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
        )


def _title_and_summary(fm: Frontmatter) -> tuple[str | None, str | None]:
    heading_lines = atx_headings(fm.body, fm.body_start_line)
    title = None
    name = fm.data.get("name")
    if isinstance(name, str) and name.strip():
        title = name.strip()
    else:
        for _, text in heading_lines:
            if text.strip():
                title = text.strip()
                break

    summary = None
    description = fm.data.get("description")
    if isinstance(description, str) and description.strip():
        summary = description.strip().splitlines()[0][:200]
    else:
        # The first non-empty BODY line, skipping heading lines themselves — otherwise a
        # document with no frontmatter description would get its own "# Title" as summary.
        heading_line_numbers = {line_no for line_no, _ in heading_lines}
        for offset, line in enumerate(fm.body.splitlines()):
            line_no = fm.body_start_line + offset
            if line_no in heading_line_numbers:
                continue
            if line.strip():
                summary = line.strip()[:200]
                break

    return title, summary


def _common_signals(fm: Frontmatter) -> tuple[DerivedSignal, ...]:
    signals = []
    stale = explicit_stale_marker_v1(fm)
    if stale is not None:
        signals.append(stale)
    lifecycle_words = lifecycle_words_v1(fm.body)
    if lifecycle_words is not None:
        signals.append(lifecycle_words)
    return tuple(signals)


def _doc_timestamp(fm: Frontmatter) -> tuple[str | None, str | None]:
    verified_on = fm.data.get("verified_on")
    if verified_on is None:
        return None, None
    return str(verified_on), "frontmatter.verified_on"


class ApprovedMemoryAdapter:
    kind = "approved_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class ReviewMemoryAdapter:
    kind = "review_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class ClaudeAutoMemoryAdapter:
    kind = "claude_auto_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)

        slug = snap.file.relative_path.split("/", 1)[0]
        ownership_hints = (OwnershipHint(kind="claude_slug", value=slug, evidence=snap.file.relative_path),)

        memory_type = None
        metadata_field = fm.data.get("metadata")
        if isinstance(metadata_field, dict):
            raw_type = metadata_field.get("type")
            if isinstance(raw_type, str):
                memory_type = raw_type
        if memory_type is None:
            raw_type = fm.data.get("type")
            if isinstance(raw_type, str):
                memory_type = raw_type

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=memory_type,
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_memory.py -v`
Expected: PASS（10 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/adapters/memory.py tests/adapters/test_memory.py
git commit -m "Add approved_memory, review_memory and claude_auto_memory adapters" -m "Shares title/summary extraction and the two common derived signals; claude_auto_memory emits a pure claude_slug ownership hint from its relative_path, leaving resolution to the orchestrator."
```

---

### Task 9：artifact adapters 與 repo 探索

**Files:**
- Create: `src/agent_context/adapters/discovery.py`
- Create: `src/agent_context/adapters/artifacts.py`
- Test: `tests/adapters/test_discovery.py`
- Test: `tests/adapters/test_artifacts.py`

**Interfaces:**
- Consumes: `GitInfo`, `git_info`, `normalize_remote` from `agent_context.ownership.git`（Task 5）; `ScanRoot` from `agent_context.config.models`（Task 4）; `AdapterContext`, `ParsedDocument`, `SourceFile`, `SourceSnapshot`, `safe_walk` from `agent_context.adapters.base`（Task 7）; `chunk_markdown` from `agent_context.adapters.chunker`（Task 7）; `atx_headings`, `checkbox_progress_v1`, `explicit_stale_marker_v1`, `lifecycle_words_v1` from `agent_context.metadata.signals`（Task 3）; `OwnershipHint` from `agent_context.ownership.resolver`（Task 5）
- Produces:
  ```python
  @dataclass(frozen=True)
  class RepoRecord:
      repo_identity: str; common_dir: Path; main_checkout: Path | None
      status: Literal["ok", "ambiguous"]; scan_root_id: str
  def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]
  ```
  `SuperpowersDocsAdapter`、`RememberNotesAdapter`（皆為 `kind`/`version="v1"` 的 `Adapter`，類別名稱為本 task 自訂，不在 skeleton 中逐字給出）。`RepoRecord` 被 `AdapterContext.repo`（Task 7，前向參照解除）、Task 10（`codex_rollout_summaries` 的 `for_path(cwd)` 不使用 `RepoRecord`，故不消費）與 Task 11（`InventoryReport.repos`）消費。

> 註：`RepoRecord.repo_identity` 採用「裸」正規化形式（有 remote 時為 `normalize_remote(remote)`，例如 `"github.com/acme/repo"`；無 remote 時為 `str(common_dir)`），刻意不加 `repo:`／`repo-local:` 前綴，使其與 `Overrides.repo_identity_aliases` 的查表鍵值空間完全一致，讓 `ProjectResolver.for_repo_identity()` 可以直接查表而不需要字串轉換。`source_root_id`（例如 `f"superpowers_docs:{repo_identity}"`）則在 adapter 層另外組字串，兩者用途不同不應混淆。
>
> 註：`superpowers_docs`／`remember_notes` 的 `parse()` 只把 `ctx.repo.repo_identity` 包成 `OwnershipHint(kind="repo_identity", value=..., ...)`，**不**呼叫 `ProjectResolver.for_repo_identity()`——`for_repo_identity()` 雖然本身是純函式（純查表），但統一不在 `parse()` 內呼叫 `ProjectResolver` 的任何方法，讓「`parse()` 不碰 `ProjectResolver`」這條界線在所有 adapter 之間保持一致，由 Task 11 的 orchestrator 透過 `resolve_hints()` 統一呼叫。
>
> 註：`discover_repos` 找到 `.git`（目錄或檔案）後不再往下遞迴（視為該 repo 的邊界），不處理巢狀 repo／submodule；spec 3.3 沒有要求巢狀探索，採最簡讀法。

- [ ] **Step 1: Write the failing test（`discover_repos`，涵蓋 Review Focus 第 3 項的目錄版本）**

```python
# tests/adapters/test_discovery.py
from pathlib import Path

import pytest

from agent_context.adapters.discovery import discover_repos
from agent_context.config.models import Overrides, ScanRoot
from agent_context.ownership.resolver import ProjectResolver


def _scan_root(path: Path, max_depth: int = 5, exclude_dirs=()) -> ScanRoot:
    return ScanRoot(scan_root_id="pg", path=path, max_depth=max_depth, exclude_dirs=tuple(exclude_dirs), follow_symlinks=False)


def test_discover_finds_a_single_repo_as_ok(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == repo.resolve()
    assert records[0].scan_root_id == "pg"


def test_discover_groups_main_checkout_and_worktree_together(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    worktree = tmp_path / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == repo.resolve()


def test_discover_marks_ambiguous_when_only_worktree_is_scanned(tmp_path, gitutil):
    repo = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(repo)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")
    records = discover_repos(_scan_root(scanned_root))
    assert len(records) == 1
    assert records[0].status == "ambiguous"
    assert records[0].main_checkout is None


def test_discover_skips_excluded_directory_names(tmp_path, gitutil):
    repo = tmp_path / "node_modules" / "some-pkg"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path, exclude_dirs=["node_modules"]))
    assert records == []


def test_discover_does_not_follow_symlinked_directories(tmp_path, gitutil):
    real_repo_root = tmp_path / "elsewhere"
    real_repo_root.mkdir()
    repo = real_repo_root / "repo-a"
    gitutil.init_repo(repo)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    (scanned_root / "link").symlink_to(real_repo_root)
    records = discover_repos(_scan_root(scanned_root))
    assert records == []


def test_discover_respects_max_depth(tmp_path, gitutil):
    repo = tmp_path / "a" / "b" / "c" / "repo-a"
    gitutil.init_repo(repo)
    records = discover_repos(_scan_root(tmp_path, max_depth=1))
    assert records == []


def test_discover_returns_empty_list_when_no_repos_found(tmp_path):
    (tmp_path / "plain-dir").mkdir()
    assert discover_repos(_scan_root(tmp_path)) == []


def test_discover_repo_identity_uses_bare_normalized_remote(tmp_path, gitutil):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    gitutil.set_remote(repo, "https://github.com/acme/repo.git")
    records = discover_repos(_scan_root(tmp_path))
    assert records[0].repo_identity == "github.com/acme/repo"


def test_discover_no_remote_repo_identity_matches_repo_project_id_for_path(tmp_path, gitutil):
    # A no-remote repo's identity must be computed by the SAME rule discover_repos() and
    # repo_project_id() both use, so that a path hint (for_path on a file inside the repo)
    # and a repo_identity hint (from discovery) resolve to the identical project_id —
    # neither carries a raw absolute path.
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    overrides = Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={})
    resolver = ProjectResolver(overrides)

    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    discovery_result = resolver.for_repo_identity(records[0].repo_identity)

    path_result = resolver.for_path(repo)

    assert discovery_result.project_id == path_result.project_id
    assert discovery_result.project_id.startswith("repo-local:")
    assert str(repo) not in discovery_result.project_id
    assert str(repo.resolve()) not in discovery_result.project_id


def test_discover_detects_when_scan_root_itself_is_a_repo(tmp_path, gitutil):
    gitutil.init_repo(tmp_path)
    records = discover_repos(_scan_root(tmp_path))
    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout == tmp_path.resolve()


def test_discover_propagates_oserror_for_a_nested_unreadable_directory(tmp_path, gitutil, monkeypatch):
    # Same contract as safe_walk(): spec 3.8 treats enumeration failure as a whole-source
    # failure no matter where in the tree it happens. A single unreadable nested directory
    # must fail discover_repos() entirely, not be silently skipped while repos found
    # elsewhere under the same scan root are reported as a complete, clean result.
    gitutil.init_repo(tmp_path / "repo-a")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    gitutil.init_repo(blocked / "repo-b")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_a_blocked_entry_lstat(tmp_path, gitutil, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify entries, same reasoning as
    # safe_walk(): on Python 3.14 both catch OSError internally and return False, so a
    # PermissionError from the underlying lstat() while classifying "blocked" would,
    # under the old boolean-query code, be silently absorbed as "not a directory" —
    # discover_repos() would just skip it with no error. Monkeypatching Path.lstat directly
    # exercises that swallow path.
    gitutil.init_repo(tmp_path / "repo-a")
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_the_git_marker_stat(tmp_path, monkeypatch):
    # The `.git` marker check (_has_git_marker) uses .stat() directly instead of
    # Path.exists(), for the same reason: .exists() catches OSError internally and returns
    # False, which would silently treat a permission-denied `.git` marker as "not a repo"
    # instead of surfacing the failure. FileNotFoundError still means "not a repo" (the
    # normal case); any other OSError must propagate.
    candidate = tmp_path / "maybe-repo"
    candidate.mkdir()
    git_marker = candidate / ".git"

    real_stat = Path.stat

    def _flaky_stat(self, *args, **kwargs):
        if self == git_marker:
            raise PermissionError("simulated permission error")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _flaky_stat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(tmp_path))


def test_discover_propagates_oserror_from_git_info_toplevel_realpath_lstat(tmp_path, gitutil, monkeypatch):
    # discover_repos() has no try/except around its git_info() calls, so git_info()'s own
    # OSError (from its now strict=True .resolve() calls — see ownership/git.py) already
    # propagates per the whole-source-failure contract. This proves it at the syscall layer:
    # Path.resolve()'s non-strict default would otherwise silently swallow a PermissionError
    # from the underlying os.lstat() of the toplevel path and return a best-effort
    # (possibly wrong) toplevel instead of raising — the reviewer's probe showed this
    # concretely corrupts repo-local identity hashing, not just a theoretical risk.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved, so a repo directly under
    # tmp_path has the SAME raw and canonical path string — a patch keyed on that string
    # would also intercept an unrelated, already-unguarded call (e.g. _has_git_marker's
    # .stat()), masking whether this test actually exercises git_info()'s .resolve(). The
    # scan_root itself is made a symlink to a real repo directory instead (git normalizes
    # symlinks in `git rev-parse --show-toplevel`'s OUTPUT — verified empirically — so
    # git_info()'s `toplevel` is already the canonical string by the time .resolve() runs
    # on it), reconstructing a genuine raw(link)-vs-canonical(real_target) discrepancy.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    gitutil.init_repo(real_target)
    link = tmp_path / "link"
    link.symlink_to(real_target)
    repo_canonical = real_target.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(repo_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        discover_repos(_scan_root(link))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_discovery.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters.discovery'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/agent_context/adapters/discovery.py
"""Bounded repo discovery under a scan root, grouped by canonical git-common-dir (spec 3.3)."""
from __future__ import annotations

import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.config.models import ScanRoot
from agent_context.ownership.git import GitInfo, git_info, normalize_remote


@dataclass(frozen=True)
class RepoRecord:
    repo_identity: str
    common_dir: Path
    main_checkout: Path | None
    status: Literal["ok", "ambiguous"]
    scan_root_id: str


def _repo_identity(info: GitInfo) -> str:
    # Must match repo_project_id()'s own rule exactly (spec: no-remote identity is never
    # a raw absolute path): normalized remote when there is one, else "repo-local:" plus a
    # hash of the canonical common_dir. ProjectResolver.for_repo_identity() special-cases
    # the "repo-local:" prefix so it is never re-wrapped as "repo:repo-local:...".
    if info.remote:
        return normalize_remote(info.remote)
    digest = hashlib.sha256(str(info.common_dir).encode("utf-8")).hexdigest()[:16]
    return f"repo-local:{digest}"


def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
    # Same contract as safe_walk(): spec 3.8 treats enumeration failure as a whole-source
    # failure no matter where in the tree it happens, so iterdir() OSError is never caught
    # here, at any depth — it always propagates to the caller. Entry classification
    # (symlink? directory?) and the `.git` marker check use explicit stat calls instead of
    # Path.is_symlink()/is_dir()/exists() for the same reason as safe_walk(): on Python
    # 3.14 those boolean methods catch OSError internally and return False, which would
    # silently treat a permission-denied entry or marker as "not present" instead of
    # surfacing the failure — the exact bug this whole-source-failure contract exists to
    # prevent.
    checkouts_by_common_dir: dict[str, list[GitInfo]] = {}

    def _has_git_marker(path: Path) -> bool:
        # .stat() (follows symlinks, matching the old .exists()'s semantics) rather than
        # .lstat(): `.git` can itself be a regular file (worktree pointer) or a directory,
        # and existence — not type — is all that's being decided here. FileNotFoundError
        # means "not a repo" (the normal, expected case); any other OSError (e.g.
        # permission denied) is an enumeration failure and propagates uncaught.
        try:
            (path / ".git").stat()
        except FileNotFoundError:
            return False
        return True

    def _process_entries(entries: list[Path], depth: int) -> None:
        for entry in entries:
            if entry.name in scan_root.exclude_dirs:
                continue
            st = entry.lstat()
            if stat.S_ISLNK(st.st_mode):
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            if _has_git_marker(entry):
                info = git_info(entry)
                if info is not None:
                    checkouts_by_common_dir.setdefault(str(info.common_dir), []).append(info)
                continue
            _walk(entry, depth + 1)

    def _walk(current: Path, depth: int) -> None:
        if depth > scan_root.max_depth:
            return
        entries = sorted(current.iterdir())
        _process_entries(entries, depth)

    if _has_git_marker(scan_root.path):
        # The scan root itself may be a repo (e.g. a single project checked out directly
        # as the configured scan root), not just something discovered among its children.
        info = git_info(scan_root.path)
        if info is not None:
            checkouts_by_common_dir.setdefault(str(info.common_dir), []).append(info)
    else:
        entries = sorted(scan_root.path.iterdir())
        _process_entries(entries, 0)

    records: list[RepoRecord] = []
    for common_dir_key, infos in checkouts_by_common_dir.items():
        main_checkouts = [info for info in infos if info.is_main_checkout]
        main_checkout: Path | None
        status: Literal["ok", "ambiguous"]
        if len(main_checkouts) == 1:
            main_checkout, status = main_checkouts[0].toplevel, "ok"
        else:
            main_checkout, status = None, "ambiguous"
        records.append(
            RepoRecord(
                repo_identity=_repo_identity(infos[0]), common_dir=Path(common_dir_key),
                main_checkout=main_checkout, status=status, scan_root_id=scan_root.scan_root_id,
            )
        )
    return records
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_discovery.py -v`
Expected: PASS（11 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/adapters/discovery.py tests/adapters/test_discovery.py
git commit -m "Add bounded repo discovery grouped by canonical git-common-dir" -m "Confirms repos via actual git calls (never directory-name guessing), skips symlinks and excluded dirs, and marks ambiguous when a unique main checkout cannot be determined."
```

- [ ] **Step 6: Write the failing test（`superpowers_docs`／`remember_notes`）**

```python
# tests/adapters/test_artifacts.py
from pathlib import Path

from agent_context.adapters.artifacts import RememberNotesAdapter, SuperpowersDocsAdapter
from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, include_globs, exclude_globs=()):
    return SourceKindPolicy(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=include_globs, exclude_globs=exclude_globs, status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )


def _repo_record(main_checkout: Path, status="ok", repo_identity="github.com/acme/repo"):
    return RepoRecord(repo_identity=repo_identity, common_dir=main_checkout / ".git", main_checkout=main_checkout, status=status, scan_root_id="pg")


def _ctx(policy, repo):
    return AdapterContext(root=None, repo=repo, policy=policy)


def _parse_file(adapter, ctx, path: Path, root_path: Path, source_root_id: str) -> ParsedDocument:
    stat = path.stat()
    relative = path.relative_to(root_path).as_posix()
    source_file = SourceFile(source_root_id=source_root_id, relative_path=relative, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


def test_superpowers_docs_enumerate_finds_plans_and_specs(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    write_bytes_file(tmp_path / "docs" / "superpowers" / "specs" / "2026-10-01-b.md", b"# B\n")
    write_bytes_file(tmp_path / "docs" / "other" / "c.md", b"# C\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    assert files == ["docs/superpowers/plans/2026-10-01-a.md", "docs/superpowers/specs/2026-10-01-b.md"]


def test_superpowers_docs_enumerate_yields_nothing_for_ambiguous_repo(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path, status="ambiguous"))
    assert list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path)) == []


def test_superpowers_docs_parse_reads_timestamp_from_filename_and_checkbox_signal(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-example-plan.md",
        b"# Example Plan\n\n- [x] Task 0\n- [ ] Task 1\n",
    )
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    repo = _repo_record(tmp_path)
    ctx = _ctx(policy, repo)
    doc = _parse_file(SuperpowersDocsAdapter(), ctx, path, tmp_path, f"superpowers_docs:{repo.repo_identity}")
    assert doc.doc_timestamp == "2026-10-01"
    assert doc.doc_timestamp_source == "filename"
    assert doc.title == "Example Plan"
    assert any(s.signal == "checkbox_progress" and s.value == "1/2" for s in doc.signals)


def test_superpowers_docs_parse_emits_a_pure_repo_identity_hint(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    repo = _repo_record(tmp_path, repo_identity="github.com/acme/repo")
    ctx = _ctx(policy, repo)
    doc = _parse_file(SuperpowersDocsAdapter(), ctx, path, tmp_path, f"superpowers_docs:{repo.repo_identity}")
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "repo_identity"
    assert hint.value == "github.com/acme/repo"


def test_remember_notes_today_glob_also_matches_done_suffixed_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / ".remember" / "today-2026-10-01.md", b"# Today\n")
    write_bytes_file(tmp_path / ".remember" / "today-2026-09-30.done.md", b"# Done\n")
    write_bytes_file(tmp_path / ".remember" / "ignored.md", b"# Ignored\n")
    policy = _policy("remember_notes", include_globs=(".remember/today-*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in RememberNotesAdapter().enumerate(ctx, tmp_path))
    assert files == [".remember/today-2026-09-30.done.md", ".remember/today-2026-10-01.md"]


def test_remember_notes_parse_falls_back_to_heading_date_when_filename_has_none(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / ".remember" / "now.md", b"# Now\n\n## 2026-10-01\n\nNote body.\n")
    policy = _policy("remember_notes", include_globs=(".remember/now.md",))
    repo = _repo_record(tmp_path)
    ctx = _ctx(policy, repo)
    doc = _parse_file(RememberNotesAdapter(), ctx, path, tmp_path, f"remember_notes:{repo.repo_identity}")
    assert doc.doc_timestamp == "2026-10-01"
    assert doc.doc_timestamp_source == "heading"
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_artifacts.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters.artifacts'`

- [ ] **Step 8: Write minimal implementation**

```python
# src/agent_context/adapters/artifacts.py
"""superpowers_docs and remember_notes: discovered per-repo artifact adapters (spec 3.5)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import (
    DerivedSignal,
    atx_headings,
    checkbox_progress_v1,
    explicit_stale_marker_v1,
    lifecycle_words_v1,
)
from agent_context.ownership.resolver import OwnershipHint

_FILENAME_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_HEADING_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _title_and_summary(fm: Frontmatter) -> tuple[str | None, str | None]:
    heading_lines = atx_headings(fm.body, fm.body_start_line)
    title = None
    name = fm.data.get("name")
    if isinstance(name, str) and name.strip():
        title = name.strip()
    else:
        for _, text in heading_lines:
            if text.strip():
                title = text.strip()
                break

    summary = None
    description = fm.data.get("description")
    if isinstance(description, str) and description.strip():
        summary = description.strip().splitlines()[0][:200]
    else:
        # The first non-empty BODY line, skipping heading lines themselves — otherwise a
        # document with no frontmatter description would get its own "# Title" as summary.
        heading_line_numbers = {line_no for line_no, _ in heading_lines}
        for offset, line in enumerate(fm.body.splitlines()):
            line_no = fm.body_start_line + offset
            if line_no in heading_line_numbers:
                continue
            if line.strip():
                summary = line.strip()[:200]
                break

    return title, summary


def _doc_timestamp_from_filename(relative_path: str) -> tuple[str | None, str | None]:
    filename = relative_path.rsplit("/", 1)[-1]
    match = _FILENAME_DATE_RE.match(filename)
    if match:
        return match.group(1), "filename"
    return None, None


def _doc_timestamp_with_heading_fallback(fm: Frontmatter, relative_path: str) -> tuple[str | None, str | None]:
    timestamp, source = _doc_timestamp_from_filename(relative_path)
    if timestamp is not None:
        return timestamp, source
    for _, heading_text in atx_headings(fm.body, fm.body_start_line):
        match = _HEADING_DATE_RE.search(heading_text)
        if match:
            return match.group(1), "heading"
    return None, None


def _enumerate_repo_files(ctx: AdapterContext, root_path: Path, source_root_id: str) -> Iterator[SourceFile]:
    if ctx.repo is None or ctx.repo.status != "ok" or ctx.repo.main_checkout is None:
        return
    for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
        stat = path.stat()
        relative = path.relative_to(root_path).as_posix()
        yield SourceFile(
            source_root_id=source_root_id, relative_path=relative,
            canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
        )


class SuperpowersDocsAdapter:
    kind = "superpowers_docs"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, f"superpowers_docs:{ctx.repo.repo_identity}")

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp_from_filename(snap.file.relative_path)

        signals: list[DerivedSignal] = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body), checkbox_progress_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        ownership_hints = (OwnershipHint(kind="repo_identity", value=ctx.repo.repo_identity, evidence=ctx.repo.repo_identity),)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class RememberNotesAdapter:
    kind = "remember_notes"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, f"remember_notes:{ctx.repo.repo_identity}")

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp_with_heading_fallback(fm, snap.file.relative_path)

        signals: list[DerivedSignal] = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        ownership_hints = (OwnershipHint(kind="repo_identity", value=ctx.repo.repo_identity, evidence=ctx.repo.repo_identity),)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_artifacts.py -v`
Expected: PASS（6 passed）

- [ ] **Step 10: Commit**
```bash
git add src/agent_context/adapters/artifacts.py tests/adapters/test_artifacts.py
git commit -m "Add superpowers_docs and remember_notes adapters" -m "Both are discovered per-repo via RepoRecord; superpowers_docs adds checkbox_progress signal, remember_notes falls back from filename date to a heading date, and today-*.md intentionally also matches today-<date>.done.md."
```

---

### Task 10：Codex adapters

**Files:**
- Create: `src/agent_context/adapters/codex.py`
- Test: `tests/adapters/test_codex.py`

**Interfaces:**
- Consumes: `AdapterContext`, `ParsedDocument`, `SourceFile`, `SourceSnapshot`, `safe_walk` from `agent_context.adapters.base`（Task 7）; `chunk_markdown` from `agent_context.adapters.chunker`（Task 7）; `Frontmatter`, `normalize_text` from `agent_context.metadata.frontmatter`（Task 2）; `atx_headings`, `explicit_stale_marker_v1`, `lifecycle_words_v1` from `agent_context.metadata.signals`（Task 3）; `MetadataCandidates` from `agent_context.metadata.resolver`（Task 6）; `OwnershipHint` from `agent_context.ownership.resolver`（Task 5）
- Produces: `CodexRolloutSummariesAdapter`、`CodexRawMemoriesAdapter`（皆為 `kind`/`version="v1"` 的 `Adapter`，類別名稱為本 task 自訂）被 Task 11（`ADAPTERS` registry）消費。

> 註：Task 5 修訂後，本 task 原本「`parse` 不得做 I/O」與 spec 3.5「ownership 證據為 header `cwd`，套用 3.4 流程」之間的張力已解除：`parse()` 只把 header 的 `cwd` 包成 `OwnershipHint(kind="path", value=cwd, ...)`（純字串操作，`cwd` 缺失時不產生任何 hint），完全不呼叫 `ProjectResolver`。真正需要呼叫 `git_info()` 的 3.4 完整流程（`for_path()`）由 Task 11 的 orchestrator 在 `parse()` 之後透過 `resolve_hints()` 呼叫，因此 `codex_rollout_summaries` 現在可以拿到與 spec 3.4 完全一致的 ownership 解析度，不再是降級版本。

- [ ] **Step 1: Write the failing test（`codex_rollout_summaries`）**

```python
# tests/adapters/test_codex.py
from pathlib import Path

import pytest

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.codex import CodexRawMemoriesAdapter, CodexRolloutSummariesAdapter
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, max_file_bytes=1_000_000, chunked=False):
    return SourceKindPolicy(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT if kind == "codex_rollout_summaries" else Authority.UNKNOWN,
        default_authority=Authority.ARTIFACT if kind == "codex_rollout_summaries" else Authority.UNKNOWN,
        default_scope=Scope.PROJECT if kind == "codex_rollout_summaries" else Scope.GLOBAL,
        default_policy=RetrievalPolicy.MANUAL_ONLY, include_globs=("*.md",), exclude_globs=(),
        status_map={}, max_file_bytes=max_file_bytes, chunked=chunked,
    )


def _ctx(kind, root_path, **policy_kwargs):
    root = SourceRoot(source_root_id=f"{kind}-root", kind=kind, path=root_path, canonical=False, required=True)
    return AdapterContext(root=root, repo=None, policy=_policy(kind, **policy_kwargs))


def _parse_file(adapter, ctx, path: Path, root_path: Path, relative_path: str | None = None) -> ParsedDocument:
    stat = path.stat()
    relative = relative_path if relative_path is not None else path.relative_to(root_path).as_posix()
    source_file = SourceFile(source_root_id=ctx.root.source_root_id, relative_path=relative, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


_ROLLOUT_HEADER = (
    "thread_id: abc123\n"
    "updated_at: 2026-09-15T10:30:00Z\n"
    "cwd: /Users/eason_tseng/playground/asurada\n"
    "git_branch: main\n"
    "\n"
)


def test_codex_rollout_summaries_enumerate_finds_markdown_files(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n").encode("utf-8"))
    write_bytes_file(tmp_path / "b.md", (_ROLLOUT_HEADER + "# Summary B\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    files = sorted(f.relative_path for f in CodexRolloutSummariesAdapter().enumerate(ctx, tmp_path))
    assert files == ["a.md", "b.md"]


def test_codex_rollout_summaries_parse_reads_updated_at_as_doc_timestamp(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n\nFirst line.\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-15T10:30:00Z"
    assert doc.doc_timestamp_source == "header.updated_at"
    assert doc.title == "Summary A"
    assert doc.summary == "First line."


def test_codex_rollout_summaries_parse_falls_back_to_filename_timestamp(tmp_path, write_bytes_file):
    header_without_updated_at = "thread_id: abc123\ncwd: /Users/eason_tseng/playground/asurada\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "2026-09-20-session.md", (header_without_updated_at + "# Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-20"
    assert doc.doc_timestamp_source == "filename"


def test_codex_rollout_summaries_parse_ignores_mtime_when_no_timestamp_available(tmp_path, write_bytes_file):
    header_without_dates = "thread_id: abc123\ncwd: /Users/eason_tseng/playground/asurada\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "session-no-date.md", (header_without_dates + "# Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp is None
    assert doc.doc_timestamp_source is None


def test_codex_rollout_summaries_parse_emits_a_pure_path_hint_from_header_cwd(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "path"
    assert hint.value == "/Users/eason_tseng/playground/asurada"


def test_codex_rollout_summaries_parse_emits_no_hint_when_cwd_is_missing(tmp_path, write_bytes_file):
    header_without_cwd = "thread_id: abc123\nupdated_at: 2026-09-15T10:30:00Z\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "a.md", (header_without_cwd + "# Summary A\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.ownership_hints == ()


def test_codex_rollout_summaries_parse_detects_stale_marker_heading(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "## 【已失效】 Old Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert any(s.signal == "explicit_stale_marker" for s in doc.signals)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_codex.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.adapters.codex'`

- [ ] **Step 3: Write minimal implementation（`CodexRolloutSummariesAdapter`）**

```python
# src/agent_context/adapters/codex.py
"""Codex adapters: plain-text-header rollout summaries and the single raw_memories.md file (spec 3.5)."""
from __future__ import annotations

import re
import stat
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, normalize_text
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import atx_headings, explicit_stale_marker_v1, lifecycle_words_v1
from agent_context.ownership.resolver import OwnershipHint

_HEADER_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s?(.*)$")
_FILENAME_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _parse_plain_header(text: str) -> tuple[dict[str, str], str, int]:
    lines = text.split("\n")
    header: dict[str, str] = {}
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            idx += 1
            break
        match = _HEADER_LINE_RE.match(line)
        if not match:
            break
        header[match.group(1)] = match.group(2).strip()
        idx += 1
    body = "\n".join(lines[idx:])
    return header, body, idx + 1


def _title_and_summary_from_body(fm: Frontmatter) -> tuple[str | None, str | None]:
    heading_lines = atx_headings(fm.body, fm.body_start_line)
    title = None
    for _, heading_text in heading_lines:
        if heading_text.strip():
            title = heading_text.strip()
            break
    summary = None
    heading_line_numbers = {line_no for line_no, _ in heading_lines}
    for offset, line in enumerate(fm.body.splitlines()):
        line_no = fm.body_start_line + offset
        if line_no in heading_line_numbers:
            continue
        if line.strip():
            summary = line.strip()[:200]
            break
    return title, summary


class CodexRolloutSummariesAdapter:
    kind = "codex_rollout_summaries"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.root is not None
        for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
            stat = path.stat()
            relative = path.relative_to(root_path).as_posix()
            yield SourceFile(
                source_root_id=ctx.root.source_root_id, relative_path=relative,
                canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
            )

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        text = normalize_text(snap.data.decode("utf-8"))
        header, body, body_start_line = _parse_plain_header(text)
        fm = Frontmatter(present=False, data={}, raw_lines=(), start_line=0, body=body, body_start_line=body_start_line, issues=())
        title, summary = _title_and_summary_from_body(fm)

        doc_timestamp = header.get("updated_at") or None
        doc_timestamp_source = "header.updated_at" if doc_timestamp else None
        if doc_timestamp is None:
            match = _FILENAME_DATE_RE.search(snap.file.relative_path)
            if match:
                doc_timestamp, doc_timestamp_source = match.group(1), "filename"

        signals = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        header_cwd = header.get("cwd")
        ownership_hints = (OwnershipHint(kind="path", value=header_cwd, evidence="header cwd"),) if header_cwd else ()

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_codex.py -v -k rollout`
Expected: PASS（7 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/adapters/codex.py tests/adapters/test_codex.py
git commit -m "Add codex_rollout_summaries adapter with plain-text header parsing" -m "Parses the non-YAML key:value header, prefers updated_at over filename over mtime for doc_timestamp, and emits a pure path hint from header cwd (no hint when cwd is missing) so parse() stays I/O-free."
```

- [ ] **Step 6: Write the failing test（`codex_raw_memories`，root 為單一檔案）**

```python
# tests/adapters/test_codex.py（追加內容）

def test_codex_raw_memories_enumerate_yields_single_file_when_root_is_a_file(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "raw_memories.md", b"Some unstructured content.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    files = list(CodexRawMemoriesAdapter().enumerate(ctx, path))
    assert len(files) == 1
    assert files[0].relative_path == "raw_memories.md"
    assert files[0].canonical_path == path


def test_codex_raw_memories_enumerate_yields_nothing_when_root_is_not_a_file(tmp_path):
    missing = tmp_path / "does-not-exist.md"
    ctx = _ctx("codex_raw_memories", missing, chunked=True, max_file_bytes=4_000_000)
    assert list(CodexRawMemoriesAdapter().enumerate(ctx, missing)) == []


def test_codex_raw_memories_enumerate_propagates_oserror_from_root_stat(tmp_path, write_bytes_file, monkeypatch):
    # root_path.is_file() is NOT used (see enumerate()'s own comment): on Python 3.14,
    # Path.is_file() delegates to os.path.isfile(), which calls the module-level os.stat()
    # and itself catches OSError, returning False — so a PermissionError while stat'ing
    # root_path would silently yield zero files with no error instead of surfacing as an
    # enumeration_error, indistinguishable from "raw_memories.md just doesn't exist yet".
    # Patching os.stat (not Path.stat) is what actually exercises that swallow path, since
    # is_file()/isfile() never go through the Path.stat() method at all.
    import os

    path = write_bytes_file(tmp_path / "raw_memories.md", b"Some unstructured content.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)

    real_stat = os.stat

    def _flaky_stat(p, *args, **kwargs):
        if os.fspath(p) == str(path):
            raise PermissionError("simulated permission error")
        return real_stat(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _flaky_stat)
    with pytest.raises(OSError):
        list(CodexRawMemoriesAdapter().enumerate(ctx, path))


def test_codex_raw_memories_parse_has_no_ownership_hints(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "raw_memories.md", b"Just a single unstructured paragraph.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    doc = _parse_file(CodexRawMemoriesAdapter(), ctx, path, path, relative_path="raw_memories.md")
    assert doc.ownership_hints == ()


def test_codex_raw_memories_parse_chunks_large_unstructured_content(tmp_path, write_bytes_file):
    paragraphs = "\n\n".join(f"Paragraph {i} with some filler text to pad it out a bit." for i in range(100))
    path = write_bytes_file(tmp_path / "raw_memories.md", paragraphs.encode("utf-8"))
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    doc = _parse_file(CodexRawMemoriesAdapter(), ctx, path, path, relative_path="raw_memories.md")
    assert len(doc.chunks) > 1
    for chunk in doc.chunks:
        assert len(chunk.text) <= 1500
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/adapters/test_codex.py -v -k raw_memories`
Expected: FAIL with `AttributeError: module 'agent_context.adapters.codex' has no attribute 'CodexRawMemoriesAdapter'`

- [ ] **Step 8: Write minimal implementation**

追加到 `src/agent_context/adapters/codex.py`：

```python
class CodexRawMemoriesAdapter:
    kind = "codex_raw_memories"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.root is not None
        # root_path.is_file() is deliberately NOT used: on Python 3.14 it catches OSError
        # internally and returns False, so a PermissionError while stat'ing root_path would
        # silently yield zero files with no error instead of surfacing as an
        # enumeration_error. .stat() (follows symlinks, same as is_file()'s semantics) is
        # called directly instead; FileNotFoundError means "nothing to enumerate" (the
        # normal case when root_path isn't configured/created yet), any other OSError
        # propagates to the caller as a whole-source enumeration failure.
        try:
            st = root_path.stat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        yield SourceFile(
            source_root_id=ctx.root.source_root_id, relative_path=root_path.name,
            canonical_path=root_path, size=st.st_size, mtime_ns=st.st_mtime_ns,
        )

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        text = normalize_text(snap.data.decode("utf-8"))
        fm = Frontmatter(present=False, data={}, raw_lines=(), start_line=0, body=text, body_start_line=1, issues=())
        title, summary = _title_and_summary_from_body(fm)

        signals = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=tuple(signals), doc_timestamp=None, doc_timestamp_source=None, memory_type=None,
        )
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/adapters/test_codex.py -v`
Expected: PASS（全部 11 個測試通過）

- [ ] **Step 10: Commit**
```bash
git add src/agent_context/adapters/codex.py tests/adapters/test_codex.py
git commit -m "Add codex_raw_memories adapter for the single large unstructured file" -m "enumerate() treats root_path as a file (not a directory), yielding at most one SourceFile; parse() reuses chunk_markdown as-is since it already degrades gracefully to size-based splitting without headings."
```

---

### Task 11：`inventory` 與 CLI

**Files:**
- Create: `src/agent_context/inventory.py`
- Modify: `src/agent_context/adapters/__init__.py`（新增 `ADAPTERS` registry）
- Modify: `src/agent_context/cli.py`（新增 `inventory` 子命令）
- Test: `tests/test_inventory.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: 全部 7 個 adapter 類別（Task 8、9、10）; `discover_repos`, `RepoRecord` from `agent_context.adapters.discovery`（Task 9）; `AdapterContext`, `IngestError`, `SourceFile`, `read_snapshot`, `parse_or_error` from `agent_context.adapters.base`（Task 7）; `ResolveInput`, `ResolvedMetadata`, `PolicyResolver` from `agent_context.metadata.resolver`（Task 6）; `OwnershipResult`, `ProjectResolver` from `agent_context.ownership.resolver`（Task 5）; `build_slug_index`, `SlugDirectoryIndex`, `SlugIndexError` from `agent_context.ownership.slug`（Task 5）; `AppConfig`, `SourceKindPolicy`, `SourceRoot`, `StatusMapping`, `load_config` from `agent_context.config`（Task 4）
- Produces:
  ```python
  @dataclass(frozen=True)
  class FieldCounts:
      files_with_valid_frontmatter_field: int; files_with_text_occurrence: int
      files_with_invalid_frontmatter_field: int; occurrence_count: int
  @dataclass(frozen=True)
  class SourceInventory:
      source_root_id: str; kind: str; file_count: int; parsed_file_count: int; total_bytes: int
      fields: Mapping[str, FieldCounts]
      quality: Mapping[str, int]
      ingest_errors: tuple[IngestError, ...]
      status_values: Mapping[str, int]
      effective_policy_counts: Mapping[str, int]
      ownership_counts: Mapping[str, int]
      enumeration_error: str | None
  @dataclass(frozen=True)
  class InventoryReport: generated_at: str; sources: tuple[SourceInventory, ...]; repos: tuple[RepoRecord, ...]; slug_index_errors: tuple[SlugIndexError, ...] = ()
  def run_inventory(config: AppConfig) -> InventoryReport
  def report_to_json(report: InventoryReport) -> str
  def report_to_markdown(report: InventoryReport) -> str

  # cli.py
  def main(argv: Sequence[str] | None = None) -> int
      # agent-context inventory [--config-dir PATH] [--local-config PATH] [--format json|markdown] [--output PATH]
  ```

> 註：`files_with_text_occurrence`／`occurrence_count` 對欄位名稱 `metadata.type` 同時比對兩種結構上互斥的寫法並加總：字面子字串 `"metadata.type"`（例如出現在 prose 裡）、以及正規表示式 `metadata:\s*\n\s+type:` 比對的巢狀 YAML 寫法（`metadata:` 換行後縮排接 `type:`，auto memory 最常見的實際寫法，字面子字串比對不到）。兩個 pattern 不可能比對到同一段字元（一個要求 `metadata` 與 `type` 之間有字面的 `.`，另一個要求 `:` 接換行），所以兩者的計數直接相加不會重複計算同一次出現。其餘追蹤欄位仍只用 `field_name in full_text` 的字面子字串比對。spec 2.8 只定義「全文任何位置出現該欄位名稱」，`metadata.type` 是唯一一個在常見寫法裡「欄位名稱」本身不會逐字出現的追蹤欄位，所以需要這個例外；三個 text-occurrence 類計數本來就只用於資料品質報告，不影響權威判定（spec 2.8：「權威判定只採用 `files_with_valid_frontmatter_field`」）。
>
> 註：`files_with_valid_frontmatter_field`／`files_with_invalid_frontmatter_field` 判斷「有效」分兩層：型別（`verified_on` 接受 `str` 或 `datetime.date`，其餘追蹤欄位要求 `str`）與允許值。允許值檢查覆蓋三類欄位：(1) 固定、不依賴 policy 的值域 —— `lifecycle`（`Lifecycle` enum 四個值加上 `deprecated` 別名，與 `PolicyResolver._frontmatter_lifecycle()` 的讀法一致）、`type` 與 `metadata.type`（`{user, feedback, project, reference}`，對齊 auto memory 的 `memory_type` 分類）；(2) `verified_on` —— 必須是 `datetime.date` 或可被 `datetime.date.fromisoformat()` 解析的 ISO 日期字串，否則判定無效且 quality kind 為 `invalid_date`；(3) `status` —— 必須是該文件所屬 source kind 自己的 `ctx.policy.status_map`（`_accumulate_inventory` 本來就持有 `ctx.policy`，取值方式與 `PolicyResolver._frontmatter_lifecycle()` 一致：`str(value).strip().lower()` 查表）的 key；`status_map` 為空字典的 source kind（代表這個 kind 根本沒宣告任何 status）沒有任何 bypass——空字典沒有任何合法 key，所以任何 status 值都判定無效，這是空字典本身的字面意義，不是「這個 kind 不限制 status」的特例。型別錯誤的 quality kind 是 `type_error`；允許值錯誤（`lifecycle`／`type`／`metadata.type`／`status` 不在值域內）統一算 `enum_invalid`。
>
> 註：`quality` 計數改為統計 `resolved.quality_issues`（`PolicyResolver.resolve()` 的輸出）而不是 `fm.issues`：前者本來就是後者的超集（resolver 一開始以 `list(fm.issues)` 作為起點，再疊加 `enum_invalid`／`ceiling_clamped`／`unknown_policy_signal`），只統計一次才不會把 frontmatter 層級的問題算兩次，同時涵蓋 resolver 層級才會出現的問題種類。
>
> 註：discovered source（`superpowers_docs`／`remember_notes`）的 `root_is_canonical` 固定傳 `False`——這兩種 kind 的 `authority_ceiling` 一律是 `artifact`（Task 4 設定），不可能達到 `approved`，因此 canonical 與否不影響其 `PolicyResolver.resolve()` 結果，固定 `False` 是安全的簡化。
>
> 註：**Plan 2 的 `reconcile` 依賴的契約**：`enumeration_error` 不是 `None` 的 source，代表這次列舉根本沒有跑完（spec 3.8「該 source 的 reconciliation 失敗；不得把該 root 的既有文件視為已刪除」），`file_count`／`fields`／`quality` 等在這種情況下全部是空值或 0，**不代表這個 source 底下真的沒有文件**。Plan 2 的 `reconcile` 在比對「這次列舉到的文件」與「index 裡既有的文件」時，遇到 `enumeration_error` 的 source 必須整個跳過差異比對（保留 index 裡既有的文件不動），不能因為這次列舉結果是空的就把既有文件當作已刪除去清掉。這個 task（`inventory`）只負責忠實回報 `enumeration_error`，不做任何刪除或比對；上述刪除保護是 Plan 2 的責任，Plan 2 的 `reconcile` 測試會驗證這一點。
>
> 註：`ownership_counts` 的 key 固定是 `ProjectResolver.resolve_hints()` 回傳的 `OwnershipResult.status`（`resolved`／`unknown`／`conflict`）三者之一；global kind（`approved_memory`、`review_memory`、`codex_raw_memories`，`ownership_hints` 恆為 `()`）的文件 `resolve_hints()` 回傳 `None`，不計入 `ownership_counts`（而不是另開第四個 bucket），因為 ownership 概念本來就不適用於這些 kind。`run_inventory` 現在額外呼叫 `build_slug_index(config.local.scan_roots)` 一次，建立好的 `SlugDirectoryIndex` 傳入唯一一個 `ProjectResolver` 實例，所有來源共用。
>
> 註：`file_count` 與新增的 `parsed_file_count` 是兩個不同的計數（spec 2.8：「列舉到的實體檔案數」）。`file_count` 在 `enumerate()` 跑完、檔案清單 `file_list` 成形時就已確定（`len(file_list)`），不受後續 decode／parse 是否成功影響；`parsed_file_count` 只在 `read_snapshot()` 與 `parse_or_error()` 都成功後才遞增。解碼或剖析失敗的檔案計入 `file_count`、不計入 `parsed_file_count`，並以 `IngestError` 的形式出現在 `ingest_errors` 裡；`fields`／`status_values`／`effective_policy_counts`／`ownership_counts`／`quality` 這些逐欄位的計數，全部只統計成功剖析的檔案（因為失敗的檔案根本沒有可讀的 frontmatter），所以它們的分母是 `parsed_file_count` 而不是 `file_count`。

- [ ] **Step 1: Write the failing test（`run_inventory`／`report_to_json`／`report_to_markdown`，涵蓋 Review Focus 第 5 項的 unicode／空白檔名）**

```python
# tests/test_inventory.py
import json
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.inventory import report_to_json, report_to_markdown, run_inventory
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=(), overrides=None):
    policies = {"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()}
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={}),
        local=local,
    )


def test_adapters_registry_keys_match_known_kinds():
    # The config loader validates roots[].kind / discovered_sources[].kind against
    # KNOWN_KINDS (Task 4) instead of importing agent_context.adapters directly, to avoid
    # Task 4 depending on Tasks 7-10's adapter modules. This test is the single place that
    # proves the two sets never drift apart.
    from agent_context.adapters import ADAPTERS
    from agent_context.config.models import KNOWN_KINDS

    assert set(ADAPTERS.keys()) == set(KNOWN_KINDS)


def test_run_inventory_counts_files_and_valid_fields(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert len(report.sources) == 1
    source = report.sources[0]
    assert source.file_count == 2
    assert source.fields["name"].files_with_valid_frontmatter_field == 2
    assert source.fields["verified_on"].files_with_valid_frontmatter_field == 1
    assert source.enumeration_error is None


def test_run_inventory_records_enumeration_error_for_missing_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].enumeration_error is not None
    assert report.sources[0].file_count == 0


def test_run_inventory_records_ingest_error_for_non_utf8_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    source = report.sources[0]
    # file_count is the number of ENUMERATED physical files (spec 2.8), including ones
    # that later fail decode/parse; parsed_file_count only counts successful parses.
    assert source.file_count == 2
    assert source.parsed_file_count == 1
    assert len(source.ingest_errors) == 1
    assert source.ingest_errors[0].error_kind == "utf8_decode"


def test_run_inventory_handles_unicode_and_space_filenames(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "中文 筆記 with space.md", b"---\nname: note\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].file_count == 1
    assert report.sources[0].ingest_errors == ()


def test_run_inventory_computes_effective_policy_counts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].effective_policy_counts == {"auto-body": 1}


def test_run_inventory_discovers_repo_scoped_superpowers_docs(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n\n- [x] done\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert len(report.sources) == 1
    assert report.sources[0].file_count == 1
    assert report.sources[0].source_root_id.startswith("superpowers_docs:")
    assert len(report.repos) == 1
    assert report.repos[0].status == "ok"


def test_run_inventory_reports_enumeration_error_for_missing_scan_root_path(tmp_path):
    # The scan_root_id reference itself is valid (config validation already rejects a
    # dangling discovered_sources.scan_root_id at load time); this is the scan root's PATH
    # not existing on disk at run time. Must surface as an enumeration_error on the source,
    # not crash run_inventory() and not silently report zero sources.
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert len(report.sources) == 1
    assert report.sources[0].enumeration_error is not None
    assert report.sources[0].source_root_id == "superpowers_docs:pg"


def test_run_inventory_nested_permission_error_fails_only_that_source(tmp_path, write_bytes_file, monkeypatch):
    write_bytes_file(tmp_path / "blocked_root" / "blocked" / "inner.md", b"---\nname: x\n---\nBody.\n")
    write_bytes_file(tmp_path / "clean_root" / "a.md", b"---\nname: a\n---\nBody.\n")
    blocked_dir = tmp_path / "blocked_root" / "blocked"

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked_dir:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    blocked_root = SourceRoot(source_root_id="blocked-root", kind="approved_memory", path=tmp_path / "blocked_root", canonical=False, required=True)
    clean_root = SourceRoot(source_root_id="clean-root", kind="approved_memory", path=tmp_path / "clean_root", canonical=False, required=True)
    config = _config(tmp_path, roots=[blocked_root, clean_root])

    report = run_inventory(config)

    by_id = {src.source_root_id: src for src in report.sources}
    assert by_id["blocked-root"].enumeration_error is not None
    assert by_id["clean-root"].enumeration_error is None
    assert by_id["clean-root"].file_count == 1


def test_run_inventory_surfaces_slug_index_errors(tmp_path, monkeypatch):
    # build_slug_index() runs independently of discovered_sources/roots (it's keyed off
    # config.local.scan_roots alone), so a scan_root with a nested unreadable directory and
    # NO roots/discovered_sources isolates slug_index_errors from enumeration_error — this
    # failure has nowhere else to surface except the report-level field.
    (tmp_path / "good").mkdir()
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])

    report = run_inventory(config)

    assert len(report.slug_index_errors) == 1
    assert report.slug_index_errors[0].scan_root_id == "pg"
    assert "simulated permission error" in report.slug_index_errors[0].message


def test_run_inventory_reports_resolved_ownership_count_for_repo_identity_hint(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])

    report = run_inventory(config)

    assert report.sources[0].ownership_counts == {"resolved": 1}


def test_run_inventory_reports_unknown_ownership_count_for_orphan_auto_memory_slug(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "auto-memory" / "orphan-slug" / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    assert report.sources[0].ownership_counts == {"unknown": 1}


def test_run_inventory_completes_with_ownership_unknown_and_manual_only_when_indexed_dir_becomes_unreadable(
    tmp_path, write_bytes_file, monkeypatch
):
    # The race this guards: build_slug_index() successfully indexes a directory, but by the
    # time a later document's ownership gets resolved against that same directory (now via
    # directory_project_id()'s strict canonicalization), it has become unreadable. This must
    # NOT abort run_inventory() for the whole source — ProjectResolver's public methods fail
    # closed into "unknown" per spec 3.4/7.5, which in turn makes PolicyResolver's existing
    # ownership_cap.unknown rule cap this project-scoped document to manual-only.
    #
    # The os.lstat block is armed only AFTER build_slug_index() has already run (wrapping
    # inventory.build_slug_index to arm a flag post-indexing) — otherwise the directory
    # would never get indexed in the first place, and this would test "orphan slug" (already
    # covered above) instead of "indexed, then became unreadable".
    import os

    import agent_context.inventory as inventory_module
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)

    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="pg", path=project_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={}),
        local=local,
    )

    real_build_slug_index = inventory_module.build_slug_index
    real_lstat = os.lstat
    armed = {"on": False}

    def _flaky_lstat(path, *args, **kwargs):
        if armed["on"] and os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    def _build_slug_index_then_arm(scan_roots):
        index = real_build_slug_index(scan_roots)
        armed["on"] = True
        return index

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    monkeypatch.setattr(inventory_module, "build_slug_index", _build_slug_index_then_arm)

    report = run_inventory(config)

    source = report.sources[0]
    assert source.enumeration_error is None
    assert source.file_count == 1
    assert source.ownership_counts == {"unknown": 1}
    assert source.effective_policy_counts == {"manual-only": 1}


def test_run_inventory_ownership_unknown_and_manual_only_when_a_resolved_alias_coexists_with_a_resolution_error(
    tmp_path, write_bytes_file, monkeypatch
):
    # Distinct from the test above: this specifically exercises merge()'s fail-open bug —
    # a claude_slug_alias override gives a VALID, resolvable claim alongside the
    # resolution_error from the indexed directory becoming unreadable. Before the fix,
    # merge() only looked at claims with a project_id, so the alias alone would make this
    # document look "resolved" (and therefore get the full auto-hint policy, not
    # manual-only) even though the forward-match directory's identity was never confirmed.
    import os

    import agent_context.inventory as inventory_module
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    project_canonical = project_dir.resolve()
    slug = claude_slug(project_canonical)

    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    scan_root = ScanRoot(scan_root_id="pg", path=project_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={slug: "alias-project"}, repo_identity_aliases={}),
        local=local,
    )

    real_build_slug_index = inventory_module.build_slug_index
    real_lstat = os.lstat
    armed = {"on": False}

    def _flaky_lstat(path, *args, **kwargs):
        if armed["on"] and os.fspath(path) == str(project_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    def _build_slug_index_then_arm(scan_roots):
        index = real_build_slug_index(scan_roots)
        armed["on"] = True
        return index

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    monkeypatch.setattr(inventory_module, "build_slug_index", _build_slug_index_then_arm)

    report = run_inventory(config)

    source = report.sources[0]
    assert source.enumeration_error is None
    assert source.file_count == 1
    assert source.ownership_counts == {"unknown": 1}
    assert source.effective_policy_counts == {"manual-only": 1}


def test_report_to_json_round_trips_source_root_id(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    assert parsed["sources"][0]["source_root_id"] == "approved-memory"


def test_report_to_json_includes_parsed_file_count(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    source = parsed["sources"][0]
    assert source["file_count"] == 2
    assert source["parsed_file_count"] == 1


def test_report_to_json_includes_slug_index_errors(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])
    report = run_inventory(config)

    parsed = json.loads(report_to_json(report))
    assert len(parsed["slug_index_errors"]) == 1
    assert parsed["slug_index_errors"][0]["scan_root_id"] == "pg"


def test_report_to_markdown_contains_source_root_id_and_policy_counts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "approved-memory" in markdown
    assert "auto-body" in markdown


def test_report_to_markdown_contains_ownership_section(tmp_path, gitutil, write_bytes_file):
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    write_bytes_file(repo / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# Plan A\n")
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[discovered])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Ownership" in markdown
    assert "resolved: 1" in markdown


def test_report_to_markdown_contains_slug_index_errors_section(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Slug index errors" in markdown
    assert "[pg]" in markdown
    assert "simulated permission error" in markdown


def test_report_to_markdown_contains_field_counts_and_ingest_errors(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    report = run_inventory(config)

    markdown = report_to_markdown(report)

    assert "## Field counts" in markdown
    assert "| name |" in markdown
    assert "## Ingest errors" in markdown
    assert "utf8_decode" in markdown
    assert "approved-memory:bad.md" in markdown
    # Sources table: file_count (enumerated, before chunking) vs parsed_file_count
    # (successfully parsed) must both be visible and distinguishable.
    sources_section = markdown.split("## Sources", 1)[1].split("##", 1)[0]
    assert "parsed_file_count" in sources_section
    source_row = next(line for line in sources_section.splitlines() if "approved-memory" in line)
    cells = [cell.strip() for cell in source_row.strip().strip("|").split("|")]
    assert cells[2] == "2"  # file_count
    assert cells[3] == "1"  # parsed_file_count


def test_run_inventory_counts_lifecycle_with_disallowed_value_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["lifecycle"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    # "lifecycle" is flagged by BOTH _classify_field (field-counts layer) AND
    # PolicyResolver._frontmatter_lifecycle() (resolved.quality_issues layer) for the same
    # document — one bad field in one file must still yield exactly 1 in quality, not 2.
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_two_different_bad_fields_in_one_file_as_two(tmp_path, write_bytes_file):
    # "lifecycle" overlaps between _classify_field and PolicyResolver (see the test above);
    # "status" does not (PolicyResolver never resolves a "status" dimension). One bad
    # lifecycle (deduplicated to 1) plus one bad status (status_map={} means every status
    # value is invalid, per test_run_inventory_counts_status_as_invalid_when_status_map_is_empty)
    # in the SAME file are two DIFFERENT fields, so the generic (field, kind) dedup key must
    # keep them separate: total enum_invalid must be 2, not collapsed to 1.
    write_bytes_file(
        tmp_path / "approved" / "a.md",
        b"---\nname: a\nlifecycle: definitely-not-a-real-value\nstatus: invented\n---\nBody.\n",
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 2


def test_run_inventory_counts_same_bad_field_in_two_files_as_two(tmp_path, write_bytes_file):
    # The dedup key set is per-document, not per-source: the SAME bad field (lifecycle) in
    # TWO different files must still contribute 2 to quality, one from each file's own
    # independent dedup — the merge must never accidentally dedup ACROSS documents.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\nlifecycle: definitely-not-a-real-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 2


def test_quality_issue_key_distinguishes_two_unknown_policy_signals_but_merges_same_field_and_kind():
    # No current adapter rule set can actually produce more than one "unknown_policy_signal"
    # issue in a single real document (the skeleton's only effect="policy" rule,
    # explicit_stale_marker_v1, is whitelisted — see _ALLOWED_POLICY_SIGNALS), so this tests
    # _quality_issue_key directly rather than through run_inventory(): it is the exact
    # mechanism _accumulate_inventory uses to decide "same problem, dedup" vs "different
    # problem, count separately", and this is the only way to exercise the
    # "two distinct unknown policy signals must not collapse" case.
    from agent_context.inventory import _quality_issue_key
    from agent_context.metadata.frontmatter import QualityIssue

    signal_a = QualityIssue(field=None, kind="unknown_policy_signal", detail="unrecognized policy-effect signal: foo.v1")
    signal_b = QualityIssue(field=None, kind="unknown_policy_signal", detail="unrecognized policy-effect signal: bar.v1")
    assert _quality_issue_key(signal_a) != _quality_issue_key(signal_b)

    lifecycle_from_resolver = QualityIssue(field="lifecycle", kind="enum_invalid", detail="lifecycle='bogus' is not valid")
    assert _quality_issue_key(lifecycle_from_resolver) == ("lifecycle", "enum_invalid")


def test_run_inventory_quality_counts_include_resolver_level_issues(tmp_path, write_bytes_file):
    # "scope: not-a-real-scope" is a type-correct string but not a valid Scope value — this
    # is caught by PolicyResolver.resolve() (enum_invalid), not by frontmatter parsing, so
    # it only shows up in resolved.quality_issues, not fm.issues.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nscope: not-a-real-scope\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_quality_classifies_list_lifecycle_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    # "lifecycle" is tracked by BOTH inventory._classify_field AND PolicyResolver (via
    # resolved.quality_issues) — classify_enum_value() must give the SAME answer in both
    # layers (a non-string raw value is "type_error", never "enum_invalid"), and the
    # (field, kind) dedup must still collapse the two layers' agreeing reports into one.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nlifecycle: [active]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_authority_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    # "authority" is NOT a field inventory._classify_field tracks at all — this exercises
    # classify_enum_value() purely through PolicyResolver.resolve()'s resolved.quality_issues
    # path (_resolve_dimension), proving the shared classifier fixes the dimensions that
    # have no inventory-side counterpart to (accidentally) agree with.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nauthority: [approved]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_scope_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nscope: [global]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_quality_classifies_list_retrieval_policy_as_type_error_not_enum_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nretrieval_policy: [auto-body]\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    assert report.sources[0].quality.get("type_error") == 1
    assert report.sources[0].quality.get("enum_invalid") is None


def test_run_inventory_counts_memory_type_with_disallowed_value_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\ntype: invented-value\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["type"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_status_against_policy_status_map(tmp_path, write_bytes_file):
    # This test uses a policy with a real status_map entry so "approved" (a key) and
    # "made-up-status" (not a key) produce different, meaningful results; see
    # test_run_inventory_counts_status_as_invalid_when_status_map_is_empty below for the
    # status_map={} case (every status value is invalid — no bypass).
    from agent_context.config.models import StatusMapping

    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\nstatus: approved\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"---\nname: b\nstatus: made-up-status\n---\nBody.\n")
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(),
        status_map={"approved": StatusMapping(review_state="approved", lifecycle=None)},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(
        policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={}),
        local=local,
    )

    report = run_inventory(config)

    counts = report.sources[0].fields["status"]
    assert counts.files_with_valid_frontmatter_field == 1
    assert counts.files_with_invalid_frontmatter_field == 1


def test_run_inventory_counts_status_as_invalid_when_status_map_is_empty(tmp_path, write_bytes_file):
    # status_map={} (_approved_policy()'s default) means this source kind declares no
    # statuses at all — spec 2.5's "status 的合法值來自 status_map" then means NO value is a
    # key of an empty map, so every status value must count as invalid. A status_map={}
    # bypass that counted any status as valid would make this check meaningless for every
    # kind that hasn't populated status_map yet.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nstatus: invented\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["status"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("enum_invalid") == 1


def test_run_inventory_counts_verified_on_invalid_date_string_as_invalid(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: definitely-not-a-date\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["verified_on"]
    assert counts.files_with_valid_frontmatter_field == 0
    assert counts.files_with_invalid_frontmatter_field == 1
    assert report.sources[0].quality.get("invalid_date") == 1


def test_run_inventory_file_count_includes_failed_parses_separately_from_parsed_file_count(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "good.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    source = report.sources[0]
    assert source.file_count == 2
    assert source.parsed_file_count == 1
    assert len(source.ingest_errors) == 1


def test_run_inventory_metadata_type_text_occurrence_recognizes_nested_yaml(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nmetadata:\n  type: feedback\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.files_with_valid_frontmatter_field == 1


def test_run_inventory_metadata_type_text_occurrence_recognizes_literal_dotted_form(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nSee metadata.type for details.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.occurrence_count == 1


def test_run_inventory_metadata_type_text_occurrence_counts_both_forms_without_double_counting(tmp_path, write_bytes_file):
    write_bytes_file(
        tmp_path / "approved" / "a.md",
        b"---\nname: a\nmetadata:\n  type: feedback\n---\nSee metadata.type for details.\n",
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    report = run_inventory(config)

    counts = report.sources[0].fields["metadata.type"]
    assert counts.files_with_text_occurrence == 1
    assert counts.occurrence_count == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_inventory.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'agent_context.inventory'`

- [ ] **Step 3: Write minimal implementation**

先在 `src/agent_context/adapters/__init__.py` 新增 registry：

```python
# src/agent_context/adapters/__init__.py
"""Source adapters: enumerate -> read_snapshot -> parse (spec 3.1, 3.5)."""
from __future__ import annotations

from agent_context.adapters.artifacts import RememberNotesAdapter, SuperpowersDocsAdapter
from agent_context.adapters.base import Adapter
from agent_context.adapters.codex import CodexRawMemoriesAdapter, CodexRolloutSummariesAdapter
from agent_context.adapters.memory import ApprovedMemoryAdapter, ClaudeAutoMemoryAdapter, ReviewMemoryAdapter

ADAPTERS: dict[str, Adapter] = {
    "approved_memory": ApprovedMemoryAdapter(),
    "review_memory": ReviewMemoryAdapter(),
    "claude_auto_memory": ClaudeAutoMemoryAdapter(),
    "superpowers_docs": SuperpowersDocsAdapter(),
    "remember_notes": RememberNotesAdapter(),
    "codex_rollout_summaries": CodexRolloutSummariesAdapter(),
    "codex_raw_memories": CodexRawMemoriesAdapter(),
}
```

```python
# src/agent_context/inventory.py
"""Read-only metadata inventory: counts per spec 2.8, combining all adapters and PolicyResolver."""
from __future__ import annotations

import dataclasses
import datetime
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_context.adapters import ADAPTERS
from agent_context.adapters.base import AdapterContext, Adapter, IngestError, SourceFile, parse_or_error, read_snapshot
from agent_context.adapters.discovery import RepoRecord, discover_repos
from agent_context.config.models import AppConfig, SourceKindPolicy, SourceRoot, StatusMapping
from agent_context.metadata.enums import Lifecycle, classify_enum_value
from agent_context.metadata.frontmatter import QualityIssue
from agent_context.metadata.resolver import PolicyResolver, ResolveInput
from agent_context.ownership.resolver import ProjectResolver
from agent_context.ownership.slug import SlugIndexError, build_slug_index

_TRACKED_FIELDS = ("name", "description", "type", "metadata.type", "status", "confidence", "verified_on", "supersedes", "lifecycle")
_EXPECTED_TYPES: dict[str, type | tuple[type, ...]] = {"verified_on": (str, datetime.date)}
_ALLOWED_FIELD_VALUES: dict[str, frozenset[str]] = {
    "type": frozenset({"user", "feedback", "project", "reference"}),
    "metadata.type": frozenset({"user", "feedback", "project", "reference"}),
}
# "metadata.type" can appear in text two structurally disjoint ways: the literal dotted
# name (e.g. mentioned in prose) and the nested YAML shape `metadata:\n  type: ...` (any
# indentation) that real auto-memory frontmatter actually uses. The two patterns can never
# match the same characters (one requires a literal "." between the words, the other a ":"
# followed by a newline), so counting both and summing never double-counts one occurrence.
_METADATA_TYPE_NESTED_RE = re.compile(r"metadata:\s*\n\s+type:")


@dataclass(frozen=True)
class FieldCounts:
    files_with_valid_frontmatter_field: int
    files_with_text_occurrence: int
    files_with_invalid_frontmatter_field: int
    occurrence_count: int


@dataclass(frozen=True)
class SourceInventory:
    source_root_id: str
    kind: str
    file_count: int
    parsed_file_count: int
    total_bytes: int
    fields: Mapping[str, FieldCounts]
    quality: Mapping[str, int]
    ingest_errors: tuple[IngestError, ...]
    status_values: Mapping[str, int]
    effective_policy_counts: Mapping[str, int]
    ownership_counts: Mapping[str, int]
    enumeration_error: str | None


@dataclass(frozen=True)
class InventoryReport:
    generated_at: str
    sources: tuple[SourceInventory, ...]
    repos: tuple[RepoRecord, ...]
    slug_index_errors: tuple[SlugIndexError, ...] = ()


def _field_value(fm_data: Mapping[str, Any], field_name: str) -> Any:
    if field_name == "metadata.type":
        metadata = fm_data.get("metadata")
        return metadata.get("type") if isinstance(metadata, Mapping) else None
    return fm_data.get(field_name)


def _field_text_occurrence_count(full_text: str, field_name: str) -> int:
    if field_name == "metadata.type":
        return full_text.count("metadata.type") + len(_METADATA_TYPE_NESTED_RE.findall(full_text))
    return full_text.count(field_name)


def _classify_field(
    fm_data: Mapping[str, Any], field_name: str, status_map: Mapping[str, StatusMapping]
) -> tuple[bool, str | None]:
    """Classify a PRESENT field value (caller must check `_field_value(...) is not None`
    first). Returns (is_valid, quality_kind); quality_kind is None when valid, else one of
    "type_error" / "enum_invalid" / "invalid_date"."""
    value = _field_value(fm_data, field_name)

    if field_name == "lifecycle":
        # Delegates to the SAME classify_enum_value() PolicyResolver._frontmatter_lifecycle()
        # uses (agent_context.metadata.enums), instead of this module's own type-check +
        # _ALLOWED_FIELD_VALUES lookup, so the two layers can never independently drift on
        # type_error vs enum_invalid for this field again.
        _, kind = classify_enum_value(value, Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED})
        return kind is None, kind

    expected_type = _EXPECTED_TYPES.get(field_name, str)
    if not isinstance(value, expected_type):
        return False, "type_error"

    if field_name == "verified_on":
        if isinstance(value, datetime.date):
            return True, None
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            return False, "invalid_date"
        return True, None

    if field_name == "status":
        # A status value is valid only if it is a key of THIS source kind's status_map
        # (spec 2.5). status_map={} means the kind declares no statuses at all, so every
        # status value is invalid — there is no "unchecked" bypass for an empty map; an
        # empty map simply has no valid keys. Lookup matches
        # PolicyResolver._frontmatter_lifecycle()'s own convention exactly:
        # str(value).strip().lower() against the status_map keys.
        if str(value).strip().lower() not in status_map:
            return False, "enum_invalid"
        return True, None

    allowed = _ALLOWED_FIELD_VALUES.get(field_name)
    if allowed is not None and str(value).strip().lower() not in allowed:
        return False, "enum_invalid"
    return True, None


def _quality_issue_key(issue: QualityIssue) -> tuple[Any, str]:
    # Dedup key for ONE resolver-level QualityIssue within a single document, chosen so it
    # converges with inventory's own per-field (field_name, kind) keys (below) whenever the
    # two layers flag the same problem — e.g. "lifecycle"/"enum_invalid", independently
    # produced by both _classify_field and PolicyResolver._frontmatter_lifecycle() for the
    # same raw value. This is a GENERIC rule, not a per-field special case: whichever field
    # PolicyResolver validates next (that inventory's _classify_field also tracks) will
    # converge to the same key automatically, with no new code needed here.
    # "unknown_policy_signal" is the one kind that has no field (PolicyResolver.resolve()
    # always sets field=None for it) and CAN legitimately repeat more than once per
    # document — once per distinct unrecognized signal — so it is keyed by its detail
    # (which embeds the specific signal_key) instead of field, to keep those separate
    # instead of collapsing them into one.
    if issue.kind == "unknown_policy_signal":
        return (issue.detail, issue.kind)
    return (issue.field, issue.kind)


def _empty_source_inventory(source_root_id: str, kind: str, enumeration_error: str) -> SourceInventory:
    return SourceInventory(
        source_root_id=source_root_id, kind=kind, file_count=0, parsed_file_count=0, total_bytes=0,
        fields={name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS},
        quality={}, ingest_errors=(), status_values={}, effective_policy_counts={},
        ownership_counts={}, enumeration_error=enumeration_error,
    )


def _accumulate_inventory(
    source_root_id: str, kind: str, root_is_canonical: bool, root_path: Path,
    files: Iterable[SourceFile], ctx: AdapterContext, adapter: Adapter,
    project_resolver: ProjectResolver, config: AppConfig, enumeration_error: str | None,
) -> SourceInventory:
    if enumeration_error is not None:
        return _empty_source_inventory(source_root_id, kind, enumeration_error)

    try:
        file_list = list(files)
    except OSError as exc:
        return _empty_source_inventory(source_root_id, kind, str(exc))

    # file_count is the number of ENUMERATED physical files (spec 2.8), fixed as soon as
    # the file list is materialized — it does NOT depend on decode/parse succeeding.
    # parsed_file_count (below) is the subset that actually got far enough to be counted
    # into fields/status_values/effective_policy_counts/ownership_counts/quality.
    file_count = len(file_list)
    parsed_file_count = 0

    fields: dict[str, FieldCounts] = {name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS}
    quality: dict[str, int] = {}
    status_values: dict[str, int] = {}
    effective_policy_counts: dict[str, int] = {}
    ownership_counts: dict[str, int] = {}
    ingest_errors: list[IngestError] = []
    total_bytes = 0

    resolver = PolicyResolver(config.policies)

    for source_file in file_list:
        snap_or_error = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
        if isinstance(snap_or_error, IngestError):
            ingest_errors.append(snap_or_error)
            continue
        snap = snap_or_error
        parsed_or_error = parse_or_error(adapter, snap, ctx)
        if isinstance(parsed_or_error, IngestError):
            ingest_errors.append(parsed_or_error)
            continue
        doc = parsed_or_error

        parsed_file_count += 1
        total_bytes += snap.file.size

        full_text = snap.data.decode("utf-8", errors="replace")
        fm = doc.candidates.frontmatter

        # Collected here and merged with resolved.quality_issues below (deduplicated via
        # _quality_issue_key), instead of tallying `quality` directly in this loop — a field
        # like "lifecycle" is flagged by BOTH this per-field classification AND
        # PolicyResolver._frontmatter_lifecycle() for the same document, and without
        # merging first, one bad field in one file would count twice in quality instead of
        # once. See _quality_issue_key's docstring for why this is a generic rule rather
        # than a field-specific special case.
        field_quality_issue_keys: set[tuple[Any, str]] = set()

        for field_name in _TRACKED_FIELDS:
            counts = fields[field_name]
            value = _field_value(fm.data, field_name)
            is_valid = False
            is_invalid = False
            if value is not None:
                is_valid, invalid_kind = _classify_field(fm.data, field_name, ctx.policy.status_map)
                is_invalid = not is_valid
                if is_invalid:
                    field_quality_issue_keys.add((field_name, invalid_kind))
            occurrence_count = _field_text_occurrence_count(full_text, field_name)
            fields[field_name] = FieldCounts(
                files_with_valid_frontmatter_field=counts.files_with_valid_frontmatter_field + (1 if is_valid else 0),
                files_with_text_occurrence=counts.files_with_text_occurrence + (1 if occurrence_count > 0 else 0),
                files_with_invalid_frontmatter_field=counts.files_with_invalid_frontmatter_field + (1 if is_invalid else 0),
                occurrence_count=counts.occurrence_count + occurrence_count,
            )

        status_raw = fm.data.get("status")
        if isinstance(status_raw, str):
            status_values[status_raw] = status_values.get(status_raw, 0) + 1

        ownership_result = project_resolver.resolve_hints(doc.ownership_hints)
        if ownership_result is not None:
            ownership_counts[ownership_result.status] = ownership_counts.get(ownership_result.status, 0) + 1
        override = config.overrides.documents.get((source_root_id, source_file.relative_path))
        resolved = resolver.resolve(
            ResolveInput(
                source_kind=kind, root_is_canonical=root_is_canonical,
                candidates=doc.candidates, override=override,
                ownership=ownership_result, signals=doc.signals,
            )
        )
        policy_key = resolved.effective_retrieval_policy.value
        effective_policy_counts[policy_key] = effective_policy_counts.get(policy_key, 0) + 1

        # resolved.quality_issues is a superset of fm.issues: PolicyResolver.resolve()
        # seeds its own quality_issues list from fm.issues and appends enum_invalid /
        # ceiling_clamped / unknown_policy_signal on top. Merge it with this document's
        # field_quality_issue_keys (above) into one deduplicated key set — via
        # _quality_issue_key, which keeps "same field + same kind" as one key (so a field
        # flagged by both layers counts once per document) while keeping distinct
        # "unknown_policy_signal" issues separate (so multiple unrecognized signals in one
        # document still each count) — before tallying `quality` once per key.
        merged_quality_issue_keys = field_quality_issue_keys | {_quality_issue_key(issue) for issue in resolved.quality_issues}
        for _, quality_kind in merged_quality_issue_keys:
            # NOT `kind` — `_accumulate_inventory`'s own `kind` parameter (the source kind,
            # e.g. "approved_memory", used in ResolveInput(source_kind=kind, ...) above and
            # on every later iteration of the file loop) must not be shadowed by this loop
            # variable: Python `for` loops do not introduce a new scope, so naming this
            # `kind` would silently overwrite the enclosing `kind` for every document
            # processed AFTER this one, corrupting their PolicyResolver.resolve() calls
            # with a quality-kind string (e.g. "enum_invalid") instead of a real source
            # kind. Only surfaces with >= 2 documents where the first has a quality issue.
            quality[quality_kind] = quality.get(quality_kind, 0) + 1

    return SourceInventory(
        source_root_id=source_root_id, kind=kind, file_count=file_count, parsed_file_count=parsed_file_count,
        total_bytes=total_bytes, fields=fields, quality=quality, ingest_errors=tuple(ingest_errors),
        status_values=status_values, effective_policy_counts=effective_policy_counts,
        ownership_counts=ownership_counts, enumeration_error=None,
    )


def _inventory_for_static_root(root: SourceRoot, policy: SourceKindPolicy, adapter: Adapter, project_resolver: ProjectResolver, config: AppConfig) -> SourceInventory:
    ctx = AdapterContext(root=root, repo=None, policy=policy)
    enumeration_error: str | None = None
    files: Iterable[SourceFile] = ()
    # No separate root.path.exists() pre-check: on Python 3.14 .exists() catches OSError
    # internally and returns False, which would misreport a permission-denied root as
    # "does not exist" rather than surfacing the real problem. adapter.enumerate() is
    # called directly; its own OSError — including FileNotFoundError, e.g. from
    # safe_walk()'s iterdir() when root.path is genuinely missing — becomes this source's
    # enumeration_error with the real underlying error message either way.
    try:
        files = list(adapter.enumerate(ctx, root.path))
    except OSError as exc:
        enumeration_error = str(exc)
    return _accumulate_inventory(
        source_root_id=root.source_root_id, kind=root.kind, root_is_canonical=root.canonical, root_path=root.path,
        files=files, ctx=ctx, adapter=adapter, project_resolver=project_resolver,
        config=config, enumeration_error=enumeration_error,
    )


def _inventory_for_discovered_repo(kind: str, repo: RepoRecord, policy: SourceKindPolicy, adapter: Adapter, project_resolver: ProjectResolver, config: AppConfig) -> SourceInventory:
    ctx = AdapterContext(root=None, repo=repo, policy=policy)
    source_root_id = f"{kind}:{repo.repo_identity}"
    files: Iterable[SourceFile] = ()
    enumeration_error: str | None = None
    if repo.status == "ok" and repo.main_checkout is not None:
        # Materializing the adapter's enumerate() generator is inside the same error
        # capture as the static-root case: a repo can become unreadable between discovery
        # and this call, and that must surface as THIS source's enumeration_error, not
        # crash run_inventory() for every other source.
        try:
            files = list(adapter.enumerate(ctx, repo.main_checkout))
        except OSError as exc:
            enumeration_error = str(exc)
    return _accumulate_inventory(
        source_root_id=source_root_id, kind=kind, root_is_canonical=False,
        # files is only ever non-empty when main_checkout is not None (see the "ok" check
        # above), so read_snapshot() is never actually called with a None/fallback root_path
        # in practice; common_dir is just a type-safe, always-valid fallback value.
        root_path=repo.main_checkout or repo.common_dir,
        files=files, ctx=ctx, adapter=adapter, project_resolver=project_resolver,
        config=config, enumeration_error=enumeration_error,
    )


def run_inventory(config: AppConfig) -> InventoryReport:
    generated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    slug_index = build_slug_index(config.local.scan_roots)
    project_resolver = ProjectResolver(config.overrides, slug_index)
    sources: list[SourceInventory] = []

    for root in config.local.roots:
        policy = config.policies[root.kind]
        adapter = ADAPTERS[root.kind]
        sources.append(_inventory_for_static_root(root, policy, adapter, project_resolver, config))

    repo_cache: dict[str, list[RepoRecord]] = {}
    repo_cache_errors: dict[str, str] = {}
    all_repos: list[RepoRecord] = []
    scan_roots_by_id = {sr.scan_root_id: sr for sr in config.local.scan_roots}

    for discovered in config.local.discovered_sources:
        scan_root = scan_roots_by_id.get(discovered.scan_root_id)
        if scan_root is None:
            continue
        if discovered.scan_root_id not in repo_cache and discovered.scan_root_id not in repo_cache_errors:
            # A missing/unreadable scan root must become an enumeration_error on every
            # source that depends on it, not crash run_inventory() for every other source
            # (and not silently report zero sources for this one, either).
            try:
                found = discover_repos(scan_root)
                repo_cache[discovered.scan_root_id] = found
                all_repos.extend(found)
            except OSError as exc:
                repo_cache_errors[discovered.scan_root_id] = str(exc)

        policy = config.policies[discovered.kind]
        adapter = ADAPTERS[discovered.kind]
        if discovered.scan_root_id in repo_cache_errors:
            source_root_id = f"{discovered.kind}:{discovered.scan_root_id}"
            sources.append(_empty_source_inventory(source_root_id, discovered.kind, repo_cache_errors[discovered.scan_root_id]))
            continue
        for repo in repo_cache[discovered.scan_root_id]:
            sources.append(_inventory_for_discovered_repo(discovered.kind, repo, policy, adapter, project_resolver, config))

    return InventoryReport(
        generated_at=generated_at, sources=tuple(sources), repos=tuple(all_repos),
        slug_index_errors=slug_index.errors,
    )


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"not JSON serializable: {obj!r}")


def report_to_json(report: InventoryReport) -> str:
    return json.dumps(dataclasses.asdict(report), indent=2, sort_keys=True, default=_json_default)


def report_to_markdown(report: InventoryReport) -> str:
    lines = ["# agent-context inventory", "", f"Generated at: {report.generated_at}", "", "## Sources", ""]
    lines.append("| source_root_id | kind | file_count | parsed_file_count | total_bytes | enumeration_error |")
    lines.append("|---|---|---|---|---|---|")
    for src in report.sources:
        lines.append(
            f"| {src.source_root_id} | {src.kind} | {src.file_count} | {src.parsed_file_count} | "
            f"{src.total_bytes} | {src.enumeration_error or ''} |"
        )

    lines += ["", "## Field counts", ""]
    for src in report.sources:
        lines.append(f"### {src.source_root_id}")
        lines.append("| field | valid | invalid | text_occurrence | occurrence_count |")
        lines.append("|---|---|---|---|---|")
        for field_name, counts in src.fields.items():
            lines.append(
                f"| {field_name} | {counts.files_with_valid_frontmatter_field} | "
                f"{counts.files_with_invalid_frontmatter_field} | {counts.files_with_text_occurrence} | "
                f"{counts.occurrence_count} |"
            )

    lines += ["", "## Status values", ""]
    for src in report.sources:
        if not src.status_values:
            continue
        lines.append(f"### {src.source_root_id}")
        for status, count in sorted(src.status_values.items()):
            lines.append(f"- {status}: {count}")

    lines += ["", "## Effective policy counts", ""]
    for src in report.sources:
        if not src.effective_policy_counts:
            continue
        lines.append(f"### {src.source_root_id}")
        for policy_name, count in sorted(src.effective_policy_counts.items()):
            lines.append(f"- {policy_name}: {count}")

    lines += ["", "## Data quality issues", ""]
    for src in report.sources:
        if not src.quality:
            continue
        lines.append(f"### {src.source_root_id}")
        for quality_kind, count in sorted(src.quality.items()):
            lines.append(f"- {quality_kind}: {count}")

    lines += ["", "## Ownership", ""]
    for src in report.sources:
        if not src.ownership_counts:
            continue
        lines.append(f"### {src.source_root_id}")
        for status, count in sorted(src.ownership_counts.items()):
            lines.append(f"- {status}: {count}")

    lines += ["", "## Ingest errors", ""]
    for src in report.sources:
        if not src.ingest_errors:
            continue
        lines.append(f"### {src.source_root_id}")
        lines.append("| document_id | error_kind | message |")
        lines.append("|---|---|---|")
        for err in src.ingest_errors:
            # "logical id": (source_root_id, relative_path) — never an absolute path.
            logical_id = f"{err.source_root_id}:{err.relative_path}"
            lines.append(f"| {logical_id} | {err.error_kind} | {err.message} |")

    lines += ["", "## Discovered repos", ""]
    lines.append("| repo_identity | status | scan_root_id | main_checkout |")
    lines.append("|---|---|---|---|")
    for repo in report.repos:
        lines.append(f"| {repo.repo_identity} | {repo.status} | {repo.scan_root_id} | {repo.main_checkout or ''} |")

    if report.slug_index_errors:
        lines += ["", "## Slug index errors", ""]
        for error in report.slug_index_errors:
            lines.append(f"- [{error.scan_root_id}] {error.path}: {error.message}")

    return "\n".join(lines) + "\n"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_inventory.py -v`
Expected: PASS（16 passed）

- [ ] **Step 5: Commit**
```bash
git add src/agent_context/adapters/__init__.py src/agent_context/inventory.py tests/test_inventory.py
git commit -m "Add run_inventory combining all adapters with PolicyResolver" -m "Counts per spec 2.8 (valid/invalid frontmatter field, text occurrence, quality issues), isolates enumeration errors per source, discovers repo-scoped sources via discover_repos(), and resolves ownership_hints post-parse via build_slug_index() + resolve_hints()."
```

- [ ] **Step 6: Write the failing test（`inventory` CLI 子命令）**

```python
# tests/test_cli.py
import json
from pathlib import Path

import yaml

from agent_context.cli import main


def _write_minimal_project_config(tmp_path):
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}, "repo_identity": {}}}
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    approved_dir = tmp_path / "approved"
    approved_dir.mkdir()
    (approved_dir / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")

    local = {
        "roots": [{"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved_dir), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    return config_dir, local_path


def test_main_without_command_prints_help_and_returns_zero(capsys):
    assert main([]) == 0
    captured = capsys.readouterr()
    assert "usage" in captured.out.lower()


def test_cli_inventory_writes_json_output_file(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.json"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 0
    data = json.loads(output_path.read_text(encoding="utf-8"))
    assert data["sources"][0]["file_count"] == 1


def test_cli_inventory_writes_markdown_output_file(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.md"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "markdown", "--output", str(output_path),
    ])

    assert exit_code == 0
    text = output_path.read_text(encoding="utf-8")
    assert "approved-memory" in text


def test_cli_inventory_returns_nonzero_on_enumeration_error(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
    local_data["roots"][0]["path"] = str(tmp_path / "does-not-exist")
    local_path.write_text(yaml.safe_dump(local_data), encoding="utf-8")

    exit_code = main(["inventory", "--config-dir", str(config_dir), "--local-config", str(local_path), "--format", "json"])

    assert exit_code == 1


def test_cli_inventory_nested_permission_error_fails_only_that_source(tmp_path, monkeypatch):
    # Full end-to-end regression for spec 3.8's "來源列舉錯誤只讓該 source 失敗，其他 source
    # 照常處理": a nested PermissionError under ONE root must fail only that root's source,
    # while a second clean root still completes normally, and the CLI exits non-zero overall.
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}, "repo_identity": {}}}
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    blocked_root = tmp_path / "blocked_root"
    blocked_dir = blocked_root / "blocked"
    blocked_dir.mkdir(parents=True)
    (blocked_dir / "inner.md").write_text("---\nname: x\n---\nBody.\n", encoding="utf-8")
    clean_root = tmp_path / "clean_root"
    clean_root.mkdir()
    (clean_root / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked_dir:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    local = {
        "roots": [
            {"source_root_id": "blocked-root", "kind": "approved_memory", "path": str(blocked_root), "canonical": True, "required": True},
            {"source_root_id": "clean-root", "kind": "approved_memory", "path": str(clean_root), "canonical": False, "required": True},
        ],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    output_path = tmp_path / "out.json"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 1
    data = json.loads(output_path.read_text(encoding="utf-8"))
    by_id = {src["source_root_id"]: src for src in data["sources"]}
    assert by_id["blocked-root"]["enumeration_error"] is not None
    assert by_id["clean-root"]["enumeration_error"] is None
    assert by_id["clean-root"]["file_count"] == 1


def test_cli_inventory_returns_nonzero_on_slug_index_error_even_with_no_enumeration_error(tmp_path, monkeypatch):
    # slug_index_errors is a report-level failure independent of any single source's
    # enumeration_error (build_slug_index() runs off config.local.scan_roots regardless of
    # roots/discovered_sources) — the CLI must still exit non-zero for it.
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()
    local_data["scan_roots"] = [{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}]
    local_path.write_text(yaml.safe_dump(local_data), encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    exit_code = main(["inventory", "--config-dir", str(config_dir), "--local-config", str(local_path), "--format", "json"])

    assert exit_code == 1
```

- [ ] **Step 7: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_cli.py -v`
Expected: FAIL（`test_main_without_command_prints_help_and_returns_zero` 可能已通過；`test_cli_inventory_*` 系列 FAIL with `SystemExit` / `argparse: error: argument command: invalid choice: 'inventory'`，因為 `inventory` 子命令尚未註冊）

- [ ] **Step 8: Write minimal implementation**

```python
# src/agent_context/cli.py
"""agent-context command-line entry point."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path


def _default_config_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "config"


def _default_local_config_path() -> Path:
    return Path.home() / ".config" / "agent-context" / "sources.local.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-context")
    subparsers = parser.add_subparsers(dest="command")

    inventory_parser = subparsers.add_parser("inventory", help="Read-only metadata inventory (spec 2.8)")
    inventory_parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
    inventory_parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    inventory_parser.add_argument("--format", choices=["json", "markdown"], default="json")
    inventory_parser.add_argument("--output", type=Path, default=None)

    return parser


def _run_inventory_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.inventory import report_to_json, report_to_markdown, run_inventory

    config = load_config(args.config_dir, args.local_config)
    report = run_inventory(config)
    text = report_to_json(report) if args.format == "json" else report_to_markdown(report)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)

    has_enumeration_error = any(s.enumeration_error is not None for s in report.sources)
    return 1 if has_enumeration_error or report.slug_index_errors else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inventory":
        return _run_inventory_command(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 9: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_cli.py tests/test_smoke.py -v`
Expected: PASS（7 passed，含 Task 0 原本的 smoke test）

- [ ] **Step 10: Commit**
```bash
git add src/agent_context/cli.py tests/test_cli.py
git commit -m "Add inventory CLI subcommand" -m "Wires load_config() + run_inventory() behind agent-context inventory, writing json or markdown to --output and returning non-zero when any source failed to enumerate."
```

- [ ] **Step 11: 對真實資料執行一次 inventory（需要使用者在執行當下明確確認，會接觸使用者本機家目錄）**

> **執行前置條件（必須取得使用者明確同意才能執行本 step，不得自動跑）：** 本 step 會寫入 `~/.config/agent-context/sources.local.yaml`（使用者家目錄設定檔，不在 repo 範圍內）並對使用者的真實個人資料（`~/.claude/projects`、`~/.codex/memories`、`~/playground`）執行讀取。寫入家目錄設定檔與讀取真實個人資料都超出本計畫其餘 task 的沙箱範圍，執行者在跑這個 step 之前必須先取得使用者當下的明確確認（不能把先前「同意執行這份 plan」當作這一步的同意）；使用者拒絕或尚未確認時，跳過本 step，只記錄「待使用者確認」，不得自行假設同意並繼續。

**先檢查 `~/.config/agent-context/sources.local.yaml` 是否已存在，不覆蓋既有檔案：**

```bash
if [ -f ~/.config/agent-context/sources.local.yaml ]; then
  echo "~/.config/agent-context/sources.local.yaml 已存在，不覆蓋。"
  echo "--- 既有內容 ---"
  cat ~/.config/agent-context/sources.local.yaml
  echo "--- 本計畫建議內容（見下方 YAML）---"
  echo "請人工比對兩者差異，決定是否手動合併；本 step 到此為止，不自動寫入。"
else
  echo "檔案不存在，可依下方內容建立。"
fi
```

只有在檔案不存在、且使用者確認要建立時，才建立 `~/.config/agent-context/sources.local.yaml`（已於 Step 3 確認以下路徑在本機真實存在）：

```yaml
roots:
  - source_root_id: approved-memory
    kind: approved_memory
    path: /Users/eason_tseng/playground/ai-agent-config/memories/approved
    canonical: true
    required: true
  - source_root_id: review-memory
    kind: review_memory
    path: /Users/eason_tseng/playground/ai-agent-config/memories/review
    canonical: false
    required: true
  - source_root_id: claude-auto-memory
    kind: claude_auto_memory
    path: /Users/eason_tseng/.claude/projects
    canonical: false
    required: true
  - source_root_id: codex-rollout-summaries
    kind: codex_rollout_summaries
    path: /Users/eason_tseng/.codex/memories/rollout_summaries
    canonical: false
    required: true
  - source_root_id: codex-raw-memories
    kind: codex_raw_memories
    path: /Users/eason_tseng/.codex/memories/raw_memories.md
    canonical: false
    required: true

scan_roots:
  - scan_root_id: playground
    path: /Users/eason_tseng/playground
    max_depth: 5
    exclude_dirs:
      - node_modules
      - .git
      - .venv
      - vendor
      - dist
      - build
    follow_symlinks: false

discovered_sources:
  - kind: superpowers_docs
    scan_root_id: playground
  - kind: remember_notes
    scan_root_id: playground

wake:
  lock_wait_seconds: 10
  stale_seconds: 60
  guard_wait_ms: 50
  spawn_timeout_seconds: 5
  safety_margin_seconds: 30

state_dir: /Users/eason_tseng/.local/state/agent-context
db_path: /Users/eason_tseng/.local/state/agent-context/index.db
```

> 註：`codex-raw-memories` 的 `path` 指向單一檔案 `/Users/eason_tseng/.codex/memories/raw_memories.md`（不是目錄）；這是 Task 10 `CodexRawMemoriesAdapter.enumerate()` 明確處理的情況（`root_path.is_file()` 分支），`SourceRoot.path` 的型別本來就是不限定目錄的 `Path`，不需要額外的 schema 改動。

執行（`inventory` 全程唯讀，不建立 `state_dir`，也不需要它存在——`state_dir`／`db_path` 只是設定欄位，供 Plan 2 的 `index`／`reconcile` 之後使用）：
```bash
.venv/bin/agent-context inventory --format markdown --output eval/local/inventory-baseline.md
cat eval/local/inventory-baseline.md
```

Expected：命令以 exit code `0` 或 `1` 結束（`1` 代表至少一個 source 列舉失敗，例如 `.claude/projects` 下有 spec 2.1 提到「約 27% slug 對應目錄已不存在」的孤兒 slug——這些孤兒目錄本身不是 `claude_auto_memory` 的 root，不影響這裡的列舉，因此預期是 `0`；若實際為 `1`，需在 task 回報中列出哪個 source 的 `enumeration_error`，不得略過）；`eval/local/inventory-baseline.md` 的 `## Sources` 表格需列出 5 個靜態 root 加上每個被探索到的 repo 各一列 `superpowers_docs:<repo_identity>`／`remember_notes:<repo_identity>` 列。

與 spec 2.1 的數字比對（執行者需在 task 回報中填入實際數字並說明差異原因）：

| 來源 | spec 2.1 數字 | 本次 inventory 實際數字 | 預期差異原因 |
|---|---|---|---|
| `claude-auto-memory` 的 `file_count` | 約 229（不含 `MEMORY.md`） | 待填 | `claude_auto_memory` adapter 的 `exclude_globs` 已排除 `MEMORY.md`，數字應相近；若差距明顯需檢查 `include_globs` 是否誤收其他檔案 |
| `approved-memory` 的 `file_count` | 8 | 待填 | 應完全相符（spec 2.1 明確盤點過這個目錄） |
| `review-memory` 的 `file_count` | 4 | 待填 | 應完全相符 |
| `codex-rollout-summaries` 的 `file_count` | 170 | 待填 | 應相近；若有落差可能是本機檔案數量隨時間變動 |
| 所有 `superpowers_docs:*` 的 `file_count` 總和 | 525 個 plan＋266 個 spec，但「約 75% 來自 worktree 重複 checkout」 | 待填 | **預期遠小於 791**（525+266）：`discover_repos` 以 `git-common-dir` 分組只保留主要 checkout，worktree 重複會被排除；這是 spec 2.1 原始盤點方法（未去重）與本 adapter（已去重）之間的刻意差異，不是 bug |

此步驟只在使用者於執行當下明確確認後才跑；會寫入使用者本機設定（`~/.config/agent-context/sources.local.yaml`，且只在該檔案原本不存在時才建立，絕不覆蓋既有檔案）與本機 gitignore 範圍內的 `eval/local/inventory-baseline.md`，不建立 `~/.local/state/agent-context/`（inventory 唯讀，不需要），皆不 commit 進 git。

- [ ] **Step 12: 執行完整測試套件（逐檔執行會漏掉 collection 階段的錯誤，例如 Task 1 修訂前兩個 `test_resolver.py` 同名的 import 衝突）**

```bash
.venv/bin/pytest -q
```

Expected：所有先前 11 個 task 累積的測試一次跑完，0 failed、0 error（collection 階段也不得出現錯誤）。這一步刻意安排在 Task 11 最後、在 Step 11 的真實資料驗證之前完全獨立——即使 Step 11 因為使用者尚未確認而跳過，本 step 仍必須執行並通過，因為它只依賴本機 `.venv`、不依賴任何使用者家目錄資料。若有任何測試失敗，回到對應 task 修正程式碼或測試，不得略過或單獨刪除失敗測試。
