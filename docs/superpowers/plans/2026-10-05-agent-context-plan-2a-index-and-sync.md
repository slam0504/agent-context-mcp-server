# agent-context Plan 2a：SQLite index 與單程序同步 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Plan 1 的核心之上建立可重建的 SQLite index：共用 ingest pipeline、`ingest_fingerprint`、schema 與 writer、`canonical_dump()`（Part A），以及全量 `rebuild`、增量 `reconcile` 與 `index --paths`、等價性與 fault oracle、CLI、效能量測工具（Part B）。

**Architecture:** inventory、rebuild、reconcile、`index --paths` 全部走同一條 ingest pipeline（列舉 → snapshot → parse → ownership → PolicyResolver → fingerprint）。writer 是唯一寫 DB 的元件；同步核心以「已持有 writer lease」的函式提供，public wrapper 才自行取得 lock，讓 Plan 2b 能用同一把鎖包住 marker／request 認領、status 更新與釋放後重新檢查。執行結果只以結構化 `RunResult` 回傳；`full_sync`／`incremental` 的失敗 track 與 status file 由 Plan 2b 寫入，DB `meta` 只保存 spec 5.2 列出的欄位。

**Tech Stack:** Python ≥ 3.13、標準函式庫 `sqlite3`（FTS5 trigram）、`fcntl`、PyYAML；開發依賴 pytest、hypothesis。

**Spec:** `docs/superpowers/specs/2026-10-01-agent-context-mcp-server-design.md`（v3.5）。實作 3.7、4.3、5.1–5.7、6.1 的 `index`／`reconcile`／`rebuild`、6.2 的路徑對應與刪除規則（marker 屬 Plan 2b）、6.5、6.6 的結果分類（以 `RunResult` 表達，寫入 status file 屬 Plan 2b）、8.2 的等價性／FTS 一致性／schema 測試、8.3 中與 marker／request／wake token／status file 無關的 fault oracle 列。
**前置文件：** `docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md`（第 1、3.1、3.5、5 項在本計畫處理）。

## 計畫系列與交付切分

| 計畫／交付 | 範圍 | 產出 |
|---|---|---|
| Plan 1（已合併） | metadata、adapter、inventory | `agent-context inventory` |
| **Plan 2a Part A（PR 1）** | Task 0–5：主要 checkout identity、pipeline、fingerprint、schema、writer、dump | 函式庫層；inventory 行為不變 |
| **Plan 2a Part B（PR 2）** | Task 6–11：lock、rebuild、reconcile、index --paths、等價性、fault oracle、CLI、量測工具 | `rebuild`／`reconcile`／`index` CLI |
| Plan 2b | spec 6.3–6.4、6.6–6.9 的跨程序檔案協定、status file 雙 track、退避、detached worker、`doctor` | 依 spec |
| Plan 3–5 | query／MCP、hooks、評估 | 依 spec |

拆分理由：Part A 與 Part B 各自有獨立驗收與測試，可分別審查與合併（混合 scope 拆票規則）；Plan 2b 的協定需要另一套並行測試設計。

## Global Constraints

- 執行期依賴維持只有 PyYAML；DB 使用標準函式庫 `sqlite3`，不得引入 ORM 或其他套件。
- `requires-python = ">=3.13"`；測試在 Python 3.13（`/tmp/ac-py313-venv`）與 3.14（`.venv`）都以 `pytest -q -W error` 通過。
- 只有 writer 路徑（`rebuild`、`reconcile`、`index --paths`）能寫 DB；reader 一律 `mode=ro` URI 加 `PRAGMA query_only=ON`，schema version 不符時 raise，不 migration。
- WAL 由 writer 建立與管理；reader 只驗證 journal mode。
- Writer lock 使用 `fcntl.flock`；同步核心函式要求呼叫端已持有 lease；public wrapper 預設非阻塞、`--wait N` 才有上限等待；不得無限等待。
- 每份文件的 `documents`／`chunks`／`policy_adjustments`／`derived_signals`／`ingest_errors` 變更在同一個 transaction；每個改變可搜尋狀態的 transaction commit 前遞增 `meta.index_generation`；無變更的 reconcile 不遞增（spec 5.7）。
- DB `meta` 只保存 spec 5.2 的欄位：`schema_version`、`index_generation`、`last_clean_generation`、`created_at`、`last_reconcile_started_at`、`last_reconcile_completed_at`、`last_reconcile_status`。**不得**在 DB 保存 `full_sync`／`incremental` 的 `last_result`、`consecutive_failures`、`next_retry_after`（spec 6.7：status file 是唯一來源，Plan 2b）。
- 「乾淨執行」(clean run) 定義：所有 planned source（static root 與 discovered repo source）的 `EnumerationResult.error is None` 且無 `planned_error`（`required=False` 且不存在的 static root 為唯一乾淨例外；ambiguous／git_error repo 與 scan-root error 都不乾淨）、`discovery_complete`、`ownership_complete`。單一文件 ingest error 不影響乾淨與否（spec 3.8）。只有乾淨的完整範圍執行能更新 `last_clean_generation`，也只有乾淨的完整範圍執行能刪除「已消失的 source」與取代 repo manifest（判定見 Task 8 的 `can_remove_vanished`）。
- 列舉失敗絕不被當成文件已刪除（spec 3.8、前置 3.5）。
- `ingest_errors.error_kind` 值域與 `IngestError.error_kind` 完全一致（前置 3.1）。
- CLI 的 `deferred` 一律 exit 0，並在 stdout 輸出一行 JSON（含 `outcome`、`reason_code`）；呼叫端只依 `reason_code` 判斷，不解析自由文字。
- `canonical_dump()` 排除時間欄位、機器專屬欄位、`index_generation`／`last_clean_generation`／`chunk_pk`（spec 5.6）。
- 效能：只提供量測工具；量測必須使用複製的設定，`db_path`／`state_dir` 指向隔離的暫存目錄，**不得**rebuild 或改寫使用者實際的 DB 與狀態；不得預先加入快取；`index --paths` 無既定時間門檻（前置第 5 項）。
- 測試只用 `tmp_path`，不讀寫 `~/.config`、`~/.claude`、`~/.codex`。讀取真實來源的量測步驟需使用者當次授權。
- commit：明確路徑、subject + 1–2 行意圖、ASCII-only subject、不加 `Co-Authored-By`；不 push。
- 使用者可見文字使用台灣慣用語。

## Review Focus

1. **DB 檔案的 schema 版本較舊或較新**：較舊 → 只有 `rebuild` 能在同一個 DB 交易內 drop／recreate；較新 → fail closed（不降版）；失敗不破壞舊 index；reader 一律明確失敗。（Task 3、Task 7）
2. **重建或 reconcile 中途中斷**：WAL 下 reader 看不到半成品；首次建置的暫存 DB 不得留下可被開啟的正式檔。（Task 7、Task 10）
3. **兩次執行之間文件被搬移、改名、權限改變**：搬移 = 刪除＋新增；權限錯誤 = 該文件 `read_error`，不是整個 source 失敗。（Task 8、Task 9）
4. **repo 在兩次執行之間變成 ambiguous／git_error 或從 scan root 消失**：discovery 或 ownership 不完整時，documents、source_roots、repos 三者都保留；兩者都完整且不在 git_error 路徑下，才刪除已消失的 repo source 與其 repo row。（Task 8、Task 10）
5. **hook 傳入的相對路徑或不存在的路徑**：依呼叫端提供的 `cwd` 解析，不依 worker 的 process cwd；不存在的路徑依最近仍存在的祖先 canonical 位置接回缺少路徑段後對應來源，無法驗證則 fail closed。（Task 9）

---

## 檔案結構（新增／修改）

```
src/agent_context/
├── pipeline.py           # Part A：PlannedRun、SourcePlan、EnumerationResult、IngestedDocument、plan_run、enumerate_source、ingest_document
├── fingerprint.py        # Part A：ingest_fingerprint 與版本常數
├── inventory.py          # Part A：改用 pipeline，輸出不變
├── adapters/discovery.py # Part A：RepoRecord 主要 checkout 的 scan root 與相對路徑
├── store/
│   ├── __init__.py
│   ├── schema.py         # Part A：SCHEMA_VERSION、DDL、triggers、open_writer、open_reader、SchemaMismatchError
│   ├── writer.py         # Part A：transaction、apply_*、replace_repos、StoredDocInfo
│   ├── dump.py           # Part A：canonical_dump
│   ├── lock.py           # Part B：WriterLock、WriterLease、WriterLockBusy
│   └── sync.py           # Part B：RunResult、*_locked 核心、rebuild／reconcile／index_paths wrapper
└── cli.py                # Part B：rebuild／reconcile／index 子命令
scripts/bench_sync.py     # Part B：效能量測（隔離 DB，結果寫 eval/local/）
```

---

## Part A（PR 1）

> 執行順序校正（code review 裁決 A，2026-10-05）：骨架原本把 `pipeline.py` 排在 `fingerprint.py` 之前，但 `pipeline.ingest_document()` 在 runtime 需要呼叫真正的 `fingerprint_for()`；照骨架順序寫，pipeline 這個 Task 的測試在實作當下根本不會真的紅燈。本計畫把兩個 Task 對調：**Task 1 現在是 `ingest_fingerprint`（`fingerprint.py`）**，**Task 2 現在是共用 ingest pipeline（`pipeline.py`）**。`fingerprint.py` 對 `pipeline.py` 的 `SourcePlan`／`PlannedRun` 只在 `TYPE_CHECKING` 下做型別標註，沒有 runtime import，所以可以先寫、先讓測試真的紅燈再綠燈，之後才被 Task 2 的 `pipeline.py` 在 runtime 呼叫；反過來 Task 2 對 Task 1 是真正的 runtime 依賴。兩個 Task 現在都是傳統 red→green：Task 1 的測試在 `fingerprint.py` 不存在時真的因 `ModuleNotFoundError` 失敗，Task 2 的測試在 `pipeline.py` 不存在時也真的因 `ModuleNotFoundError` 失敗，不需要骨架原本「特徵化測試」那種替代驗證方式。

### Task 0：前置第 1 項——主要 checkout 的 scan root 與相對路徑

**Files:**
- Modify: `src/agent_context/adapters/discovery.py`
- Modify: `tests/adapters/test_discovery.py`（只新增測試函式，既有 18 個測試不改）

**Interfaces:**
- Consumes：`agent_context.config.models.ScanRoot`、`agent_context.ownership.git.GitInfo`／`git_info`、`agent_context.ownership.identity`、`agent_context.ownership.slug.canonical_path`（全部 Plan 1 既有）
- Produces：`RepoRecord` 新增欄位 `main_checkout_relative: str | None = None`；`RepoEvidence` 新增欄位 `scan_root_path: Path | None = None`（兩者都放在欄位最後、給預設值，原因見下方「與骨架的差異」）。`classify_repo_evidence()` 的 `scan_root_id`／`main_checkout_relative` 選取規則改變，供 Task 2 的 `plan_run()`、Task 5 的 `canonical_dump()` 使用。

**與骨架的差異：**

1. 骨架說「`RepoEvidence` 需攜帶觀察者 scan root 的 canonical path」，但沒說欄位要不要給預設值。既有 Plan 1 測試 `tests/test_inventory.py::test_classify_repo_evidence_is_one_record_per_common_dir_for_every_evidence_mix` 直接用 3 個位置參數建構 `RepoEvidence("x", corrupt, None)`（對應 `scan_root_id, common_dir, checkout`）。若把 `scan_root_path` 插在 `scan_root_id` 之後（最直覺的位置），這個測試會因為「少一個必要位置參數」而 `TypeError`，違反「Plan 1 全部測試不改即通過」。做法：`scan_root_path` 放在欄位最後、預設 `None`；`classify_repo_evidence()` 遇到 `scan_root_path is None` 時，`main_checkout_relative` 一律留 `None`（視為「無法計算相對路徑」），不拋例外。`RepoRecord.main_checkout_relative` 同樣給預設值 `None`，原因相同（`tests/adapters/test_artifacts.py::_repo_record` 用 keyword-only 建構，雖然不受位置參數影響，但保留預設值讓既有呼叫點不用全部加這個欄位）。
2. 骨架說「`main_checkout_relative`...有多個時再用固定規則挑選，例如取其中最小的 id」——這裡固定規則就是「在『實際看到主要 checkout』的觀察者中取最小 `scan_root_id`」，用 `main_checkout.relative_to(chosen.scan_root_path)` 算相對路徑；算不出來（理論上只會在合成測試資料、未提供 `scan_root_path` 時發生）就退回 `None`，不拋例外（fail soft，不是 fail closed——這裡只是「資訊性」的 logical identity，不是存取權限判斷，計算不出來不影響主要狀態判定）。

- [ ] **Step 1：在 `tests/adapters/test_discovery.py` 尾端新增失敗測試**

```python
# --- Plan 2a Task 0 (plan2a prerequisites item 1): main checkout's own scan root ---

def test_classify_repo_evidence_picks_the_scan_root_that_saw_the_main_checkout(tmp_path, gitutil):
    # Regression for the documented bug: the old rule picked the LOWEST scan_root_id among
    # ALL observers. Naming the main-checkout observer "z-main" (lexically after
    # "a-worktree") proves this is no longer "pick the smaller name" by coincidence.
    main_dir = tmp_path / "main_area"
    main_dir.mkdir()
    repo = main_dir / "repo-a"
    gitutil.init_repo(repo)
    worktree_dir = tmp_path / "worktree_area"
    worktree_dir.mkdir()
    worktree = worktree_dir / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")

    z_main = ScanRoot(scan_root_id="z-main", path=main_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    a_worktree = ScanRoot(scan_root_id="a-worktree", path=worktree_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    from agent_context.adapters.discovery import classify_repo_evidence, observe_repos

    evidence = observe_repos(z_main) + observe_repos(a_worktree)
    records = classify_repo_evidence(evidence)

    assert len(records) == 1
    record = records[0]
    assert record.status == "ok"
    assert record.scan_root_id == "z-main"
    assert record.main_checkout_relative == "repo-a"


def test_classify_repo_evidence_scan_root_selection_is_order_and_naming_independent(tmp_path, gitutil):
    main_dir = tmp_path / "main_area"
    main_dir.mkdir()
    repo = main_dir / "repo-a"
    gitutil.init_repo(repo)
    worktree_dir = tmp_path / "worktree_area"
    worktree_dir.mkdir()
    worktree = worktree_dir / "repo-a-wt"
    gitutil.add_worktree(repo, worktree, "feature")

    main_scan_root = ScanRoot(scan_root_id="alpha-main", path=main_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    worktree_scan_root = ScanRoot(scan_root_id="zulu-worktree", path=worktree_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    from agent_context.adapters.discovery import classify_repo_evidence, observe_repos

    main_evidence = observe_repos(main_scan_root)
    worktree_evidence = observe_repos(worktree_scan_root)

    forward = classify_repo_evidence(main_evidence + worktree_evidence)
    reversed_order = classify_repo_evidence(worktree_evidence + main_evidence)

    assert len(forward) == 1 and len(reversed_order) == 1
    assert forward[0].scan_root_id == reversed_order[0].scan_root_id == "alpha-main"
    assert forward[0].main_checkout_relative == reversed_order[0].main_checkout_relative == "repo-a"


def test_classify_repo_evidence_main_checkout_relative_is_dot_when_scan_root_itself_is_the_repo(tmp_path, gitutil):
    gitutil.init_repo(tmp_path)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    records = discover_repos(scan_root)

    assert len(records) == 1
    assert records[0].status == "ok"
    assert records[0].main_checkout_relative == "."


def test_classify_repo_evidence_main_checkout_relative_is_none_for_ambiguous(tmp_path, gitutil):
    main_elsewhere = tmp_path / "main-elsewhere" / "repo-a"
    gitutil.init_repo(main_elsewhere)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    worktree = scanned_root / "repo-a-wt"
    gitutil.add_worktree(main_elsewhere, worktree, "feature")
    ambiguous_records = discover_repos(_scan_root(scanned_root))
    assert ambiguous_records[0].status == "ambiguous"
    assert ambiguous_records[0].main_checkout_relative is None


def test_classify_repo_evidence_main_checkout_relative_is_none_for_git_error(tmp_path):
    broken = tmp_path / "broken-repo"
    broken.mkdir()
    (broken / ".git").write_text("gitdir: /nonexistent/gitdir/elsewhere\n", encoding="utf-8")
    git_error_records = discover_repos(_scan_root(tmp_path))
    assert git_error_records[0].status == "git_error"
    assert git_error_records[0].main_checkout_relative is None
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/adapters/test_discovery.py -k "picks_the_scan_root or order_and_naming_independent or main_checkout_relative" -v`
Expected: 5 個新測試全部 FAIL，錯誤訊息為：
```
AttributeError: 'RepoRecord' object has no attribute 'main_checkout_relative'
```
（舊的 18 個測試此時仍全部 PASS，因為它們不讀這個欄位。）

- [ ] **Step 3：最小實作——取代 `src/agent_context/adapters/discovery.py` 全部內容**

```python
"""Bounded repo discovery under a scan root, grouped by canonical git-common-dir (spec 3.3)."""
from __future__ import annotations

import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.config.models import ScanRoot
from agent_context.ownership.git import GitInfo, git_info
from agent_context.ownership.identity import RepoIdentityCollisionError, git_error_identity, identity_for_git_info
from agent_context.ownership.slug import canonical_path


@dataclass(frozen=True)
class RepoRecord:
    """One repo per canonical common_dir (spec v3.3, 3.3). repo_identity is
    "repo-local:<hash(common_dir)>", or "git-error:<hash(observed dir)>" when git failed
    there (ownership.identity). status: "ok" = exactly one main checkout observed;
    "ambiguous" = zero or several main checkouts (e.g. only worktrees were seen);
    "git_error" = git rejected the directory. Independent clones are different repos and
    are never ambiguous because of each other."""
    repo_identity: str
    common_dir: Path
    main_checkout: Path | None
    status: Literal["ok", "ambiguous", "git_error"]
    scan_root_id: str
    main_checkout_relative: str | None = None
    """POSIX path of main_checkout relative to the scan root that actually observed it as
    the main checkout (Plan 2 prerequisites item 1) -- NOT relative to "whichever scan
    root has the lowest scan_root_id", which may have only observed a worktree. None when
    status != "ok" (scan_root_id there falls back to the lowest id among ALL observers,
    since there is no main-checkout observer to prefer)."""


def repo_source_root_id(kind: str, repo_identity: str) -> str:
    """source_root_id of a discovered repo's row (and of every SourceFile/IngestError in it).

    Wave 4 W1 -- why the generated id families are disjoint by construction:
    every generated id is "{kind}:{tag}:{payload}", where kind is one of KNOWN_KINDS (none
    contains ":"), and tag is a constant chosen here -- "repo" for this family,
    "scan-root-error" for scan_root_error_source_root_id() -- that contains no ":" either.
    So for any generated id, the text before the first ":" is exactly the kind and the text
    between the first and second ":" is exactly the tag, whatever the payload contains
    (a repo identity is itself "repo-local:<hash>" or "git-error:<hash>"; a scan_root_id may
    contain anything).
    Two ids from different families therefore differ at the tag; two ids from the same
    family are equal only if (kind, payload) are equal. Static roots' source_root_ids are
    rejected at config load if they contain ":", so they can never equal any generated id.
    The previous scheme put the payload directly after "{kind}:", which let a payload
    forge the other family's tag.
    """
    return f"{kind}:repo:{repo_identity}"


def scan_root_error_source_root_id(kind: str, scan_root_id: str) -> str:
    """source_root_id of the row reporting that scan root `scan_root_id` could not be
    discovered at all; see repo_source_root_id() for the disjointness argument."""
    return f"{kind}:scan-root-error:{scan_root_id}"


@dataclass(frozen=True)
class RepoEvidence:
    """One raw discovery observation: scan root `scan_root_id` found a checkout whose
    canonical git-common-dir is `common_dir` (`checkout` = what git reported for it), or
    found a `.git` marker in directory `common_dir` (canonical path) that git rejected
    (`checkout` is None). Unlike RepoRecord this carries no conclusion, so evidence from
    several scan roots can be unioned and classified once (wave 4 W2). `scan_root_path` is
    the canonical path of the observing scan root itself (plan2a prerequisites item 1),
    needed to express a main checkout's logical identity as "scan root id + relative
    path" instead of an absolute, machine-specific path. It defaults to None (appended
    last, instead of inserted after scan_root_id) so that
    tests/test_inventory.py::test_classify_repo_evidence_is_one_record_per_common_dir_for_every_evidence_mix
    (Plan 1, unmodified) can keep constructing RepoEvidence positionally with its
    original 3 arguments; classify_repo_evidence() below treats a None scan_root_path the
    same as "cannot compute a relative path" and leaves main_checkout_relative=None."""
    scan_root_id: str
    common_dir: Path
    checkout: GitInfo | None
    scan_root_path: Path | None = None


def observe_repos(scan_root: ScanRoot) -> list[RepoEvidence]:
    # Same contract as safe_walk(): spec 3.8 treats enumeration failure as a whole-source
    # failure no matter where in the tree it happens, so iterdir() OSError is never caught
    # here, at any depth — it always propagates to the caller. Entry classification
    # (symlink? directory?) and the `.git` marker check use explicit stat calls instead of
    # Path.is_symlink()/is_dir()/exists() for the same reason as safe_walk(): on Python
    # 3.14 those boolean methods catch OSError internally and return False, which would
    # silently treat a permission-denied entry or marker as "not present" instead of
    # surfacing the failure — the exact bug this whole-source-failure contract exists to
    # prevent.
    # Resolved once per scan root (plan2a prerequisites item 1): canonical_path() is the
    # same strict canonicalizer every other path identity in this module goes through,
    # and plan_run() (Plan 2a Task 2) needs this exact value too, to map a main checkout
    # back to "scan root id + relative path" regardless of which scan root's spelling of
    # its own .path was configured.
    scan_root_canonical = canonical_path(scan_root.path, strict=True)
    evidence: list[RepoEvidence] = []

    def _observe(path: Path) -> None:
        info = git_info(path)
        if info is not None:
            evidence.append(RepoEvidence(scan_root.scan_root_id, info.common_dir, info, scan_root_canonical))
            return
        # M5: `.git` exists but git itself rejected this directory (CalledProcessError —
        # safe.directory/dubious ownership, a corrupt repo, ...). Silently dropping it
        # would make it indistinguishable from "nothing here", and in Plan 2 a
        # disappearance from discovery must not be treated as a deletion. Wave 4 W2: keyed
        # by canonical_path(), the same canonicalizer git_info() applies to every other
        # common_dir — otherwise one corrupt directory reached through two spellings (a
        # symlink vs the real path, or a different letter case on a case-insensitive
        # filesystem) became two "different" repos. An OSError here propagates, per the
        # whole-source-failure contract.
        evidence.append(RepoEvidence(scan_root.scan_root_id, canonical_path(path, strict=True), None, scan_root_canonical))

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
                _observe(entry)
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
        _observe(scan_root.path)
    else:
        entries = sorted(scan_root.path.iterdir())
        _process_entries(entries, 0)
    return evidence


def classify_repo_evidence(evidence: Iterable[RepoEvidence]) -> list[RepoRecord]:
    """Exactly one RepoRecord per canonical common_dir, decided from the UNION of every
    observation of it — a function of the evidence SET, independent of input order and
    scan_root_id naming. The same common_dir observed several times is one repo. Per
    common_dir: git rejected it in any observation -> "git_error"; otherwise "ok" iff the
    checkouts observed anywhere include exactly one distinct main checkout, else
    "ambiguous" (spec 3.3), main_checkout=None. scan_root_id is the lowest observing
    scan_root_id (informational only; see the Plan 2 prerequisites note).

    Raises RepoIdentityCollisionError if two different common_dirs produce the same
    identity hash: they are never merged.
    """
    groups: dict[Path, list[RepoEvidence]] = {}
    for item in evidence:
        groups.setdefault(item.common_dir, []).append(item)

    records: list[RepoRecord] = []
    locations_by_identity: dict[str, list[Path]] = {}
    for common_dir in sorted(groups, key=str):
        group = groups[common_dir]
        if any(item.checkout is None for item in group):
            scan_root_id = min(item.scan_root_id for item in group)
            record = RepoRecord(
                repo_identity=git_error_identity(common_dir), common_dir=common_dir,
                main_checkout=None, status="git_error", scan_root_id=scan_root_id,
                main_checkout_relative=None,
            )
        else:
            # All checkouts here share this common_dir, so they share one identity.
            checkouts = {item.checkout for item in group}
            identity = identity_for_git_info(next(iter(checkouts)))
            # Plan 2 prerequisites item 1: scan_root_id/main_checkout_relative must come
            # from an observer that actually SAW the main checkout -- not from "whichever
            # scan_root_id sorts lowest among every observer", which may have only seen a
            # worktree (e.g. a-worktree < z-main lexically, but a-worktree never observed
            # the main checkout at all).
            main_observers = [item for item in group if item.checkout.is_main_checkout]
            main_checkouts = {item.checkout.toplevel for item in main_observers}
            if len(main_checkouts) == 1:
                (main_checkout,) = main_checkouts
                chosen = min(main_observers, key=lambda item: item.scan_root_id)
                relative: str | None = None
                if chosen.scan_root_path is not None:
                    if main_checkout == chosen.scan_root_path:
                        relative = "."
                    else:
                        try:
                            relative = main_checkout.relative_to(chosen.scan_root_path).as_posix()
                        except ValueError:
                            # Defensive only: every real observer built by observe_repos()
                            # supplies a scan_root_path that main_checkout is actually
                            # nested under. This only triggers for synthetic RepoEvidence
                            # built directly in a test without scan_root_path.
                            relative = None
                record = RepoRecord(
                    repo_identity=identity, common_dir=common_dir, main_checkout=main_checkout,
                    status="ok", scan_root_id=chosen.scan_root_id, main_checkout_relative=relative,
                )
            else:
                scan_root_id = min(item.scan_root_id for item in group)
                record = RepoRecord(
                    repo_identity=identity, common_dir=common_dir, main_checkout=None,
                    status="ambiguous", scan_root_id=scan_root_id, main_checkout_relative=None,
                )
        locations_by_identity.setdefault(record.repo_identity, []).append(common_dir)
        records.append(record)

    for identity, locations in sorted(locations_by_identity.items()):
        if len(locations) > 1:
            raise RepoIdentityCollisionError(identity, locations)
    return records


def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
    return classify_repo_evidence(observe_repos(scan_root))
```

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/adapters/test_discovery.py tests/test_inventory.py tests/adapters/test_artifacts.py -v`
Expected: PASS（23 + 既有 `test_inventory.py`／`test_artifacts.py` 全部通過；`test_classify_repo_evidence_is_one_record_per_common_dir_for_every_evidence_mix` 不改、不受影響地通過，證明向後相容）。

- [ ] **Step 5：Commit**

```bash
git add src/agent_context/adapters/discovery.py tests/adapters/test_discovery.py
git commit -m "Add main checkout scan root and relative path to repo discovery" -m "RepoRecord now records which scan root actually observed the main checkout (not just the lowest scan_root_id among all observers) and its relative path, fixing the logical-identity bug noted in the Plan 2 prerequisites."
```

---

### Task 1：`ingest_fingerprint`

**Files:**
- Create: `src/agent_context/fingerprint.py`
- Modify: `src/agent_context/adapters/chunker.py`（新增 `DEFAULT_CHUNK_MAX_CHARS` 常數，供 `fingerprint.py` 與 `chunk_markdown()` 共用同一個數字）
- Modify: `src/agent_context/ownership/resolver.py`（spec 3.7 第 5 項補上「本次 slug index 拓樸」這個組成項，見下方「與骨架的差異」第 3 點）
- Modify: `src/agent_context/adapters/base.py`、`src/agent_context/adapters/codex.py`、`src/agent_context/adapters/artifacts.py`、`src/agent_context/adapters/memory.py`（新增 `emits_path_hints` class attribute，見下方「與骨架的差異」第 4 點）
- Test: `tests/test_fingerprint.py`（新檔案）
- Test: `tests/ownership/test_resolver.py`（只新增一個測試函式，既有測試不改）
- Test: `tests/adapters/test_base.py`（只新增兩個測試函式，既有測試不改）

**Interfaces：**
- Consumes：`agent_context.adapters.chunker.CHUNKER_VERSION`／`DEFAULT_CHUNK_MAX_CHARS`（本 task 新增）、`agent_context.adapters.base.SourceFile`、`agent_context.config.models.AppConfig`（全部 Plan 1 既有）。
- Produces（骨架原文，對調自骨架原本的 Task 2，見本章節開頭的執行順序校正說明；簽名比骨架多一個 `root_is_canonical` 參數，見下方「與骨架的差異」第 2 點）：
  ```python
  FRONTMATTER_PARSER_VERSION = "v1"
  def ingest_fingerprint(*, adapter_version: str, chunker_version: str, chunk_max_chars: int,
                         policy_hash: str, override_hash: str, ownership_fingerprint: str,
                         parser_version: str, root_is_canonical: bool) -> str
  def fingerprint_for(plan: SourcePlan, f: SourceFile, run: PlannedRun, config: AppConfig) -> str
  ```
  `fingerprint_for()` 對 `SourcePlan`／`PlannedRun`（Task 2 的 `pipeline.py` 模組）只在 `TYPE_CHECKING` 下做型別標註，執行期不 import `pipeline.py`——它實際只用到 `plan.adapter.version`、`plan.kind`、`plan.source_root_id`、`plan.root_is_canonical`、`run.project_resolver.fingerprint`、`f.relative_path` 這幾個屬性，duck typing 即可。Task 2 的 `pipeline.ingest_document()`／`ingest_snapshot()` 在 runtime 會呼叫這個函式。

**與骨架的差異：**

1. **Task 編號對調（code review 裁決 A）**：骨架把這個模組歸在 Task 2、pipeline 歸在 Task 1；對調後兩個 Task 都能維持真正的 red→green（見本章節開頭的執行順序校正說明），不需要骨架原本「最小實作提前建立另一個 Task 的模組」那種安排。
2. **`chunker.py` 新增 `DEFAULT_CHUNK_MAX_CHARS = 1500` 常數**，取代原本寫死在 `chunk_markdown()` 預設參數裡的字面值 `1500`，行為完全不變；這樣 `fingerprint_for()` 回報的 `chunk_max_chars` 跟 chunker 實際使用的數字保證是同一個常數，不是兩份各自維護的拷貝。
3. **（第 3 輪 code review 缺陷 4，spec v3.5 3.7）`ingest_fingerprint()` 從六項擴充為七項，`fingerprint_for()` 真正把第 5、7 項接到真實的 `SourcePlan`／`ProjectResolver` 狀態**：
   - 第 7 項（來源信任輸入）：新增 `root_is_canonical: bool` 參數，`fingerprint_for()` 填入 `plan.root_is_canonical`。修正前 `fingerprint_for()` 完全沒讀這個欄位——同一份 bytes 在 `SourceRoot.canonical=True`／`False` 下 fingerprint 相同，但 `PolicyResolver.resolve()`（spec 2.4，`metadata/resolver.py` 既有邏輯：`if authority == Authority.APPROVED and not inp.root_is_canonical: authority = Authority.UNKNOWN`）算出的 authority 不同，導致快取結果與信任設定脫鉤。
   - 第 5 項（ownership resolver 指紋）：`fingerprint_for()` 本身不變（仍只讀 `run.project_resolver.fingerprint`），但 `ownership/resolver.py` 的 `ownership_resolver_fingerprint()`／`ProjectResolver.fingerprint` 補上「本次 slug index 拓樸」：

     ```python
     def ownership_resolver_fingerprint(overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> str
     ```

     新增的 `slug_index` 參數預設 `None`（視為空索引，與 `ProjectResolver` 自己的預設值一致，所以既有測試 `test_claude_slug_alias_change_changes_the_ownership_resolver_fingerprint`——只傳 `overrides`、不傳 `slug_index`——兩邊比較的仍是同一份「空拓樸」，斷言不用改）。拓樸是「每個 slug（排序後）、每個該 slug 對應的目錄（已由 `build_slug_index()` 排序）的 project identity 與解析狀態」，直接用 `directory_project_id()` 算 project identity 即可——`repo_identity`／`project_id` 本身含 hash 在同一台機器上是可比較、確定性的值，fingerprint 只要求同機可比對，不要求跨機器可讀。這**不是** `for_claude_slug()`（含 alias 合併邏輯）也**不是** `for_path()`：`for_path()` 直接對給定路徑做 git／目錄解析，完全不經過 slug index（spec 3.7 新增段落），所以程式碼與計畫文字都不寫「`for_path()` 依賴 slug index」這種說法。`ProjectResolver.fingerprint` 改成 `functools.cached_property`（原本是 `@property`）：拓樸計算需要對每個 slug 索引到的目錄呼叫 `directory_project_id()`（可能觸發檔案系統/`git` 呼叫），而 `fingerprint_for()` 在同一個 run 裡每份文件都會讀一次這個屬性——快取成同一個 run 只算一次，避免對同一批目錄重複解析；`ProjectResolver` 的 `_slug_index` 在一個 run 的生命週期內本來就不會變，快取不會讀到過期值。
   - 修正前「同一份 bytes，只改 `root_is_canonical`／slug 拓樸，fingerprint 不變」的 bug，由本 task 新增的三個測試覆蓋（見下方）。
4. **（第 3 輪 code review 項目 B）`Adapter` 新增 `emits_path_hints: bool` class attribute**：spec 3.7 新增段落說明，`path` 類型的 `OwnershipHint`（例如 Codex rollout 檔頭的 `cwd`）是 `ProjectResolver.for_path()` 直接對該路徑做 git／目錄解析，不經過 slug index，路徑也可能落在任何 scan root 之外，因此**不納入** fingerprint；改用「宣告會產生 `path` hint 的 source kind，每次 reconcile 都重新 ingest 全部文件」這個重算 gate（spec 3.7 結尾段落、6.5 步驟 3-4，Part B 實作）。這個 class attribute 就是 gate 判斷「這個 kind 要不要無條件重算」的依據，Part A 先把介面準備好：7 個已註冊 adapter 都要明確宣告，預設沒有隱含值。目前只有 `CodexRolloutSummariesAdapter`（產生 `OwnershipHint(kind="path", ...)` 的那個）設 `True`，其餘 6 個（`ApprovedMemoryAdapter`／`ReviewMemoryAdapter`／`ClaudeAutoMemoryAdapter`／`SuperpowersDocsAdapter`／`RememberNotesAdapter`／`CodexRawMemoriesAdapter`）設 `False`。
5. **（第 4 輪 code review 缺陷修正）`ProjectResolver` 內每個 slug 目錄只呼叫一次 `directory_project_id()`**：上一輪的 `fingerprint`（`@cached_property`）計算拓樸時，與之後任何一次 `for_claude_slug()` 呼叫，各自獨立呼叫 `directory_project_id(d)`——如果底層解析對同一個目錄前後兩次回傳不同結果（目錄在兩次呼叫之間改變、檔案系統／git 查詢不穩定），`fingerprint` 記錄的拓樸就會跟 `for_claude_slug()` 實際回報的 ownership 不一致，讓 fingerprint 失去「這個 run 的 ownership 變了就一定變」的保證。修法：`ProjectResolver.__init__` 新增 `self._directory_resolution_cache`，新增方法 `_resolve_directory(d)` 把 `directory_project_id(d)` 的成功／失敗結果快取起來；`fingerprint`（透過 `ownership_resolver_fingerprint(..., resolve=self._resolve_directory)`）與 `for_claude_slug()` 都改成呼叫這個方法，不再各自直接呼叫 `directory_project_id()`。`_slug_index_topology()`／`ownership_resolver_fingerprint()` 兩個自由函式新增可選的 `resolve` 參數（預設是一個不快取的 `_resolve_directory_uncached()`），單獨呼叫（不經過 `ProjectResolver`）時行為不變，既有測試斷言不用改。
6. **（第 5 輪 code review 缺陷修正）`_slug_index_topology()` 的錯誤項改成帶上實際錯誤字串，而不是丟棄成 `None`**：第 4 輪修正讓 `fingerprint` 與 `for_claude_slug()` 共用同一個快取的 `_resolve_directory()` 呼叫，但 `_slug_index_topology()` 收到 `(None, error)` 時仍只記錄 `[slug, "error", None]`——把 `error` 這個字串直接丟棄。`for_claude_slug()` 卻把同一個 `error` 原樣寫進 `OwnershipClaim(rule="resolution_error", evidence=error)`，最終持久化到 `documents.ownership_evidence`／`ingest_errors.message`。審查者的反例：兩個新的 `ProjectResolver`，同一個目錄分別拋出訊息不同的 `OSError`，兩者的 topology 都是 `[slug, "error", None]`、fingerprint 完全相同，但實際持久化的 evidence 不同——內容沒變的增量 reconcile 因為 fingerprint 相同不會重新 ingest，全量 rebuild 卻會寫入新 evidence，`canonical_dump()` 不再等價。修法：把 `project_id, _error = resolve(d)` 改成 `project_id, error = resolve(d)`，錯誤項記成 `[slug, "error", error]`——兩邊都是同一次 `resolve(d)` 呼叫（透過 `ProjectResolver._resolve_directory` 的快取）的同一個字串，不是各自格式化出來的兩份拷貝。

- [ ] **Step 1：寫 `tests/test_fingerprint.py`（新檔案，完整內容）**

```python
"""Task 1 (spec 3.7): ingest_fingerprint() changes if ANY of its seven components changes.

These tests only call the pure ingest_fingerprint() function directly -- no pipeline.py
dependency -- so they can genuinely fail with ModuleNotFoundError before fingerprint.py
exists, and genuinely pass once it does. fingerprint_for()'s wiring through a real
pipeline.plan_run()/enumerate_source() (items 5 and 7 in particular, which depend on
real SourcePlan/PlannedRun state) is exercised separately by Task 2's
test_fingerprint_for_reflects_a_document_override_change and the two regression tests
for items 5/7 (tests/test_pipeline.py), which need pipeline.py and therefore cannot run
until that task.
"""
from agent_context.fingerprint import ingest_fingerprint


def _base_kwargs():
    return dict(
        adapter_version="v1", chunker_version="v1", chunk_max_chars=1500,
        policy_hash="policy-hash-a", override_hash="override-hash-a",
        ownership_fingerprint="ownership-fp-a", parser_version="v1",
        root_is_canonical=True,
    )


def test_ingest_fingerprint_is_deterministic_for_identical_input():
    kwargs = _base_kwargs()
    assert ingest_fingerprint(**kwargs) == ingest_fingerprint(**kwargs)


def test_ingest_fingerprint_changes_when_adapter_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "adapter_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_chunker_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "chunker_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_chunk_max_chars_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "chunk_max_chars": 800})
    assert base != changed


def test_ingest_fingerprint_changes_when_policy_hash_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "policy_hash": "policy-hash-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_override_hash_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "override_hash": "override-hash-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_ownership_fingerprint_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "ownership_fingerprint": "ownership-fp-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_parser_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "parser_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_root_is_canonical_changes():
    # spec 3.7 item 7: the source root's `canonical` setting decides the document's trust
    # ceiling (spec 2.4) -- flipping it must invalidate the fingerprint even though none of
    # the other six components changed.
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "root_is_canonical": False})
    assert base != changed
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/test_fingerprint.py -v`
Expected: 收集階段就失敗（import error，不是個別測試失敗）：
```
ModuleNotFoundError: No module named 'agent_context.fingerprint'
```

- [ ] **Step 3：最小實作**

`src/agent_context/adapters/chunker.py`——只改以下兩處，其餘不動：

```python
CHUNKER_VERSION = "v1"
# Shared with fingerprint.py (spec 3.7 item 2: "chunker 版本與設定") so ingest_fingerprint()
# reports the exact max_chars every adapter's chunk_markdown(...) call actually uses, rather
# than a second, independently-maintained copy of the literal 1500 drifting from this one.
DEFAULT_CHUNK_MAX_CHARS = 1500
```

以及把 `chunk_markdown` 的簽名從 `max_chars: int = 1500` 改成：

```python
def chunk_markdown(body: str, body_start_line: int, max_chars: int = DEFAULT_CHUNK_MAX_CHARS) -> tuple[Chunk, ...]:
```

`src/agent_context/fingerprint.py`（新檔案，完整內容）：

```python
"""ingest_fingerprint: combined fingerprint of every input that can change what ingesting
a document produces (spec 3.7). A document is re-parsed when its content hash OR this
fingerprint changes; Plan 2b's reconcile is the actual consumer (Part B), this module only
defines the pure computation.

fingerprint_for()'s type hints for `plan`/`run` are PlannedRun/SourcePlan from
agent_context.pipeline. That import is TYPE_CHECKING-only (see below) deliberately: this
module has no runtime dependency on pipeline.py, while pipeline.py calls fingerprint_for()
at runtime -- making this module safe to import first and avoiding a circular import.

Item 5 (ownership resolver fingerprint) and item 7 (source root canonical setting) are
spec 3.7 additions beyond the original six-item skeleton contract (code review round 3):
item 5's slug-index-topology component lives inside
agent_context.ownership.resolver.ownership_resolver_fingerprint() (ProjectResolver.fingerprint
already returns it), not here -- this module just forwards whatever that property reports.
Item 7 (root_is_canonical) is new as of this fix: it decides a document's trust ceiling
(spec 2.4), so flipping a source root's `canonical` setting without changing the
fingerprint would leave an already-ingested document's authority stale.
"""
from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from agent_context.adapters.base import SourceFile
from agent_context.adapters.chunker import CHUNKER_VERSION, DEFAULT_CHUNK_MAX_CHARS
from agent_context.config.models import AppConfig

if TYPE_CHECKING:
    from agent_context.pipeline import PlannedRun, SourcePlan

# spec 3.7 item 6 ("schema parser version"): the frontmatter/YAML parsing rules in
# agent_context.metadata.frontmatter. Bump when those rules change in a way that could
# change a document's parsed metadata for the same bytes.
FRONTMATTER_PARSER_VERSION = "v1"


def ingest_fingerprint(
    *,
    adapter_version: str,
    chunker_version: str,
    chunk_max_chars: int,
    policy_hash: str,
    override_hash: str,
    ownership_fingerprint: str,
    parser_version: str,
    root_is_canonical: bool,
) -> str:
    """sha256 of the canonical JSON of all seven spec 3.7 components. Each is an
    independent axis: changing any ONE of them must change the result (verified by this
    task's tests)."""
    payload = json.dumps(
        {
            "adapter_version": adapter_version,
            "chunker_version": chunker_version,
            "chunk_max_chars": chunk_max_chars,
            "policy_hash": policy_hash,
            "override_hash": override_hash,
            "ownership_fingerprint": ownership_fingerprint,
            "parser_version": parser_version,
            "root_is_canonical": root_is_canonical,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def fingerprint_for(plan: "SourcePlan", f: SourceFile, run: "PlannedRun", config: AppConfig) -> str:
    """Convenience wrapper: gathers all seven spec 3.7 components for one document from the
    pipeline's own already-built objects, so callers never have to assemble them by hand."""
    return ingest_fingerprint(
        adapter_version=plan.adapter.version,
        chunker_version=CHUNKER_VERSION,
        chunk_max_chars=DEFAULT_CHUNK_MAX_CHARS,
        policy_hash=config.policy_hash(plan.kind),
        override_hash=config.override_hash(plan.source_root_id, f.relative_path),
        ownership_fingerprint=run.project_resolver.fingerprint,
        parser_version=FRONTMATTER_PARSER_VERSION,
        root_is_canonical=plan.root_is_canonical,
    )
```

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/test_fingerprint.py -v`
Expected: PASS（9 個測試）。

- [ ] **Step 5：補 `ownership/resolver.py` 的 slug index 拓樸——先新增失敗測試**

在 `tests/ownership/test_resolver.py` 尾端新增（既有測試一行不改）：

```python
def test_slug_index_topology_change_changes_the_ownership_resolver_fingerprint(tmp_path):
    # spec 3.7 item 5's second half: the fingerprint must also reflect "this run's slug
    # index topology" (each slug's resolved project identity/status), independent of the
    # claude_project_slug alias set already covered above -- a repo appearing under a scan
    # root changes ownership resolution for its slug even with zero alias changes.
    from agent_context.ownership.resolver import ownership_resolver_fingerprint

    empty = SlugDirectoryIndex(dirs_by_slug={})
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one_dir = SlugDirectoryIndex(dirs_by_slug={"slug-a": (tmp_path / "a",)})
    one_dir_different_target = SlugDirectoryIndex(dirs_by_slug={"slug-a": (tmp_path / "b",)})

    overrides = Overrides(documents={}, claude_slug_aliases={})
    fp_empty = ownership_resolver_fingerprint(overrides, empty)
    fp_one_dir = ownership_resolver_fingerprint(overrides, one_dir)
    fp_one_dir_different_target = ownership_resolver_fingerprint(overrides, one_dir_different_target)

    assert len({fp_empty, fp_one_dir, fp_one_dir_different_target}) == 3
    assert ProjectResolver(overrides, one_dir).fingerprint == fp_one_dir
    # No slug_index argument at all must behave exactly like an empty index (default
    # matches ProjectResolver's own default), so the pre-existing alias-only test above
    # (which never passes a slug_index) keeps comparing like with like.
    assert ownership_resolver_fingerprint(overrides) == fp_empty


def test_project_resolver_resolves_each_slug_directory_once_and_fingerprint_matches_ownership(tmp_path, monkeypatch):
    # Defect (post-Round-3 code review): fingerprint's slug-index-topology component and
    # for_claude_slug() each independently called directory_project_id() for the same
    # directory. If the underlying resolution is non-deterministic across calls (e.g. a
    # directory's identity flaps), the fingerprint can describe a DIFFERENT ownership than
    # what for_claude_slug() actually returned for the same slug in the same resolver --
    # the fingerprint stops characterizing the ownership it is supposed to invalidate on.
    import agent_context.ownership.resolver as resolver_module

    d = tmp_path / "proj"
    d.mkdir()
    index = SlugDirectoryIndex(dirs_by_slug={"myslug": (d,)})
    overrides = Overrides(documents={}, claude_slug_aliases={})

    calls: list[Path] = []
    counter = {"n": 0}

    def _fake_directory_project_id(path):
        calls.append(path)
        counter["n"] += 1
        return f"dir:{counter['n']:04x}"

    monkeypatch.setattr(resolver_module, "directory_project_id", _fake_directory_project_id)

    resolver = ProjectResolver(overrides, index)
    fp = resolver.fingerprint
    result = resolver.for_claude_slug("myslug")

    assert len(calls) == 1, f"underlying resolver called {len(calls)} times for the same directory, expected 1"

    expected_payload = json.dumps(
        {
            "version": resolver_module.OWNERSHIP_RESOLVER_VERSION,
            "claude_project_slug": [],
            "slug_index_topology": [["myslug", "resolved", result.project_id]],
        },
        sort_keys=True, ensure_ascii=False,
    )
    expected_fp = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()
    assert fp == expected_fp, "fingerprint's topology must bake in the same project_id for_claude_slug() returned"


def test_two_resolvers_with_different_errors_for_the_same_directory_get_different_fingerprints(tmp_path, monkeypatch):
    # Code review counter-example: two independent ProjectResolver instances (e.g. two
    # separate runs) can see the SAME directory fail to resolve for two DIFFERENT reasons
    # (a flaky filesystem error, a transient git error, ...). _slug_index_topology() used
    # to collapse every error to [slug, "error", None], discarding the exact message
    # for_claude_slug() writes into OwnershipClaim.evidence (and from there into the
    # persisted documents.ownership_evidence / ingest_errors.message row) -- so the
    # fingerprint was identical for both resolvers even though the persisted evidence
    # differs. A content-stable incremental reconcile (same ingest_fingerprint) would then
    # keep the stale evidence while a full rebuild overwrites it with the new evidence,
    # breaking canonical_dump() equivalence between rebuild and reconcile.
    import agent_context.ownership.resolver as resolver_module

    d = tmp_path / "proj"
    d.mkdir()
    index = SlugDirectoryIndex(dirs_by_slug={"myslug": (d,)})
    overrides = Overrides(documents={}, claude_slug_aliases={})

    def _raising(message):
        def _fake(path):
            raise OSError(message)
        return _fake

    monkeypatch.setattr(resolver_module, "directory_project_id", _raising("first failure reading proj"))
    resolver_a = ProjectResolver(overrides, index)
    fp_a = resolver_a.fingerprint
    result_a = resolver_a.for_claude_slug("myslug")

    monkeypatch.setattr(resolver_module, "directory_project_id", _raising("second failure reading proj"))
    resolver_b = ProjectResolver(overrides, index)
    fp_b = resolver_b.fingerprint
    result_b = resolver_b.for_claude_slug("myslug")

    error_claim_a = next(c for c in result_a.claims if c.rule == "resolution_error")
    error_claim_b = next(c for c in result_b.claims if c.rule == "resolution_error")
    assert error_claim_a.evidence == "first failure reading proj"
    assert error_claim_b.evidence == "second failure reading proj"

    assert fp_a != fp_b, "different underlying resolution errors must not fingerprint identically"

    topology_a = resolver_module._slug_index_topology(index, resolve=resolver_a._resolve_directory)
    topology_b = resolver_module._slug_index_topology(index, resolve=resolver_b._resolve_directory)
    assert topology_a == [["myslug", "error", error_claim_a.evidence]]
    assert topology_b == [["myslug", "error", error_claim_b.evidence]]
```

`tests/ownership/test_resolver.py` 檔案開頭的 import 區塊也要加一行（既有 `import hashlib` 後面）：

```python
import hashlib
import json
from pathlib import Path
```

Run: `.venv/bin/pytest tests/ownership/test_resolver.py -v`
Expected: 三個新測試都失敗——第一個因 `TypeError: ownership_resolver_fingerprint() takes 1 positional argument but 2 were given`，第二個因 `underlying resolver called 2 times for the same directory, expected 1`（`AssertionError`），第三個（第 5 輪 code review 缺陷修正，見下方 Step 6 的「與骨架的差異」說明）因 `assert fp_a != fp_b` 失敗（兩個 fingerprint 相同）；既有 48 個測試仍全部 PASS。

- [ ] **Step 6：最小實作——`ownership/resolver.py`**

`import` 區塊新增：

```python
from functools import cached_property
from typing import Any
```

（放在既有 `from agent_context.config.models import Overrides` 等 import 之前）把既有的：

```python
from collections.abc import Sequence
```

改成：

```python
from collections.abc import Callable, Sequence
```

把：

```python
def ownership_resolver_fingerprint(overrides: Overrides) -> str:
    payload = json.dumps(
        {"version": OWNERSHIP_RESOLVER_VERSION, "claude_project_slug": sorted(overrides.claude_slug_aliases.items())},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
```

改成（第 5 項的拓樸計算與第 7 項「同一個 resolver 內每個目錄只解析一次」一次到位，不分兩階段寫，避免中間狀態誤導讀者）：

```python
def _resolve_directory_uncached(d: Path) -> tuple[str | None, str | None]:
    """Default, uncached directory_project_id(d) call: returns (project_id, None) on
    success or (None, error_message) on OSError. The default `resolve` for both
    _slug_index_topology() and ownership_resolver_fingerprint() when called standalone
    (no ProjectResolver instance) -- there is nothing to share a cache with in that case."""
    try:
        return directory_project_id(d), None
    except OSError as exc:
        return None, str(exc)


def _slug_index_topology(
    slug_index: SlugDirectoryIndex,
    resolve: Callable[[Path], tuple[str | None, str | None]] = _resolve_directory_uncached,
) -> list[list[Any]]:
    """spec 3.7 item 5's second half: for each slug (sorted) and each directory the slug
    index currently maps it to (already sorted by build_slug_index()), the resolved
    project identity (or None) and status -- independent of claude_project_slug aliases
    (the sibling component above already covers those) and NOT the same computation as
    for_claude_slug()/for_path(): for_path() resolves a single given path directly via
    git/directory identity and never consults the slug index at all. A repo appearing
    under, disappearing from, or changing status in a scan root changes this list, which
    is exactly what must invalidate every affected document's ingest_fingerprint.

    `resolve` defaults to an uncached single call, but ProjectResolver.fingerprint passes
    its own cached resolver (see ProjectResolver._resolve_directory) so that this topology
    and for_claude_slug()'s forward-match claims observe the exact same per-directory
    outcome within one resolver instance, instead of two independent directory_project_id()
    calls that could diverge (code review: fingerprint must match the ownership it
    characterizes)."""
    topology: list[list[Any]] = []
    for slug in sorted(slug_index.dirs_by_slug):
        for d in slug_index.dirs_by_slug[slug]:
            project_id, error = resolve(d)
            if project_id is None:
                # Keep the SAME error string for_claude_slug() writes into
                # OwnershipClaim.evidence (both come from the same resolve(d) call, cached
                # per directory by ProjectResolver._resolve_directory) -- not a reformatted
                # copy. Two resolvers that hit different OSErrors for the same directory
                # must fingerprint differently, or a content-stable incremental reconcile
                # would keep stale persisted evidence while a full rebuild overwrites it
                # with new evidence, breaking canonical_dump() equivalence (code review).
                topology.append([slug, "error", error])
            else:
                topology.append([slug, "resolved", project_id])
    return topology


def ownership_resolver_fingerprint(
    overrides: Overrides,
    slug_index: SlugDirectoryIndex | None = None,
    *,
    resolve: Callable[[Path], tuple[str | None, str | None]] = _resolve_directory_uncached,
) -> str:
    index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})
    payload = json.dumps(
        {
            "version": OWNERSHIP_RESOLVER_VERSION,
            "claude_project_slug": sorted(overrides.claude_slug_aliases.items()),
            "slug_index_topology": _slug_index_topology(index, resolve=resolve),
        },
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
```

把 `ProjectResolver.__init__`：

```python
    def __init__(self, overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> None:
        self._overrides = overrides
        self._slug_index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})
```

改成（新增每個 resolver 實例自己的解析快取，供 `fingerprint` 與 `for_claude_slug()` 共用）：

```python
    def __init__(self, overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> None:
        self._overrides = overrides
        self._slug_index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})
        # Shared between the fingerprint's slug-index-topology component and
        # for_claude_slug()'s forward-match claims -- see _resolve_directory() below.
        self._directory_resolution_cache: dict[Path, tuple[str | None, str | None]] = {}

    def _resolve_directory(self, d: Path) -> tuple[str | None, str | None]:
        """Resolve directory_project_id(d) at most once per ProjectResolver instance.
        Without this cache, the fingerprint property and for_claude_slug() each made their
        own independent directory_project_id() call for the same directory; if that
        underlying resolution is not perfectly stable across calls (the directory changes
        between the two calls, a flaky filesystem/git lookup, ...), the fingerprint could
        describe a different ownership than what for_claude_slug() actually returned for
        the same slug in the same run -- defeating the fingerprint's purpose of
        invalidating exactly when the ownership it characterizes changes (spec 3.7 item 5).
        Returns (project_id, None) on success or (None, error_message) on OSError."""
        if d not in self._directory_resolution_cache:
            self._directory_resolution_cache[d] = _resolve_directory_uncached(d)
        return self._directory_resolution_cache[d]
```

把：

```python
    @property
    def fingerprint(self) -> str:
        return ownership_resolver_fingerprint(self._overrides)
```

改成：

```python
    @cached_property
    def fingerprint(self) -> str:
        # Cached: spec 3.7 item 5's slug-index-topology component resolves every directory
        # the slug index maps (via directory_project_id(), which can touch the filesystem/
        # git), and fingerprint_for() reads this property once per document in a run --
        # recomputing it from scratch per document would redo that work for every single
        # file. A PlannedRun's ProjectResolver instance (and its slug index) is fixed for
        # the lifetime of one run, so this value never needs to change after first access.
        # Passing self._resolve_directory makes the topology share its per-directory cache
        # with for_claude_slug() (see that method and _resolve_directory() above).
        return ownership_resolver_fingerprint(self._overrides, self._slug_index, resolve=self._resolve_directory)
```

最後，把 `for_claude_slug()` 裡解析每個候選目錄的那段：

```python
        for d in self._slug_index.dirs_by_slug.get(slug, ()):
            # directory_project_id() is strict and may raise OSError — e.g. the race where
            # an indexed directory disappears or becomes unreadable between build_slug_index()
            # and this call. Appending a resolution_error claim here (rather than skipping
            # the directory) is what lets merge() step 1 above see it and fail closed instead
            # of letting the alias or another matching directory silently win.
            try:
                project_id = directory_project_id(d)
            except OSError as exc:
                claims.append(OwnershipClaim(rule="resolution_error", project_id=None, evidence=str(exc)))
                continue
            claims.append(
                OwnershipClaim(rule="claude_slug_forward_match", project_id=project_id, evidence=f"forward slug match: {d}")
            )
```

改成（呼叫 `self._resolve_directory()`，不再直接呼叫 `directory_project_id()`，與 `fingerprint` 共用同一份快取）：

```python
        for d in self._slug_index.dirs_by_slug.get(slug, ()):
            # _resolve_directory() is strict and may report an OSError — e.g. the race
            # where an indexed directory disappears or becomes unreadable between
            # build_slug_index() and this call. Appending a resolution_error claim here
            # (rather than skipping the directory) is what lets merge() step 1 above see
            # it and fail closed instead of letting the alias or another matching
            # directory silently win. Routing through _resolve_directory() (rather than
            # calling directory_project_id() directly) means this observes the exact same
            # outcome the fingerprint property already baked in for this directory.
            project_id, error = self._resolve_directory(d)
            if error is not None:
                claims.append(OwnershipClaim(rule="resolution_error", project_id=None, evidence=error))
                continue
            claims.append(
                OwnershipClaim(rule="claude_slug_forward_match", project_id=project_id, evidence=f"forward slug match: {d}")
            )
```

Run: `.venv/bin/pytest tests/ownership/test_resolver.py -v`
Expected: PASS（50 個測試）。

- [ ] **Step 7：補 `emits_path_hints`——先新增失敗測試**

在 `tests/adapters/test_base.py` 尾端新增（既有測試一行不改）：

```python
def test_every_registered_adapter_declares_emits_path_hints_and_only_codex_rollout_summaries_is_true():
    # spec 3.7's concluding paragraph: a `path` hint (e.g. Codex rollout's header `cwd`) is
    # resolved directly against the given path and never goes through the slug index, so
    # it is deliberately excluded from ingest_fingerprint. The gate that keeps such
    # documents correct anyway (Part B) is driven by this class attribute, so every
    # registered adapter must declare it explicitly rather than silently defaulting.
    from agent_context.adapters import ADAPTERS

    values = {kind: adapter.emits_path_hints for kind, adapter in ADAPTERS.items()}
    assert values == {
        "approved_memory": False,
        "review_memory": False,
        "claude_auto_memory": False,
        "superpowers_docs": False,
        "remember_notes": False,
        "codex_rollout_summaries": True,
        "codex_raw_memories": False,
    }


def test_emits_path_hints_true_adapter_produces_a_path_hint_and_false_adapter_does_not(tmp_path, write_bytes_file):
    from agent_context.adapters import ADAPTERS
    from agent_context.adapters.base import AdapterContext, SourceFile, read_snapshot
    from agent_context.config.models import SourceRoot

    rollout_root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    rollout_path = write_bytes_file(tmp_path / "rollouts" / "2026-01-01-session.md", b"cwd: /some/project\n\nSummary body.\n")
    rollout_adapter = ADAPTERS["codex_rollout_summaries"]
    assert rollout_adapter.emits_path_hints is True
    rollout_ctx = AdapterContext(root=rollout_root, repo=None, policy=_policy(source_kind="codex_rollout_summaries"))
    rollout_file = SourceFile(
        source_root_id="codex-rollouts", relative_path="2026-01-01-session.md", source_path=rollout_path,
        canonical_path=rollout_path, size=rollout_path.stat().st_size, mtime_ns=rollout_path.stat().st_mtime_ns,
    )
    rollout_snap = read_snapshot(rollout_file, rollout_root.path, max_bytes=10_000, chunked=False)
    rollout_parsed = rollout_adapter.parse(rollout_snap, rollout_ctx)
    assert any(h.kind == "path" for h in rollout_parsed.ownership_hints)

    memory_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    memory_path = write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    memory_adapter = ADAPTERS["approved_memory"]
    assert memory_adapter.emits_path_hints is False
    memory_ctx = AdapterContext(root=memory_root, repo=None, policy=_policy(source_kind="approved_memory"))
    memory_file = SourceFile(
        source_root_id="approved-memory", relative_path="a.md", source_path=memory_path,
        canonical_path=memory_path, size=memory_path.stat().st_size, mtime_ns=memory_path.stat().st_mtime_ns,
    )
    memory_snap = read_snapshot(memory_file, memory_root.path, max_bytes=10_000, chunked=False)
    memory_parsed = memory_adapter.parse(memory_snap, memory_ctx)
    assert all(h.kind != "path" for h in memory_parsed.ownership_hints)
```

Run: `.venv/bin/pytest tests/adapters/test_base.py -k emits_path_hints -v`
Expected: 兩個測試都因 `AttributeError: '...Adapter' object has no attribute 'emits_path_hints'` 失敗。

- [ ] **Step 8：最小實作——`emits_path_hints`**

`src/agent_context/adapters/base.py` 的 `Adapter` Protocol 新增一個宣告（只加屬性，不改其他部分）：

```python
class Adapter(Protocol):
    kind: str
    version: str
    emits_path_hints: bool
    """True iff parse() can produce an OwnershipHint(kind="path", ...) -- a hint resolved
    directly against the given path (ProjectResolver.for_path()), never through the slug
    index, and therefore excluded from ingest_fingerprint (spec 3.7's concluding
    paragraph). Part B's reconcile re-ingests every document of a source kind that
    declares this True on every run, instead of trusting the fingerprint to detect a
    changed ownership outcome."""
```

7 個已註冊 adapter 各自的 `kind = "..."` / `version = "v1"` 兩行後面都加一行（其餘不動）：

- `src/agent_context/adapters/codex.py`：`CodexRolloutSummariesAdapter` 加 `emits_path_hints = True`；`CodexRawMemoriesAdapter` 加 `emits_path_hints = False`。
- `src/agent_context/adapters/memory.py`：`ApprovedMemoryAdapter`／`ReviewMemoryAdapter`／`ClaudeAutoMemoryAdapter` 都加 `emits_path_hints = False`。
- `src/agent_context/adapters/artifacts.py`：`SuperpowersDocsAdapter`／`RememberNotesAdapter` 都加 `emits_path_hints = False`。

Run: `.venv/bin/pytest tests/adapters/ -v`
Expected: PASS（124 個測試，含新增的 2 個）。

- [ ] **Step 9：執行完整測試套件確認沒有連帶破壞**

Run: `.venv/bin/pytest -q`
Expected: 全綠（510 個測試：Plan 1 既有 478 + Task 0 新增 5 + 本 task 新增 17 + 既有骨架測試重算後的數字，詳見本計畫驗證章節的實測結果）。

- [ ] **Step 10：Commit**

```bash
git add src/agent_context/fingerprint.py src/agent_context/adapters/chunker.py \
        src/agent_context/ownership/resolver.py \
        src/agent_context/adapters/base.py src/agent_context/adapters/codex.py \
        src/agent_context/adapters/artifacts.py src/agent_context/adapters/memory.py \
        tests/test_fingerprint.py tests/ownership/test_resolver.py tests/adapters/test_base.py
git commit -m "Add ingest_fingerprint and fingerprint_for" -m "Pure fingerprint computation for spec 3.7's seven-item contract (item 5: ownership resolver fingerprint now includes the slug index topology; item 7: source root canonical setting), sharing chunker.py's DEFAULT_CHUNK_MAX_CHARS. SourcePlan/PlannedRun are referenced only under TYPE_CHECKING. Adapters now declare emits_path_hints, the gate Part B uses for path hints (excluded from the fingerprint since they bypass the slug index). ProjectResolver now resolves each slug directory at most once per instance and shares that result between fingerprint and for_claude_slug(), so the two can never disagree about the same directory within one run."
```

---

### Task 2：共用 ingest pipeline

**Files:**
- Create: `src/agent_context/pipeline.py`
- Modify: `src/agent_context/inventory.py`（改用 `pipeline.plan_run()`／`enumerate_source()`／`ingest_snapshot()`；詳細原因見下方「與骨架的差異」）
- Modify: `src/agent_context/config/loader.py`（新增檢查：`roots[]`／`scan_roots[]` 的 `path` 不得是檔案系統根目錄；見下方「與骨架的差異」第 6 點）
- Modify: `tests/test_inventory.py`（只改三個既有測試的 monkeypatch 目標模組與對應 import，斷言不變；見下方「與骨架的差異」第 2 點）
- Test: `tests/test_pipeline.py`（新檔案）
- Test: `tests/config/test_loader.py`（只新增兩個測試函式，既有測試不改）

**Interfaces：**
- Consumes：Plan 1 全部現有模組（`adapters.*`、`config.models`、`metadata.resolver`、`ownership.resolver`、`ownership.slug`）、Task 1 的 `agent_context.fingerprint.fingerprint_for()`（真正的 runtime import）。
- Produces（骨架原文；`ingest_snapshot` 為審查裁決 C 新增，`PathNormalizer`／`path_normalizer()`／`PersistedOwnership`／`persisted_ownership()` 為第 3 輪 code review 項目 F 新增，骨架都沒有）：
  ```python
  @dataclass(frozen=True)
  class SourcePlan:
      source_root_id: str; kind: str; adapter: Adapter; ctx: AdapterContext
      root_path: Path | None; root_is_canonical: bool; required: bool
      repo: RepoRecord | None; planned_error: str | None
  @dataclass(frozen=True)
  class PlannedRun:
      sources: tuple[SourcePlan, ...]; repos: tuple[RepoRecord, ...]
      slug_index_errors: tuple[SlugIndexError, ...]
      scan_root_errors: Mapping[str, str]; scan_root_paths: Mapping[str, Path]
      discovery_complete: bool; ownership_complete: bool
      project_resolver: ProjectResolver; policy_resolver: PolicyResolver
  @dataclass(frozen=True)
  class EnumerationResult:
      files: tuple[SourceFile, ...]; error: str | None; optional_missing: bool
  @dataclass(frozen=True)
  class IngestedDocument:
      parsed: ParsedDocument; resolved: ResolvedMetadata
      ownership: OwnershipResult | None; ingest_fingerprint: str
  @dataclass(frozen=True)
  class FailedDocument:
      file: SourceFile; error: IngestError; ingest_fingerprint: str
  def plan_run(config: AppConfig) -> PlannedRun
  def enumerate_source(plan: SourcePlan) -> EnumerationResult
  def ingest_document(run: PlannedRun, plan: SourcePlan, f: SourceFile, config: AppConfig) -> IngestedDocument | FailedDocument
  def ingest_snapshot(run: PlannedRun, plan: SourcePlan, snap: SourceSnapshot, config: AppConfig) -> IngestedDocument | FailedDocument
  class PathNormalizer:
      def normalize(self, text: str | None) -> str | None
  def path_normalizer(run: PlannedRun, config: AppConfig) -> PathNormalizer
  @dataclass(frozen=True)
  class PersistedOwnership:
      project_id: str | None; ownership_status: str; ownership_evidence: str | None
  def persisted_ownership(doc: IngestedDocument, normalizer: PathNormalizer) -> PersistedOwnership
  ```
  五個 dataclass 與 `plan_run`／`enumerate_source`／`ingest_document` 的簽名全部照骨架實作，沒有改變。`ingest_snapshot()` 是審查裁決 C 新增的函式：`ingest_document()` 讀檔後直接呼叫它，持有 snapshot 的呼叫端（inventory）可以跳過 `ingest_document()`、直接把自己已經讀到的 `SourceSnapshot` 交給它，不用再讀第二次。`PathNormalizer`／`path_normalizer()`／`PersistedOwnership`／`persisted_ownership()`（第 3 輪 code review 項目 F）是 spec 5.6「寫入 DB 前正規化」與 spec 3.7 結尾段落「path hint 重算 gate 必須用與 writer 完全相同的正規化」共用的唯一入口——**Part B 的 `emits_path_hints` 重算 gate（Task 8）比對「重新 ingest 的結果」與「DB 已存的值」時，必須呼叫這個函式，不得自己另寫一份序列化／正規化規則**，否則兩邊對正規化的理解一旦出現差異，gate 就會誤判成「每次 reconcile 都有變化」而重寫全部該 kind 的文件。

**與骨架的差異：**

1. **`ingest_document()`／`ingest_snapshot()` 的拆分（code review 裁決 C）**：`ingest_document(run, plan, f, config)` 現在只做「`read_snapshot()` → 讀檔錯誤包成 `FailedDocument`；否則交給 `ingest_snapshot(run, plan, snap, config)`」。`ingest_snapshot()` 接手剩下的 parse／ownership／policy／fingerprint 邏輯，不碰檔案系統。這讓一個已經持有 `SourceSnapshot`（例如 inventory，為了自己的 `total_bytes`／逐欄位全文搜尋需要原始 bytes）的呼叫端可以直接呼叫 `ingest_snapshot()`，不必再透過 `ingest_document()` 讀第二次——下一點的 inventory 修改就是這個函式唯一的消費者。`IngestedDocument`／`FailedDocument` 的欄位與 `ingest_document()` 的外部行為（給定同一個 `f`，回傳值與之前完全相同）都不變；Task 3／4／5 既有測試呼叫 `ingest_document()` 的地方不用改。
2. **`inventory.run_inventory()` 改為直接呼叫 `pipeline.plan_run()`（code review 裁決 B，取代上一輪草稿「inventory 保留自己的規劃迴圈」的偏差）**：三個既有、不得修改斷言的 Plan 1 測試——
   - `test_run_inventory_fails_loud_when_two_rows_share_a_source_root_id`
   - `test_run_inventory_completes_with_ownership_unknown_and_manual_only_when_indexed_dir_becomes_unreadable`
   - `test_run_inventory_ownership_unknown_and_manual_only_when_a_resolved_alias_coexists_with_a_resolution_error`

   原本用 `monkeypatch.setattr(inventory_module, "build_slug_index", ...)` 或 `"scan_root_error_source_root_id"` 注入故障，只對「呼叫方程式碼本身位於 `agent_context.inventory` 模組、且用裸名稱呼叫」的呼叫點有效。`run_inventory()` 改呼叫 `pipeline.plan_run()` 後，`build_slug_index()`／`scan_root_error_source_root_id()` 這兩個名字的實際呼叫都發生在 `pipeline.py` 的全域命名空間裡，所以這三個測試改成 `monkeypatch.setattr(pipeline_module, ...)`（`import agent_context.pipeline as pipeline_module`，必要時與既有的 `inventory_module` 匯入並存）——**只改 monkeypatch 目標模組與對應的 import，三個測試原本的斷言一字不改**（完整 diff 見驗證章節）。`enumerate_source()`／`ingest_snapshot()`（本 task 真正要交付的另外兩個函式）與 `SourcePlan`／`PlannedRun`／`EnumerationResult`／`IngestedDocument`／`FailedDocument` 五個 dataclass，繼續完全重用 `pipeline.py`。Part B（Task 7–9 的 `rebuild`／`reconcile`／`index_paths`，全新程式碼）原本就規劃直接呼叫 `pipeline.plan_run()`，現在與 inventory 走同一條路徑，不再分歧。

   行為上的代價（刻意接受，已確認不影響任何既有測試斷言）：`pipeline.plan_run()` 對**全部** `config.local.scan_roots` 呼叫 `observe_repos()`（不只是被 `discovered_sources` 引用的），所以 `InventoryReport.repos` 現在可能包含「沒有任何 discovered source 引用的 scan root 底下發現的 repo」——這正是本輪審查要消除的「inventory 與 index 分歧」之一；換成 `pipeline.plan_run()` 之後兩者的觀察範圍保證一致。
3. **移除「讀兩次」的偏差**：上一輪草稿裡 `_accumulate_inventory()` 對每份文件呼叫一次 `read_snapshot()`（給自己的 `total_bytes`／全文搜尋用）、再呼叫 `ingest_document()`（內部又讀一次）。現在 `_accumulate_inventory()` 只呼叫一次 `read_snapshot()`，把同一個 `SourceSnapshot` 直接交給 `ingest_snapshot()`（見第 1 點），每份文件只讀一次；inventory.py 裡原本說明這個取捨的 docstring 段落已移除。
4. **（第 3 輪 code review 項目 F）新增 `PathNormalizer`／`path_normalizer()`／`PersistedOwnership`／`persisted_ownership()`**：spec 5.6 要求 `ingest_errors.message` 與 `ownership_evidence` 在寫入 DB 前正規化（把已知絕對路徑前綴換成 logical token），而 spec 3.7 結尾段落要求 Part B 的 `emits_path_hints` 重算 gate 用「與 writer 完全相同的寫入前正規化」比對重新 ingest 的結果與 DB 既有值。如果 writer 與 gate 各自實作一份正規化規則，兩邊對「同一份原始路徑該變成什麼」的理解只要有一絲差異，gate 就會把每一份 `emits_path_hints=True` 的文件都誤判成「變了」，每次 reconcile 都重寫。因此這四個名字放在 `pipeline.py`（`PlannedRun`／`IngestedDocument` 本來就定義在這裡，Task 4 的 `writer.py` 已經依賴 `pipeline.py`，不產生新的循環依賴），作為 Task 4 的 `apply_document()`／`apply_failed_document()` 與 Part B 的 gate 共用的唯一入口：
   - `PathNormalizer.normalize(text)`：把文字中出現的已知絕對路徑前綴換成 `<root:{id}>`／`<scan_root:{id}>`／`<common_dir:{repo_identity}>`，只在路徑分隔邊界上替換（`/a/root2` 不會被 `/a/root` 誤換），最長前綴優先，前綴等長時固定依 `kind_rank`（root ＜ scan_root ＜ common_dir）再依 id 字典序排序——結果不依賴 token 建構時的插入順序。
   - `path_normalizer(run, config)`：從這次 `PlannedRun` 與 `AppConfig` 建出所有 token——每個 source root／scan root 都同時貢獻設定中的拼法與 canonical 拼法（含經 symlink 進入的拼法），每個 discovered repo 貢獻其 canonical `common_dir`。
   - `persisted_ownership(doc, normalizer)`：把 `IngestedDocument.ownership` 轉成要寫進 `documents.project_id`／`ownership_status`／`ownership_evidence` 的值，`ownership_evidence` 經過 `normalizer.normalize()`。`doc.ownership is None`（例如 approved_memory 這種完全不產生 ownership hint 的來源）時回報固定的 `ownership_status="unknown"`，不是 `None`——`documents.ownership_status` 欄位本身仍是 nullable TEXT，但應用層保證永遠寫入一個具體字串，讓 Part B 的 gate／`StoredDocInfo` 不用額外處理 `None` 這個特例。
5. **（第 4 輪 code review 缺陷修正）`PathNormalizer.normalize()` 改用 callable 替換，不再把 token 字串直接傳給 `re.sub()` 的 replacement 參數**：`re.sub()` 的 replacement 若是字串，會把其中的反斜線序列（`\1`、`\g<name>` 等）當成 group 參照解析；`source_root_id`／`scan_root_id` 是使用者自訂字串，一旦恰好含有這類字元，原本的寫法會直接丟出 `re.error: invalid group reference`（或更隱蔽地把某個 capture group 的內容插進結果，而不是插入 token 本身）。改成 `lambda _m, _token=tok.token: _token` 這種 callable 後，回傳值永遠被逐字插入，不會被當成模板語法解析。新增回歸測試 `test_path_normalizer_token_containing_a_backslash_group_reference_is_inserted_literally`（見下方 Step 1 測試檔）。
6. **（第 4 輪 code review 缺陷修正）設定載入時拒絕檔案系統根目錄當 source root／scan root**：`PathNormalizer` 的邊界規則要求前綴後面接著 `/` 或字串結尾才算匹配（spec 5.6），但前綴若是 `/` 本身，它後面幾乎不可能真的緊接著另一個 `/`——等於這個 token 永遠不會命中任何實際路徑。掃描整個檔案系統也不是合理的設定（遞迴深度、檔案數量都不受控），而且 normalizer 本來就無法為 `/` 定義一個有意義的 logical token（它不是任何更具體目錄的「前綴」，是所有路徑的前綴）。因此在 `config/loader.py` 新增 `_require_not_filesystem_root(path, context)`，在 `roots[].path`／`scan_roots[].path` 解析出絕對路徑之後立刻呼叫：路徑 `.resolve()` 後等於其 `anchor`（POSIX 上即 `/`）就拋既有的 `ConfigError`。這是 Plan 1 設定驗證行為的變更（骨架／Plan 1 原本沒有這條限制），不是單純補 bug——Plan 1 時代沒有 `PathNormalizer`，`/` 在當時是一個（雖然不實用但）技術上合法的設定值。這條規則後來已明文補進 spec 3.3（`roots[].path`／`scan_roots[].path` 經 canonical 化後不得是 `/`），且使用者已於 2026-10-05 確認採用方案 A（拒絕並回報設定錯誤）——此處實作與該決定一致，不再是待決事項。新增回歸測試 `test_static_root_path_as_filesystem_root_raises`／`test_scan_root_path_as_filesystem_root_raises`（`tests/config/test_loader.py`，見下方「`config/loader.py` 的最小修改」）。

- [ ] **Step 1：寫 `tests/test_pipeline.py`（新檔案，完整內容）**

```python
from pathlib import Path

import pytest

from agent_context.adapters.base import IngestError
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
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import (
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    SourcePlan,
    enumerate_source,
    ingest_document,
    plan_run,
)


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
        policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


def test_plan_run_builds_one_source_plan_per_static_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    run = plan_run(config)

    assert len(run.sources) == 1
    plan = run.sources[0]
    assert plan.source_root_id == "approved-memory"
    assert plan.kind == "approved_memory"
    assert plan.root_path == tmp_path / "approved"
    assert plan.root_is_canonical is True
    assert plan.required is True
    assert plan.repo is None
    assert plan.planned_error is None
    assert run.discovery_complete is True
    assert run.ownership_complete is True


def test_plan_run_discovery_complete_is_false_for_a_broken_scan_root_even_if_unreferenced(tmp_path):
    # Plan 2a prerequisites item 1 / Task 2 contract: discovery_complete must be computed
    # over ALL config.local.scan_roots, not only the ones discovered_sources references --
    # otherwise a scan root nothing happens to reference would vacuously count as complete.
    referenced = ScanRoot(scan_root_id="referenced", path=tmp_path / "referenced", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    (tmp_path / "referenced").mkdir()
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="referenced")]
    config = _config(tmp_path, scan_roots=[referenced, broken], discovered_sources=discovered)

    run = plan_run(config)

    assert run.discovery_complete is False
    assert "broken" in run.scan_root_errors
    # The referenced scan root is unaffected: no SourcePlan exists for "broken" because no
    # discovered_sources entry names it, but discovery_complete still reflects the failure.
    assert all(plan.planned_error is None for plan in run.sources)


def test_plan_run_ownership_complete_is_false_independent_of_discovery_complete(tmp_path, gitutil, monkeypatch):
    # Isolates ownership_complete from discovery_complete: build_slug_index() walks INTO a
    # git repo's working tree (no early stop at .git), while observe_repos() stops
    # descending the moment it sees a .git marker. A permission error on a subdirectory
    # INSIDE the repo therefore breaks slug indexing without breaking repo discovery.
    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    blocked = repo / "blocked"
    blocked.mkdir()

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)

    run = plan_run(config)

    assert run.discovery_complete is True
    assert run.ownership_complete is False
    assert len(run.slug_index_errors) == 1


def test_plan_run_scan_root_paths_maps_canonical_paths(tmp_path):
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")])

    run = plan_run(config)

    assert run.scan_root_paths["pg"] == tmp_path.resolve()


def test_enumerate_source_returns_planned_error_without_touching_filesystem(tmp_path):
    policy = _superpowers_policy()
    plan = SourcePlan(
        source_root_id="superpowers_docs:scan-root-error:pg", kind="superpowers_docs",
        adapter=object(), ctx=None, root_path=None, root_is_canonical=False,
        required=True, repo=None, planned_error="scan root could not be observed",
    )

    result = enumerate_source(plan)

    assert result == EnumerationResult(files=(), error="scan root could not be observed", optional_missing=False)


def test_enumerate_source_optional_missing_true_for_missing_optional_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=False)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]

    result = enumerate_source(plan)

    assert result == EnumerationResult(files=(), error=None, optional_missing=True)


def test_enumerate_source_reports_error_for_missing_required_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]

    result = enumerate_source(plan)

    assert result.files == ()
    assert result.error is not None
    assert result.optional_missing is False


def test_ingest_document_returns_ingested_document_for_a_valid_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]
    enum_result = enumerate_source(plan)
    assert len(enum_result.files) == 1
    f = enum_result.files[0]

    doc = ingest_document(run, plan, f, config)

    assert isinstance(doc, IngestedDocument)
    assert doc.parsed.title == "a"
    assert doc.resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY
    assert len(doc.ingest_fingerprint) == 64
    int(doc.ingest_fingerprint, 16)  # must be hex


def test_ingest_document_returns_failed_document_for_undecodable_bytes(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]
    enum_result = enumerate_source(plan)
    f = enum_result.files[0]

    doc = ingest_document(run, plan, f, config)

    assert isinstance(doc, FailedDocument)
    assert isinstance(doc.error, IngestError)
    assert doc.error.error_kind == "utf8_decode"
    assert len(doc.ingest_fingerprint) == 64


def test_fingerprint_for_reflects_a_document_override_change(tmp_path, write_bytes_file):
    # Integration check for fingerprint_for()'s wiring (Task 1) through a real pipeline
    # plan_run()/enumerate_source() (Task 2): an override added for one document's
    # (source_root_id, relative_path) must change ITS fingerprint while leaving a sibling
    # document's fingerprint untouched. Needs pipeline.py to exist, unlike Task 1's own
    # tests/test_fingerprint.py, which only calls ingest_fingerprint() directly.
    from agent_context.config.models import DocumentOverride
    from agent_context.fingerprint import fingerprint_for

    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)

    def _build(overrides_map):
        return _config(tmp_path, roots=[root], overrides=Overrides(documents=overrides_map, claude_slug_aliases={}))

    config_without_override = _build({})
    run = plan_run(config_without_override)
    plan = run.sources[0]
    files = {f.relative_path: f for f in enumerate_source(plan).files}

    fp_a_before = fingerprint_for(plan, files["a.md"], run, config_without_override)
    fp_b_before = fingerprint_for(plan, files["b.md"], run, config_without_override)

    override = DocumentOverride(
        source_root_id="approved-memory", relative_path="a.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    config_with_override = _build({("approved-memory", "a.md"): override})
    run2 = plan_run(config_with_override)
    plan2 = run2.sources[0]

    fp_a_after = fingerprint_for(plan2, files["a.md"], run2, config_with_override)
    fp_b_after = fingerprint_for(plan2, files["b.md"], run2, config_with_override)

    assert fp_a_before != fp_a_after
    assert fp_b_before == fp_b_after


def test_ingest_fingerprint_changes_when_source_root_canonical_setting_changes_and_so_does_authority(tmp_path, write_bytes_file):
    # Regression (code review round 3, defect 4 / spec 3.7 item 7): fingerprint_for() must
    # reflect the source root's `canonical` setting -- it decides the document's trust
    # ceiling (spec 2.4: authority=APPROVED is clamped to UNKNOWN on a non-canonical root).
    # Before the fix, the SAME bytes produced the SAME fingerprint under both settings even
    # though the resolved authority differed, so a cached ingest result would keep
    # reporting the WRONG authority after the setting changed.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _run(canonical):
        root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=canonical, required=True)
        config = _config(tmp_path, roots=[root])
        run = plan_run(config)
        plan = run.sources[0]
        f = enumerate_source(plan).files[0]
        return ingest_document(run, plan, f, config)

    doc_canonical = _run(True)
    doc_noncanonical = _run(False)

    assert isinstance(doc_canonical, IngestedDocument)
    assert isinstance(doc_noncanonical, IngestedDocument)
    assert doc_canonical.resolved.authority != doc_noncanonical.resolved.authority
    assert doc_canonical.ingest_fingerprint != doc_noncanonical.ingest_fingerprint


def test_ingest_fingerprint_changes_when_slug_index_topology_changes_and_so_does_ownership(tmp_path, write_bytes_file):
    # Regression (code review round 3, defect 4 / spec 3.7 item 5): a directory appearing
    # under a scan root changes the slug index's topology (a slug that used to resolve to
    # nothing now resolves to a real directory), which must change ingest_fingerprint even
    # though the document's own bytes never changed. Before the fix, ProjectResolver's
    # fingerprint only covered the resolver version and alias set, so this stayed constant
    # while ownership flipped from "unknown" to "resolved".
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)

    def _config_with_scan_roots(scan_roots):
        local = LocalConfig(
            roots=(root,), scan_roots=tuple(scan_roots), discovered_sources=(),
            wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
        )
        return AppConfig(policies={"claude_auto_memory": auto_memory_policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)

    config_without_repo = _config_with_scan_roots([])
    run1 = plan_run(config_without_repo)
    plan1 = run1.sources[0]
    f1 = enumerate_source(plan1).files[0]
    doc1 = ingest_document(run1, plan1, f1, config_without_repo)

    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config_with_repo = _config_with_scan_roots([scan_root])
    run2 = plan_run(config_with_repo)
    plan2 = run2.sources[0]
    f2 = enumerate_source(plan2).files[0]
    doc2 = ingest_document(run2, plan2, f2, config_with_repo)

    assert isinstance(doc1, IngestedDocument)
    assert isinstance(doc2, IngestedDocument)
    assert doc1.ownership.status == "unknown"
    assert doc2.ownership.status == "resolved"
    assert doc1.ingest_fingerprint != doc2.ingest_fingerprint


def test_path_normalizer_result_does_not_depend_on_token_insertion_order(tmp_path):
    # spec 5.6: "結果不得取決於設定或 mapping 的插入順序". Build the same two tokens (one
    # whose prefix is a strict extension of the other, so they compete for the same text)
    # in both orders and confirm normalize() agrees.
    from agent_context.pipeline import PathNormalizer, _PathToken

    long_token = _PathToken(prefix=str(tmp_path / "root"), token="<root:short>", kind_rank=0, id_key="short")
    longer_token = _PathToken(prefix=str(tmp_path / "root" / "nested"), token="<root:long>", kind_rank=0, id_key="long")
    text = f"error at {tmp_path / 'root' / 'nested' / 'file.md'}"

    forward = PathNormalizer([long_token, longer_token]).normalize(text)
    reversed_order = PathNormalizer([longer_token, long_token]).normalize(text)

    assert forward == reversed_order
    assert forward == "error at <root:long>/file.md"


def test_path_normalizer_only_replaces_at_a_path_separator_boundary(tmp_path):
    # spec 5.6's named example: "/a/root2" must never be mangled by a "/a/root" token.
    from agent_context.pipeline import PathNormalizer, _PathToken

    token = _PathToken(prefix=str(tmp_path / "root"), token="<root:r>", kind_rank=0, id_key="r")
    normalizer = PathNormalizer([token])

    sibling_text = f"see {tmp_path / 'root2'}/file.md"
    nested_text = f"see {tmp_path / 'root'}/file.md"
    embedded_text = f"see /other{tmp_path / 'root'}/file.md"
    quoted_text = f"[Errno 2] No such file: '{tmp_path / 'root'}/file.md'"

    assert normalizer.normalize(sibling_text) == sibling_text
    assert normalizer.normalize(nested_text) == "see <root:r>/file.md"
    assert normalizer.normalize(embedded_text) == embedded_text
    assert normalizer.normalize(quoted_text) == "[Errno 2] No such file: '<root:r>/file.md'"
    assert normalizer.normalize(str(tmp_path / "root")) == "<root:r>"


def test_path_normalizer_token_containing_a_backslash_group_reference_is_inserted_literally(tmp_path):
    # Defect: normalize() passed tok.token straight through as re.sub()'s replacement
    # STRING argument. re.sub() treats backslash sequences in a replacement string
    # specially (\\1, \\g<name>, ...), so a source_root_id/scan_root_id containing one
    # of those sequences raised "invalid group reference" or silently inserted a captured
    # group instead of the literal token. A callable replacement sidesteps that entirely.
    from agent_context.pipeline import PathNormalizer, _PathToken

    token = _PathToken(prefix=str(tmp_path / "root"), token=r"<root:\1-weird>", kind_rank=0, id_key="r")
    normalizer = PathNormalizer([token])

    text = f"see {tmp_path / 'root'}/file.md"
    assert normalizer.normalize(text) == r"see <root:\1-weird>/file.md"


def test_run_inventory_reads_each_document_snapshot_exactly_once(tmp_path, write_bytes_file, monkeypatch):
    # Code review decision C: ingest_document() used to call read_snapshot() internally
    # AND inventory called it again for its own byte-level metrics, reading the same file
    # twice per document. inventory now reads once and hands that snapshot to
    # ingest_snapshot() instead of ingest_document(). Counts calls to the bare name
    # agent_context.inventory itself calls (a `from X import Y` import, called as `Y(...)`).
    import agent_context.inventory as inventory_module

    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    real_read_snapshot = inventory_module.read_snapshot
    calls = {"count": 0}

    def _counting_read_snapshot(*args, **kwargs):
        calls["count"] += 1
        return real_read_snapshot(*args, **kwargs)

    monkeypatch.setattr(inventory_module, "read_snapshot", _counting_read_snapshot)

    report = inventory_module.run_inventory(config)

    assert report.sources[0].parsed_file_count == 1
    assert calls["count"] == 1
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/test_pipeline.py -v`
Expected: 收集階段就失敗（import error，不是個別測試失敗）：
```
ModuleNotFoundError: No module named 'agent_context.pipeline'
```

- [ ] **Step 3：最小實作**

`src/agent_context/pipeline.py`（新檔案，完整內容）：

```python
"""Shared ingest pipeline: plan -> enumerate -> snapshot -> parse -> ownership -> policy ->
fingerprint (spec 4.3). inventory, rebuild, reconcile and `index --paths` (Plan 2a Part B)
all walk the same three functions below over the same PlannedRun, instead of each
re-implementing source planning and per-document ingestion.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_context.adapters import ADAPTERS
from agent_context.adapters.base import (
    Adapter,
    AdapterContext,
    IngestError,
    ParsedDocument,
    SourceFile,
    SourceSnapshot,
    parse_or_error,
    read_snapshot,
)
from agent_context.adapters.discovery import (
    RepoEvidence,
    RepoRecord,
    classify_repo_evidence,
    observe_repos,
    repo_source_root_id,
    scan_root_error_source_root_id,
)
from agent_context.config.models import AppConfig, DiscoveredSource
from agent_context.fingerprint import fingerprint_for
from agent_context.metadata.resolver import PolicyResolver, ResolvedMetadata, ResolveInput
from agent_context.ownership.resolver import OwnershipResult, ProjectResolver
from agent_context.ownership.slug import SlugIndexError, build_slug_index, canonical_path


@dataclass(frozen=True)
class SourcePlan:
    source_root_id: str
    kind: str
    adapter: Adapter
    ctx: AdapterContext
    root_path: Path | None
    root_is_canonical: bool
    required: bool
    repo: RepoRecord | None
    planned_error: str | None
    """A discovery-time-known enumeration error (ambiguous/git_error repo, scan-root
    error): enumerate_source() returns it immediately without touching the filesystem."""


@dataclass(frozen=True)
class PlannedRun:
    sources: tuple[SourcePlan, ...]
    repos: tuple[RepoRecord, ...]
    slug_index_errors: tuple[SlugIndexError, ...]
    scan_root_errors: Mapping[str, str]
    scan_root_paths: Mapping[str, Path]
    discovery_complete: bool
    """True iff EVERY config.local.scan_root completed observe_repos with no error --
    independent of whether any discovered_sources entry references it, so an unreferenced
    broken scan root still makes this False (never a vacuous success)."""
    ownership_complete: bool
    project_resolver: ProjectResolver
    policy_resolver: PolicyResolver


@dataclass(frozen=True)
class EnumerationResult:
    files: tuple[SourceFile, ...]
    error: str | None
    optional_missing: bool


@dataclass(frozen=True)
class IngestedDocument:
    parsed: ParsedDocument
    resolved: ResolvedMetadata
    ownership: OwnershipResult | None
    ingest_fingerprint: str


@dataclass(frozen=True)
class FailedDocument:
    file: SourceFile
    error: IngestError
    ingest_fingerprint: str


def plan_run(config: AppConfig) -> PlannedRun:
    slug_index = build_slug_index(config.local.scan_roots)
    project_resolver = ProjectResolver(config.overrides, slug_index)
    policy_resolver = PolicyResolver(config.policies)
    sources: list[SourcePlan] = []

    for root in config.local.roots:
        policy = config.policies[root.kind]
        adapter = ADAPTERS[root.kind]
        ctx = AdapterContext(root=root, repo=None, policy=policy)
        sources.append(
            SourcePlan(
                source_root_id=root.source_root_id, kind=root.kind, adapter=adapter, ctx=ctx,
                root_path=root.path, root_is_canonical=root.canonical, required=root.required,
                repo=None, planned_error=None,
            )
        )

    # Every configured scan root is observed here, NOT just the ones discovered_sources
    # references -- discovery_complete must never be vacuously True just because nothing
    # happens to reference a broken scan root.
    repo_cache: dict[str, list[RepoEvidence]] = {}
    repo_cache_errors: dict[str, str] = {}
    scan_root_paths: dict[str, Path] = {}
    for scan_root in config.local.scan_roots:
        try:
            scan_root_paths[scan_root.scan_root_id] = canonical_path(scan_root.path, strict=True)
        except OSError as exc:
            repo_cache_errors[scan_root.scan_root_id] = str(exc)
            continue
        try:
            repo_cache[scan_root.scan_root_id] = observe_repos(scan_root)
        except OSError as exc:
            repo_cache_errors[scan_root.scan_root_id] = str(exc)

    global_repos = classify_repo_evidence(item for items in repo_cache.values() for item in items)
    global_repos_by_common_dir = {repo.common_dir: repo for repo in global_repos}

    discovered_by_kind: dict[str, list[DiscoveredSource]] = {}
    for discovered in config.local.discovered_sources:
        discovered_by_kind.setdefault(discovered.kind, []).append(discovered)

    for kind in sorted(discovered_by_kind):
        discovered_list = discovered_by_kind[kind]
        policy = config.policies[kind]
        adapter = ADAPTERS[kind]
        kind_scan_root_ids = {d.scan_root_id for d in discovered_list}

        for scan_root_id in sorted(kind_scan_root_ids & set(repo_cache_errors)):
            source_root_id = scan_root_error_source_root_id(kind, scan_root_id)
            sources.append(
                SourcePlan(
                    source_root_id=source_root_id, kind=kind, adapter=adapter,
                    ctx=AdapterContext(root=None, repo=None, policy=policy),
                    root_path=None, root_is_canonical=False, required=True, repo=None,
                    planned_error=repo_cache_errors[scan_root_id],
                )
            )

        relevant_common_dirs: set[Path] = set()
        for scan_root_id in kind_scan_root_ids:
            for item in repo_cache.get(scan_root_id, []):
                relevant_common_dirs.add(item.common_dir)

        for repo in sorted(
            (global_repos_by_common_dir[d] for d in relevant_common_dirs if d in global_repos_by_common_dir),
            key=lambda r: r.repo_identity,
        ):
            source_root_id = repo_source_root_id(kind, repo.repo_identity)
            ctx = AdapterContext(root=None, repo=repo, policy=policy)
            planned_error: str | None = None
            if repo.status == "git_error":
                planned_error = f"repo discovery error: git rejected this directory ({repo.repo_identity})"
            elif repo.status == "ambiguous":
                planned_error = f"ambiguous repo: no unique main checkout ({repo.repo_identity})"
            sources.append(
                SourcePlan(
                    source_root_id=source_root_id, kind=kind, adapter=adapter, ctx=ctx,
                    root_path=repo.main_checkout, root_is_canonical=False, required=True,
                    repo=repo, planned_error=planned_error,
                )
            )

    return PlannedRun(
        sources=tuple(sources), repos=tuple(global_repos), slug_index_errors=slug_index.errors,
        scan_root_errors=dict(repo_cache_errors), scan_root_paths=scan_root_paths,
        discovery_complete=not repo_cache_errors, ownership_complete=not slug_index.errors,
        project_resolver=project_resolver, policy_resolver=policy_resolver,
    )


def enumerate_source(plan: SourcePlan) -> EnumerationResult:
    if plan.planned_error is not None:
        return EnumerationResult(files=(), error=plan.planned_error, optional_missing=False)

    if plan.root_path is None:
        # Defensive only: every SourcePlan with root_path=None also has planned_error set
        # (see plan_run()'s ambiguous/git_error branch), so this is unreachable in
        # practice -- caught here instead of crashing if that invariant is ever violated.
        return EnumerationResult(files=(), error="no root path to enumerate", optional_missing=False)

    if not plan.required:
        try:
            plan.root_path.lstat()
        except FileNotFoundError:
            return EnumerationResult(files=(), error=None, optional_missing=True)

    try:
        files = tuple(plan.adapter.enumerate(plan.ctx, plan.root_path))
    except OSError as exc:
        return EnumerationResult(files=(), error=str(exc), optional_missing=False)
    return EnumerationResult(files=files, error=None, optional_missing=False)


def ingest_document(run: PlannedRun, plan: SourcePlan, f: SourceFile, config: AppConfig) -> IngestedDocument | FailedDocument:
    """Reads `f` once and hands the resulting snapshot to ingest_snapshot(). A caller that
    already has a SourceSnapshot in hand for another reason (e.g. inventory, which also
    needs the raw bytes for its own byte-level metrics) should call ingest_snapshot()
    directly instead, so the file is never read twice for one document (code review
    decision C)."""
    snap_or_error = read_snapshot(f, plan.root_path, max_bytes=plan.ctx.policy.max_file_bytes, chunked=plan.ctx.policy.chunked)
    if isinstance(snap_or_error, IngestError):
        fingerprint = fingerprint_for(plan, f, run, config)
        return FailedDocument(file=f, error=snap_or_error, ingest_fingerprint=fingerprint)
    return ingest_snapshot(run, plan, snap_or_error, config)


def ingest_snapshot(run: PlannedRun, plan: SourcePlan, snap: SourceSnapshot, config: AppConfig) -> IngestedDocument | FailedDocument:
    """The parse/ownership/policy/fingerprint half of ingest_document(), split out (code
    review decision C) so a caller that already read the file for its own reasons never has
    to read it a second time just to get this. Touches no filesystem."""
    f = snap.file
    fingerprint = fingerprint_for(plan, f, run, config)

    parsed_or_error = parse_or_error(plan.adapter, snap, plan.ctx)
    if isinstance(parsed_or_error, IngestError):
        return FailedDocument(file=f, error=parsed_or_error, ingest_fingerprint=fingerprint)
    parsed = parsed_or_error

    ownership = run.project_resolver.resolve_hints(parsed.ownership_hints)
    override = config.overrides.documents.get((plan.source_root_id, f.relative_path))
    resolved = run.policy_resolver.resolve(
        ResolveInput(
            source_kind=plan.kind, root_is_canonical=plan.root_is_canonical,
            candidates=parsed.candidates, override=override, ownership=ownership, signals=parsed.signals,
        )
    )
    return IngestedDocument(parsed=parsed, resolved=resolved, ownership=ownership, ingest_fingerprint=fingerprint)


@dataclass(frozen=True)
class _PathToken:
    prefix: str
    token: str
    kind_rank: int
    """Tie-break when two prefixes have the exact same length (spec 5.6): 0=source root,
    1=scan root, 2=repo common dir -- lower rank wins."""
    id_key: str
    """Second tie-break (same kind_rank, same length): lexicographic by the owning id, so
    the result never depends on config/mapping insertion order."""


class PathNormalizer:
    """Replaces known absolute machine paths with logical tokens before anything is
    written to the index DB (spec 5.6): source roots -> <root:{source_root_id}>, scan
    roots -> <scan_root:{scan_root_id}>, repo common dirs -> <common_dir:{repo_identity}>.
    Built once per PlannedRun (path_normalizer()) and threaded through apply_document()/
    apply_failed_document() via persisted_ownership() below -- this is the ONLY place that
    performs this substitution, so Part B's path-hint recompute gate (spec 3.7/6.5) and the
    writer can never disagree on what a freshly re-ingested document's stored values
    "should" look like.

    Boundary rule (spec 5.6): a prefix matches only when it is not preceded by a path
    character (so "/a/root" never matches inside "/other/a/root") and is followed by "/"
    or end-of-string (so it never matches inside "/a/root2"). Quotes, spaces and other
    punctuation before the path still count as a boundary, which is how OS error
    messages usually embed paths.
    """

    def __init__(self, tokens: Sequence[_PathToken]) -> None:
        # Longest-prefix-first; ties broken by kind_rank then id_key, so the result never
        # depends on insertion/mapping order (spec 5.6).
        dedup: dict[tuple[str, str], _PathToken] = {}
        for tok in tokens:
            if tok.prefix:
                dedup[(tok.prefix, tok.token)] = tok
        self._tokens: tuple[_PathToken, ...] = tuple(
            sorted(dedup.values(), key=lambda t: (-len(t.prefix), t.kind_rank, t.id_key))
        )

    def normalize(self, text: str | None) -> str | None:
        if not text:
            return text
        result = text
        for tok in self._tokens:
            if tok.prefix in result:
                # A callable replacement, not tok.token itself: re.sub() treats
                # backslash sequences ("\1", "\g<name>", ...) in a STRING replacement
                # specially, so a source_root_id/scan_root_id containing one would raise
                # "invalid group reference" or silently substitute a captured group
                # instead of the literal token. A callable's return value is always
                # inserted verbatim.
                result = re.sub(
                    r"(?<![\w.~/-])" + re.escape(tok.prefix) + r"(?=/|$)", lambda _m, _token=tok.token: _token, result
                )
        return result


def path_normalizer(run: PlannedRun, config: AppConfig) -> PathNormalizer:
    """Builds the one PathNormalizer for this run: every source root and scan root
    contributes BOTH its configured spelling and its canonical (symlink-resolved) spelling
    (spec 5.6), and every discovered repo contributes its canonical common_dir."""
    tokens: list[_PathToken] = []
    for root in config.local.roots:
        token = f"<root:{root.source_root_id}>"
        tokens.append(_PathToken(prefix=str(root.path), token=token, kind_rank=0, id_key=root.source_root_id))
        canonical = canonical_path(root.path, strict=False)
        tokens.append(_PathToken(prefix=str(canonical), token=token, kind_rank=0, id_key=root.source_root_id))
    for scan_root in config.local.scan_roots:
        token = f"<scan_root:{scan_root.scan_root_id}>"
        tokens.append(_PathToken(prefix=str(scan_root.path), token=token, kind_rank=1, id_key=scan_root.scan_root_id))
        canonical = run.scan_root_paths.get(scan_root.scan_root_id)
        if canonical is not None:
            tokens.append(_PathToken(prefix=str(canonical), token=token, kind_rank=1, id_key=scan_root.scan_root_id))
    for repo in run.repos:
        token = f"<common_dir:{repo.repo_identity}>"
        tokens.append(_PathToken(prefix=str(repo.common_dir), token=token, kind_rank=2, id_key=repo.repo_identity))
    return PathNormalizer(tokens)


@dataclass(frozen=True)
class PersistedOwnership:
    project_id: str | None
    ownership_status: str
    ownership_evidence: str | None


def persisted_ownership(doc: IngestedDocument, normalizer: PathNormalizer) -> PersistedOwnership:
    """The single source of truth for how an IngestedDocument's ownership fields are
    normalized before being written to (or compared against) the documents table (spec
    3.7/5.6/6.5). writer.apply_document() and Part B's emits_path_hints recompute gate
    MUST both call this -- if they each normalized ownership_evidence independently, a
    freshly re-ingested document could disagree with the stored row on a spelling the
    writer already tokenized, making the gate think every document of that source kind
    changed on every reconcile.

    ownership_status is deliberately always a concrete string (never None): a document
    with zero ownership hints (doc.ownership is None, e.g. a global-scope approved_memory
    doc) is reported as "unknown" -- the same status PolicyResolver's ownership_cap
    already treats identically to an explicit unresolved claim.
    """
    ownership = doc.ownership
    if ownership is None:
        return PersistedOwnership(project_id=None, ownership_status="unknown", ownership_evidence=None)
    evidence_json = json.dumps(
        [{"rule": c.rule, "project_id": c.project_id, "evidence": normalizer.normalize(c.evidence)} for c in ownership.claims]
    )
    return PersistedOwnership(project_id=ownership.project_id, ownership_status=ownership.status, ownership_evidence=evidence_json)
```

`src/agent_context/inventory.py`（取代整份檔案；與 Plan 1 版本相比，改變的只有 import 區塊、`_accumulate_inventory()`／`run_inventory()` 兩個函式的內部實作——其餘 dataclass 與 helper 函式逐行不變）：

```python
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

from agent_context.adapters.base import IngestError, read_snapshot
from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import AppConfig, StatusMapping
from agent_context.metadata.enums import Lifecycle, classify_enum_value
from agent_context.metadata.frontmatter import QualityIssue
from agent_context.ownership.slug import SlugIndexError
from agent_context.pipeline import FailedDocument, PlannedRun, SourcePlan, enumerate_source, ingest_snapshot, plan_run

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


class DuplicateSourceRootIdError(RuntimeError):
    """Raised by run_inventory() when two report rows share one source_root_id (wave 4 W1
    defense in depth). The id families are disjoint by construction (see
    discovery.repo_source_root_id()), so this firing means an internal invariant broke;
    the inventory fails loudly instead of returning a report whose rows -- and every
    (source_root_id, relative_path) document identity derived from them -- are ambiguous."""

    def __init__(self, duplicate_ids: list[str]) -> None:
        self.duplicate_ids = duplicate_ids
        super().__init__(f"duplicate source_root_id(s) in inventory report: {duplicate_ids}")


@dataclass(frozen=True)
class SourceInventory:
    source_root_id: str
    """Unique across InventoryReport.sources. Three disjoint families: a static root's
    configured id (never contains ":"), "{kind}:repo:{repo identity}" for a discovered
    repo ("{kind}:repo:repo-local:<hash>" or "{kind}:repo:git-error:<hash>"), and
    "{kind}:scan-root-error:{scan_root_id}" for a scan root that could not be discovered
    -- see discovery.repo_source_root_id() for why the latter two can never coincide.
    There is exactly one repo row per (kind, RepoRecord).
    run_inventory() also checks uniqueness of the final list and raises
    DuplicateSourceRootIdError rather than return a colliding report."""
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
    """None means a clean, complete enumeration (file_count/parsed_file_count are trustworthy
    and ANY file present at discovery time was seen). Non-None covers every way this source's
    file list for this run cannot be trusted as complete or safe to reconcile against — a
    static root's/discovered repo's walk raising OSError, a missing scan root, AND an
    ambiguous discovered repo (status != "ok": no unique main checkout, so file_count=0 here
    is "we don't know", not "really zero"). Plan 2's reconcile step must treat non-None here
    exactly like "do not delete this source's existing documents" — never key that decision on
    file_count alone."""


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


def _accumulate_inventory(run: PlannedRun, plan: SourcePlan, config: AppConfig) -> SourceInventory:
    """Per-source-row accounting (spec 2.8), built on top of enumerate_source()/
    ingest_snapshot() (Task 2) instead of re-walking/re-parsing files itself.

    Reads each file's snapshot exactly once via read_snapshot(), then hands that same
    SourceSnapshot to ingest_snapshot() for parsing/ownership/policy -- this function's own
    byte-level metrics (`total_bytes`, and `_field_text_occurrence_count`'s full-text scan)
    come from that one read, not a second one (code review decision C). IngestedDocument
    itself still carries no raw bytes, by design -- the write path (Task 4/5) never needs
    them.
    """
    enum_result = enumerate_source(plan)
    if enum_result.error is not None:
        return _empty_source_inventory(plan.source_root_id, plan.kind, enum_result.error)

    file_list = list(enum_result.files)
    file_count = len(file_list)
    parsed_file_count = 0

    fields: dict[str, FieldCounts] = {name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS}
    quality: dict[str, int] = {}
    status_values: dict[str, int] = {}
    effective_policy_counts: dict[str, int] = {}
    ownership_counts: dict[str, int] = {}
    ingest_errors: list[IngestError] = []
    total_bytes = 0

    for source_file in file_list:
        snap_or_error = read_snapshot(source_file, plan.root_path, max_bytes=plan.ctx.policy.max_file_bytes, chunked=plan.ctx.policy.chunked)
        if isinstance(snap_or_error, IngestError):
            ingest_errors.append(snap_or_error)
            continue
        snap = snap_or_error

        doc_or_failed = ingest_snapshot(run, plan, snap, config)
        if isinstance(doc_or_failed, FailedDocument):
            ingest_errors.append(doc_or_failed.error)
            continue
        doc = doc_or_failed
        parsed = doc.parsed

        parsed_file_count += 1
        # M8 (Plan 1): len(snap.data) -- the bytes actually read and hashed -- not
        # source_file.size (the enumerate()-time stat), which can be stale by read time.
        total_bytes += len(snap.data)

        full_text = snap.data.decode("utf-8", errors="replace")
        fm = parsed.candidates.frontmatter

        # See _quality_issue_key's docstring: merged with resolved.quality_issues below so
        # a field flagged by both this per-field classification and PolicyResolver counts
        # once per document, not twice.
        field_quality_issue_keys: set[tuple[Any, str]] = set()

        for field_name in _TRACKED_FIELDS:
            counts = fields[field_name]
            value = _field_value(fm.data, field_name)
            is_valid = False
            is_invalid = False
            if value is not None:
                is_valid, invalid_kind = _classify_field(fm.data, field_name, plan.ctx.policy.status_map)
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

        # doc.ownership is the SAME resolve_hints() call ingest_snapshot() already fed into
        # doc.resolved's ownership_cap -- not recomputed here.
        if doc.ownership is not None:
            ownership_counts[doc.ownership.status] = ownership_counts.get(doc.ownership.status, 0) + 1

        resolved = doc.resolved
        policy_key = resolved.effective_retrieval_policy.value
        effective_policy_counts[policy_key] = effective_policy_counts.get(policy_key, 0) + 1

        merged_quality_issue_keys = field_quality_issue_keys | {_quality_issue_key(issue) for issue in resolved.quality_issues}
        for _, quality_kind in merged_quality_issue_keys:
            quality[quality_kind] = quality.get(quality_kind, 0) + 1

    return SourceInventory(
        source_root_id=plan.source_root_id, kind=plan.kind, file_count=file_count, parsed_file_count=parsed_file_count,
        total_bytes=total_bytes, fields=fields, quality=quality, ingest_errors=tuple(ingest_errors),
        status_values=status_values, effective_policy_counts=effective_policy_counts,
        ownership_counts=ownership_counts, enumeration_error=None,
    )


def _check_unique_source_root_ids(sources: Iterable[SourceInventory]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source in sources:
        if source.source_root_id in seen:
            duplicates.add(source.source_root_id)
        seen.add(source.source_root_id)
    if duplicates:
        raise DuplicateSourceRootIdError(sorted(duplicates))


def run_inventory(config: AppConfig) -> InventoryReport:
    """Orchestration per spec 2.8. Planning and per-document ingestion are fully shared
    with the rest of Plan 2a via pipeline.plan_run()/enumerate_source()/ingest_snapshot()
    (Task 2), so inventory can never observe a different set of scan roots or repos, or
    ingest a document differently, than rebuild/reconcile/index --paths do.

    Code review decision B: an earlier draft of this plan kept a second copy of
    plan_run()'s planning loop here instead of calling pipeline.plan_run() directly,
    because three existing, unmodified Plan 1 tests
    (test_run_inventory_fails_loud_when_two_rows_share_a_source_root_id,
    test_run_inventory_completes_with_ownership_unknown_and_manual_only_when_indexed_dir_becomes_unreadable,
    test_run_inventory_ownership_unknown_and_manual_only_when_a_resolved_alias_coexists_with_a_resolution_error)
    inject faults via `monkeypatch.setattr(inventory_module, "build_slug_index", ...)` /
    `"scan_root_error_source_root_id"`, which only intercepts a bare-name call made from
    code whose __globals__ IS agent_context.inventory. Calling pipeline.plan_run() instead
    moves that exact call into pipeline.py's own globals, so those three tests were updated
    to monkeypatch agent_context.pipeline instead (see tests/test_inventory.py; only the
    patched module and its import changed -- no assertion did).

    One behavioural change from no longer keeping a separate, narrower loop here:
    pipeline.plan_run() observes ALL of config.local.scan_roots (not only the ones
    discovered_sources references), so report.repos can now include a repo discovered
    under a scan_root nothing references. Accepted deliberately so inventory and
    rebuild/reconcile/index --paths never diverge on which scan roots were observed;
    confirmed (see this plan's verification) not to change any existing test's assertions.
    """
    generated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    run = plan_run(config)
    sources = [_accumulate_inventory(run, plan, config) for plan in run.sources]
    _check_unique_source_root_ids(sources)
    return InventoryReport(
        generated_at=generated_at, sources=tuple(sources), repos=run.repos,
        slug_index_errors=run.slug_index_errors,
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

`tests/test_inventory.py`——只改三個既有測試裡 monkeypatch 的目標模組與對應 import，其餘測試程式碼與全部斷言不變：

```python
def test_run_inventory_fails_loud_when_two_rows_share_a_source_root_id(tmp_path, gitutil, monkeypatch):
    # Wave 4 W1 defense in depth: even if a future change to an id builder reintroduced a
    # collision, run_inventory() must never return a report with two rows sharing one
    # source_root_id as if it were a success. Inject the collision by making the
    # scan-root-error builder emit the repo row's exact id.
    import agent_context.inventory as inventory_module
    import agent_context.pipeline as pipeline_module
    from agent_context.adapters.discovery import repo_source_root_id

    from agent_context.adapters.discovery import discover_repos

    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    (record,) = discover_repos(ScanRoot(scan_root_id="probe", path=repo, max_depth=1, exclude_dirs=(), follow_symlinks=False))
    good_scan_root = ScanRoot(scan_root_id="good", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    failing_scan_root = ScanRoot(scan_root_id="bad", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="good"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="bad"),
    ]
    config = _config(tmp_path, scan_roots=[good_scan_root, failing_scan_root], discovered_sources=discovered)
    monkeypatch.setattr(
        pipeline_module, "scan_root_error_source_root_id",
        lambda kind, scan_root_id: repo_source_root_id(kind, record.repo_identity),
    )

    with pytest.raises(inventory_module.DuplicateSourceRootIdError) as excinfo:
        run_inventory(config)

    assert f"superpowers_docs:repo:{record.repo_identity}" in str(excinfo.value)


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

    import agent_context.pipeline as pipeline_module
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
        overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )

    real_build_slug_index = pipeline_module.build_slug_index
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
    monkeypatch.setattr(pipeline_module, "build_slug_index", _build_slug_index_then_arm)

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

    import agent_context.pipeline as pipeline_module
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
        overrides=Overrides(documents={}, claude_slug_aliases={slug: "alias-project"}),
        local=local,
    )

    real_build_slug_index = pipeline_module.build_slug_index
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
    monkeypatch.setattr(pipeline_module, "build_slug_index", _build_slug_index_then_arm)

    report = run_inventory(config)

    source = report.sources[0]
    assert source.enumeration_error is None
    assert source.file_count == 1
    assert source.ownership_counts == {"unknown": 1}
    assert source.effective_policy_counts == {"manual-only": 1}
```

（上面三個程式碼區塊只是逐一標出要改的測試函式全文，不是三個獨立檔案——實際編輯 `tests/test_inventory.py` 時原地取代這三個函式本體，檔案其餘部分不動。）

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/test_pipeline.py tests/test_inventory.py tests/test_cli.py -v`
Expected: PASS（16 個新測試，含第 4 輪 code review 新增的 `test_path_normalizer_token_containing_a_backslash_group_reference_is_inserted_literally`＋全部既有 inventory／cli 測試，三個改過 monkeypatch 目標的測試斷言與之前完全相同）。

- [ ] **Step 5：補 `config/loader.py` 拒絕檔案系統根目錄——先新增失敗測試**

在 `tests/config/test_loader.py` 尾端新增（既有測試一行不改）：

```python
def test_static_root_path_as_filesystem_root_raises(tmp_path):
    # Defect: PathNormalizer's boundary regex requires the matched prefix to be followed
    # by "/" or end-of-string -- a prefix of "/" can therefore never usefully match any
    # real absolute path (the character right after it is almost never another "/"), so
    # scanning the entire filesystem as a source root would silently produce a normalizer
    # token that never fires. Reject it at config load time instead.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "whole-disk", "kind": "claude_auto_memory", "path": "/", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_path_as_filesystem_root_raises(tmp_path):
    # Same rule as test_static_root_path_as_filesystem_root_raises, for scan_roots.
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "whole-disk", "path": "/", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)
```

Run: `.venv/bin/pytest tests/config/test_loader.py -k filesystem_root -v`
Expected: 兩個新測試都因 `Failed: DID NOT RAISE ConfigError` 失敗；既有 113 個測試不受影響。

- [ ] **Step 6：最小實作——`config/loader.py`**

在 `_require_absolute_path()` 後面新增一個函式（只加函式，不改其他部分）：

```python
def _require_not_filesystem_root(path: Path, context: str) -> Path:
    # pipeline.PathNormalizer's boundary regex only matches a token prefix when it is
    # followed by "/" or end-of-string -- the filesystem root "/" is (almost) never
    # immediately followed by another "/", so a source/scan root configured as "/" would
    # build a normalizer token that can never fire, while the scan itself is also never a
    # reasonable thing to do (it would walk the entire filesystem). Reject it here, at
    # load time, rather than let it silently do nothing later.
    if path.resolve() == Path(path.anchor):
        raise ConfigError(f"{context}: must not be the filesystem root, got {path!r}")
    return path
```

把 `roots[]`／`scan_roots[]` 兩處解析 `path` 欄位的那一行（兩處文字完全相同，縮排皆為 16 個空格）：

```python
                path=_require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
```

各自改成：

```python
                path=_require_not_filesystem_root(
                    _require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
                    f"{context}.path",
                ),
```

`state_dir`／`db_path` 兩處呼叫 `_require_absolute_path()` 的地方不動——這條限制只適用於會被掃描、也會被 `PathNormalizer` 當 token 前綴的 `roots[]`／`scan_roots[]`，不是任何絕對路徑欄位。

Run: `.venv/bin/pytest tests/config/test_loader.py -v`
Expected: PASS（115 個測試）。

- [ ] **Step 7：執行完整測試套件確認沒有連帶破壞**

Run: `.venv/bin/pytest tests/test_pipeline.py tests/test_inventory.py tests/test_cli.py tests/config/test_loader.py -v`
Expected: 全部 PASS。

- [ ] **Step 8：Commit**

```bash
git add src/agent_context/pipeline.py src/agent_context/inventory.py src/agent_context/config/loader.py \
        tests/test_pipeline.py tests/test_inventory.py tests/config/test_loader.py
git commit -m "Add shared ingest pipeline (plan_run/enumerate_source/ingest_document/ingest_snapshot)" -m "inventory.run_inventory() now calls pipeline.plan_run() directly instead of keeping a second planning loop, and reads each document's snapshot exactly once via the new ingest_snapshot(). Three Plan 1 tests' fault-injection monkeypatches were retargeted from the inventory module to the pipeline module; their assertions are unchanged. Also adds PathNormalizer/path_normalizer() and PersistedOwnership/persisted_ownership() (spec 5.6/6.5): the single shared normalization entry point Task 4's writer and Part B's path-hint recompute gate must both use. PathNormalizer.normalize() now uses a callable re.sub() replacement instead of passing a token string directly (a token containing a backslash group reference previously raised re.error), and config/loader.py now rejects a roots[]/scan_roots[] path that resolves to the filesystem root, since PathNormalizer's boundary rule can never match a bare \"/\" prefix."
```

---

### Task 3：schema 與連線

**Files:**
- Create: `src/agent_context/store/__init__.py`
- Create: `src/agent_context/store/schema.py`
- Test: `tests/store/test_schema.py`

**Interfaces（骨架原文；`TempDatabase`／`create_temp_database`／`discard_temp_database`／`publish_temp_database` 為第 5 輪 code review 缺陷 2 新增，取代第 3／4 輪的 `create_database`，骨架沒有）：**
```python
SCHEMA_VERSION = 1
class SchemaMismatchError(RuntimeError):
    found: int | None; expected: int
class TempDatabase:  # frozen dataclass
    conn: sqlite3.Connection; path: Path; identity: tuple[int, int]
def create_temp_database(target: Path) -> TempDatabase
def discard_temp_database(temp: TempDatabase) -> bool
def publish_temp_database(temp: TempDatabase, target: Path) -> None
def open_writer(db_path: Path, *, allow_older_for_rebuild: bool = False) -> sqlite3.Connection
def open_reader(db_path: Path) -> sqlite3.Connection
def create_schema(conn) -> None
def drop_all(conn) -> None
def drop_fts_triggers(conn) -> None; def create_fts_triggers(conn) -> None
def fts_integrity_check(conn) -> None
def read_meta(conn) -> Mapping[str, str]
```

**與骨架的差異：**

1. `meta` 表用「固定欄位、恆為一列」而不是 key-value 列（骨架沒有規定儲存方式，只列出 spec 5.2 要求的欄位：`schema_version`、`index_generation`、`last_clean_generation`、`created_at`、`last_reconcile_started_at`、`last_reconcile_completed_at`、`last_reconcile_status`）。這是實作細節決定，不是偏離契約。
2. `repos` 表只存 `repo_identity`、`common_dir`（診斷用）、`scan_root_id`、`main_checkout_relative`、`status`、`first_seen`、`last_seen`，不存 `main_checkout` 絕對路徑——完全照 Task 3 骨架文字（「`repos` 表儲存 `repo_identity`、`common_dir`（診斷）、`scan_root_id`、`main_checkout_relative`、`status`、`first_seen`、`last_seen`」），也與 spec 5.6 的 `canonical_dump()` 只需要 logical identity 一致。
3. **連線一律用 `isolation_level=None`（autocommit）**，骨架沒有明講這一點，但這是讓 Task 4 的 `transaction()`（手動 `BEGIN IMMEDIATE`／`COMMIT`／`ROLLBACK`）正確運作的必要條件：Python `sqlite3` 模組預設的 `isolation_level=""`（legacy 模式）會在任何 DML 陳述式（包括 `fts_integrity_check()` 自己的 `INSERT INTO chunks_fts(chunks_fts) VALUES ('integrity-check')`）執行前，自動偷偷開一個隱性 transaction，且不會自動結束；下一次呼叫 `transaction()` 的 `BEGIN IMMEDIATE` 就會撞成 `sqlite3.OperationalError: cannot start a transaction within a transaction`。這個坑在 Task 4 寫 writer 測試時才會現形（實測記錄見 Task 4），但修法在 Task 3 的 `open_writer()`／`open_reader()` 裡，所以一併在這裡交代與修正，避免以為是 Task 4 自己的 bug。
4. **（第 3 輪 code review 缺陷 1）所有 DDL 一律用 `conn.execute()` 逐條執行，不用 `conn.executescript()`**：`sqlite3.Connection.executescript()` 會先隱式 `COMMIT` 任何進行中的交易才開始執行，執行完也不留交易——實測：在 `BEGIN IMMEDIATE` 之後呼叫 `drop_all()`（原本整段用 `executescript()`），`drop_all()` 一回傳 `conn.in_transaction` 就已經是 `False`；舊資料在這一刻就已經被永久 commit，之後任何失敗（例如 `create_schema()` 沒跑完）呼叫 `rollback()` 都是 no-op，救不回來。`create_fts_triggers()` 新建的三個 trigger 各自是一個完整的 `CREATE TRIGGER ... BEGIN ... END` 陳述式，內部的多個 `;` 是 trigger body 的一部分，`conn.execute()` 一次只接受一個陳述式的限制不受影響（已實測確認）。修正後 `create_schema`／`drop_all`／`drop_fts_triggers`／`create_fts_triggers` 全部改成對一個 tuple of SQL 字串逐條呼叫 `conn.execute()`，呼叫者（`transaction()`）的 `BEGIN IMMEDIATE` 交易全程保持開啟，中途失敗時 `rollback()` 能完整還原。
5. **（第 3 輪 code review 缺陷 2）`open_writer()` 改用「只開既有檔」的 URI，且先讀 schema_version 再決定要不要動 PRAGMA**：舊版 `open_writer()` 先 `db_path.exists()` 檢查、再用 `sqlite3.connect(str(db_path))` 連線、然後立刻 `PRAGMA journal_mode=WAL`，最後才檢查 schema_version——這有兩個問題，都已實測重現：(a) `exists()` 到 `connect()` 之間有競爭視窗，若檔案在這之間消失，`sqlite3.connect(str(path))`（不是 URI 模式）會悄悄建立一個新的空檔案，而不是報錯；(b) 即使檔案一直存在，若 schema 版本比較新而被拒絕，檔案已經被 `PRAGMA journal_mode=WAL` 從原本的 journal mode（例如 `DELETE`）永久改成 `WAL`，`SchemaMismatchError` 回報的是「拒絕」，但磁碟上的檔案已經被動過。修正：`open_writer()` 改成 `_open_existing_rw()`，用 `Path.resolve().as_uri() + "?mode=rw"`（`uri=True`）開啟——`mode=rw` 只開「已存在」的檔案，不存在就讓 SQLite 自己拋 `sqlite3.OperationalError`，轉成 `FileNotFoundError`，不會有額外的 `exists()` 檢查、也不會建立新檔案；拿到連線後先用一個不帶副作用的 `SELECT` 讀 schema_version，**接受後**才執行 `PRAGMA journal_mode=WAL`／`PRAGMA foreign_keys=ON`，被拒絕的連線在關閉前完全沒有 PRAGMA 副作用。
6. **（第 3 輪 code review 缺陷 2，第 4 輪再次加固，第 5 輪改成私有暫存檔＋不覆蓋發布）首次建置不再是 `open_writer()`「只開既有檔」契約的變體，而是完全依 spec 5.5「暫存 DB 的建立與發布規則」改寫**：spec 5.5「首次建立 DB」需要的是「建立一個全新、保證還不存在的暫存檔」，語意上與 `open_writer()`「打開一個已經存在的檔案」完全相反；若合併成一個函式用參數切換，呼叫者很容易在不該建立檔案的地方不小心建立了檔案。
   - 第 3 輪的版本用 `db_path.exists()` 檢查、再用 `mode=rwc` 連線，留下「`exists()` 之後、`connect()` 之前」的競爭視窗。第 4 輪改成 `_exclusive_create(db_path)`（`os.open(..., O_CREAT|O_EXCL|O_RDWR, 0o600)`）原子性宣告路徑，再用 `os.stat(db_path)` 驗證拿到的還是剛剛那個 inode，防的是「宣告之後、SQLite 用路徑重新打開之前，路徑被整個替換掉」這個更窄的視窗——但驗證通過後，**設定 WAL pragma 之前**仍有第三個視窗：若此時路徑再被換成另一個既有、含資料、`DELETE` journal 的 DB，`os.stat()` 讀到的仍是舉證時的（已經過期）結果，函式照樣判定「身分相符」而不拋錯，接著對自己持有的、如今已與路徑脫鉤的連線執行 `PRAGMA journal_mode=WAL` 與 `create_schema()`。審查者實測：對 27dad9d 的 `create_database()` monkeypatch `os.stat`（先呼叫真正的 `os.stat` 取得會通過驗證的結果，再把路徑換成一個有 `competitor` 表、`journal_mode=DELETE` 的既有 DB），函式確實沒有拋錯，隨後 `create_schema()`＋`commit()` 直接把 competitor 的整份資料表覆寫掉（`competitor` 表消失，變成全新 schema；journal_mode 變成 `wal`）——不是「WAL 檔案命名衝突」這種小問題，是真的靜默摧毀了另一個程序的資料。
   - 第 5 輪改用「先在私有暫存檔案裡完成一切、最後才用不覆蓋的方式發布」，徹底不給「檢查之後、使用之前」這種視窗存在的空間，而不是繼續加驗證：
     - `create_temp_database(target: Path) -> TempDatabase`：在 `target.parent` 用 `tempfile.mkstemp(prefix=f".{target.name}.build-", dir=...)`（`O_CREAT|O_EXCL`、權限 `0600`，`mkstemp()` 自己的保證）建立一個隨機命名的私有檔案，完全不檢查、不觸碰 `target` 本身——`target` 存在或不存在對這個函式沒有任何差別。`TempDatabase` 是 frozen dataclass，帶 `conn`、`path`（暫存檔路徑）、`identity`（建立時的 `(st_dev, st_ino)`）。docstring 明確寫出合作式競爭邊界（spec 5.5）：只防 agent-context 自己的程序（都先持有 writer lock），同一使用者身分下刻意替換這個私有暫存檔的程序不在防範範圍，因為這類程序本來就能直接改動正式 DB。
     - `discard_temp_database(temp: TempDatabase) -> bool`：關閉連線後，先比對 `temp.path` 目前的 `(st_dev, st_ino)` 是否等於 `temp.identity`，相符才刪除暫存檔與它的 `-wal`／`-shm`，回傳 `True`；不相符（檔案已被換成別的東西）或檔案已不存在，什麼都不刪，回傳 `False`。
     - `publish_temp_database(temp: TempDatabase, target: Path) -> None`：關閉連線（確保呼叫端的 checkpoint 真的完成），若暫存檔旁邊還留著 `-wal` 檔（代表 checkpoint 沒有真正跑完），拋 `RuntimeError` 而不發布；否則用 `os.link(temp.path, target)` 不覆蓋地發布——`target` 已存在就讓 `os.link()` 原生拋出的 `FileExistsError` 往上傳，`target` 完全不受影響，暫存檔留在原地供 `discard_temp_database()` 清理；只有 link 成功後才刪除暫存名稱，確保 `target` 與暫存名稱不會同時都不存在。
   - 呼叫者（Part B 的 `rebuild_locked`）自己在 `create_temp_database()` 回傳的 `conn` 上呼叫 `create_schema()`，checkpoint、關閉後再呼叫 `publish_temp_database()`；這個分工與 `open_writer(allow_older_for_rebuild=True)` 把 `drop_all()`／`create_schema()` 留給呼叫者的方式一致，不受本次修正影響。
7. **（第 3 輪 code review 缺陷 3）`open_writer()`／`open_reader()` 都用 `Path.resolve().as_uri()` 編碼，不直接把 `db_path` 字串塞進 URI**：舊版 `open_reader()` 用 `f"file:{db_path}?mode=ro"`——若檔名本身含有 `?`、`#`、`%`（合法檔名字元），會被誤判成 URI 的 query string／fragment／percent-escape。實測：對檔名 `index?copy.db` 呼叫這段程式，SQLite 真正開啟的是檔名 `index`（空白新檔），而 `index?copy.db` 完全沒被動到。`Path.resolve().as_uri()` 會把這三個保留字元正確 percent-encode（`?`→`%3F`、`#`→`%23`、`%`→`%25`），`open_writer()`／`open_reader()` 都改用這個編碼方式。

- [ ] **Step 1：寫 `tests/store/test_schema.py`（新檔案，完整內容）**

```python
import os
import sqlite3
from pathlib import Path

import pytest

from agent_context.adapters.base import IngestError
from agent_context.store import schema


def _fresh_db(tmp_path):
    # Real first-build code (rebuild_locked, Part B) sets WAL before create_schema(); this
    # helper mirrors that so every test here starts from a realistic on-disk state unless
    # a test specifically wants to probe a non-WAL database (see the WAL test below).
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.commit()
    conn.close()
    return db_path


def _fresh_db_with_journal_mode(tmp_path, journal_mode, name="index.db"):
    db_path = tmp_path / name
    conn = sqlite3.connect(str(db_path))
    conn.execute(f"PRAGMA journal_mode={journal_mode}")
    schema.create_schema(conn)
    conn.commit()
    conn.close()
    return db_path


def test_open_writer_raises_file_not_found_for_missing_db(tmp_path, monkeypatch):
    db_path = tmp_path / "does-not-exist.db"
    # Even if a stale/racy existence check said True (the race this guards against:
    # Path.exists() succeeding right before the file is removed by another process),
    # open_writer() must still fail closed and never create an empty database file --
    # because it never does a separate check-then-open at all; it opens mode=rw
    # (existing-only) directly and lets SQLite itself be the single source of truth.
    monkeypatch.setattr(Path, "exists", lambda self: True)
    with pytest.raises(FileNotFoundError):
        schema.open_writer(db_path)
    monkeypatch.undo()
    assert not os.path.exists(str(db_path))


def test_open_writer_succeeds_on_matching_schema_version(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = schema.open_writer(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    conn.close()


def test_open_writer_rejects_newer_schema_version_without_downgrading(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError) as excinfo:
        schema.open_writer(db_path)
    assert excinfo.value.found == schema.SCHEMA_VERSION + 1
    assert excinfo.value.expected == schema.SCHEMA_VERSION

    # The database itself must be untouched (SchemaMismatchError closes the connection
    # without writing anything) -- still openable and still reporting the newer version.
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT schema_version FROM meta").fetchone()[0] == schema.SCHEMA_VERSION + 1
    conn.close()


def test_open_writer_does_not_mutate_journal_mode_or_file_bytes_when_rejecting_a_newer_schema(tmp_path):
    # Regression (defect 2): the old open_writer() set PRAGMA journal_mode=WAL (and
    # foreign_keys=ON) BEFORE checking schema_version, so a rejected (newer-schema) DB
    # still got silently converted from its original journal mode to WAL on disk. The
    # fix reads schema_version with a plain, side-effect-free query first and only
    # mutates PRAGMAs after accepting the connection.
    db_path = _fresh_db_with_journal_mode(tmp_path, "DELETE")
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    before_bytes = db_path.read_bytes()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path)

    conn = sqlite3.connect(str(db_path))
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert str(journal_mode).lower() == "delete"
    assert db_path.read_bytes() == before_bytes


def test_open_writer_rejects_older_schema_version_unless_allow_older_for_rebuild(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION - 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path)

    conn = schema.open_writer(db_path, allow_older_for_rebuild=True)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION - 1
    conn.close()


def test_open_writer_rejects_newer_schema_even_with_allow_older_for_rebuild(tmp_path):
    # allow_older_for_rebuild only ever widens what counts as acceptable in the OLDER
    # direction; a newer schema must still fail closed (no silent downgrade).
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path, allow_older_for_rebuild=True)


@pytest.mark.parametrize("filename", ["index?copy.db", "a#b.db", "a%b.db"])
def test_open_writer_opens_filenames_with_reserved_uri_characters(tmp_path, filename):
    # Regression (defect 3): a naive f"file:{db_path}?mode=rw" URI treats "?"/"#"/"%" in
    # the filename itself as URI syntax (query string / fragment / percent-escape), so
    # "index?copy.db" got split into filename "index" + query "copy.db" and a sibling
    # file "index" was created instead of opening the real file.
    db_path = _fresh_db_with_journal_mode(tmp_path, "WAL", name=filename)

    conn = schema.open_writer(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.commit()
    conn.close()

    siblings = {p.name for p in tmp_path.iterdir()} - {
        db_path.name, db_path.name + "-wal", db_path.name + "-shm", db_path.name + "-journal",
    }
    assert siblings == set()


@pytest.mark.parametrize("filename", ["index?copy.db", "a#b.db", "a%b.db"])
def test_open_reader_opens_filenames_with_reserved_uri_characters(tmp_path, filename):
    db_path = _fresh_db_with_journal_mode(tmp_path, "WAL", name=filename)

    conn = schema.open_reader(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.close()

    siblings = {p.name for p in tmp_path.iterdir()} - {
        db_path.name, db_path.name + "-wal", db_path.name + "-shm", db_path.name + "-journal",
    }
    assert siblings == set()


def test_open_reader_is_actually_read_only(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = schema.open_reader(db_path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.close()


def test_open_reader_verifies_wal_journal_mode(tmp_path):
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=DELETE")
    schema.create_schema(conn)
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError):
        schema.open_reader(db_path)


def test_open_reader_rejects_schema_version_mismatch(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_reader(db_path)


def test_create_schema_sets_initial_meta_row(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    meta = schema.read_meta(conn)
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert meta["index_generation"] == 0
    assert meta["last_clean_generation"] is None
    assert meta["created_at"]
    conn.close()


def _competitor_db(db_path, journal_mode="DELETE"):
    # A pre-existing (or concurrently created) real database at the target path, with its
    # own table and journal mode, standing in for "some other process's data that
    # create_temp_database()/publish_temp_database() must never touch or mix WAL files
    # with" throughout the tests below.
    competitor = sqlite3.connect(str(db_path))
    competitor.execute(f"PRAGMA journal_mode={journal_mode}")
    competitor.execute("CREATE TABLE competitor (id INTEGER PRIMARY KEY)")
    competitor.execute("INSERT INTO competitor (id) VALUES (1)")
    competitor.commit()
    competitor.close()


def test_create_temp_database_creates_two_distinct_private_files_next_to_the_target(tmp_path):
    target = tmp_path / "index.db"
    temp_a = schema.create_temp_database(target)
    temp_b = schema.create_temp_database(target)
    try:
        assert temp_a.path != temp_b.path
        assert temp_a.path != target
        assert temp_b.path != target
        assert temp_a.path.parent == target.parent
        assert temp_b.path.parent == target.parent
        assert not target.exists()
        for temp in (temp_a, temp_b):
            mode = os.stat(temp.path).st_mode
            assert (mode & 0o777) == 0o600
    finally:
        temp_a.conn.close()
        temp_b.conn.close()


def _journal_mode(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()


def test_create_temp_database_never_touches_an_existing_target(tmp_path):
    target = tmp_path / "index.db"
    _competitor_db(target, journal_mode="DELETE")
    before = target.read_bytes()
    before_journal_mode = _journal_mode(target)

    temp = schema.create_temp_database(target)
    try:
        assert target.read_bytes() == before
        after_journal_mode = _journal_mode(target)
        assert str(after_journal_mode).lower() == str(before_journal_mode).lower() == "delete"
        verify = sqlite3.connect(str(target))
        try:
            assert verify.execute("SELECT id FROM competitor").fetchall() == [(1,)]
        finally:
            verify.close()
    finally:
        temp.conn.close()


def test_create_temp_database_removes_its_temp_file_when_connect_fails(tmp_path, monkeypatch):
    target = tmp_path / "index.db"

    def _failing_connect(*args, **kwargs):
        raise sqlite3.OperationalError("injected connect failure")

    monkeypatch.setattr(schema.sqlite3, "connect", _failing_connect)

    with pytest.raises(sqlite3.OperationalError, match="injected connect failure"):
        schema.create_temp_database(target)

    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_create_temp_database_closes_and_removes_its_temp_file_when_a_pragma_fails(tmp_path, monkeypatch):
    target = tmp_path / "index.db"
    real_connect = sqlite3.connect
    opened = []

    class _PragmaFailingConnection:
        def __init__(self, conn):
            self._conn = conn
            self.closed = False

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA"):
                raise sqlite3.OperationalError("injected pragma failure")
            return self._conn.execute(sql, *args)

        def close(self):
            self.closed = True
            self._conn.close()

    def _connect(*args, **kwargs):
        wrapper = _PragmaFailingConnection(real_connect(*args, **kwargs))
        opened.append(wrapper)
        return wrapper

    monkeypatch.setattr(schema.sqlite3, "connect", _connect)

    with pytest.raises(sqlite3.OperationalError, match="injected pragma failure"):
        schema.create_temp_database(target)

    assert len(opened) == 1 and opened[0].closed
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_publish_temp_database_links_to_target_and_removes_the_temp_name(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()
    temp_path = temp.path

    schema.publish_temp_database(temp, target)

    assert target.exists()
    assert not temp_path.exists()
    conn = sqlite3.connect(str(target))
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()


def test_publish_temp_database_raises_file_exists_error_without_modifying_an_existing_target(tmp_path):
    target = tmp_path / "index.db"
    _competitor_db(target, journal_mode="DELETE")
    before = target.read_bytes()

    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()

    with pytest.raises(FileExistsError):
        schema.publish_temp_database(temp, target)

    assert target.read_bytes() == before
    assert temp.path.exists(), "temp file must still be around for the caller to discard"


def test_publish_temp_database_refuses_to_publish_while_a_wal_file_remains(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    assert wal_path.exists()

    # A second, straggling connection to the same temp file means temp.conn is not the
    # LAST connection when publish_temp_database() closes it, so SQLite's own
    # checkpoint-on-close does not run and the -wal file survives -- the one realistic way
    # this can happen is the caller's own checkpoint not having actually completed (e.g. a
    # reader it forgot about), which is exactly what this guard must catch instead of
    # silently publishing a main file with stale/missing WAL state.
    straggler = sqlite3.connect(f"{temp.path.resolve().as_uri()}?mode=rw", uri=True)
    straggler.execute("PRAGMA journal_mode=WAL")

    try:
        with pytest.raises(RuntimeError):
            schema.publish_temp_database(temp, target)
        assert not target.exists()
        assert wal_path.exists()
    finally:
        straggler.close()


def test_discard_temp_database_deletes_the_file_and_its_wal_and_shm_siblings(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    shm_path = temp.path.with_name(temp.path.name + "-shm")

    discarded = schema.discard_temp_database(temp)

    assert discarded is True
    assert not temp.path.exists()
    assert not wal_path.exists()
    assert not shm_path.exists()


def test_discard_temp_database_does_not_delete_a_file_that_was_replaced_by_a_different_inode(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    temp.conn.close()

    # Simulate the one competing scenario the module's docstring says it does NOT defend
    # against (a process with the same user identity deliberately swapping the private
    # temp file) -- discard_temp_database() must still refuse to delete whatever now
    # occupies that path, because it is no longer the file this TempDatabase claimed.
    replacement = tmp_path / "replacement.db"
    _competitor_db(replacement, journal_mode="DELETE")
    os.replace(replacement, temp.path)

    discarded = schema.discard_temp_database(temp)

    assert discarded is False
    assert temp.path.exists()
    verify = sqlite3.connect(str(temp.path))
    try:
        assert verify.execute("SELECT id FROM competitor").fetchall() == [(1,)]
    finally:
        verify.close()


def test_fts_sync_triggers_keep_chunks_fts_consistent_through_insert_update_delete(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))

    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'alpha'").fetchall()

    conn.execute("UPDATE chunks SET text = 'beta content' WHERE relative_path = 'a.md'")
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'alpha'").fetchall() == []
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchall()

    conn.execute("DELETE FROM chunks WHERE relative_path = 'a.md'")
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchall() == []

    conn.close()


def test_drop_all_then_create_schema_round_trips_in_one_transaction(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )

    conn.execute("BEGIN IMMEDIATE")
    schema.drop_all(conn)
    schema.create_schema(conn)
    conn.commit()

    # Fresh schema: the old chunk is gone and chunks_fts stays in sync (would raise on
    # integrity-check if drop_all()/create_schema() left a stale external-content index).
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    schema.fts_integrity_check(conn)
    meta = schema.read_meta(conn)
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert meta["index_generation"] == 0
    conn.close()


def test_drop_all_then_create_schema_rolls_back_atomically_on_mid_transaction_failure(tmp_path, monkeypatch):
    # Regression (defect 1): drop_all()/create_schema() used to call conn.executescript(),
    # which implicitly COMMITs any pending transaction before running and leaves none open
    # afterward -- so a failure partway through left the already-dropped old schema/data
    # permanently committed, with rollback() a silent no-op. Every DDL statement must
    # instead go through conn.execute() so BEGIN IMMEDIATE's transaction stays open for the
    # whole drop+recreate sequence.
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )
    conn.commit()
    original_schema_version = schema.read_meta(conn)["schema_version"]

    def _boom(conn):
        raise RuntimeError("simulated failure mid create_schema")

    monkeypatch.setattr(schema, "create_fts_triggers", _boom)

    conn.execute("BEGIN IMMEDIATE")
    schema.drop_all(conn)
    assert conn.in_transaction is True  # drop_all() must not auto-commit the DROPs

    with pytest.raises(RuntimeError):
        schema.create_schema(conn)
    assert conn.in_transaction is True  # the failing step must not have auto-committed either

    conn.rollback()
    assert conn.in_transaction is False

    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
    assert conn.execute("SELECT text FROM chunks WHERE relative_path = 'a.md'").fetchone()[0] == "alpha content"
    assert schema.read_meta(conn)["schema_version"] == original_schema_version
    conn.close()


def test_ingest_errors_error_kind_check_constraint_matches_ingest_error_literal(tmp_path):
    # Front-door proof that the CHECK constraint's value domain is EXACTLY
    # IngestError.error_kind's Literal values (prerequisites doc item 3.1) -- not just "a
    # reasonable-looking list someone typed twice". get_type_hints resolves the forward
    # reference string left by `from __future__ import annotations` in adapters/base.py.
    import typing

    hints = typing.get_type_hints(IngestError)
    literal_values = set(typing.get_args(hints["error_kind"]))
    assert literal_values == set(schema.ERROR_KINDS)

    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    for kind in schema.ERROR_KINDS:
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES (?, ?, ?, 'm', 'fp', 't', 't')",
            (f"s-{kind}", "x.md", kind),
        )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES ('s-bad', 'x.md', 'not_a_real_kind', 'm', 'fp', 't', 't')"
        )
    conn.close()
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/store/test_schema.py -v`
Expected: 收集階段失敗：
```
ImportError: cannot import name 'schema' from 'agent_context.store' (.../src/agent_context/store/__init__.py)
```
（因為 `src/agent_context/store/__init__.py` 與 `schema.py` 都還不存在。）

- [ ] **Step 3：最小實作**

`src/agent_context/store/__init__.py`：
```python
"""SQLite index storage: schema, writer, canonical dump (spec 4.3, 5.1-5.7)."""
```

`src/agent_context/store/schema.py`（新檔案，完整內容）：

```python
"""SQLite schema, connections and FTS5 trigram external-content wiring (spec 4.3, 5.2).

Only this module opens a raw sqlite3.Connection to the index database. Writers get a
read-write connection with WAL enabled (open_writer); every other caller (reader CLI, MCP,
query library) gets a strictly read-only connection (open_reader) that fails loudly on a
schema_version mismatch instead of migrating.

Every DDL statement below (create_schema/drop_all/drop_fts_triggers/create_fts_triggers)
goes through conn.execute() one statement at a time -- never conn.executescript(). Python's
sqlite3 executescript() implicitly COMMITs any pending transaction before running and
leaves none open afterward, so under a caller's own BEGIN IMMEDIATE (Task 4's
transaction(), used by rebuild_locked's older-schema recovery path), a mid-script failure
left whatever had already run permanently committed with no transaction left for
rollback() to undo. conn.execute() never does that implicit commit, so the whole
drop+recreate sequence stays inside ONE transaction the caller controls.
"""
from __future__ import annotations

import datetime
import os
import sqlite3
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1

# Must stay identical to IngestError.error_kind's Literal values (adapters/base.py) --
# verified by a dedicated test (Task 3) rather than only by convention.
ERROR_KINDS: tuple[str, ...] = ("utf8_decode", "too_large", "parse_exception", "read_error", "path_changed")


class SchemaMismatchError(RuntimeError):
    def __init__(self, found: int | None, expected: int) -> None:
        self.found = found
        self.expected = expected
        super().__init__(f"index schema_version mismatch: found {found!r}, expected {expected}")


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _read_schema_version(conn: sqlite3.Connection) -> int | None:
    try:
        row = conn.execute("SELECT schema_version FROM meta").fetchone()
    except sqlite3.OperationalError:
        # No "meta" table at all: not one of our databases (or a half-created one).
        return None
    if row is None:
        return None
    return int(row[0])


def _open_existing_rw(db_path: Path) -> sqlite3.Connection:
    """Open an existing database file read-write via a correctly-encoded SQLite URI
    (defect 2/3 fix) -- never a separate exists()-then-connect: that left a TOCTOU window
    where a plain sqlite3.connect(str(path)) would silently CREATE a fresh, empty database
    if the file vanished between the check and the connect, and a naive
    f"file:{db_path}?mode=rw" string mis-parsed any "?", "#" or "%" already in the
    filename as URI syntax. Path.resolve().as_uri() percent-encodes those characters, and
    mode=rw opens ONLY an existing file, raising if it is missing -- SQLite itself is the
    single source of truth, not a separate Path.exists() call.
    """
    uri = f"{db_path.resolve().as_uri()}?mode=rw"
    try:
        return sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.OperationalError as exc:
        raise FileNotFoundError(f"no index database at {db_path}") from exc


@dataclass(frozen=True)
class TempDatabase:
    """A private, not-yet-published database created by create_temp_database() for spec
    5.5's first-build step. `identity` is the (st_dev, st_ino) recorded at creation time --
    the only thing discard_temp_database() trusts to decide whether `path` is still the
    file this value was created for."""

    conn: sqlite3.Connection
    path: Path
    identity: tuple[int, int]


def create_temp_database(target: Path) -> TempDatabase:
    """Create a brand new, private temp database next to `target` for spec 5.5's
    first-build step. Never touches `target` itself -- `target` existing or not existing
    makes no difference, since this function neither reads nor depends on it. The temp
    file is claimed via tempfile.mkstemp() (its own O_CREAT|O_EXCL guarantee, mode 0600)
    so no path collision is possible, then opened through SQLite by its own resolved
    file: URI and switched to WAL.

    Cooperative race boundary (spec 5.5): this defends only against other agent-context
    processes, all of which take the writer lock (6.3) before calling this. A process
    under the SAME user identity that deliberately replaces this private temp file
    afterward is not defended against -- such a process could modify the real index.db
    directly anyway, so stat-validating the open here would not add any real protection.
    """
    fd, temp_path_str = tempfile.mkstemp(prefix=f".{target.name}.build-", dir=str(target.parent))
    temp_path = Path(temp_path_str)
    try:
        identity = os.fstat(fd)
    finally:
        os.close(fd)
    owned = (identity.st_dev, identity.st_ino)
    uri = f"{temp_path.resolve().as_uri()}?mode=rw"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        if conn is not None:
            conn.close()
        _remove_owned_temp_files(temp_path, owned)
        raise
    return TempDatabase(conn=conn, path=temp_path, identity=owned)


def _remove_owned_temp_files(path: Path, identity: tuple[int, int]) -> bool:
    # Only delete what this process created: a path match alone is not proof of ownership.
    try:
        current = os.stat(path)
    except FileNotFoundError:
        return False
    if (current.st_dev, current.st_ino) != identity:
        return False
    path.unlink()
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    return True


def discard_temp_database(temp: TempDatabase) -> bool:
    """Clean up a TempDatabase that will never be published (an aborted first build).
    Closes the connection, then deletes the temp file and its -wal/-shm siblings ONLY if
    `temp.path` still names the exact inode recorded at creation time (spec 5.5's cleanup
    rule): a path match alone is not enough, since by this module's own cooperative race
    boundary something else may have replaced it. Returns False, deleting nothing, if the
    identity no longer matches or the file is already gone."""
    temp.conn.close()
    return _remove_owned_temp_files(temp.path, temp.identity)


def publish_temp_database(temp: TempDatabase, target: Path) -> None:
    """Publish a completed TempDatabase as the new `target` (spec 5.5's link-then-remove
    step). The caller is expected to have already checkpointed and closed `temp.conn`;
    this also closes it defensively in case that was missed. Refuses to publish
    (RuntimeError) if a -wal file still sits next to the temp path -- a clean WAL
    connection close removes it, so its presence means the checkpoint never actually
    completed, and linking now would leave `target` without matching WAL state.

    Publishing never overwrites: os.link() raises FileExistsError, leaving `target`
    completely untouched, if it already exists -- the temp file is left in place (still
    named with its temp name) for the caller to discard_temp_database(). Only a
    successful link removes the temp name, so `target` and the temp name are never both
    missing at the same time."""
    temp.conn.close()
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    if wal_path.exists():
        raise RuntimeError(f"temp database {temp.path} still has a WAL file; checkpoint before publishing")
    os.link(temp.path, target)
    temp.path.unlink()


def open_writer(db_path: Path, *, allow_older_for_rebuild: bool = False) -> sqlite3.Connection:
    """Open a read-write connection to an EXISTING database. Raises FileNotFoundError if
    db_path does not exist (first-build uses create_temp_database()/publish_temp_database()
    instead -- never this function for a database that doesn't exist yet). Raises SchemaMismatchError if the
    on-disk schema_version is newer than SCHEMA_VERSION (never silently downgraded), or
    older and allow_older_for_rebuild is False. An older schema with
    allow_older_for_rebuild=True returns the connection as-is; the caller (rebuild_locked)
    is responsible for drop_all() + create_schema() inside its own transaction.

    schema_version is read via a plain, side-effect-free SELECT BEFORE any PRAGMA is
    issued, and journal_mode=WAL/foreign_keys=ON are only set AFTER the version is
    accepted (defect 2 fix) -- the old code set journal_mode=WAL first, so a database
    that got REJECTED here (e.g. a newer schema) was still silently converted from its
    original journal mode to WAL on disk.
    """
    conn = _open_existing_rw(db_path)
    found = _read_schema_version(conn)
    if found == SCHEMA_VERSION or (found is not None and found < SCHEMA_VERSION and allow_older_for_rebuild):
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    conn.close()
    raise SchemaMismatchError(found, SCHEMA_VERSION)


def open_reader(db_path: Path) -> sqlite3.Connection:
    """Open a strictly read-only connection: mode=ro URI plus PRAGMA query_only=ON as a
    second, independent guard against any write even if mode=ro were ever bypassed.
    Verifies the on-disk journal is WAL (writer's responsibility to have created) and that
    schema_version matches exactly -- any mismatch, older or newer, is SchemaMismatchError;
    this module never migrates a reader's view of the schema.

    Uses the same Path.resolve().as_uri() encoding as open_writer() (defect 3 fix) --
    db_path is never interpolated into the URI string raw.
    """
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    conn.execute("PRAGMA query_only=ON")
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if str(journal_mode).lower() != "wal":
        conn.close()
        raise RuntimeError(f"index database is not in WAL journal mode (found {journal_mode!r})")
    found = _read_schema_version(conn)
    if found != SCHEMA_VERSION:
        conn.close()
        raise SchemaMismatchError(found, SCHEMA_VERSION)
    return conn


_TABLE_DDL: tuple[str, ...] = (
    """
    CREATE TABLE meta (
        schema_version INTEGER NOT NULL,
        index_generation INTEGER NOT NULL,
        last_clean_generation INTEGER,
        created_at TEXT NOT NULL,
        last_reconcile_started_at TEXT,
        last_reconcile_completed_at TEXT,
        last_reconcile_status TEXT
    )
    """,
    """
    CREATE TABLE source_roots (
        source_root_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        last_enum_status TEXT,
        last_enum_at TEXT
    )
    """,
    """
    CREATE TABLE repos (
        repo_identity TEXT PRIMARY KEY,
        common_dir TEXT NOT NULL,
        scan_root_id TEXT NOT NULL,
        main_checkout_relative TEXT,
        status TEXT NOT NULL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE documents (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        canonical_path TEXT,
        source_kind TEXT NOT NULL,
        size INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        content_hash TEXT NOT NULL,
        ingest_fingerprint TEXT NOT NULL,
        content_group_id TEXT NOT NULL,
        project_id TEXT,
        ownership_status TEXT,
        ownership_evidence TEXT,
        authority TEXT NOT NULL,
        lifecycle TEXT NOT NULL,
        scope TEXT NOT NULL,
        configured_retrieval_policy TEXT NOT NULL,
        effective_retrieval_policy TEXT NOT NULL,
        metadata_basis TEXT NOT NULL,
        memory_type TEXT,
        doc_timestamp TEXT,
        doc_timestamp_source TEXT,
        title TEXT,
        summary TEXT,
        indexed_at TEXT NOT NULL,
        PRIMARY KEY (source_root_id, relative_path)
    )
    """,
    """
    CREATE TABLE policy_adjustments (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        evidence TEXT NOT NULL,
        before TEXT NOT NULL,
        after TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE derived_signals (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        signal TEXT NOT NULL,
        value TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        evidence TEXT,
        effect TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE chunks (
        chunk_pk INTEGER PRIMARY KEY,
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        ordinal INTEGER NOT NULL,
        heading_path TEXT NOT NULL,
        text TEXT NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        UNIQUE (source_root_id, relative_path, ordinal)
    )
    """,
    """
    CREATE VIRTUAL TABLE chunks_fts USING fts5(
        text,
        content='chunks',
        content_rowid='chunk_pk',
        tokenize='trigram'
    )
    """,
    """
    CREATE TABLE ingest_errors (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        canonical_path TEXT,
        error_kind TEXT NOT NULL CHECK (error_kind IN ({error_kinds})),
        message TEXT NOT NULL,
        ingest_fingerprint TEXT NOT NULL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        PRIMARY KEY (source_root_id, relative_path)
    )
    """.format(error_kinds=", ".join(f"'{k}'" for k in ERROR_KINDS)),
)


_DROP_TABLE_STATEMENTS: tuple[str, ...] = (
    "DROP TABLE IF EXISTS chunks_fts",
    "DROP TABLE IF EXISTS chunks",
    "DROP TABLE IF EXISTS ingest_errors",
    "DROP TABLE IF EXISTS derived_signals",
    "DROP TABLE IF EXISTS policy_adjustments",
    "DROP TABLE IF EXISTS documents",
    "DROP TABLE IF EXISTS repos",
    "DROP TABLE IF EXISTS source_roots",
    "DROP TABLE IF EXISTS meta",
)

_DROP_TRIGGER_STATEMENTS: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS chunks_ai",
    "DROP TRIGGER IF EXISTS chunks_ad",
    "DROP TRIGGER IF EXISTS chunks_au",
)

_CREATE_TRIGGER_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
        INSERT INTO chunks_fts(rowid, text) VALUES (new.chunk_pk, new.text);
    END
    """,
    """
    CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.chunk_pk, old.text);
    END
    """,
    """
    CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.chunk_pk, old.text);
        INSERT INTO chunks_fts(rowid, text) VALUES (new.chunk_pk, new.text);
    END
    """,
)


def create_schema(conn: sqlite3.Connection) -> None:
    """Create every spec 5.2 table, the chunks_fts external-content trigram index and its
    sync triggers, and the single meta row (index_generation=0, last_clean_generation NULL
    -- no clean run has happened yet). Caller is responsible for the transaction.

    Every statement goes through conn.execute() individually (never executescript()) --
    see this module's docstring for why."""
    for stmt in _TABLE_DDL:
        conn.execute(stmt)
    create_fts_triggers(conn)
    conn.execute(
        "INSERT INTO meta (schema_version, index_generation, last_clean_generation, created_at) VALUES (?, 0, NULL, ?)",
        (SCHEMA_VERSION, _now_iso()),
    )


def drop_all(conn: sqlite3.Connection) -> None:
    """Drop every object create_schema() creates, for rebuild() to call immediately before
    create_schema() inside the SAME transaction (older-schema recovery, spec 5.5)."""
    drop_fts_triggers(conn)
    for stmt in _DROP_TABLE_STATEMENTS:
        conn.execute(stmt)


def drop_fts_triggers(conn: sqlite3.Connection) -> None:
    for stmt in _DROP_TRIGGER_STATEMENTS:
        conn.execute(stmt)


def create_fts_triggers(conn: sqlite3.Connection) -> None:
    """spec 5.2's external-content sync contract: chunks never written without these
    triggers active (except during rebuild's drop -> bulk write -> 'rebuild' -> recreate
    window, where writer.py does the FTS 'rebuild' command instead)."""
    for stmt in _CREATE_TRIGGER_STATEMENTS:
        conn.execute(stmt)


def fts_integrity_check(conn: sqlite3.Connection) -> None:
    """Raises (sqlite3.DatabaseError) if chunks_fts has drifted from chunks; does nothing
    on success."""
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('integrity-check')")


def read_meta(conn: sqlite3.Connection) -> Mapping[str, str]:
    row = conn.execute(
        "SELECT schema_version, index_generation, last_clean_generation, created_at, "
        "last_reconcile_started_at, last_reconcile_completed_at, last_reconcile_status FROM meta"
    ).fetchone()
    columns = (
        "schema_version", "index_generation", "last_clean_generation", "created_at",
        "last_reconcile_started_at", "last_reconcile_completed_at", "last_reconcile_status",
    )
    return {column: value for column, value in zip(columns, row)}
```

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/store/test_schema.py -v`
Expected: PASS（29 個測試：骨架原本的 12 個＋第 3 輪新增的 9 個——缺陷 1 的原子性回歸測試、缺陷 2 的 journal-mode／競爭保護回歸測試、缺陷 3 的 3 種保留字元檔名 × open_writer／open_reader 共 6 個——再加上第 5 輪新增的 7 個 `create_temp_database`／`publish_temp_database`／`discard_temp_database` 回歸測試，以及第 6 輪新增的 2 個初始化失敗清理測試（connect 失敗、PRAGMA 失敗）；第 4 輪的 `create_database()`／`_exclusive_create()` 與其 2 個測試已在第 5 輪移除，見下方「與骨架的差異」第 6 點）。

- [ ] **Step 5：Commit**

```bash
git add src/agent_context/store/__init__.py src/agent_context/store/schema.py tests/store/test_schema.py
git commit -m "Add SQLite schema, writer/reader connections and FTS trigger wiring" -m "SCHEMA_VERSION=1 with fail-closed version checks (never downgrades automatically); chunks_fts kept in sync with chunks via AFTER INSERT/DELETE/UPDATE triggers.

Fixes three review defects: (1) create_schema/drop_all/drop_fts_triggers/create_fts_triggers now execute each DDL statement individually instead of via executescript(), which implicitly committed and broke the atomicity of a caller's BEGIN IMMEDIATE transaction; (2) open_writer() opens the existing file via a correctly-encoded URI (mode=rw) and only mutates journal_mode/foreign_keys after accepting the schema version, instead of checking Path.exists() then connecting (a TOCTOU window) and setting PRAGMA journal_mode=WAL before verifying the schema; (3) open_writer()/open_reader() both percent-encode db_path via Path.resolve().as_uri() instead of raw string interpolation, so filenames containing '?', '#' or '%' are opened correctly instead of being mis-parsed as URI syntax. First build now goes through create_temp_database()/publish_temp_database()/discard_temp_database() (spec 5.5): a private temp file next to the target, published by a non-overwriting link, never a check-then-open on the target path itself -- replacing the create_database()/_exclusive_create() pair, which still had a stat-after-open race a competitor could win (reproduced against the prior commit)."
```

---

### Task 4：writer

**Files:**
- Create: `src/agent_context/store/writer.py`
- Test: `tests/store/test_writer.py`

**Interfaces（骨架原文）：**
```python
@dataclass(frozen=True)
class StoredDocInfo:
    size: int; mtime_ns: int; content_hash: str; ingest_fingerprint: str
    project_id: str | None; ownership_status: str; ownership_evidence: str | None
@contextmanager
def transaction(conn) -> Iterator[None]
def bump_generation(conn) -> int
def apply_document(conn, doc: IngestedDocument) -> None
def apply_failed_document(conn, failed: FailedDocument) -> None
def delete_document(conn, source_root_id: str, relative_path: str) -> None
def delete_source(conn, source_root_id: str) -> None
def upsert_source_root(conn, source_root_id: str, kind: str, enum_status: str, at: str) -> None
def update_repos(conn, repos: Sequence[RepoRecord], *, complete: bool, seen_at: str) -> None
def stored_documents(conn, source_root_id: str) -> dict[str, StoredDocInfo]
def stored_source_root_ids(conn) -> frozenset[str]
def set_meta(conn, key: str, value: str) -> None
```

**與骨架的差異：**

1. **`apply_document(conn, doc: IngestedDocument, *, source_kind: str, normalizer: PathNormalizer) -> None`／`apply_failed_document(conn, failed: FailedDocument, *, normalizer: PathNormalizer) -> None`——都多了必要的 keyword-only 參數。**
   - `source_kind`(真正的簽名不可行，不是便宜行事)：`documents.source_kind`(spec 5.2 必要欄位)必須寫入，但 `IngestedDocument`(`parsed: ParsedDocument; resolved: ResolvedMetadata; ownership: OwnershipResult | None; ingest_fingerprint: str`)完全不帶 source kind——`ParsedDocument`／`ResolvedMetadata`／`OwnershipResult` 三者都不儲存這個輸入值。對靜態 root 而言 `source_root_id`(例如 `"approved-memory"`)是使用者自訂字串，不像 discovered repo 的 id 會把 kind 編進前綴，所以也無法從 `doc.parsed.file.source_root_id` 反推。呼叫端(Part B 的 rebuild／reconcile／index_paths)呼叫 `apply_document` 時，手上原本就有產生這個 `doc` 的 `SourcePlan`(`plan.kind`)，所以多這一個參數是成本最小、且不影響骨架列出的其他任何型別或行為的修法。
   - `normalizer`(第 3 輪 code review 項目 F)：`project_id`／`ownership_status`／`ownership_evidence`(`apply_document`)與 `message`(`apply_failed_document`)都透過 `pipeline.persisted_ownership(doc, normalizer)` 與 `normalizer.normalize(...)` 這個**唯一共用入口**算出，不在 `writer.py` 內另外維護一份序列化／正規化規則——Part B 的 `emits_path_hints` 重算 gate(Task 8)必須呼叫同一個 `persisted_ownership()` 來比對「重新 ingest 的結果」是否與 DB 已存的值相同；兩邊各自實作的話，只要正規化規則有一絲差異，gate 就會把每一份該 kind 的文件都誤判成「變了」。
   - `apply_failed_document` 的 `normalizer` 用途比 `apply_document` 窄：只用來正規化 `message`(`ingest_errors` 沒有 `ownership_evidence`／`project_id` 欄位)。
2. **`StoredDocInfo` 新增 `project_id: str | None`、`ownership_status: str`、`ownership_evidence: str | None`(第 3 輪 code review 項目 B)**：這三個是**已經正規化、已經寫入 DB 的值**，不是重新計算——Part B 的重算 gate 要比較「這次重新 ingest 後經過 `persisted_ownership()` 的結果」與「DB 現在存的值」是否相同，`stored_documents()` 原本只回報 `size`／`mtime_ns`／`content_hash`／`ingest_fingerprint`，不夠讓 gate 判斷 ownership 相關欄位有沒有變，所以一併補上。`ownership_status` 型別是 `str`(不是 `str | None`)：`persisted_ownership()` 對 `doc.ownership is None` 的情況固定回報 `"unknown"`，不是 `None`，所以這個欄位實際寫入的值永遠是具體字串(即使 DB 的 `ownership_status` 欄位本身仍是 nullable `TEXT`，應用層保證不會寫入 `NULL`)。
3. **`isolation_level=None` 的連帶影響(詳見 Task 3「與骨架的差異」第 3 點)**：本 task 寫測試時才實際撞到「`cannot start a transaction within a transaction`」——第一次串接 `plan_run → ingest_document → apply_document/apply_failed_document → transaction()` 的手動驗證腳本裡，在一個 `with writer.transaction(conn):` 區塊結束、呼叫 `schema.fts_integrity_check(conn)`(內部是一個 `INSERT`)之後，下一個 `with writer.transaction(conn):` 就壞在 `conn.execute("BEGIN IMMEDIATE")`。修法記在 Task 3(`open_writer()`／`open_reader()` 一律 `isolation_level=None`)，這裡只附上實測到的錯誤訊息供對照：
   ```
   sqlite3.OperationalError: cannot start a transaction within a transaction
   ```

- [ ] **Step 1：寫 `tests/store/test_writer.py`（新檔案，完整內容）**

```python
import sqlite3

import pytest

from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import (
    FailedDocument,
    IngestedDocument,
    enumerate_source,
    ingest_document,
    path_normalizer,
    persisted_ownership,
    plan_run,
)
from agent_context.store import schema, writer


def _approved_config(tmp_path, overrides=None):
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": policy}, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}), local=local)


def _fresh_db(tmp_path):
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    return conn


def _ingest_all(conn, run, plan, config, normalizer):
    for f in enumerate_source(plan).files:
        doc = ingest_document(run, plan, f, config)
        if isinstance(doc, FailedDocument):
            writer.apply_failed_document(conn, doc, normalizer=normalizer)
        else:
            writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)


def test_apply_document_writes_documents_chunks_and_matches_fts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nHello world body.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)

    row = conn.execute("SELECT source_kind, title, authority, effective_retrieval_policy FROM documents WHERE relative_path = 'a.md'").fetchone()
    assert row == ("approved_memory", "a", "approved", "auto-body")
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'Hello'").fetchall()
    schema.fts_integrity_check(conn)
    conn.close()


def test_apply_failed_document_writes_ingest_error_and_preserves_first_seen(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    first_seen = conn.execute("SELECT first_seen FROM ingest_errors WHERE relative_path = 'bad.md'").fetchone()[0]

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    second_seen_row = conn.execute("SELECT first_seen, last_seen FROM ingest_errors WHERE relative_path = 'bad.md'").fetchone()

    assert second_seen_row[0] == first_seen
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE relative_path = 'bad.md'").fetchone()[0] == 0
    conn.close()


def test_apply_document_removes_a_prior_ingest_error_for_the_same_document_id(tmp_path, write_bytes_file):
    # A document that previously failed and now parses successfully must not keep a
    # stale ingest_errors row sitting alongside its new documents row.
    path = tmp_path / "approved" / "a.md"
    write_bytes_file(path, b"\xff\xfe not utf-8")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    assert conn.execute("SELECT COUNT(*) FROM ingest_errors").fetchone()[0] == 1

    path.write_bytes(b"---\nname: fixed\n---\nBody.\n")
    run2 = plan_run(config)
    plan2 = run2.sources[0]
    normalizer2 = path_normalizer(run2, config)
    with writer.transaction(conn):
        _ingest_all(conn, run2, plan2, config, normalizer2)

    assert conn.execute("SELECT COUNT(*) FROM ingest_errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
    conn.close()


def test_transaction_rolls_back_everything_on_a_mid_transaction_failure(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    class _Boom(Exception):
        pass

    with pytest.raises(_Boom):
        with writer.transaction(conn):
            _ingest_all(conn, run, plan, config, normalizer)
            writer.bump_generation(conn)
            raise _Boom("simulated failure mid-transaction")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert schema.read_meta(conn)["index_generation"] == 0
    schema.fts_integrity_check(conn)  # chunks_fts must not have drifted from the rolled-back chunks table
    conn.close()


def test_delete_document_removes_chunks_and_fts_can_no_longer_match_the_text(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nUnique marker phrase.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'marker'").fetchall()

    with writer.transaction(conn):
        writer.delete_document(conn, "approved-memory", "a.md")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'marker'").fetchall() == []
    schema.fts_integrity_check(conn)
    conn.close()


def test_delete_source_removes_documents_and_the_source_roots_row(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, "ok", "2026-01-01T00:00:00+00:00")
    assert writer.stored_source_root_ids(conn) == frozenset({"approved-memory"})

    with writer.transaction(conn):
        writer.delete_source(conn, "approved-memory")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert writer.stored_source_root_ids(conn) == frozenset()
    conn.close()


def test_update_repos_complete_true_replaces_manifest_and_preserves_first_seen(tmp_path):
    conn = _fresh_db(tmp_path)
    repo_a = RepoRecord(repo_identity="repo-local:aaaa000000000000", common_dir=tmp_path / "a" / ".git", main_checkout=tmp_path / "a", status="ok", scan_root_id="pg", main_checkout_relative="a")
    repo_b = RepoRecord(repo_identity="repo-local:bbbb000000000000", common_dir=tmp_path / "b" / ".git", main_checkout=tmp_path / "b", status="ok", scan_root_id="pg", main_checkout_relative="b")

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a], complete=True, seen_at="2026-01-01T00:00:00+00:00")
    first_seen = conn.execute("SELECT first_seen FROM repos WHERE repo_identity = ?", (repo_a.repo_identity,)).fetchone()[0]

    # Second complete run observes repo_a again (first_seen must survive) and repo_b for
    # the first time; repo_a is NOT in this run's list -- complete=True removes vanished repos.
    with writer.transaction(conn):
        writer.update_repos(conn, [repo_b], complete=True, seen_at="2026-01-02T00:00:00+00:00")

    rows = conn.execute("SELECT repo_identity FROM repos").fetchall()
    assert rows == [(repo_b.repo_identity,)]

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a, repo_b], complete=True, seen_at="2026-01-03T00:00:00+00:00")
    assert conn.execute("SELECT first_seen FROM repos WHERE repo_identity = ?", (repo_a.repo_identity,)).fetchone()[0] != first_seen
    conn.close()


def test_update_repos_complete_false_only_upserts_observed_repos(tmp_path):
    conn = _fresh_db(tmp_path)
    repo_a = RepoRecord(repo_identity="repo-local:aaaa000000000000", common_dir=tmp_path / "a" / ".git", main_checkout=tmp_path / "a", status="ok", scan_root_id="pg", main_checkout_relative="a")
    repo_b = RepoRecord(repo_identity="repo-local:bbbb000000000000", common_dir=tmp_path / "b" / ".git", main_checkout=tmp_path / "b", status="ok", scan_root_id="pg", main_checkout_relative="b")

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a, repo_b], complete=True, seen_at="2026-01-01T00:00:00+00:00")

    # Partial run only observes repo_a; complete=False must leave repo_b's row untouched.
    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a], complete=False, seen_at="2026-01-02T00:00:00+00:00")

    identities = {row[0] for row in conn.execute("SELECT repo_identity FROM repos").fetchall()}
    assert identities == {repo_a.repo_identity, repo_b.repo_identity}
    conn.close()


def test_stored_documents_reports_project_id_ownership_status_and_ownership_evidence(tmp_path, write_bytes_file):
    # Item B (round 3): StoredDocInfo must carry the PERSISTED (already-normalized)
    # ownership triple, so Part B's reconcile gate can compare a freshly re-ingested
    # document's persisted_ownership() against what is actually stored, without a second
    # round of DB reads/joins.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)

    stored = writer.stored_documents(conn, "approved-memory")["a.md"]
    # approved_memory never produces ownership hints, so doc.ownership is None --
    # persisted_ownership() reports that as the concrete "unknown" status, never NULL.
    assert stored.project_id is None
    assert stored.ownership_status == "unknown"
    assert stored.ownership_evidence is None
    conn.close()


def test_apply_document_persists_ownership_through_the_shared_normalizer_and_strips_the_absolute_path(tmp_path, write_bytes_file):
    # Regression (item F): persisted_ownership() is the SINGLE place that normalizes
    # ownership_evidence before writing it -- if apply_document() did this independently
    # from a future reconcile gate, the two could disagree on spelling and the gate would
    # think every document changed on every run. Uses claude_auto_memory's slug forward
    # match (the ownership_evidence literally embeds the matched directory's absolute
    # path) as a document whose evidence has a real path to normalize.
    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    from agent_context.ownership.slug import claude_slug

    slug = claude_slug(project_dir.resolve())
    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(policies={"claude_auto_memory": auto_memory_policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)

    run = plan_run(config)
    plan = run.sources[0]
    f = enumerate_source(plan).files[0]
    doc = ingest_document(run, plan, f, config)
    assert isinstance(doc, IngestedDocument)
    assert doc.ownership is not None and doc.ownership.status == "resolved"
    assert str(project_dir.resolve()) in doc.ownership.claims[0].evidence  # raw evidence has the absolute path pre-normalization

    normalizer = path_normalizer(run, config)
    conn = _fresh_db(tmp_path)
    with writer.transaction(conn):
        writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)

    stored = writer.stored_documents(conn, plan.source_root_id)[f.relative_path]
    expected = persisted_ownership(doc, normalizer)
    assert stored.project_id == expected.project_id
    assert stored.ownership_status == expected.ownership_status
    assert stored.ownership_evidence == expected.ownership_evidence
    assert str(project_dir.resolve()) not in (stored.ownership_evidence or "")

    # Re-ingesting the SAME unchanged document must persist to the exact same values --
    # this is the precondition Part B's "second reconcile writes nothing" gate depends on.
    run2 = plan_run(config)
    plan2 = run2.sources[0]
    f2 = enumerate_source(plan2).files[0]
    doc2 = ingest_document(run2, plan2, f2, config)
    normalizer2 = path_normalizer(run2, config)
    assert persisted_ownership(doc2, normalizer2) == expected
    conn.close()
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/store/test_writer.py -v`
Expected: 收集階段失敗：
```
ImportError: cannot import name 'writer' from 'agent_context.store' (.../src/agent_context/store/__init__.py)
```

- [ ] **Step 3：最小實作——建立 `src/agent_context/store/writer.py`（新檔案，完整內容）**

```python
"""The only module that writes to documents/chunks/policy_adjustments/derived_signals/
ingest_errors/repos/source_roots/meta (spec 4.3 architecture constraint #2). Every
function here assumes the caller already holds a writer connection (schema.open_writer())
and wraps the whole unit of work in transaction() below; no function here commits.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from agent_context.adapters.discovery import RepoRecord
from agent_context.pipeline import FailedDocument, IngestedDocument, PathNormalizer, persisted_ownership


@dataclass(frozen=True)
class StoredDocInfo:
    size: int
    mtime_ns: int
    content_hash: str
    ingest_fingerprint: str
    project_id: str | None
    ownership_status: str
    ownership_evidence: str | None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """BEGIN IMMEDIATE / COMMIT / ROLLBACK. BEGIN IMMEDIATE (not a bare BEGIN) takes the
    write lock up front, so a concurrent writer connection fails fast at the start of the
    transaction rather than partway through after already doing work -- moot in practice
    given the writer.lock discipline (Task 6, Part B) serializes writers anyway, but keeps
    this module correct standalone."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def bump_generation(conn: sqlite3.Connection) -> int:
    new_generation = conn.execute("SELECT index_generation FROM meta").fetchone()[0] + 1
    conn.execute("UPDATE meta SET index_generation = ?", (new_generation,))
    return new_generation


_SETTABLE_META_KEYS = frozenset(
    {
        "index_generation",
        "last_clean_generation",
        "last_reconcile_started_at",
        "last_reconcile_completed_at",
        "last_reconcile_status",
    }
)
"""schema_version and created_at are set exactly once, by schema.create_schema(); they are
deliberately excluded here so set_meta() can never be used to rewrite either."""


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in _SETTABLE_META_KEYS:
        raise ValueError(f"meta key {key!r} is not settable via set_meta()")
    conn.execute(f"UPDATE meta SET {key} = ?", (value,))  # noqa: S608 -- key is allowlisted above


def _delete_document_dependents(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> None:
    for table in ("chunks", "policy_adjustments", "derived_signals"):
        conn.execute(f"DELETE FROM {table} WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))  # noqa: S608


def apply_document(conn: sqlite3.Connection, doc: IngestedDocument, *, source_kind: str, normalizer: PathNormalizer) -> None:
    """Deviation from the Task 4 skeleton (documented, not silent): adds two required
    keyword-only parameters.

    `source_kind`: IngestedDocument (Task 2's contract) carries a
    ParsedDocument/ResolvedMetadata/OwnershipResult/fingerprint but no source_kind -- a
    static root's source_root_id (e.g. "approved-memory") does not encode kind at all, so
    there is no way to recover it from `doc` alone, and `documents.source_kind` (spec 5.2)
    is a required column. The caller (Part B's rebuild/reconcile/index_paths) already has
    `plan.kind` on hand from the same SourcePlan it used to build `doc`.

    `normalizer`: the SAME PathNormalizer (pipeline.path_normalizer()) Part B's
    emits_path_hints recompute gate must use (spec 5.6/6.5) -- project_id/
    ownership_status/ownership_evidence are derived via pipeline.persisted_ownership(doc,
    normalizer), the one shared normalization entry point, so this function never
    maintains its own, independently-drifting serialization rule.

    Removes any prior row for this document_id from every table (including ingest_errors,
    so a document that previously failed and now succeeds does not keep a stale error),
    then inserts the new documents/chunks/policy_adjustments/derived_signals rows.
    """
    file = doc.parsed.file
    now = _now_iso()

    conn.execute("DELETE FROM ingest_errors WHERE source_root_id = ? AND relative_path = ?", (file.source_root_id, file.relative_path))
    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (file.source_root_id, file.relative_path))
    _delete_document_dependents(conn, file.source_root_id, file.relative_path)

    persisted = persisted_ownership(doc, normalizer)

    resolved = doc.resolved
    metadata_basis = json.dumps({field: layer.value for field, layer in resolved.metadata_basis.items()}, sort_keys=True)

    conn.execute(
        """
        INSERT INTO documents (
            source_root_id, relative_path, canonical_path, source_kind, size, mtime_ns,
            content_hash, ingest_fingerprint, content_group_id, project_id,
            ownership_status, ownership_evidence, authority, lifecycle, scope,
            configured_retrieval_policy, effective_retrieval_policy, metadata_basis,
            memory_type, doc_timestamp, doc_timestamp_source, title, summary, indexed_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            file.source_root_id, file.relative_path, str(file.canonical_path), source_kind,
            file.size, file.mtime_ns, doc.parsed.content_hash, doc.ingest_fingerprint,
            # content_group_id (spec 5.1: "完整內容的 hash") is the same raw-bytes hash as
            # content_hash, stored under its own column because the two columns serve
            # different purposes (per-document change detection vs. cross-document
            # content-identical grouping), not because they are computed differently.
            doc.parsed.content_hash,
            persisted.project_id, persisted.ownership_status, persisted.ownership_evidence,
            resolved.authority.value, resolved.lifecycle.value, resolved.scope.value,
            resolved.configured_retrieval_policy.value, resolved.effective_retrieval_policy.value,
            metadata_basis, doc.parsed.memory_type, doc.parsed.doc_timestamp, doc.parsed.doc_timestamp_source,
            doc.parsed.title, doc.parsed.summary, now,
        ),
    )

    for chunk in doc.parsed.chunks:
        conn.execute(
            "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                file.source_root_id, file.relative_path, chunk.ordinal,
                json.dumps(list(chunk.heading_path)), chunk.text, chunk.start_line, chunk.end_line,
            ),
        )

    for adjustment in resolved.policy_adjustments:
        conn.execute(
            "INSERT INTO policy_adjustments (source_root_id, relative_path, rule_id, reason, evidence, before, after) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                file.source_root_id, file.relative_path, adjustment.rule_id, adjustment.reason,
                json.dumps(adjustment.evidence, sort_keys=True), adjustment.before.value, adjustment.after.value,
            ),
        )

    for signal in doc.parsed.signals:
        evidence_json = (
            json.dumps(
                {"start_line": signal.evidence.start_line, "end_line": signal.evidence.end_line, "matched_text": signal.evidence.matched_text}
            )
            if signal.evidence is not None
            else None
        )
        conn.execute(
            "INSERT INTO derived_signals (source_root_id, relative_path, signal, value, rule_version, evidence, effect) "
            "VALUES (?,?,?,?,?,?,?)",
            (file.source_root_id, file.relative_path, signal.signal, signal.value, signal.rule_version, evidence_json, signal.effect),
        )


def apply_failed_document(conn: sqlite3.Connection, failed: FailedDocument, *, normalizer: PathNormalizer) -> None:
    """Removes any prior documents/chunks/policy_adjustments/derived_signals row for this
    document_id, then upserts ingest_errors -- preserving first_seen across repeated
    failures (the INSERT's own first_seen value is only used the first time; ON CONFLICT's
    UPDATE never touches the column, so an existing first_seen simply survives).

    `normalizer` (required, same deviation as apply_document()): `message` is normalized
    via the shared PathNormalizer BEFORE being written (spec 5.6) -- the same entry point
    apply_document() uses for ownership_evidence, so canonical_dump() never has to
    normalize anything itself at read time.
    """
    f = failed.file
    now = _now_iso()
    message = normalizer.normalize(failed.error.message)

    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (f.source_root_id, f.relative_path))
    _delete_document_dependents(conn, f.source_root_id, f.relative_path)

    conn.execute(
        """
        INSERT INTO ingest_errors (source_root_id, relative_path, canonical_path, error_kind, message, ingest_fingerprint, first_seen, last_seen)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT (source_root_id, relative_path) DO UPDATE SET
            canonical_path = excluded.canonical_path,
            error_kind = excluded.error_kind,
            message = excluded.message,
            ingest_fingerprint = excluded.ingest_fingerprint,
            last_seen = excluded.last_seen
        """,
        (f.source_root_id, f.relative_path, str(f.canonical_path), failed.error.error_kind, message, failed.ingest_fingerprint, now, now),
    )


def delete_document(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> None:
    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))
    _delete_document_dependents(conn, source_root_id, relative_path)
    conn.execute("DELETE FROM ingest_errors WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))


def delete_source(conn: sqlite3.Connection, source_root_id: str) -> None:
    """Removes every document/chunk/policy_adjustment/derived_signal/ingest_error AND the
    source_roots row itself, in one transaction (the caller's)."""
    for table in ("documents", "chunks", "policy_adjustments", "derived_signals", "ingest_errors"):
        conn.execute(f"DELETE FROM {table} WHERE source_root_id = ?", (source_root_id,))  # noqa: S608
    conn.execute("DELETE FROM source_roots WHERE source_root_id = ?", (source_root_id,))


def upsert_source_root(conn: sqlite3.Connection, source_root_id: str, kind: str, enum_status: str, at: str) -> None:
    conn.execute(
        """
        INSERT INTO source_roots (source_root_id, kind, last_enum_status, last_enum_at)
        VALUES (?,?,?,?)
        ON CONFLICT (source_root_id) DO UPDATE SET
            kind = excluded.kind, last_enum_status = excluded.last_enum_status, last_enum_at = excluded.last_enum_at
        """,
        (source_root_id, kind, enum_status, at),
    )


def update_repos(conn: sqlite3.Connection, repos: Sequence[RepoRecord], *, complete: bool, seen_at: str) -> None:
    """complete=True replaces the whole manifest: every repo_identity NOT in `repos` is
    deleted. complete=False only upserts the observed repos, leaving every other existing
    row untouched. Either way, an existing row's first_seen survives (the ON CONFLICT
    UPDATE never touches that column -- same trick as apply_failed_document's
    ingest_errors upsert); a brand-new row gets first_seen=seen_at.

    The caller decides `complete` using the exact same can_remove_vanished gate Task 8
    uses for delete_source() -- never just discovery_complete alone (see Task 8's own
    docstring for why a repo observed only through an incomplete ownership resolution is
    not safe to treat as "the whole truth" either).
    """
    observed_identities = {repo.repo_identity for repo in repos}
    for repo in repos:
        conn.execute(
            """
            INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT (repo_identity) DO UPDATE SET
                common_dir = excluded.common_dir,
                scan_root_id = excluded.scan_root_id,
                main_checkout_relative = excluded.main_checkout_relative,
                status = excluded.status,
                last_seen = excluded.last_seen
            """,
            (repo.repo_identity, str(repo.common_dir), repo.scan_root_id, repo.main_checkout_relative, repo.status, seen_at, seen_at),
        )
    if complete:
        if observed_identities:
            placeholders = ",".join("?" for _ in observed_identities)
            conn.execute(f"DELETE FROM repos WHERE repo_identity NOT IN ({placeholders})", tuple(observed_identities))  # noqa: S608
        else:
            conn.execute("DELETE FROM repos")


def stored_documents(conn: sqlite3.Connection, source_root_id: str) -> dict[str, StoredDocInfo]:
    rows = conn.execute(
        "SELECT relative_path, size, mtime_ns, content_hash, ingest_fingerprint, "
        "project_id, ownership_status, ownership_evidence FROM documents WHERE source_root_id = ?",
        (source_root_id,),
    ).fetchall()
    return {
        relative_path: StoredDocInfo(
            size=size, mtime_ns=mtime_ns, content_hash=content_hash, ingest_fingerprint=ingest_fingerprint,
            project_id=project_id, ownership_status=ownership_status, ownership_evidence=ownership_evidence,
        )
        for relative_path, size, mtime_ns, content_hash, ingest_fingerprint, project_id, ownership_status, ownership_evidence in rows
    }


def stored_source_root_ids(conn: sqlite3.Connection) -> frozenset[str]:
    rows = conn.execute("SELECT source_root_id FROM source_roots").fetchall()
    return frozenset(row[0] for row in rows)
```

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/store/test_writer.py -v`
Expected: PASS（10 個測試，含交易中途失敗全部 rollback、FTS 在增量修改／刪除／rollback 後 integrity-check 通過且刪除的文字 MATCH 不到、`delete_source` 同時移除 `source_roots` row、`update_repos` complete=True/False 兩種行為、`stored_documents()` 回報的 ownership 三欄位、透過共用 `persisted_ownership()` 正規化並從 DB 讀回驗證相等的回歸測試）。

- [ ] **Step 5：Commit**

```bash
git add src/agent_context/store/writer.py tests/store/test_writer.py
git commit -m "Add writer: transaction, apply/delete document, update_repos" -m "The only module that writes documents/chunks/policy_adjustments/derived_signals/ingest_errors/repos/source_roots/meta; callers own the transaction boundary.

apply_document()/apply_failed_document() take a required normalizer: PathNormalizer parameter and derive project_id/ownership_status/ownership_evidence (and the ingest_errors.message) via pipeline.persisted_ownership()/normalizer.normalize() -- the single shared normalization entry point Part B's path-hint recompute gate must also use, so the two can never disagree on spelling. StoredDocInfo now also carries project_id/ownership_status/ownership_evidence (the persisted, already-normalized values) so that gate can compare without a second read."
```

---

### Task 5：`canonical_dump`

**Files:**
- Create: `src/agent_context/store/dump.py`
- Test: `tests/store/test_dump.py`

**Interfaces（骨架原文）：**
```python
def canonical_dump(conn) -> dict[str, list[dict[str, Any]]]
```

**與骨架的差異：** `repos` 以 `(scan_root_id, main_checkout_relative)` 表示主要 checkout，照骨架文字實作。

**（第 3 輪 code review 缺陷 5）spec 5.6「`ingest_errors`...經路徑正規化的 `message`」的正規化時機，從「dump 讀出時」改成「writer 寫入前」**：上一輪的 `canonical_dump()` 自己定義了一個最小可行的正規化規則——只把 `message` 裡出現的、這一列自己的 `canonical_path` 字串換成固定字串 `"<canonical_path>"`。這個規則有兩個問題，都已實測重現：(a) 它只處理 `ingest_errors.message`，完全沒處理 `documents.ownership_evidence`——slug 正向比對產生的 `ownership_evidence`(例如 `"forward slug match: /abs/path/to/project"`)整段絕對路徑原封不動留在 dump 裡；(b) 即使只看 `message`，它也只認得「這一列自己的 `canonical_path`」這一種拼法，認不得 source root／scan root 的設定拼法或其他列的路徑。

修正後正規化移到**寫入 DB 前**(Task 2 的 `pipeline.persisted_ownership()`／`PathNormalizer`，Task 4 的 `writer.apply_document()`／`apply_failed_document()` 呼叫)，涵蓋 `ownership_evidence` 與 `message` 兩個欄位、source root／scan root／repo common_dir 三種 token、設定拼法與 canonical 拼法兩種形式；`canonical_dump()` 本身不再做任何正規化，只是把已經正規化好的值原樣讀出來——`_normalize_message()` 整個函式移除。`ingest_errors.canonical_path` 欄位本身不變，繼續只存在 DB 裡、不進 dump，供診斷用；`ownership_evidence` 裡被換掉的原始絕對路徑寫入後不會再保留，這是刻意的取捨，需要還原時只能回頭對照設定裡的 source root／scan root 路徑。

計畫文字與程式碼都不寫「machine-path-independent」這種全稱主張，改用 spec 5.6 的「保證範圍」說法：dump 保證不含已設定 source root、scan root 與 repo common dir(設定拼法與 canonical 拼法下)的絕對路徑前綴；已知 root 之外的路徑(例如 Codex `cwd` 指向的目錄)、Claude slug 本身、OS 錯誤訊息文字，以及 `repo_identity`／`source_root_id`／`project_id` 裡的 hash，仍可能是機器相關的值，不在這個保證範圍內。

- [ ] **Step 1：寫 `tests/store/test_dump.py`（新檔案，完整內容）**

```python
import copy
import sqlite3
import time

from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.resolver import directory_project_id
from agent_context.ownership.slug import claude_slug
from agent_context.pipeline import FailedDocument, IngestedDocument, enumerate_source, ingest_document, path_normalizer, plan_run
from agent_context.store import dump, schema, writer


def _build_db(tmp_path, file_order="forward"):
    (tmp_path / "approved").mkdir(exist_ok=True)
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nAlpha body.\n")
    (tmp_path / "approved" / "b.md").write_bytes(b"---\nname: b\n---\nBeta body.\n")
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)
    run = plan_run(config)
    plan = run.sources[0]
    files = list(enumerate_source(plan).files)
    if file_order == "reversed":
        files = list(reversed(files))

    conn = sqlite3.connect(str(tmp_path / "index.db"), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        for f in files:
            doc = ingest_document(run, plan, f, config)
            if isinstance(doc, FailedDocument):
                writer.apply_failed_document(conn, doc, normalizer=normalizer)
            else:
                writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, "ok", "now")
        writer.bump_generation(conn)
    return conn


def test_canonical_dump_is_identical_across_different_insertion_orders_and_machines(tmp_path_factory):
    # "Different machines" here means: different tmp directories (different absolute
    # paths) and a real wall-clock gap between builds (different timestamps) -- the two
    # exact classes of machine-specific/time-specific data spec 5.6 requires excluding.
    # This fixture has no scan_roots/repos/ownership hints at all, so none of its data is
    # actually machine-path-derived -- full dump equality (including ingest_fingerprint)
    # holds without any translation, per spec 5.6's note that a same-machine equivalence
    # comparison (full dump) is unaffected by machine-relative values that never appear.
    dir1 = tmp_path_factory.mktemp("machine1")
    dir2 = tmp_path_factory.mktemp("machine2")
    conn1 = _build_db(dir1, file_order="forward")
    time.sleep(0.01)
    conn2 = _build_db(dir2, file_order="reversed")

    assert dump.canonical_dump(conn1) == dump.canonical_dump(conn2)
    conn1.close()
    conn2.close()


def test_canonical_dump_excludes_time_and_machine_specific_fields(tmp_path):
    conn = _build_db(tmp_path)
    result = dump.canonical_dump(conn)

    for table_rows in result.values():
        for row in table_rows:
            assert "indexed_at" not in row
            assert "first_seen" not in row
            assert "last_seen" not in row
            assert "size" not in row
            assert "mtime_ns" not in row
            assert "canonical_path" not in row
            assert "chunk_pk" not in row
    assert "index_generation" not in result["meta"][0]
    assert "last_clean_generation" not in result["meta"][0]
    conn.close()


def test_canonical_dump_documents_are_sorted_by_source_root_id_and_relative_path(tmp_path):
    conn = _build_db(tmp_path)
    result = dump.canonical_dump(conn)
    paths = [row["relative_path"] for row in result["documents"]]
    assert paths == sorted(paths)
    conn.close()


def _build_cross_machine_db(root_dir, gitutil):
    """One corpus exercising all three spec 5.6 write-time-normalization cases:
    (a) a source-root read error reached through a symlinked static root (configured
        spelling), produced by a genuine read_snapshot() OSError after the enumerated
        file is deleted;
    (b) a claude_auto_memory document whose ownership_evidence is resolved via a slug
        forward match onto a plain directory under a scan root (canonical spelling, via
        build_slug_index()'s strict canonicalization);
    (c) a git repo discovered under the same scan root (a `repos` row).
    """
    real_approved = root_dir / "real_approved"
    real_approved.mkdir(parents=True)
    (real_approved / "a.md").write_bytes(b"---\nname: a\n---\nBody.\n")
    approved_link = root_dir / "approved_link"
    approved_link.symlink_to(real_approved)
    approved_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=approved_link, canonical=True, required=True)
    approved_policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )

    project_dir = root_dir / "myproject"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    (root_dir / "auto-memory" / slug / "memory").mkdir(parents=True)
    (root_dir / "auto-memory" / slug / "memory" / "a.md").write_bytes(b"---\nname: a\n---\nBody.\n")
    auto_memory_root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=root_dir / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )

    repo_dir = root_dir / "myrepo"
    gitutil.init_repo(repo_dir)

    scan_root = ScanRoot(scan_root_id="pg", path=root_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(approved_root, auto_memory_root), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=root_dir / "state", db_path=root_dir / "state" / "index.db",
    )
    config = AppConfig(
        policies={"approved_memory": approved_policy, "claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )

    run = plan_run(config)
    normalizer = path_normalizer(run, config)

    conn = sqlite3.connect(str(root_dir / "index.db"), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)

    approved_plan = next(p for p in run.sources if p.source_root_id == "approved-memory")
    auto_memory_plan = next(p for p in run.sources if p.source_root_id == "claude-auto-memory")

    with writer.transaction(conn):
        # (a): enumerate while the file exists, delete it, THEN ingest -> a genuine
        # read_snapshot() OSError whose message embeds the symlinked root's path.
        approved_files = enumerate_source(approved_plan).files
        for f in approved_files:
            (real_approved / f.relative_path).unlink()
        for f in approved_files:
            doc = ingest_document(run, approved_plan, f, config)
            assert isinstance(doc, FailedDocument)
            writer.apply_failed_document(conn, doc, normalizer=normalizer)

        # (b): claude_auto_memory doc, ownership resolved via slug forward match.
        for f in enumerate_source(auto_memory_plan).files:
            doc = ingest_document(run, auto_memory_plan, f, config)
            assert isinstance(doc, IngestedDocument)
            assert doc.ownership is not None and doc.ownership.status == "resolved"
            writer.apply_document(conn, doc, source_kind=auto_memory_plan.kind, normalizer=normalizer)

        # (c): the git repo discovered under the scan root.
        writer.update_repos(conn, run.repos, complete=True, seen_at="2026-01-01T00:00:00+00:00")
        writer.bump_generation(conn)

    return conn, run, config, slug, project_dir


def _translate_machine_identities(dump_dict, run, slug, project_dir):
    """Test-local "golden test" translation (spec 5.6's last paragraph): replaces every
    hash-based identity this fixture can produce with a logical, machine-independent form,
    so two machines' dumps become comparable. NOT part of the production API -- a real
    golden test would do exactly this ad hoc, per the identities its own fixture produces."""
    substitutions: list[tuple[str, str]] = []

    for repo_row in dump_dict["repos"]:
        token = f"<repo:{repo_row['scan_root_id']}:{repo_row['main_checkout_relative']}>"
        substitutions.append((repo_row["repo_identity"], token))

    scan_root_path = run.scan_root_paths["pg"]
    relative = project_dir.resolve().relative_to(scan_root_path).as_posix()
    dir_identity = directory_project_id(project_dir.resolve())
    substitutions.append((dir_identity, f"<dir:pg:{relative}>"))
    substitutions.append((slug, f"<slug_dir:pg:{relative}>"))

    def _apply(value):
        if isinstance(value, str):
            for old, new in substitutions:
                if old:
                    value = value.replace(old, new)
            return value
        if isinstance(value, list):
            return [_apply(v) for v in value]
        if isinstance(value, dict):
            return {k: _apply(v) for k, v in value.items()}
        return value

    return _apply(copy.deepcopy(dump_dict))


def test_canonical_dump_is_equivalent_across_machines_after_translating_hash_based_identities(tmp_path_factory, gitutil):
    # Regression (defect 5) + item D: two different tmp roots ("machines"), each with an
    # equivalent corpus covering a read error through a symlinked root, project-scoped
    # ownership_evidence via a slug forward match, and a discovered repo row. After
    # translating repo_identity/project_id hashes and the Claude slug to logical,
    # scan-root-relative identities (what a real golden test would do, spec 5.6's last
    # paragraph) and excluding ingest_fingerprint (only comparable on one machine), the
    # two dumps must be completely equal, and neither dump may contain either machine's
    # absolute tmp root anywhere.
    dir1 = tmp_path_factory.mktemp("machine1")
    dir2 = tmp_path_factory.mktemp("machine2")

    conn1, run1, config1, slug1, project_dir1 = _build_cross_machine_db(dir1, gitutil)
    conn2, run2, config2, slug2, project_dir2 = _build_cross_machine_db(dir2, gitutil)

    dump1 = dump.canonical_dump(conn1)
    dump2 = dump.canonical_dump(conn2)

    translated1 = _translate_machine_identities(dump1, run1, slug1, project_dir1)
    translated2 = _translate_machine_identities(dump2, run2, slug2, project_dir2)

    def _strip_fingerprint(d):
        for row in d["documents"]:
            row.pop("ingest_fingerprint", None)
        for row in d["ingest_errors"]:
            row.pop("ingest_fingerprint", None)
        return d

    assert _strip_fingerprint(translated1) == _strip_fingerprint(translated2)

    # The writer-time PathNormalizer must have stripped BOTH machines' absolute roots
    # (configured and canonical spelling) from everything actually written -- neither raw
    # dump may still contain either machine's tmp root, under any spelling.
    serialized = repr(dump1) + repr(dump2)
    for root_dir in (dir1, dir2):
        assert str(root_dir) not in serialized
        assert str(root_dir.resolve()) not in serialized

    conn1.close()
    conn2.close()
```

- [ ] **Step 2：執行測試確認失敗**

Run: `.venv/bin/pytest tests/store/test_dump.py -v`
Expected: 收集階段失敗：
```
ImportError: cannot import name 'dump' from 'agent_context.store' (.../src/agent_context/store/__init__.py)
```

- [ ] **Step 3：最小實作——建立 `src/agent_context/store/dump.py`（新檔案，完整內容）**

```python
"""canonical_dump(): a deterministic snapshot of the index's logical content (spec 5.6).
Equivalence tests (Task 10, Part B) compare a full rebuild's dump against an incremental
update's dump; they must be byte-for-byte equal regardless of insertion order, which is
why every table here is read in an explicit, stable sort order rather than relying on
SQLite's incidental row order.

`ingest_errors.message` and `documents.ownership_evidence` are NOT normalized here --
writer.apply_document()/apply_failed_document() already normalize them (via
pipeline.persisted_ownership()/PathNormalizer) BEFORE writing (spec 5.6's "寫入 DB 前"),
so this module just reads back whatever is stored.
"""
from __future__ import annotations

import sqlite3
from typing import Any

# Deliberately excludes (spec 5.6): time fields (indexed_at, first_seen, last_seen,
# reconcile timestamps), machine-specific fields (absolute canonical_path, common_dir,
# size, mtime_ns), and per-run fields (index_generation, last_clean_generation, chunk_pk).


def canonical_dump(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    dump: dict[str, list[dict[str, Any]]] = {}

    (schema_version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    dump["meta"] = [{"schema_version": schema_version}]

    dump["source_roots"] = [
        {"source_root_id": source_root_id, "kind": kind}
        for source_root_id, kind in conn.execute("SELECT source_root_id, kind FROM source_roots ORDER BY source_root_id")
    ]

    # Main checkout's logical identity (spec 5.6): "scan root id + relative path", not
    # the absolute common_dir -- the only machine-independent way to compare two repos
    # discovered on different machines (or the same machine at different times).
    dump["repos"] = [
        {"repo_identity": repo_identity, "status": status, "scan_root_id": scan_root_id, "main_checkout_relative": main_checkout_relative}
        for repo_identity, status, scan_root_id, main_checkout_relative in conn.execute(
            "SELECT repo_identity, status, scan_root_id, main_checkout_relative FROM repos ORDER BY repo_identity"
        )
    ]

    documents_columns = (
        "source_root_id", "relative_path", "source_kind", "content_hash", "ingest_fingerprint",
        "content_group_id", "project_id", "ownership_status", "ownership_evidence", "authority",
        "lifecycle", "scope", "configured_retrieval_policy", "effective_retrieval_policy",
        "metadata_basis", "memory_type", "doc_timestamp", "doc_timestamp_source", "title", "summary",
    )
    dump["documents"] = [
        dict(zip(documents_columns, row))
        for row in conn.execute(f"SELECT {', '.join(documents_columns)} FROM documents ORDER BY source_root_id, relative_path")
    ]

    chunks_columns = ("source_root_id", "relative_path", "ordinal", "heading_path", "text", "start_line", "end_line")
    dump["chunks"] = [
        dict(zip(chunks_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(chunks_columns)} FROM chunks ORDER BY source_root_id, relative_path, ordinal"
        )
    ]

    policy_columns = ("source_root_id", "relative_path", "rule_id", "reason", "evidence", "before", "after")
    dump["policy_adjustments"] = [
        dict(zip(policy_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(policy_columns)} FROM policy_adjustments ORDER BY source_root_id, relative_path, rule_id"
        )
    ]

    signal_columns = ("source_root_id", "relative_path", "signal", "value", "rule_version", "evidence", "effect")
    dump["derived_signals"] = [
        dict(zip(signal_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(signal_columns)} FROM derived_signals "
            "ORDER BY source_root_id, relative_path, signal, rule_version"
        )
    ]

    dump["ingest_errors"] = [
        {
            "source_root_id": source_root_id, "relative_path": relative_path, "error_kind": error_kind,
            "ingest_fingerprint": ingest_fingerprint, "message": message,
        }
        for source_root_id, relative_path, error_kind, message, ingest_fingerprint in conn.execute(
            "SELECT source_root_id, relative_path, error_kind, message, ingest_fingerprint "
            "FROM ingest_errors ORDER BY source_root_id, relative_path"
        )
    ]

    return dump
```

- [ ] **Step 4：執行測試確認通過**

Run: `.venv/bin/pytest tests/store/test_dump.py -v`
Expected: PASS（4 個測試：同一台機器、不同插入順序＋不同暫存目錄＋相隔時間建立的 DB，`canonical_dump()` 完全相等的等價性測試；排除時間／機器專屬欄位；documents 排序；以及涵蓋「經 symlink root 列舉後刪檔的真實讀檔錯誤」「claude_auto_memory 經 slug 正向比對命中目錄的 ownership_evidence」「discovered repo 列」三種情境、兩台不同 tmp 機器經 logical identity 轉換後完全相等、且兩邊 dump 都不含任一機器絕對 tmp root 的跨機器正規化回歸測試）。

- [ ] **Step 5：Commit**

```bash
git add src/agent_context/store/dump.py tests/store/test_dump.py
git commit -m "Add canonical_dump for rebuild-vs-incremental equivalence testing" -m "Excludes time fields, machine-specific fields and chunk_pk/generation counters per spec 5.6; every table is read back in an explicit sort order so dump output never depends on insertion order.

Fixes defect 5: message/ownership_evidence normalization moved from dump-read-time to writer-write-time (apply_document()/apply_failed_document() via pipeline.persisted_ownership()/PathNormalizer, Task 4) -- canonical_dump() now just reads back already-normalized values instead of doing its own ad hoc canonical_path substring replacement, which only ever covered a row's own canonical_path and left every other absolute path (ownership_evidence, scan-root-reached messages) leaking through."
```

Part A 驗收：Task 0–5 測試、Plan 1 全部測試不改即通過；兩個 Python 版本 `pytest -q -W error` 全綠。

---

## Part B（PR 2）

Part B 的每個 Task 都遵守同一個節奏：先寫會失敗的測試，執行並確認失敗；再放最小骨架（型別與進入點存在，但沒有行為），確認測試因為**行為缺陷**而失敗，而不是只因為「函式不存在」；最後才寫完整實作並確認通過。每個 code block 前的 HTML 註解（`write`／`replace-old`／`replace-new`／`run`／`exec`）是讓腳本能逐字重放本計畫的標記，閱讀時可忽略。測試指令一律在 repo 根目錄以 `PYTHONPATH=src` 執行，確保 import 的是工作樹內的 `agent_context`。


### Task 6：writer lock

**Files：**
- Create: `src/agent_context/store/lock.py`
- Test: `tests/store/test_lock.py`

**Interfaces：**

- Consumes：只用標準函式庫（`fcntl`、`errno`、`math`、`time`、`pathlib`），不依賴 Part A 的程式碼。
- Produces：`WriterLockBusy`、`InvalidLease`、`WriterLease`（`lock_path`、`ensure_active(expected_lock_path)`）、`WriterLock(lock_path, wait_seconds=0.0)`（context manager，進入時回傳 `WriterLease`；`wait_seconds` 必須是有限且不小於 0 的數，否則建構時 raise `ValueError`）。後續所有 `*_locked` 核心進入時呼叫 `lease.ensure_active(config.local.state_dir / "writer.lock")`。

**Interfaces（骨架原文）：**

```python
# store/lock.py
class WriterLockBusy(RuntimeError): ...
class InvalidLease(RuntimeError): ...
class WriterLease:                                   # 只能由 WriterLock 建立（建構函式需模組私有 sentinel）；持有實際 lock fd 與 active 狀態
    lock_path: Path
    def ensure_active(self, expected_lock_path: Path) -> None   # 已釋放、偽造、或 lock_path 不等於 expected → InvalidLease
class WriterLock:                                    # context manager → WriterLease；離開時釋放 flock 並把 lease 標為 inactive
    def __init__(self, lock_path: Path, wait_seconds: float = 0.0) -> None
```

lock 檔位於 `config.local.state_dir/writer.lock`。所有 `*_locked` 核心進入時呼叫 `lease.ensure_active(config.local.state_dir / "writer.lock")`。測試：真實 subprocess 持有鎖時父程序非阻塞取得 → `WriterLockBusy`、子程序結束後可取得；偽造 lease（未經 WriterLock）、路徑不符的 lease、context 結束後重用的 stale lease，傳入任一 locked core 都 raise `InvalidLease` 且不寫 DB。


**與骨架的差異：**

1. **「偽造、路徑不符、過期三種 lease 都 raise `InvalidLease` 且不寫 DB」中的「不寫 DB」拆到 Task 7–9 驗證。** `lock.py` 本身不碰任何資料庫，這個 Task 只能驗證三種 lease 都讓 `ensure_active()` raise；「傳入 locked core 後 DB 不變」的斷言放在 Task 7、8、9 各自的 `*_locked` 測試（forged／mismatched／stale 三種都在 Task 7，forged 在 Task 8、9）。
2. **`ensure_active()` 比骨架多一層「作用中 lease 登錄表」（`_ACTIVE_LEASES`）以物件身分比對。** 骨架要求建構函式需要模組私有 sentinel，但這只擋得住直接呼叫 `WriterLease(...)`；以 `object.__new__(WriterLease)` 再手動塞 `lock_path`／`_active` 的偽造物件會繞過建構函式，單靠旗標欄位無法識別。登錄表只在 `WriterLock.__enter__` 成功取得 flock 後登錄、`__exit__` 時移除，`ensure_active()` 要求 `self` 就是登錄表中該路徑的那個物件。簽名與骨架一致，屬實作補強。
3. **`WriterLock` 建構時驗證 `wait_seconds`。** 骨架只說「不得無限等待」，沒有規定型別檢查。`float` 型別本身接受 `nan` 與 `inf`：鎖競爭時，等待迴圈的 deadline 對 `inf` 永遠不會到、對 `nan` 的比較永遠為假，都會無限輪詢；負數則等同不等待但語意不明。因此負數、`nan`、`inf` 一律在建構時 raise `ValueError`，不留到進入競爭迴圈才出事。CLI 的 `--wait` 在 Task 11 於解析階段就擋下同樣的值。

- [ ] **Step 1：寫 `tests/store/test_lock.py`（新檔案，完整內容）**

涵蓋：真實 subprocess 持鎖時父程序非阻塞取得 → `WriterLockBusy`、子程序結束後可取得；`wait_seconds` 輪詢到對方釋放；偽造（繞過建構函式）、直接以假 sentinel 建構、路徑不符、context 結束後重用的 stale lease 都 raise `InvalidLease`；lock 檔的父目錄不存在時會建立；同一程序釋放後可再取得；`wait_seconds` 為負數、`nan`、`inf` 時建構即 raise `ValueError`（且不建立鎖檔）。

<!-- write: tests/store/test_lock.py -->
````python
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_context.store.lock import InvalidLease, WriterLease, WriterLock, WriterLockBusy

_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""


def _spawn_lock_holder(repo_src: Path, lock_path: Path, hold_seconds: float) -> subprocess.Popen:
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    full_env = os.environ.copy()
    full_env["PYTHONPATH"] = str(repo_src)
    proc = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), str(hold_seconds)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=full_env,
    )
    line = proc.stdout.readline()
    assert line.strip() == "locked", f"lock holder did not report ready: stdout={line!r} stderr={proc.stderr.read()!r}"
    return proc


def _reap(holder: subprocess.Popen) -> None:
    holder.wait(timeout=5)
    holder.stdout.close()
    holder.stderr.close()
    assert holder.returncode == 0


def _repo_src() -> Path:
    # tests/store/test_lock.py -> tests/store -> tests -> repo root -> src
    return Path(__file__).resolve().parent.parent.parent / "src"


def test_subprocess_holds_lock_then_parent_gets_lockbusy_then_succeeds_after_release(tmp_path):
    lock_path = tmp_path / "writer.lock"
    holder = _spawn_lock_holder(_repo_src(), lock_path, hold_seconds=1.5)
    try:
        with pytest.raises(WriterLockBusy):
            with WriterLock(lock_path, wait_seconds=0.0):
                pass
    finally:
        _reap(holder)

    # Subprocess has released the lock: a fresh non-blocking acquisition now succeeds.
    with WriterLock(lock_path, wait_seconds=0.0) as lease:
        assert lease.lock_path == lock_path


def test_wait_seconds_polls_until_subprocess_releases(tmp_path):
    lock_path = tmp_path / "writer.lock"
    holder = _spawn_lock_holder(_repo_src(), lock_path, hold_seconds=1.0)
    try:
        started = time.monotonic()
        with WriterLock(lock_path, wait_seconds=5.0) as lease:
            elapsed = time.monotonic() - started
            assert elapsed >= 0.9, "wrapper returned before the subprocess actually released the lock"
            assert lease.lock_path == lock_path
    finally:
        _reap(holder)


def test_ensure_active_rejects_forged_lease(tmp_path):
    lock_path = tmp_path / "writer.lock"
    forged = object.__new__(WriterLease)
    forged.lock_path = lock_path
    forged._active = True

    with pytest.raises(InvalidLease):
        forged.ensure_active(lock_path)


def test_writer_lease_constructor_rejects_a_hand_built_sentinel(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with pytest.raises(InvalidLease):
        WriterLease(lock_path, object())


def test_ensure_active_rejects_mismatched_lock_path(tmp_path):
    with WriterLock(tmp_path / "writer.lock") as lease:
        with pytest.raises(InvalidLease):
            lease.ensure_active(tmp_path / "other.lock")


def test_ensure_active_rejects_stale_lease_after_context_exit(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with WriterLock(lock_path) as lease:
        pass

    with pytest.raises(InvalidLease):
        lease.ensure_active(lock_path)


def test_lock_file_created_under_parent_directory_that_does_not_yet_exist(tmp_path):
    lock_path = tmp_path / "nested" / "state" / "writer.lock"
    with WriterLock(lock_path) as lease:
        assert lock_path.exists()
        assert lease.lock_path == lock_path


def test_second_acquisition_in_same_process_after_release_succeeds(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with WriterLock(lock_path) as lease1:
        assert lease1.lock_path == lock_path
    with WriterLock(lock_path) as lease2:
        assert lease2.lock_path == lock_path


@pytest.mark.parametrize("wait_seconds", [-1.0, float("nan"), float("inf")])
def test_wait_seconds_must_be_a_finite_non_negative_number(tmp_path, wait_seconds):
    # nan and inf would make the contention loop poll forever (its deadline never passes).
    lock_path = tmp_path / "writer.lock"

    with pytest.raises(ValueError, match="wait_seconds"):
        WriterLock(lock_path, wait_seconds=wait_seconds)

    assert not lock_path.exists()
````


- [ ] **Step 2：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["No module named 'agent_context.store.lock'"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_lock.py
````

Expected: FAIL（collection error）：

```text
ModuleNotFoundError: No module named 'agent_context.store.lock'
```

- [ ] **Step 3：放最小骨架 `src/agent_context/store/lock.py`（型別與介面存在，沒有任何鎖定或檢查行為）**

<!-- write: src/agent_context/store/lock.py -->
````python
"""Writer lock -- skeleton only: the types exist, but nothing locks and nothing validates."""
from __future__ import annotations

from pathlib import Path


class WriterLockBusy(RuntimeError):
    pass


class InvalidLease(RuntimeError):
    pass


class WriterLease:
    def __init__(self, lock_path: Path, _sentinel: object = None) -> None:
        self.lock_path = lock_path

    def ensure_active(self, expected_lock_path: Path) -> None:
        return None


class WriterLock:
    def __init__(self, lock_path: Path, wait_seconds: float = 0.0) -> None:
        self._lock_path = lock_path

    def __enter__(self) -> WriterLease:
        return WriterLease(self._lock_path)

    def __exit__(self, exc_type, exc, tb) -> None:
        return None
````


- [ ] **Step 4：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["10 failed", "Failed: DID NOT RAISE WriterLockBusy"], "key": "t6_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_lock.py
````

Expected: 11 個測試中 10 個 FAIL、1 個 PASS（「同一程序釋放後可再取得」在骨架上本來就成立）。骨架不鎖也不檢查，所以鎖競爭、wait 輪詢、lock 檔建立、四種 lease 檢查與三種非法 `wait_seconds` 都因行為缺陷而失敗（不是因為模組不存在）：

```text
FAILED tests/store/test_lock.py::test_subprocess_holds_lock_then_parent_gets_lockbusy_then_succeeds_after_release
FAILED tests/store/test_lock.py::test_wait_seconds_polls_until_subprocess_releases
FAILED tests/store/test_lock.py::test_ensure_active_rejects_forged_lease - Fa...
FAILED tests/store/test_lock.py::test_writer_lease_constructor_rejects_a_hand_built_sentinel
FAILED tests/store/test_lock.py::test_ensure_active_rejects_mismatched_lock_path
...（其餘 5 行略）

E           Failed: DID NOT RAISE WriterLockBusy
E               AssertionError: wrapper returned before the subprocess actually released the lock
E               assert <elapsed> >= 0.9
E       Failed: DID NOT RAISE InvalidLease
10 failed, 1 passed
```

- [ ] **Step 5：完整實作——取代 `src/agent_context/store/lock.py` 全部內容**

<!-- write: src/agent_context/store/lock.py -->
````python
"""Writer lock (Part B): a single cooperative lock over
config.local.state_dir/writer.lock, taken via fcntl.flock (spec 6.3's single-writer
discipline). Every `*_locked` core function (Task 7-9) requires the caller to already
hold a WriterLease for this exact path; only the public wrapper acquires the lock
itself, so Plan 2b can wrap marker/request claiming and status updates in the SAME
lease instead of taking the lock twice.
"""
from __future__ import annotations

import errno
import fcntl
import math
import time
from pathlib import Path


class WriterLockBusy(RuntimeError):
    """Raised by WriterLock.__enter__ when the lock could not be acquired within
    wait_seconds. wait_seconds=0.0 (the default) is a single non-blocking attempt --
    callers must never wait unbounded (Global Constraints)."""


class InvalidLease(RuntimeError):
    """Raised by WriterLease.ensure_active() when the lease is not a live, active
    lease for the expected lock path: forged (not built by WriterLock), built for a
    different lock_path, or already released (stale)."""


_LEASE_SENTINEL = object()
"""Module-private: WriterLease.__init__ requires this exact object, so a lease built
by calling WriterLease(...) directly (without going through WriterLock) can never
pass construction. A forged lease that instead bypasses __init__ entirely (e.g.
object.__new__(WriterLease), then setting lock_path/_active by hand) is caught by
_ACTIVE_LEASES below instead -- identity, not field values, is what ensure_active()
ultimately trusts."""

_ACTIVE_LEASES: dict[str, "WriterLease"] = {}
"""lock_path (resolved to a string) -> the single WriterLease object WriterLock
currently considers live for that path. ensure_active() requires `self` to BE that
exact object (identity, not equality) -- a forged lease is a different Python object
even if every field is copied, and a stale lease's entry has already been removed by
WriterLock.__exit__."""


def _registry_key(lock_path: Path) -> str:
    return str(lock_path.resolve())


class WriterLease:
    """Proof of holding config.local.state_dir/writer.lock. Only
    WriterLock.__enter__ constructs a valid one."""

    def __init__(self, lock_path: Path, _sentinel: object) -> None:
        if _sentinel is not _LEASE_SENTINEL:
            raise InvalidLease("WriterLease must be constructed by WriterLock, not directly")
        self.lock_path = lock_path
        self._active = True

    def ensure_active(self, expected_lock_path: Path) -> None:
        if not self._active:
            raise InvalidLease(f"writer lease for {self.lock_path} is no longer active (released)")
        if self.lock_path != expected_lock_path:
            raise InvalidLease(f"writer lease is for {self.lock_path!r}, expected {expected_lock_path!r}")
        if _ACTIVE_LEASES.get(_registry_key(expected_lock_path)) is not self:
            raise InvalidLease(f"writer lease for {self.lock_path} is not the currently held lease (forged or stale)")

    def _deactivate(self) -> None:
        self._active = False


class WriterLock:
    """Context manager: `with WriterLock(lock_path) as lease:` takes an exclusive
    fcntl.flock on lock_path (created if missing) and yields a WriterLease.
    wait_seconds=0.0 is a single non-blocking attempt -> WriterLockBusy immediately
    on contention; wait_seconds>0 polls up to that many seconds before giving up."""

    _POLL_INTERVAL_SECONDS = 0.05

    def __init__(self, lock_path: Path, wait_seconds: float = 0.0) -> None:
        if not math.isfinite(wait_seconds) or wait_seconds < 0:
            raise ValueError(f"wait_seconds must be a finite number >= 0, got {wait_seconds!r}")
        self._lock_path = lock_path
        self._wait_seconds = wait_seconds
        self._fh = None
        self._lease: WriterLease | None = None

    def __enter__(self) -> WriterLease:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._lock_path, "a+")
        deadline = time.monotonic() + self._wait_seconds
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    fh.close()
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fh.close()
                    raise WriterLockBusy(f"writer lock busy: {self._lock_path}") from exc
                time.sleep(min(self._POLL_INTERVAL_SECONDS, remaining))
        self._fh = fh
        self._lease = WriterLease(self._lock_path, _LEASE_SENTINEL)
        _ACTIVE_LEASES[_registry_key(self._lock_path)] = self._lease
        return self._lease

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self._fh is not None
        assert self._lease is not None
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            key = _registry_key(self._lock_path)
            if _ACTIVE_LEASES.get(key) is self._lease:
                del _ACTIVE_LEASES[key]
            self._lease._deactivate()
````


- [ ] **Step 6：執行測試確認通過**

<!-- run: {"expect": "pass", "contains": ["11 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_lock.py
````

Expected: PASS（`11 passed`）。

- [ ] **Step 7：Commit**

<!-- exec -->
````bash
git add src/agent_context/store/lock.py tests/store/test_lock.py
git commit -q -m "Add writer lock and lease" -m "Cooperative flock single-writer lock. WriterLease.ensure_active() rejects forged, mismatched and released leases so every locked core can trust that its caller really holds the lock. wait_seconds must be finite and non-negative."
````

<!-- verify-task: 6 -->


---

### Task 7：`rebuild`

**Files：**
- Modify: `src/agent_context/pipeline.py`（新增 `DuplicateSourceRootIdError`、`check_unique_source_root_ids`，`plan_run` return 前強制檢查）
- Modify: `src/agent_context/inventory.py`（改為 import pipeline 的例外與檢查函式）
- Modify: `src/agent_context/cli.py`（`DuplicateSourceRootIdError` 的 import 來源改為 pipeline）
- Modify: `src/agent_context/store/schema.py`（`_read_schema_version` 只把整數視為可讀的版本，並把 `sqlite3.DatabaseError`（不是 SQLite 的檔案、毀損映像）也當作無法讀取）
- Modify: `tests/test_pipeline.py`（只新增測試，既有斷言不變）
- Create: `src/agent_context/store/sync.py`
- Test: `tests/store/test_sync_rebuild.py`

**Interfaces：**

- Consumes（Part A 實際名稱與簽名）：`pipeline.plan_run(config) -> PlannedRun`、`pipeline.enumerate_source(plan) -> EnumerationResult`、`pipeline.ingest_document(run, plan, f, config) -> IngestedDocument | FailedDocument`、`pipeline.path_normalizer(run, config) -> PathNormalizer`；`schema.create_temp_database(target) -> TempDatabase`、`schema.publish_temp_database(temp, target)`、`schema.discard_temp_database(temp) -> bool`、`schema.open_writer(db_path, *, allow_older_for_rebuild=False)`、`schema.open_reader(db_path)`、`schema.create_schema`／`drop_all`／`drop_fts_triggers`／`create_fts_triggers`／`read_meta`、`schema.SCHEMA_VERSION`、`schema.SchemaMismatchError`；`writer.transaction`、`writer.apply_document(conn, doc, *, source_kind, normalizer)`、`writer.apply_failed_document(conn, failed, *, normalizer)`、`writer.update_repos`、`writer.upsert_source_root`、`writer.bump_generation`、`writer.set_meta`；Task 6 的 `WriterLock`／`WriterLease`／`WriterLockBusy`。
- Produces：`RunOutcome`、`ReasonCode`、`RunResult`（比骨架多一個 `processed` 欄位，見差異第 7 點）、`rebuild_locked(config, lease)`、`rebuild(config, *, wait_seconds=0.0)`；`pipeline.DuplicateSourceRootIdError`、`pipeline.check_unique_source_root_ids(ids)`（從 `inventory` 移入，`inventory` 仍可用同名 import）。

**Interfaces（骨架原文）：**

```python
# store/sync.py
RunOutcome = Literal["succeeded", "completed_with_errors", "partial", "failed", "deferred"]
ReasonCode = Literal["no_index", "schema_mismatch", "schema_newer", "lock_busy", "incomplete_run",
                     "config_error", "identity_collision", "transaction_failed"]
@dataclass(frozen=True)
class RunResult:
    outcome: RunOutcome; reason_code: ReasonCode | None
    documents_written: int; documents_deleted: int; ingest_errors: int
    failed_sources: tuple[str, ...]; clean: bool
    index_generation: int | None; message: str | None
def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult
def rebuild(config: AppConfig, *, wait_seconds: float = 0.0) -> RunResult
```

Part B 共通寫入規則（Task 7–9）：每次執行以 `pipeline.path_normalizer(run, config)` 建立**一個** `PathNormalizer`，傳給所有 `writer.apply_document(conn, doc, *, source_kind, normalizer)`／`apply_failed_document(conn, failed, *, normalizer)` 呼叫（Part A Task 4 的實際簽名）；sync 層不得自行正規化或序列化 ownership 欄位與錯誤訊息。首次建置一律走 Part A 的 `schema.create_temp_database(db_path)` → 寫入 → checkpoint、關閉連線 → `schema.publish_temp_database(temp, db_path)`；任何失敗（含不乾淨執行的 abort、`publish` 因正式路徑已存在拋 `FileExistsError`）都呼叫 `schema.discard_temp_database(temp)` 清理。整段在持有 writer lease 時進行（spec 5.5 的合作式競爭邊界）；不得用 `open_writer()` 建檔，也不得用 rename 覆蓋正式路徑。

Part B 共通規劃規則（Task 7–9）：
- 一律以 `pipeline.plan_run(config)` 取得完整規劃（含 discovery 與 slug index），fingerprint 只能由 `agent_context.fingerprint.fingerprint_for` 計算（pipeline 會 import 它）。`index --paths` 也不例外：不得使用部分 slug index、不完整輸入的快取、跨執行或持久化的快取，或簡化的 fingerprint，否則它與 reconcile 算出的 fingerprint 會不同，破壞等價性。量測之前不做任何最佳化；量測並經 profiling 確認瓶頸後，才可依前置文件第 5 項評估 invocation-local 快取。實際成本由 Task 11 量測，是否訂門檻待量測後由 owner 決定。
- 執行位置（spec 6.2）：完整 `plan_run` 只能在取得 writer lock 之後、於 `*_locked` 核心內執行。spec 6.2 第 2–3 步（hook 的輕量路徑對應、建立 dirty marker）與第 4 步（no-index／schema request、wake）屬於 Plan 2b／Plan 4，不得呼叫 `plan_run`。Part 2a 的 public wrapper 一律是：唯讀 preflight → 取得 lock → locked core（在核心內 `plan_run`）。Plan 2b 需要確保 `plan_run` 執行期間（真實資料約 40 秒）worker heartbeat 持續更新，避免被觀察成 `stale_worker`（spec 6.7），這一點列為 Plan 2b 的待辦，不在本計畫實作。
- 身分唯一性：`plan_run` 在 return 前強制檢查所有 `SourcePlan.source_root_id` 唯一，重複時拋出 `DuplicateSourceRootIdError`。這個例外類別與泛用的 id 檢查（輸入為 id 序列）都移到 `pipeline`；`inventory` 改為 import 同一個例外與檢查函式，並同步更新 CLI 的 import 與既有的 exit 3 測試（斷言不變）。`RepoIdentityCollisionError` 會在 `plan_run` 建構過程中先拋出。sync 與 CLI 邊界把這兩種例外都映射成 outcome failed、reason `identity_collision`（CLI exit 3），並且不做任何 DB mutation。Plan 2b 已建立的 marker、request、status 依它自己的失敗協定處理，本計畫不刪除它們。
- `source_roots` manifest：只有「本次實際列舉過」的 source 才以 `upsert_source_root` 更新 `last_enum_status`／`last_enum_at`。rebuild 與 full reconcile 更新所有實際列舉的 source；partial reconcile 只更新被選取且實際列舉的 source；`index --paths` 只更新為了處理目標路徑而實際列舉的 source，沒有列舉就不寫 status。其餘 row 保留原值。只有 `can_remove_vanished`（Task 8）或 rebuild 的乾淨路徑可以移除已不在規劃中的 row。

流程依 spec 5.5：不開交易先完成規劃、列舉、ingest。**DB 已存在**時，只要執行不乾淨（任何必要 root 列舉錯誤、scan-root error、ambiguous／git_error repo、slug index error）就 abort（outcome failed、reason `incomplete_run`、DB 不變），不發布缺資料的新索引。**DB 不存在**時：同樣要求乾淨執行，不乾淨就 abort（outcome failed、reason `incomplete_run`），刪除暫存 DB、不留下正式檔；乾淨時依上述流程建立暫存 DB、寫入、checkpoint、關閉後以 `publish_temp_database` 不覆蓋地發布。乾淨但有單一文件 ingest error 時可發布為 `completed_with_errors`，並依 spec 5.7 設定 `last_clean_generation`。首次建置過程失敗則以 `discard_temp_database` 刪除暫存檔（只刪身分相符的自己的檔案）。DB 已存在的成功路徑：單一 `BEGIN IMMEDIATE`：`drop_fts_triggers` → 清空 → 寫入 → FTS `'rebuild'` → `create_fts_triggers` → `update_repos(complete=True)` → 遞增 generation → 設 `last_clean_generation` → 更新 `meta.last_reconcile_*`；checkpoint best effort。較舊 schema：`open_writer(allow_older_for_rebuild=True)` 後在同一交易 `drop_all` + `create_schema`；較新 schema：outcome failed、reason `schema_newer`，DB 不動。

rebuild 的 meta 規則（spec 5.7）：成功時更新 `meta.last_reconcile_started_at`／`last_reconcile_completed_at`／`last_reconcile_status`（這些更新不遞增 `index_generation`），並把 `last_clean_generation` 設為新的 `index_generation`。


**與骨架的差異：**

1. **不乾淨執行在建立暫存 DB 之前就中止。** 骨架寫「不乾淨就 abort……刪除暫存 DB、不留下正式檔」。實作把「乾淨與否」的判斷放在任何 DB 操作之前（規劃、列舉、ingest 都不開交易，結果已在手上），所以不乾淨時根本不會建立暫存檔，沒有東西需要刪除。最終狀態相同（沒有正式檔、沒有暫存檔），測試以 `not db_path.exists()` 與「state 目錄下沒有 `.build-` 暫存檔」驗證。寫入階段（`apply_*`）中途失敗時才會走 `discard_temp_database`，同樣有測試。
2. **`rebuild` 回傳的 `documents_deleted` 固定為 0。** rebuild 是整庫清空重寫，不是逐筆刪除；`documents_deleted` 的語意保留給 reconcile 與 `index --paths` 的逐筆刪除。
3. **`ReasonCode` 的 `config_error` 不由 rebuild 產生。** 呼叫端傳入的是已載入的 `AppConfig`，載入錯誤由 CLI 以 `ConfigError`（exit 2）處理。`config_error` 在 Task 8 用於「`--source` 指向不存在的 source」。
4. **checkpoint 的 best-effort 分支沒有獨立測試。** `PRAGMA wal_checkpoint(PASSIVE)` 在實務上幾乎不拋 `OperationalError`，無法穩定重現；骨架也未點名此項。程式碼保留 `try/except sqlite3.OperationalError`，只是沒有測試涵蓋。
5. **較舊 schema 的恢復會讓 `meta.created_at` 重設，這是可接受的語意。** 骨架要求「同一交易 `drop_all` + `create_schema`」，`create_schema` 會重建 `meta` 並寫入新的 `created_at`。審查結論：spec 沒有要求保留它（5.4 只規定只有 indexer 能 migration，5.5 步驟 4 只要求重建必要 schema 並更新 `schema_version`）；`created_at` 不參與 `canonical_dump`（dump 只取 `meta.schema_version`），也沒有任何流程讀它。因此不特別保存舊值，也不為此增加程式碼。
6. **判斷「較舊 schema」只讀 `meta.schema_version`。** 骨架沒有指定讀取方式。真正的舊版 `meta` 不一定有現行的其他欄位，`schema.read_meta()` 會 SELECT 全部欄位，對這類 DB 會在進入 `drop_all`／`create_schema` 之前就拋 `OperationalError`；rebuild 的存在目的正是恢復這類 DB，所以只以 `SELECT schema_version FROM meta` 判斷。
7. **`RunResult` 比骨架多一個 `processed` 欄位**（`tuple[tuple[str, str], ...]`，預設為空 tuple）。依 spec 6.6 的 incremental 結果分類與審查結論（incremental 只依認領的目標文件判定，並以正向的「已處理」清單決定刪除哪些 marker），`index_paths` 必須列出確定處理完成的 `(source_root_id, relative_path)`（見 Task 9）。這個欄位只對 `index_paths` 有意義：`rebuild` 與 `reconcile` 不逐一認領 marker，一律回傳空 tuple，Plan 2b 也只在 incremental 使用它。欄位有預設值，所以既有的建構式與測試不受影響，CLI 的 JSON 輸出（`dataclasses.asdict`）自然包含它。
8. **`schema_newer` 只用於「版本可讀且大於現行版本」。** 骨架寫「較新 schema：`schema_newer`」，沒有規定無法判斷版本時如何回報。`meta` 缺少 `schema_version` 欄位、沒有任何一列、值不是整數，或整個是 key／value 結構，都無法證明那是較新的版本，也無法證明它是本程式的資料庫。選擇：fail closed，回報 `failed`／`schema_mismatch`，DB 完全不動，不嘗試 drop／recreate（呼叫端若確定那個檔案可丟棄，必須自己刪除）；reconcile 與 `index --paths` 對同一種資料庫本來就回報 `deferred`／`schema_mismatch`。為了讓「值不是整數」也走這條路，`schema._read_schema_version` 不再 `int()` 強轉（SQLite 欄位是動態型別，文字 `'abc'` 會讓強轉拋出 `ValueError`，浮點數 `1.5` 會被靜默截成 `1`），改成只接受整數（排除 `bool`），其餘回傳 `None`；這是 Part A 檔案的修改，只改這個函式。
9. **無法讀取、或不屬於我們的檔案，一律回報受控的 `schema_mismatch`，並要求人工確認後移除（Round 4 審查結論）。** 審查者在 `8464dd0` 實測：`index.db` 是任意非 SQLite 的 bytes 時，rebuild、reconcile、index 三者都直接拋出 `sqlite3.DatabaseError: file is not a database`，因為 `_read_schema_version` 只接住 `OperationalError`；空檔與沒有 `meta` 表的外來 SQLite（journal 為 DELETE）在 rebuild 與 reconcile 是正確的，`index` 卻因為 `open_reader` 先檢查 journal mode 而拋出 `RuntimeError`（修正見 Task 9 差異第 6 點）。這個 Task 的修正：`_read_schema_version` 改為接住 `sqlite3.DatabaseError`（`OperationalError` 的父類別，涵蓋「file is not a database」與毀損映像），這些檔案一律得到 `SchemaMismatchError(found=None)`；rebuild 回報 `failed`／`schema_mismatch`，reconcile 與 incremental 回報 `deferred`／`schema_mismatch`（Task 8、9）；有效但版本較新的 DB 仍回報 `schema_newer`。檔案位元組不會被改寫：版本是在任何 `PRAGMA journal_mode=WAL` 之前以唯讀的 `SELECT` 讀取，`-wal`／`-shm`／`-journal` 也不會出現。外來的 WAL 模式 SQLite 也一樣：`open_writer` 的讀寫連線是該檔案的最後一個連線，關閉時 SQLite 會移除自己建立的 `-wal`／`-shm`，主檔位元組不變，測試以 `foreign_wal_sqlite_without_meta` 固定這一點。只有唯讀的 `open_reader` 沒有這個性質（見 Task 9 差異第 6 點）。版本無法讀取時，`message` 寫出 DB 的絕對路徑，並說明「無法確認是本工具建立的索引；確認後請手動移除這個檔案再執行 rebuild」。工具無法判斷那個檔案是不是本來就屬於我們，所以不自動刪除或覆蓋（`_unreadable_index_message`，Task 8、9 的 `deferred` 結果共用）。

#### 7.1　`DuplicateSourceRootIdError` 與唯一性檢查移到 pipeline

骨架規定：`plan_run` 在 return 前強制檢查所有 `SourcePlan.source_root_id` 唯一，例外類別與泛用的 id 檢查移到 `pipeline`，`inventory` 與 CLI 改 import 同一份。既有的 `tests/test_inventory.py`（用 monkeypatch `pipeline.scan_root_error_source_root_id` 製造重複 id）與 `tests/test_cli.py`（exit 3）斷言**完全不變**——`inventory` 重新 import 同一個例外類別，所以 `inventory_module.DuplicateSourceRootIdError` 仍然解析得到。

- [ ] **Step 1：在 `tests/test_pipeline.py` 新增失敗測試**

兩處修改：import 區塊加入 `DuplicateSourceRootIdError`／`check_unique_source_root_ids`；在第一個測試之後加入兩個新測試（既有測試一個字都不動）。

**找到（1/2）：**

<!-- replace-old: tests/test_pipeline.py -->
````python
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    SourcePlan,
````

**改成（1/2）：**

<!-- replace-new: tests/test_pipeline.py -->
````python
    DuplicateSourceRootIdError,
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    SourcePlan,
    check_unique_source_root_ids,
````


**找到（2/2）：**

<!-- replace-old: tests/test_pipeline.py -->
````python
    assert run.ownership_complete is True
````

**改成（2/2）：**

<!-- replace-new: tests/test_pipeline.py -->
````python
    assert run.ownership_complete is True


def test_plan_run_raises_duplicate_source_root_id_error_for_colliding_static_roots(tmp_path):
    # Part B Task 7: plan_run() must reject a duplicate source_root_id BEFORE returning a
    # PlannedRun -- every downstream consumer (inventory, rebuild/reconcile/index --paths)
    # relies on (source_root_id, relative_path) being a unique document identity (spec 5.1);
    # two SourcePlan rows sharing an id would make every document identity derived from them
    # ambiguous.
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])

    with pytest.raises(DuplicateSourceRootIdError) as excinfo:
        plan_run(config)

    assert excinfo.value.duplicate_ids == ["dup"]


def test_check_unique_source_root_ids_is_the_generic_id_check_pipeline_and_inventory_share(tmp_path):
    check_unique_source_root_ids(["a", "b", "c"])  # no error on distinct ids

    with pytest.raises(DuplicateSourceRootIdError) as excinfo:
        check_unique_source_root_ids(["a", "b", "a", "c", "b"])

    assert excinfo.value.duplicate_ids == ["a", "b"]
````


- [ ] **Step 2：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["cannot import name 'DuplicateSourceRootIdError'"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_pipeline.py
````

Expected: FAIL（collection error）：

```text
ImportError: cannot import name 'DuplicateSourceRootIdError' from 'agent_context.pipeline'
```

- [ ] **Step 3：最小骨架——只新增例外類別與檢查函式，`plan_run` 還不呼叫它**

**找到（1/2）：**

<!-- replace-old: src/agent_context/pipeline.py -->
````python
from collections.abc import Mapping, Sequence
````

**改成（1/2）：**

<!-- replace-new: src/agent_context/pipeline.py -->
````python
from collections.abc import Iterable, Mapping, Sequence
````


**找到（2/2）：**

<!-- replace-old: src/agent_context/pipeline.py -->
````python
from agent_context.ownership.slug import SlugIndexError, build_slug_index, canonical_path
````

**改成（2/2）：**

<!-- replace-new: src/agent_context/pipeline.py -->
````python
from agent_context.ownership.slug import SlugIndexError, build_slug_index, canonical_path


class DuplicateSourceRootIdError(RuntimeError):
    """Raised by plan_run() when two SourcePlan rows would share one source_root_id, and
    by inventory.run_inventory() (via check_unique_source_root_ids(), defense in depth) if
    its own report rows ever did -- moved here from inventory (Part B Task 7) because
    rebuild/reconcile/index --paths rely on the same invariant: every (source_root_id,
    relative_path) pair is a unique document identity (spec 5.1), so two SourcePlan rows
    sharing an id would make every document identity derived from them ambiguous."""

    def __init__(self, duplicate_ids: list[str]) -> None:
        self.duplicate_ids = duplicate_ids
        super().__init__(f"duplicate source_root_id(s): {duplicate_ids}")


def check_unique_source_root_ids(source_root_ids: Iterable[str]) -> None:
    """Generic id-uniqueness check shared by plan_run() (over SourcePlan.source_root_id)
    and inventory.run_inventory() (over SourceInventory.source_root_id) -- one rule, used
    by both layers, instead of each maintaining its own copy."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source_root_id in source_root_ids:
        if source_root_id in seen:
            duplicates.add(source_root_id)
        seen.add(source_root_id)
    if duplicates:
        raise DuplicateSourceRootIdError(sorted(duplicates))
````


- [ ] **Step 4：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["1 failed", "Failed: DID NOT RAISE DuplicateSourceRootIdError"], "key": "t7_pipe_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_pipeline.py
````

Expected: 只有「`plan_run` 對重複 id 要 raise」這一個測試 FAIL——`check_unique_source_root_ids` 本身已可用（它的測試通過），但 `plan_run` 還沒呼叫它：

```text
FAILED tests/test_pipeline.py::test_plan_run_raises_duplicate_source_root_id_error_for_colliding_static_roots

E       Failed: DID NOT RAISE DuplicateSourceRootIdError
1 failed, 17 passed
```

- [ ] **Step 5：讓 `plan_run` 呼叫檢查，並把 inventory／CLI 改成 import pipeline 的同一份**

**找到：**

<!-- replace-old: src/agent_context/pipeline.py -->
````python

    return PlannedRun(
````

**改成：**

<!-- replace-new: src/agent_context/pipeline.py -->
````python

    check_unique_source_root_ids(s.source_root_id for s in sources)
    return PlannedRun(
````


**找到（1/5）：**

<!-- replace-old: src/agent_context/inventory.py -->
````python
from collections.abc import Iterable, Mapping
````

**改成（1/5）：**

<!-- replace-new: src/agent_context/inventory.py -->
````python
from collections.abc import Mapping
````


**找到（2/5）：**

<!-- replace-old: src/agent_context/inventory.py -->
````python
from agent_context.pipeline import FailedDocument, PlannedRun, SourcePlan, enumerate_source, ingest_snapshot, plan_run
````

**改成（2/5）：**

<!-- replace-new: src/agent_context/inventory.py -->
````python
from agent_context.pipeline import (
    DuplicateSourceRootIdError,
    FailedDocument,
    PlannedRun,
    SourcePlan,
    check_unique_source_root_ids,
    enumerate_source,
    ingest_snapshot,
    plan_run,
)
````


**找到（3/5）：**

<!-- replace-old: src/agent_context/inventory.py -->
````python
    occurrence_count: int


class DuplicateSourceRootIdError(RuntimeError):
    """Raised by run_inventory() when two report rows share one source_root_id (wave 4 W1
    defense in depth). The id families are disjoint by construction (see
    discovery.repo_source_root_id()), so this firing means an internal invariant broke;
    the inventory fails loudly instead of returning a report whose rows -- and every
    (source_root_id, relative_path) document identity derived from them -- are ambiguous."""

    def __init__(self, duplicate_ids: list[str]) -> None:
        self.duplicate_ids = duplicate_ids
        super().__init__(f"duplicate source_root_id(s) in inventory report: {duplicate_ids}")
````

**改成（3/5）：**

<!-- replace-new: src/agent_context/inventory.py -->
````python
    occurrence_count: int
````


**找到（4/5）：**

<!-- replace-old: src/agent_context/inventory.py -->
````python

def _check_unique_source_root_ids(sources: Iterable[SourceInventory]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source in sources:
        if source.source_root_id in seen:
            duplicates.add(source.source_root_id)
        seen.add(source.source_root_id)
    if duplicates:
        raise DuplicateSourceRootIdError(sorted(duplicates))


````

**改成（4/5）：**

<!-- replace-new: src/agent_context/inventory.py -->
````python

````


**找到（5/5）：**

<!-- replace-old: src/agent_context/inventory.py -->
````python
    _check_unique_source_root_ids(sources)
````

**改成（5/5）：**

<!-- replace-new: src/agent_context/inventory.py -->
````python
    check_unique_source_root_ids(s.source_root_id for s in sources)
````


**找到：**

<!-- replace-old: src/agent_context/cli.py -->
````python
    from agent_context.inventory import DuplicateSourceRootIdError
````

**改成：**

<!-- replace-new: src/agent_context/cli.py -->
````python
    from agent_context.pipeline import DuplicateSourceRootIdError
````


- [ ] **Step 6：執行測試確認通過（含既有的 inventory／CLI 測試，斷言未改）**

<!-- run: {"expect": "pass", "contains": ["passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/test_pipeline.py tests/test_inventory.py tests/test_cli.py
````

Expected: PASS。

#### 7.2　`rebuild_locked`／`rebuild`

**設計摘要（實作以此為準）：**

- 規劃、列舉、ingest 全部在不開交易的情況下完成（spec 5.5 第 2 步）；之後才依「DB 是否存在」分流。
- 乾淨與否：`discovery_complete` 與 `ownership_complete` 為真，且每個 source 的 `EnumerationResult.error is None`。`enumerate_source` 已把「必要但不存在的 root」「ambiguous／git_error repo」「scan root 錯誤」都回報為 `error`（只有「`required=False` 且不存在」是 `optional_missing=True`、`error=None`），所以只檢查 `.error` 就涵蓋所有 `planned_error`。
- 寫入共用 `_rewrite_all`：`drop_fts_triggers` → 清空 → 寫入 → FTS `'rebuild'` → `create_fts_triggers` → `update_repos(complete=True)` → `upsert_source_root` → `bump_generation` → `last_clean_generation`／`last_reconcile_*`。已存在的 DB 在 `open_writer(allow_older_for_rebuild=True)` 取得的連線上單一 `BEGIN IMMEDIATE` 完成；較舊 schema（只讀 `schema_version` 判斷，見差異第 6 點）先 `drop_all` + `create_schema`；較新 schema 與無法讀取版本的 schema 都由 `open_writer` 擋下，DB 不動：版本可讀且大於現行版本才回報 `schema_newer`，其餘（缺欄位、缺列、值不是整數、`meta` 為不同結構）回報 `schema_mismatch`（見差異第 8 點）。首次建置走 `create_temp_database` → 寫入 → `wal_checkpoint(TRUNCATE)`、關閉 → `publish_temp_database`，任何失敗都 `discard_temp_database`。
- 重複 `source_root_id` 與 `RepoIdentityCollisionError` 在 `plan_run` 內拋出，這裡映射成 `failed`／`identity_collision`，不碰 DB。
- 開啟既有 DB 時，任意非 SQLite 的 bytes、空檔、沒有 `meta` 表的外來 SQLite（journal 為 DELETE 或 WAL）都是 `SchemaMismatchError(found=None)`：回報 `failed`／`schema_mismatch`，`message` 含 DB 的絕對路徑與人工移除的指示，檔案位元組不變（差異第 9 點）。
- 寫入交易的任何例外都映射成 `failed`／`transaction_failed`。既有 DB 的整個重建在單一交易內，失敗時完整 rollback，回報 DB 當下的 `index_generation`（`_current_generation`；讀不到時為 `None`，例如舊版 `meta` 根本沒有這個欄位）；首次建置失敗則丟棄暫存 DB。

- [ ] **Step 7：寫 `tests/store/test_sync_rebuild.py`（新檔案，完整內容）**

涵蓋骨架點名的全部情境：首次建置、不乾淨時不發布且無正式檔、只有單一文件錯誤時發布為 `completed_with_errors` 並設 `last_clean_generation`、首次建置寫入失敗時清掉暫存 DB、既有 DB 重建遞增 generation、既有 DB 遇不乾淨執行時 DB 不變、較舊 schema 經 rebuild 恢復（含只有 `schema_version`、`created_at` 兩欄且舊版 `documents` 結構不同的真正舊版 `meta`）、既有 DB 與舊版 `meta` 的寫入交易失敗時 rollback 並回報 `failed`／`transaction_failed`、不乾淨的 scan root（沒有任何 source 引用的壞 scan root、slug index 錯誤）讓 rebuild 以 `incomplete_run` 中止、較新 schema fail closed 且 DB 不動、版本無法讀取（`meta` 為 key／value 結構、`schema_version` 不是數字、`meta` 沒有任何一列）時回報 `failed`／`schema_mismatch`（不是 `schema_newer`）且 DB 不動、任意 bytes、空檔、沒有 `meta` 表的外來 SQLite（journal 為 DELETE 與 WAL 各一）四種檔案都回報受控的 `failed`／`schema_mismatch`，`message` 含 DB 的絕對路徑與人工移除再 rebuild 的指示，檔案位元組（含 `-wal`／`-shm`／`-journal` 是否存在）不變、偽造／路徑不符／過期三種 lease 傳入 `rebuild_locked` 都 `InvalidLease` 且不建 DB、以真實 subprocess 持鎖時 `rebuild()` 回報 `deferred`／`lock_busy`、重複 `source_root_id` 與 `RepoIdentityCollisionError` 都映射成 `identity_collision`。

<!-- write: tests/store/test_sync_rebuild.py -->
````python
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease, WriterLock


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _config(tmp_path, roots=(), overrides=None, scan_roots=()):
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy()},
        overrides=overrides or Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


def _one_root_config(tmp_path, *, required=True):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=required)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_rebuild_first_build_creates_db_and_publishes(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nHello body.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.reason_code is None
    assert result.documents_written == 1
    assert result.ingest_errors == 0
    assert result.clean is True
    assert result.index_generation == 1
    assert config.local.db_path.exists()
    # No leftover temp build files beside the published DB.
    leftovers = [p for p in config.local.db_path.parent.iterdir() if p.name.startswith(".index.db.build-")]
    assert leftovers == []

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 1


def test_rebuild_first_build_not_clean_does_not_publish(tmp_path):
    # Required root does not exist -> enumerate_source() returns an error, not
    # optional_missing (required=True) -- the run is not clean, so nothing is published.
    config = _one_root_config(tmp_path)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert result.failed_sources == ("approved-memory",)
    assert not config.local.db_path.exists()


def test_rebuild_first_build_single_document_error_still_completes_with_errors(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "good.md", b"---\nname: good\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")

    result = sync.rebuild(config)

    assert result.outcome == "completed_with_errors"
    assert result.reason_code is None
    assert result.documents_written == 1
    assert result.ingest_errors == 1
    assert result.clean is True
    assert config.local.db_path.exists()

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 1
    assert len(dump["documents"]) == 1
    assert len(dump["ingest_errors"]) == 1


def test_rebuild_first_build_failure_discards_temp_database(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert not config.local.db_path.exists()
    state_dir = config.local.state_dir
    leftover_build_files = [p for p in state_dir.iterdir() if ".build-" in p.name] if state_dir.exists() else []
    assert leftover_build_files == []


def test_rebuild_aborts_when_an_unreferenced_scan_root_is_broken(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, roots=[root], scan_roots=[broken])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert not config.local.db_path.exists()


def test_rebuild_aborts_when_slug_indexing_is_incomplete(tmp_path, monkeypatch):
    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == tmp_path / "scan" / "blocked":
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert not config.local.db_path.exists()


def test_rebuild_existing_db_rewrites_and_bumps_generation(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.index_generation == 1

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    second = sync.rebuild(config)

    assert second.outcome == "succeeded"
    assert second.documents_written == 2
    assert second.index_generation == 2

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 2
    assert len(dump["documents"]) == 2
    assert {doc["relative_path"] for doc in dump["documents"]} == {"a.md", "b.md"}


def test_rebuild_existing_db_not_clean_leaves_db_untouched(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
        meta_before = schema.read_meta(conn)
    finally:
        conn.close()

    # Make the root disappear out from under an existing, otherwise-successful DB.
    shutil.rmtree(tmp_path / "approved")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_after = canonical_dump(conn)
        meta_after = schema.read_meta(conn)
    finally:
        conn.close()
    assert dump_after == dump_before
    assert meta_after == meta_before


def test_rebuild_existing_db_transaction_failure_rolls_back_and_reports_the_unchanged_generation(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 0
    assert result.index_generation == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        assert canonical_dump(conn) == dump_before
    finally:
        conn.close()


def test_rebuild_transaction_failure_on_an_older_meta_layout_rolls_back_the_recreate(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES (0, '2020-01-01T00:00:00+00:00')")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    # The old meta table has no index_generation column, so there is no generation to report.
    assert result.index_generation is None
    conn = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert conn.execute("SELECT schema_version FROM meta").fetchall() == [(0,)]
    finally:
        conn.close()


def test_rebuild_recovers_older_schema_in_the_same_transaction(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["schema_version"] == schema.SCHEMA_VERSION


def test_rebuild_recovers_a_genuinely_older_meta_layout(tmp_path):
    # A real version-0 database does not have today's meta columns, so rebuild must decide
    # "older, recreate everything" from schema_version alone.
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES (0, '2020-01-01T00:00:00+00:00')")
    conn.execute("CREATE TABLE documents (legacy_id TEXT)")
    conn.execute("INSERT INTO documents VALUES ('legacy')")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert [doc["relative_path"] for doc in dump["documents"]] == ["a.md"]


def test_rebuild_fails_closed_on_newer_schema_and_leaves_db_untouched(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute(f"UPDATE meta SET schema_version = {schema.SCHEMA_VERSION + 1}")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "schema_newer"

    conn = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        (version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    finally:
        conn.close()
    assert version == schema.SCHEMA_VERSION + 1


def _snapshot(db_path: Path) -> list:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        objects = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        meta = conn.execute("SELECT * FROM meta").fetchall()
    finally:
        conn.close()
    return [objects, meta]


@pytest.mark.parametrize("kind", ["key_value_meta", "non_numeric_version", "missing_meta_row"])
def test_rebuild_fails_closed_with_schema_mismatch_when_the_stored_version_is_unreadable(tmp_path, kind):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    if kind == "key_value_meta":
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO meta VALUES ('created_at', '2020-01-01T00:00:00+00:00')")
    else:
        schema.create_schema(conn)
        if kind == "non_numeric_version":
            conn.execute("UPDATE meta SET schema_version = 'abc'")
        else:
            conn.execute("DELETE FROM meta")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    before = _snapshot(config.local.db_path)

    result = sync.rebuild(config)

    # Nothing says this database is ours or newer, so it is neither recreated nor
    # reported as "newer": the schema is simply not what this version can work with.
    assert result.outcome == "failed"
    assert result.reason_code == "schema_mismatch"
    assert _snapshot(config.local.db_path) == before


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta", "foreign_wal_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        journal_mode = "WAL" if kind == "foreign_wal_sqlite_without_meta" else "DELETE"
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.execute("INSERT INTO notes VALUES ('data that belongs to someone else')")
        conn.close()
        # Closing the last connection of a WAL database removes -wal/-shm; a foreign file
        # at rest has no sidecars, so any sidecar a later test sees was created by the code under test.
        assert [p.name for p in db_path.parent.glob(db_path.name + "*")] == [db_path.name]


def _index_files(db_path: Path) -> dict[str, bytes]:
    """Every byte of the index and of its -wal/-shm/-journal companions, so that a reader
    which merely opened the file (and thereby created or rewrote anything) shows up."""
    return {p.name: p.read_bytes() for p in sorted(db_path.parent.glob(db_path.name + "*"))}


def _assert_names_the_file_and_the_manual_removal(message, db_path: Path) -> None:
    assert message is not None
    assert str(db_path) in message
    assert "remove" in message
    assert "rebuild" in message


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_rebuild_reports_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = sync.rebuild(config)

    # The tool cannot tell whether this file is one of its own indexes, so it neither
    # replaces nor repairs it: it names the file and asks for a human decision.
    assert result.outcome == "failed"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


def test_rebuild_locked_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.rebuild_locked(config, forged)
    assert not config.local.db_path.exists()


def test_rebuild_locked_rejects_mismatched_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    with WriterLock(tmp_path / "other.lock") as lease:
        with pytest.raises(InvalidLease):
            sync.rebuild_locked(config, lease)
    assert not config.local.db_path.exists()


def test_rebuild_locked_rejects_stale_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        pass

    with pytest.raises(InvalidLease):
        sync.rebuild_locked(config, lease)
    assert not config.local.db_path.exists()


_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""



def test_rebuild_wrapper_returns_deferred_lock_busy_when_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    lock_path = config.local.state_dir / "writer.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    repo_src = Path(__file__).resolve().parent.parent.parent / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    holder = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), "1.0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        line = holder.stdout.readline()
        assert line.strip() == "locked"

        result = sync.rebuild(config)

        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
        assert not config.local.db_path.exists()
    finally:
        holder.wait(timeout=5)
        holder.stdout.close()
        holder.stderr.close()
        assert holder.returncode == 0


def test_rebuild_maps_duplicate_source_root_id_to_identity_collision(tmp_path):
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"
    assert not config.local.db_path.exists()


def test_rebuild_maps_repo_identity_collision_to_identity_collision(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    import agent_context.pipeline as pipeline_module

    def _boom(evidence):
        raise RepoIdentityCollisionError("repo-local:deadbeef", [Path("/a/.git"), Path("/b/.git")])

    monkeypatch.setattr(pipeline_module, "classify_repo_evidence", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"
    assert not config.local.db_path.exists()
````


- [ ] **Step 8：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["cannot import name 'sync'"], "key": "t7_sync_red"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_rebuild.py
````

Expected: FAIL（collection error）：

```text
ImportError: cannot import name 'sync' from 'agent_context.store'
```

- [ ] **Step 9：最小骨架 `src/agent_context/store/sync.py`（型別與進入點存在，一律回報失敗）**

<!-- write: src/agent_context/store/sync.py -->
````python
"""Part B sync core -- skeleton only: the result types and entry points exist, nothing runs yet."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from agent_context.config.models import AppConfig
from agent_context.store.lock import WriterLease

RunOutcome = Literal["succeeded", "completed_with_errors", "partial", "failed", "deferred"]
ReasonCode = Literal[
    "no_index", "schema_mismatch", "schema_newer", "lock_busy", "incomplete_run",
    "config_error", "identity_collision", "transaction_failed",
]


@dataclass(frozen=True)
class RunResult:
    outcome: RunOutcome
    reason_code: ReasonCode | None
    documents_written: int
    documents_deleted: int
    ingest_errors: int
    failed_sources: tuple[str, ...]
    clean: bool
    index_generation: int | None
    message: str | None
    processed: tuple[tuple[str, str], ...] = ()


def _not_implemented() -> RunResult:
    return RunResult(
        outcome="failed", reason_code="transaction_failed", documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult:
    return _not_implemented()


def rebuild(config: AppConfig, *, wait_seconds: float = 0.0) -> RunResult:
    return _not_implemented()
````


- [ ] **Step 10：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["26 failed", "AssertionError: assert 'failed' == 'succeeded'"], "key": "t7_sync_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_rebuild.py
````

Expected: 26 個測試全部 FAIL（骨架一律回報 `failed`，結果欄位、發布與否、lease 檢查、lock busy 的行為皆不正確；需要 monkeypatch `sync.writer` 的測試在骨架上連該屬性都沒有）：

```text
FAILED tests/store/test_sync_rebuild.py::test_rebuild_first_build_creates_db_and_publishes
FAILED tests/store/test_sync_rebuild.py::test_rebuild_first_build_not_clean_does_not_publish
FAILED tests/store/test_sync_rebuild.py::test_rebuild_first_build_single_document_error_still_completes_with_errors
FAILED tests/store/test_sync_rebuild.py::test_rebuild_first_build_failure_discards_temp_database
FAILED tests/store/test_sync_rebuild.py::test_rebuild_aborts_when_an_unreferenced_scan_root_is_broken
...（其餘 21 行略）

E       AssertionError: assert 'failed' == 'succeeded'
E
E         - succeeded
E         + failed
26 failed
```

- [ ] **Step 11：完整實作——取代 `src/agent_context/store/sync.py` 全部內容，並修改 `schema._read_schema_version`**

<!-- write: src/agent_context/store/sync.py -->
````python
"""Part B sync core (spec 5.5, 6.1, 6.5, 6.2): RunResult and the three `*_locked`
functions (rebuild_locked, Task 7; reconcile_locked, Task 8; index_paths_locked, Task 9)
plus their public wrappers. Every `*_locked` function requires the caller to already
hold a WriterLease for config.local.state_dir/writer.lock -- it calls
lease.ensure_active() first and never acquires the lock itself; only the public
wrapper does that (Task 6), which is what lets Plan 2b wrap marker/request claiming and
status updates in the SAME lease instead of taking the lock twice.

Only the public wrappers decide `deferred` vs taking the lock; `*_locked` functions
never return outcome="deferred" themselves (Task 9's preflight is the one exception,
done entirely in its own wrapper before any lock is attempted).
"""
from __future__ import annotations

import datetime
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_context.config.models import AppConfig
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import (
    DuplicateSourceRootIdError,
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    PathNormalizer,
    PlannedRun,
    enumerate_source,
    ingest_document,
    path_normalizer,
    plan_run,
)
from agent_context.store import schema, writer
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy

RunOutcome = Literal["succeeded", "completed_with_errors", "partial", "failed", "deferred"]
ReasonCode = Literal[
    "no_index", "schema_mismatch", "schema_newer", "lock_busy", "incomplete_run",
    "config_error", "identity_collision", "transaction_failed",
]


@dataclass(frozen=True)
class RunResult:
    outcome: RunOutcome
    reason_code: ReasonCode | None
    documents_written: int
    documents_deleted: int
    ingest_errors: int
    failed_sources: tuple[str, ...]
    clean: bool
    index_generation: int | None
    message: str | None
    # (source_root_id, relative_path) of every target index_paths positively finished,
    # sorted and unique. Plan 2b deletes exactly these markers and keeps the rest, so an
    # identity missing here must mean "not processed", never "nothing to do". Only
    # index_paths fills it; rebuild and reconcile have no per-target claim and leave it
    # empty, and a failed index_paths run leaves it empty because every claimed marker goes
    # back (re-running is safe).
    processed: tuple[tuple[str, str], ...] = ()


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _writer_lock_path(config: AppConfig) -> Path:
    return config.local.state_dir / "writer.lock"


def _checkpoint_best_effort(conn: sqlite3.Connection) -> None:
    """Spec 5.5 step 6: checkpoint is best effort for an existing DB -- an existing
    reader can legitimately make it busy, and that must never turn an already-committed
    rebuild into a reported failure."""
    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except sqlite3.OperationalError:
        pass


@dataclass(frozen=True)
class _GatheredRun:
    """The output of planning + enumeration + per-document ingestion for rebuild (spec
    5.5 step 2): done entirely before any DB write transaction is opened."""

    run: PlannedRun
    normalizer: PathNormalizer
    enum_results: dict[str, EnumerationResult]
    documents: dict[str, list[IngestedDocument | FailedDocument]]


def _gather_rebuild_input(config: AppConfig) -> _GatheredRun:
    run = plan_run(config)
    normalizer = path_normalizer(run, config)
    enum_results: dict[str, EnumerationResult] = {}
    documents: dict[str, list[IngestedDocument | FailedDocument]] = {}
    for plan in run.sources:
        result = enumerate_source(plan)
        enum_results[plan.source_root_id] = result
        documents[plan.source_root_id] = [ingest_document(run, plan, f, config) for f in result.files]
    return _GatheredRun(run=run, normalizer=normalizer, enum_results=enum_results, documents=documents)


def _is_clean(run: PlannedRun, enum_results: dict[str, EnumerationResult]) -> bool:
    """Global Constraints' clean-run definition: discovery and ownership both complete,
    and every planned source enumerated without error. enumerate_source() already
    reports a required-but-missing root, an ambiguous/git_error repo, or a scan-root
    error as EnumerationResult.error (never as optional_missing=True, which is reserved
    for an absent OPTIONAL static root) -- so checking `.error is None` here already
    covers every planned_error case, with no separate check needed."""
    if not run.discovery_complete or not run.ownership_complete:
        return False
    return all(result.error is None for result in enum_results.values())


def _failed_sources(enum_results: dict[str, EnumerationResult]) -> tuple[str, ...]:
    return tuple(sorted(sid for sid, result in enum_results.items() if result.error is not None))


def _apply_all(conn: sqlite3.Connection, gathered: _GatheredRun) -> tuple[int, int]:
    documents_written = 0
    ingest_errors_count = 0
    for plan in gathered.run.sources:
        for doc in gathered.documents[plan.source_root_id]:
            if isinstance(doc, FailedDocument):
                writer.apply_failed_document(conn, doc, normalizer=gathered.normalizer)
                ingest_errors_count += 1
            else:
                writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=gathered.normalizer)
                documents_written += 1
    return documents_written, ingest_errors_count


_WIPE_TABLES: tuple[str, ...] = ("ingest_errors", "derived_signals", "policy_adjustments", "chunks", "documents", "source_roots")


def _wipe_all_document_tables(conn: sqlite3.Connection) -> None:
    for table in _WIPE_TABLES:
        conn.execute(f"DELETE FROM {table}")  # noqa: S608 -- table name is the fixed allowlist above


def _rewrite_all(conn: sqlite3.Connection, gathered: _GatheredRun) -> tuple[int, int]:
    """The write half of spec 5.5 shared by rebuild's existing-DB and first-build paths,
    inside the caller's own transaction: drop the FTS sync triggers, wipe every
    document-ish table, write everything back, FTS 'rebuild', recreate the triggers,
    replace the repos manifest and source_roots rows, bump the generation and set the
    meta fields spec 5.7 assigns to a successful full-scope rebuild."""
    schema.drop_fts_triggers(conn)
    _wipe_all_document_tables(conn)
    documents_written, ingest_errors_count = _apply_all(conn, gathered)
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    schema.create_fts_triggers(conn)
    now = _now_iso()
    writer.update_repos(conn, gathered.run.repos, complete=True, seen_at=now)
    for plan in gathered.run.sources:
        status = "ok" if gathered.enum_results[plan.source_root_id].error is None else "error"
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, status, now)
    new_generation = writer.bump_generation(conn)
    writer.set_meta(conn, "last_clean_generation", str(new_generation))
    writer.set_meta(conn, "last_reconcile_started_at", now)
    writer.set_meta(conn, "last_reconcile_completed_at", now)
    writer.set_meta(conn, "last_reconcile_status", "succeeded" if ingest_errors_count == 0 else "completed_with_errors")
    return documents_written, ingest_errors_count


def _failed_result(
    reason_code: ReasonCode,
    message: str,
    *,
    documents_written: int = 0,
    documents_deleted: int = 0,
    ingest_errors: int = 0,
    failed_sources: tuple[str, ...] = (),
    index_generation: int | None = None,
) -> RunResult:
    return RunResult(
        outcome="failed", reason_code=reason_code, documents_written=documents_written,
        documents_deleted=documents_deleted, ingest_errors=ingest_errors, failed_sources=failed_sources,
        clean=False, index_generation=index_generation, message=message,
    )


def _current_generation(conn: sqlite3.Connection) -> int | None:
    """The generation the DB is at right now, for a failed run to report next to the
    work it already committed. None when it cannot be read (e.g. a rolled-back rebuild of
    a genuinely older schema, whose meta table has no such column)."""
    try:
        (generation,) = conn.execute("SELECT index_generation FROM meta").fetchone()
    except sqlite3.OperationalError:
        return None
    return int(generation)


def _unreadable_index_message(db_path: Path, exc: Exception) -> str | None:
    """A version we could read that merely differs is a plain version problem, and the
    exception text already says so. A file whose version cannot be read, or that is not
    in WAL mode, may not be an index of ours at all: the tool cannot tell, so it names the
    file and leaves the removal to the user instead of deleting or overwriting it."""
    if isinstance(exc, schema.SchemaMismatchError) and exc.found is not None:
        return None
    return (
        f"cannot confirm that {db_path.absolute()} is an index created by this tool "
        "(its schema version cannot be read, or it is not in WAL journal mode); "
        "once you have confirmed that, remove the file by hand and run rebuild"
    )


def _stored_schema_version(conn: sqlite3.Connection) -> int:
    """Rebuild decides "older, recreate everything" from schema_version alone: a
    genuinely older meta table need not have any of today's other columns, so
    schema.read_meta() would fail on exactly the databases rebuild exists to recover."""
    (version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    return int(version)


def _rebuild_existing_db(config: AppConfig, gathered: _GatheredRun) -> RunResult:
    try:
        conn = schema.open_writer(config.local.db_path, allow_older_for_rebuild=True)
    except schema.SchemaMismatchError as exc:
        # allow_older_for_rebuild means only a newer or an unreadable version gets here.
        # Only a version we could read and that is newer is "newer"; an unreadable one is
        # not known to be ours, so it fails closed with the database left untouched.
        newer = exc.found is not None and exc.found > schema.SCHEMA_VERSION
        message = _unreadable_index_message(config.local.db_path, exc) or str(exc)
        return _failed_result("schema_newer" if newer else "schema_mismatch", message)

    found_version = _stored_schema_version(conn)
    try:
        with writer.transaction(conn):
            if found_version < schema.SCHEMA_VERSION:
                schema.drop_all(conn)
                schema.create_schema(conn)
            documents_written, ingest_errors_count = _rewrite_all(conn, gathered)
    except Exception as exc:
        result = _failed_result("transaction_failed", str(exc), index_generation=_current_generation(conn))
        conn.close()
        return result

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()
    outcome: RunOutcome = "succeeded" if ingest_errors_count == 0 else "completed_with_errors"
    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=0,
        ingest_errors=ingest_errors_count, failed_sources=(), clean=True,
        index_generation=new_generation, message=None,
    )


def _rebuild_first_build(config: AppConfig, gathered: _GatheredRun) -> RunResult:
    temp = schema.create_temp_database(config.local.db_path)
    try:
        with writer.transaction(temp.conn):
            schema.create_schema(temp.conn)
            documents_written, ingest_errors_count = _rewrite_all(temp.conn, gathered)
        temp.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        temp.conn.close()
    except Exception as exc:
        schema.discard_temp_database(temp)
        return _failed_result("transaction_failed", str(exc))

    try:
        schema.publish_temp_database(temp, config.local.db_path)
    except (FileExistsError, RuntimeError) as exc:
        schema.discard_temp_database(temp)
        return _failed_result("transaction_failed", str(exc))

    conn = schema.open_reader(config.local.db_path)
    try:
        new_generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()

    outcome: RunOutcome = "succeeded" if ingest_errors_count == 0 else "completed_with_errors"
    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=0,
        ingest_errors=ingest_errors_count, failed_sources=(), clean=True,
        index_generation=new_generation, message=None,
    )


def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult:
    lease.ensure_active(_writer_lock_path(config))

    try:
        gathered = _gather_rebuild_input(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _failed_result("identity_collision", str(exc))

    if not _is_clean(gathered.run, gathered.enum_results):
        result = _failed_result(
            "incomplete_run", "rebuild aborted: run was not clean (discovery/ownership incomplete or a source failed to enumerate)"
        )
        return replace(result, failed_sources=_failed_sources(gathered.enum_results))

    if config.local.db_path.exists():
        return _rebuild_existing_db(config, gathered)
    return _rebuild_first_build(config, gathered)


def rebuild(config: AppConfig, *, wait_seconds: float = 0.0) -> RunResult:
    lock_path = _writer_lock_path(config)
    try:
        with WriterLock(lock_path, wait_seconds=wait_seconds) as lease:
            return rebuild_locked(config, lease)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )

````


`schema._read_schema_version` 只接受整數，並把 `sqlite3.DatabaseError` 當作無法讀取（見差異第 8、9 點）：

**找到：**

<!-- replace-old: src/agent_context/store/schema.py -->
````python
    except sqlite3.OperationalError:
        # No "meta" table at all: not one of our databases (or a half-created one).
        return None
    if row is None:
        return None
    return int(row[0])
````

**改成：**

<!-- replace-new: src/agent_context/store/schema.py -->
````python
    except sqlite3.DatabaseError:
        # No "meta" table (OperationalError), or not an SQLite database at all ("file is
        # not a database", a malformed image): not one of our databases.
        return None
    if row is None:
        return None
    version = row[0]
    # SQLite is dynamically typed, so a foreign or damaged meta table can hold text or a
    # real here; anything that is not a plain integer is "unreadable", never coerced.
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    return version
````


- [ ] **Step 12：執行測試確認通過，再跑全套**

<!-- run: {"expect": "pass", "contains": ["26 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_rebuild.py
````

Expected: `26 passed`。

<!-- run: {"expect": "pass", "contains": ["passed"], "key": "t7_full"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error
````

Expected: 全套 PASS（Plan 1 與 Part A 的既有測試不改即通過）。

- [ ] **Step 13：Commit**

<!-- exec -->
````bash
git add src/agent_context/pipeline.py src/agent_context/inventory.py src/agent_context/cli.py tests/test_pipeline.py src/agent_context/store/schema.py src/agent_context/store/sync.py tests/store/test_sync_rebuild.py
git commit -q -m "Add rebuild and share the duplicate source id check" -m "rebuild_locked/rebuild implement spec 5.5: first build through a temp DB and non-overwriting publish, in-place rewrite of an existing DB, older-schema recovery, fail closed on a newer or unreadable schema. DuplicateSourceRootIdError and its generic check move to pipeline so plan_run enforces id uniqueness for every caller."
````

<!-- verify-task: 7 -->


---

### Task 8：`reconcile`

**Files：**
- Modify: `src/agent_context/store/sync.py`
- Test: `tests/store/test_sync_reconcile.py`

**Interfaces：**

- Consumes：Task 7 的 `RunResult`、`rebuild` 的輔助函式（`_failed_result`、`_current_generation`、`_checkpoint_best_effort`、`_writer_lock_path`、`_now_iso`）；Part A 的 `fingerprint.fingerprint_for(plan, f, run, config)`、`pipeline.persisted_ownership(doc, normalizer)`、`pipeline.SourcePlan`、`writer.stored_documents`／`stored_source_root_ids`／`delete_document`／`delete_source`／`update_repos`／`upsert_source_root`／`set_meta`／`bump_generation`／`transaction`、`StoredDocInfo`。
- Produces：`reconcile_locked(config, lease, *, sources=None)`、`reconcile(config, *, sources=None, wait_seconds=0.0)`；內部的 `_TransactionFailed`、`_guarded_transaction`、`_select_reconcile_candidates`、`_unchanged_path_hint_doc`、`_apply_one_candidate`、`_delete_one_document`、`_delete_one_vanished_source`、`_run_incomplete`、`_record_observed_manifest`、`_deferred_result`、`_deferred_schema_mismatch`（Task 9 重用）。

**Interfaces（骨架原文，其中 `can_remove_vanished` 一句已更正）：**

```python
def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult
def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult
```

DB 不存在 → deferred／`no_index`；schema 不符 → deferred／`schema_mismatch`。候選（spec 6.5）＝`(mtime_ns, size)` 或 fingerprint 變更、新增、消失，**加上** adapter 宣告 `emits_path_hints` 的 source kind 的全部文件；讀 snapshot 比對 hash，hash 與 fingerprint 都未變則不寫；每份文件各自交易。

path-hint 重算 gate（spec 3.7）：`emits_path_hints` kind 的文件即使 hash 與 fingerprint 都未變也重新 ingest，然後比對 `content_hash`、`ingest_fingerprint` 與 `pipeline.persisted_ownership(doc, normalizer)` 的三個欄位是否等於 `stored_documents()` 回傳的 `StoredDocInfo`；全部相同 → 不寫入、不計入 `documents_written`。比對只能透過 `persisted_ownership()`，不得另寫正規化或比較規則。若整次執行沒有任何寫入或刪除，不遞增 `index_generation`（spec 5.7）。回歸測試：evidence 含已知絕對路徑（位於 scan root 下的 cwd）的 codex rollout 文件，連續兩次無變更 reconcile，第二次 `documents_written == 0` 且 `index_generation` 不變。

刪除規則：
- `EnumerationResult.error is None` 的 source：刪除本次未列舉到的文件。
- 有 `error`／`planned_error` 的 source：一律保留。
- 單一全域判定 `can_remove_vanished = sources is None and discovery_complete and ownership_complete and 沒有任何 planned source 列舉失敗或帶 planned_error`（與 `RunResult.clean` 是同一個值；原公式只檢查 repo 的 `planned_error`，漏掉其他 source 的列舉失敗，已依審查更正，見差異第 5 點）。部分範圍執行（`sources` 有值）時，未選取的 DB source 不是「已消失」。
- DB 有、本次規劃中沒有的 source（repo 消失或 static root 從設定移除）：只有 `can_remove_vanished` 為真才 `delete_source`；否則保留。
- `update_repos(complete=can_remove_vanished)` 與 `delete_source` 使用同一個 gate；不完整時保留舊 repo rows，讓 documents、source_roots、repos 三者保持一致（canonical_dump 不出現半套狀態）。
- fault test：full reconcile 遇 git_error／ambiguous repo → documents、source_roots、舊 repos rows 全保留；partial reconcile → 未選取來源與完整 repo manifest 都保留；full clean reconcile → 三者才一起刪除。

結果分類依 spec 6.6。meta 規則（spec 5.7）：每次 reconcile 都更新 `meta.last_reconcile_*`（不遞增 `index_generation`）；只有完整範圍（`sources is None`）且乾淨時，才把 `last_clean_generation` 設為執行結束時的 `index_generation`，即使本次沒有任何寫入、generation 沒有遞增也要設定。


**設計摘要（實作以此為準）：**

- `reconcile_locked` 先 `ensure_active`，再看 DB：不存在 → `deferred`／`no_index`；`open_writer`（不允許舊版）遇到任何版本不符（較舊、較新或無法讀取，包含任意非 SQLite 的 bytes、空檔與沒有 `meta` 表的外來 SQLite，後者的 journal 為 DELETE 或 WAL）→ `deferred`／`schema_mismatch`。reconcile 不做 migration，那是 rebuild 的工作；版本無法讀取時 `message` 含 DB 的絕對路徑與人工移除再 rebuild 的指示（Task 7 差異第 9 點，`_deferred_schema_mismatch`），檔案位元組不變。這個檢查發生在**已持有 lock 之後**；「不取鎖就 deferred」的 preflight 只屬於 `index --paths`（Task 9）。
- 之後才 `plan_run`；重複 id／`RepoIdentityCollisionError` → `failed`／`identity_collision`；`sources` 內有不存在的 `source_root_id` → `failed`／`config_error`。
- 先對所有被選取的 source 各自 `enumerate_source`（唯讀）：有 `error` 的 source 只記入 `failed_sources`，它的既有文件**一律保留**（不計算候選、不計算 vanished），其他 source 照常處理。
- **manifest 先於任何文件交易寫入。** 列舉完成後、第一份文件的 transaction 之前，以一個獨立交易（`_record_observed_manifest`）對實際列舉過的 source 做 `upsert_source_root`（成功記 `ok`、失敗記 `error`），並以 `update_repos(complete=False)` upsert 本次觀察到的 repo。這個交易不改變可搜尋狀態，所以不遞增 generation。理由：文件是逐筆 commit 的，若 manifest 留到最後才寫，中途失敗會留下已 commit 的文件、卻沒有對應的 `source_roots`／`repos` 列。刪除類操作（`delete_source`、`update_repos(complete=True)` 的取代）與 meta 更新仍留在最後，因為只有整個 run 確認完整才能做。
- 候選（spec 6.5）＝新增、`(mtime_ns, size)` 變、`ingest_fingerprint` 變，加上 adapter `emits_path_hints` 的 kind 的**全部**文件。`emits_path_hints` 的文件重新 ingest 後，用 `persisted_ownership()` 與 `stored_documents()` 的 `content_hash`／`ingest_fingerprint`／三個 ownership 欄位全部比對，完全相同就不寫入、不計入 `documents_written`。
- **每份文件各自一個 transaction，且每個 transaction 在 commit 前 `bump_generation`**（Global Constraints）。所以 generation 的增量等於實際變更的文件數，沒有任何變更時不變。
- **所有 DB 交易的失敗都映射成同一種結果。** `_guarded_transaction` 包住每個交易區段（manifest、每份文件、刪除、最後的 meta 交易），區段內的任何例外都轉成 `_TransactionFailed`，在 `reconcile_locked` 最外層回報 `failed`／`transaction_failed`；區段外（規劃、列舉、ingest）的程式錯誤不會被吞掉。先前已 commit 的交易保持不變，失敗的那一個 rollback。失敗結果仍如實回報已 commit 的 `documents_written`／`documents_deleted`／`ingest_errors`，以及 DB 當下的 `index_generation`，讓呼叫端看到的計數與 DB 一致。
- 兩種刪除粒度不同：**成功列舉的 source 內**「DB 有、這次沒列舉到」的文件無條件逐筆刪除；**整個 source** 已不在規劃中（repo 消失、static root 從設定移除）只在 `can_remove_vanished` 為真時 `delete_source`，且 `update_repos(complete=can_remove_vanished)` 用同一個 gate。`can_remove_vanished` 就是 `clean`（同一個變數，不另外計算），定義見下一點與差異第 5 點。
- **`clean` 與 `can_remove_vanished` 是同一個值**（`RunResult.clean`）：完整範圍（`sources is None`）、`discovery_complete`、`ownership_complete`，且沒有任何 planned source 列舉失敗或帶 `planned_error`（`enumerate_source` 把 `planned_error` 也回報成 `error`，所以只需檢查列舉結果）。它同時決定三件事：是否更新 `last_clean_generation`、是否可以移除「已不在規劃中」的 source、是否以 `update_repos(complete=True)` 取代 repos manifest。整個 source 的刪除無法復原，只有乾淨的完整執行才有資格做（Global Constraints）；某個仍在規劃中的 root 暫時 `OSError` 時，這次執行沒有看見完整的世界，已消失的 static source、repo 與 repo manifest 一律保留。單一文件的 ingest error 不影響乾淨與否。
- 結果分類：有 source 列舉失敗、或 `discovery_complete`／`ownership_complete` 任一為假（`_run_incomplete`）→ `partial`；否則有單一文件錯誤 → `completed_with_errors`；否則 `succeeded`。後者包含「沒有任何 source 引用的壞 scan root」與 slug index 錯誤：它們不會讓任何 source 列舉失敗，但代表這次的探索或 ownership 判斷不完整，不能回報成乾淨成功。`failed_sources` 除了列舉失敗的 source，還列出 `scan_root_errors` 的 scan root id，讓呼叫端知道是哪一個壞掉。文件照常處理（ownership 不完整時，依 Plan 1 規則降為 unknown／manual-only；fingerprint 已包含拓撲錯誤，修好之後會自動重新 ingest）。
- 最後一個不遞增 generation 的 transaction：`can_remove_vanished` 為真時以 `update_repos(complete=True)` 取代 repos manifest，更新 `meta.last_reconcile_*`（outcome 為 `partial` 時狀態記為 `partial`），且只有 `clean` 時才把 `last_clean_generation` 設為此時的 `index_generation`（即使本次沒有任何寫入也要設定）。

**與骨架的差異：**

1. **`sources` 含不存在的 `source_root_id` 時回報 `failed`／`config_error`。** 骨架的 `ReasonCode` 有 `config_error` 但沒有指定何時使用；這是呼叫端指定了無效範圍，不屬於其他任何一個 reason，所以在這裡使用，CLI 對應 exit 2（Task 11）。
2. **列舉失敗的 source，以及探索／ownership 不完整，都回報 `partial`，不是 `failed`。** spec 6.6 的結果分類表把「部分 root 列舉失敗」定義為 `partial`；spec 8.3 的 fault oracle 表「狀態」欄寫 `failed`，那一欄是 Plan 2b 的狀態檔呈現層（含 `failed_sources`），不在 Part B 的 `RunResult` 範圍。這裡採用 6.6 的分類，並在 Task 10 的 fault oracle 以 `partial` 驗證。
3. **`RunResult.clean` 對 reconcile 的定義**見上方設計摘要：骨架沒有定義 `clean` 欄位在 reconcile 的語意；這裡定義為「完整範圍且乾淨」，也就是有資格更新 `last_clean_generation` 並移除已消失 source 的那個值（見第 5 點）。
4. **整個 source 被移除時，`documents_deleted` 加上該 source 被刪除的 `documents` 列數**（刪除前以 `COUNT(*)` 取得），讓回報的刪除數與實際一致。
5. **`can_remove_vanished` 的公式與骨架不同（審查缺陷修正）。** 骨架原文的公式沒有考慮「仍在規劃中的 source 列舉失敗」，與 Global Constraints「只有乾淨的完整範圍執行能刪除已消失的 source」不一致。審查者的實測：兩個 static root A、B 建好索引後，從設定移除 B，同時讓仍在設定裡的 A 無法列舉；reconcile 回報 `partial`，卻仍刪除了 B 的 document 與 `source_roots` 列（`documents_deleted=1`，generation 也前進了）。實作改為 `can_remove_vanished = clean`，上方骨架原文的公式已同步更正。回歸測試涵蓋兩種情境：已從規劃消失的 static source，以及消失的 repo 與 repo manifest，在某個仍在規劃中的 root 列舉失敗時，`documents`、`source_roots`、`repos` 三者都保持不變，`documents_deleted` 為 0。

- [ ] **Step 1：寫 `tests/store/test_sync_reconcile.py`（新檔案，完整內容）**

涵蓋：no_index／schema_mismatch 的 deferred；新增與刪除（generation 逐筆遞增）；連續兩次無變更 reconcile 不寫入、generation 不變；`emits_path_hints` gate（無變更時 0 寫入、hint 路徑身分改變後才重寫）；一個 root 列舉失敗 → `partial` 且該 root 既有文件保留、其他 root 照常更新；`sources` 含未知 id → `config_error`；重複 id → `identity_collision`；第二份文件寫入失敗時第一份已 commit、第二份保留舊版本；新 repo（新 source）加上第二份文件失敗時，`source_roots`／`repos` 已有新 source、結果計數與 generation 和 DB 一致；manifest 與 meta 各階段（`update_repos`、`upsert_source_root`、最後的 `update_repos`、`set_meta`）注入失敗都回報 `failed`／`transaction_failed` 且例外不外洩；沒有 source 引用的壞 scan root 與 slug index 錯誤都是 `partial`、`clean` 為假；full clean reconcile 一起刪除消失的 repo source、`source_roots`、`repos`；partial scope、不完整 discovery、以及某個仍在規劃中的 root 列舉失敗（已從設定移除的 static source，或消失的 repo 與 repo manifest）時三者都保留且 `documents_deleted` 為 0；`schema_version` 不是數字時 `deferred`／`schema_mismatch` 而不是拋出例外；任意 bytes、空檔、沒有 `meta` 表的外來 SQLite（journal 為 DELETE 與 WAL 各一）四種檔案都 `deferred`／`schema_mismatch`、`message` 含路徑與移除指示、檔案位元組不變；偽造 lease 不寫 DB；subprocess 持鎖時 `deferred`／`lock_busy`。

<!-- write: tests/store/test_sync_reconcile.py -->
````python
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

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
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=()):
    policies = {
        "approved_memory": _approved_policy(), "codex_rollout_summaries": _codex_policy(),
        "superpowers_docs": _superpowers_policy(),
    }
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies=policies, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _one_root_config(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""



def test_reconcile_defers_when_no_index(tmp_path):
    # Unlike index --paths (Task 9), reconcile_locked is itself a *_locked core that
    # requires an already-held lease -- the no_index/schema_mismatch check happens AFTER
    # the wrapper takes the writer lock, not instead of taking it (that "skip the lock
    # entirely" shortcut is specific to index --paths' read-only preflight).
    config = _one_root_config(tmp_path)

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    assert not config.local.db_path.exists()


def test_reconcile_defers_when_schema_is_older_or_newer(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"


def test_reconcile_defers_when_the_stored_schema_version_is_not_a_number(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 'abc'")
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta", "foreign_wal_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        journal_mode = "WAL" if kind == "foreign_wal_sqlite_without_meta" else "DELETE"
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.execute("INSERT INTO notes VALUES ('data that belongs to someone else')")
        conn.close()
        # Closing the last connection of a WAL database removes -wal/-shm; a foreign file
        # at rest has no sidecars, so any sidecar a later test sees was created by the code under test.
        assert [p.name for p in db_path.parent.glob(db_path.name + "*")] == [db_path.name]


def _index_files(db_path: Path) -> dict[str, bytes]:
    """Every byte of the index and of its -wal/-shm/-journal companions, so that a reader
    which merely opened the file (and thereby created or rewrote anything) shows up."""
    return {p.name: p.read_bytes() for p in sorted(db_path.parent.glob(db_path.name + "*"))}


def _assert_names_the_file_and_the_manual_removal(message, db_path: Path) -> None:
    assert message is not None
    assert str(db_path) in message
    assert "remove" in message
    assert "rebuild" in message


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


def test_reconcile_writes_new_files_and_deletes_vanished(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded" and first.index_generation == 1

    (tmp_path / "approved" / "a.md").unlink()
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.documents_deleted == 1
    assert result.index_generation == 3  # one bump for the delete, one for the write
    assert result.clean is True

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert {doc["relative_path"] for doc in dump["documents"]} == {"b.md"}


def test_reconcile_second_run_with_no_changes_writes_nothing_and_keeps_generation(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    once = sync.reconcile(config)
    assert once.outcome == "succeeded"
    assert once.documents_written == 0
    assert once.documents_deleted == 0
    assert once.index_generation == 1  # unchanged: no transaction ever bumped it

    twice = sync.reconcile(config)
    assert twice.documents_written == 0
    assert twice.index_generation == 1


def _write_codex_rollout(path: Path, cwd: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"thread_id: t1\ncwd: {cwd}\ngit_branch: main\n\n{body}\n", encoding="utf-8")


def test_reconcile_path_hint_kind_is_rewritten_every_run_but_skipped_when_unchanged(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    cwd_dir = tmp_path / "some-project"
    cwd_dir.mkdir()
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(cwd_dir), "Summary body.")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.index_generation == 1

    # Nothing on disk changed at all -- the emits_path_hints gate re-ingests "a.md"
    # unconditionally but must find it identical and skip the write.
    second = sync.reconcile(config)
    assert second.outcome == "succeeded"
    assert second.documents_written == 0
    assert second.index_generation == 1

    # The hinted path's identity actually changes (not-a-directory -> a directory is
    # already true above; flip it the other way: directory -> gone) -- now the
    # recomputed ownership evidence/fingerprint differs, so it DOES get rewritten.
    shutil.rmtree(cwd_dir)
    third = sync.reconcile(config)
    assert third.documents_written == 1
    assert third.index_generation == 2


def test_reconcile_partial_when_one_root_fails_preserves_its_documents(tmp_path):
    root_a = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write_codex_rollout(tmp_path / "rollouts" / "r.md", str(tmp_path / "proj"), "Body.")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    shutil.rmtree(tmp_path / "rollouts")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("codex-rollouts",)
    assert result.documents_written == 1  # approved-memory's b.md still gets written
    assert result.clean is False

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_after = canonical_dump(conn)
    finally:
        conn.close()
    before_paths = {(d["source_root_id"], d["relative_path"]) for d in dump_before["documents"]}
    after_paths = {(d["source_root_id"], d["relative_path"]) for d in dump_after["documents"]}
    assert before_paths <= after_paths  # nothing from the failed root was removed
    assert ("approved-memory", "b.md") in after_paths


def test_reconcile_unknown_source_filter_is_config_error(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    result = sync.reconcile(config, sources=["does-not-exist"])

    assert result.outcome == "failed"
    assert result.reason_code == "config_error"


def test_reconcile_duplicate_source_root_id_is_identity_collision(tmp_path):
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"


def test_reconcile_transaction_failure_keeps_earlier_commits_but_reports_failed(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        hashes_before = dict(conn.execute("SELECT relative_path, content_hash FROM documents").fetchall())
    finally:
        conn.close()

    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body one.\n")
    (tmp_path / "approved" / "b.md").write_bytes(b"---\nname: b\n---\nChanged body two.\n")

    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.reconcile(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"

    conn = schema.open_reader(config.local.db_path)
    try:
        hashes_after = dict(conn.execute("SELECT relative_path, content_hash FROM documents").fetchall())
    finally:
        conn.close()
    # a.md's own transaction committed before b.md's raised and rolled back -- partial
    # progress from an earlier per-document transaction is never undone by a later one's
    # failure (each document is its own transaction, spec 6.5 point 5).
    assert hashes_after["a.md"] != hashes_before["a.md"]
    assert hashes_after["b.md"] == hashes_before["b.md"]


def _fail_apply_document_for(monkeypatch, suffix):
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path.endswith(suffix):
            raise RuntimeError(f"simulated failure on {suffix}")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)


def _new_repo_scan_config(tmp_path, gitutil):
    """An index built before any repo exists under the scan root, then a brand-new repo
    (and therefore a brand-new source) with two plan documents appears."""
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    (tmp_path / "scan").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"

    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "1.md", b"---\nname: one\n---\nBody.\n")
    _write(repo / "docs" / "superpowers" / "plans" / "2.md", b"---\nname: two\n---\nBody.\n")
    return config


def test_reconcile_failure_after_a_new_source_keeps_its_manifest_and_reports_the_commits(tmp_path, gitutil, monkeypatch):
    config = _new_repo_scan_config(tmp_path, gitutil)
    _fail_apply_document_for(monkeypatch, "2.md")

    result = sync.reconcile(config)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    # 1.md committed in its own transaction before 2.md failed, so the manifest rows that
    # describe its source and repo must already be there and the result must say so.
    assert [d["relative_path"] for d in dump["documents"]] == ["docs/superpowers/plans/1.md"]
    assert {r["source_root_id"] for r in dump["source_roots"]} == {d["source_root_id"] for d in dump["documents"]}
    assert len(dump["repos"]) == 1
    assert result.documents_written == 1
    assert result.index_generation == generation == 2


@pytest.mark.parametrize(
    ("failing", "committed_documents", "generation"),
    [
        ("update_repos_before_documents", 0, 1),
        ("upsert_source_root", 0, 1),
        ("update_repos_in_final_transaction", 1, 2),
        ("set_meta", 1, 2),
    ],
)
def test_reconcile_maps_a_manifest_or_meta_transaction_failure_to_transaction_failed(
    tmp_path, monkeypatch, failing, committed_documents, generation
):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    conn = schema.open_reader(config.local.db_path)
    try:
        hash_before = conn.execute("SELECT content_hash FROM documents").fetchone()[0]
    finally:
        conn.close()
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    real_update_repos = sync.writer.update_repos

    def _update_repos(conn, repos, *, complete, seen_at):
        if failing == "update_repos_before_documents" or (failing == "update_repos_in_final_transaction" and complete):
            raise RuntimeError("manifest-boom")
        return real_update_repos(conn, repos, complete=complete, seen_at=seen_at)

    def _boom(*args, **kwargs):
        raise RuntimeError("manifest-boom")

    monkeypatch.setattr(sync.writer, "update_repos", _update_repos)
    if failing == "upsert_source_root":
        monkeypatch.setattr(sync.writer, "upsert_source_root", _boom)
    if failing == "set_meta":
        monkeypatch.setattr(sync.writer, "set_meta", _boom)

    result = sync.reconcile(config)

    conn = schema.open_reader(config.local.db_path)
    try:
        hash_after = conn.execute("SELECT content_hash FROM documents").fetchone()[0]
        db_generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == committed_documents
    assert (hash_after != hash_before) == (committed_documents == 1)
    assert result.index_generation == db_generation == generation


def _block_directory(monkeypatch, blocked: Path) -> None:
    """Makes listing `blocked` raise, so slug indexing records an error for it while every
    source root still enumerates normally."""
    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)


def test_reconcile_with_an_unreferenced_broken_scan_root_is_partial_not_succeeded(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_config = _config(tmp_path, roots=config.local.roots, scan_roots=[broken])
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(broken_config)

    assert result.outcome == "partial"
    assert result.clean is False
    assert result.failed_sources == ("broken",)
    conn = schema.open_reader(config.local.db_path)
    try:
        paths = {d["relative_path"] for d in canonical_dump(conn)["documents"]}
        status = schema.read_meta(conn)["last_reconcile_status"]
    finally:
        conn.close()
    assert "b.md" in paths  # the documents are still processed
    assert status == "partial"


def test_reconcile_with_a_slug_index_error_is_partial_not_succeeded(tmp_path, monkeypatch):
    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    _block_directory(monkeypatch, tmp_path / "scan" / "blocked")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.clean is False
    conn = schema.open_reader(config.local.db_path)
    try:
        paths = {d["relative_path"] for d in canonical_dump(conn)["documents"]}
    finally:
        conn.close()
    assert "b.md" in paths


def test_reconcile_full_clean_removes_vanished_repo_source_and_repo_row(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.documents_written == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        repos_before = canonical_dump(conn)["repos"]
    finally:
        conn.close()
    assert len(repos_before) == 1

    shutil.rmtree(repo)

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.clean is True
    assert result.documents_deleted == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        remaining_source_roots = {row["source_root_id"] for row in dump["source_roots"]}
    finally:
        conn.close()
    assert dump["documents"] == []
    assert dump["repos"] == []
    assert remaining_source_roots == set()


def test_reconcile_partial_scope_never_removes_a_vanished_source(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    shutil.rmtree(repo)
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config, sources=["approved-memory"])

    assert result.outcome == "succeeded"
    assert result.clean is False  # partial scope is never "clean" (never updates last_clean_generation)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    # The vanished repo source's document is untouched: can_remove_vanished requires
    # sources is None, which a partial (--source) reconcile never satisfies.
    repo_docs = [d for d in dump["documents"] if d["relative_path"] == "docs/superpowers/plans/p.md"]
    assert len(repo_docs) == 1


def test_reconcile_incomplete_discovery_never_removes_a_vanished_source(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    good_scan_root = ScanRoot(scan_root_id="good", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_scan_root = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="good"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="broken"),
    ]
    config = _config(tmp_path, scan_roots=[good_scan_root, broken_scan_root], discovered_sources=discovered)

    first = sync.rebuild(config)
    assert first.outcome == "failed"  # rebuild itself refuses: discovery_complete is False

    # Build the DB a different way: create it, then reconcile under the same broken
    # scan root config (discovery_complete False throughout) to prove reconcile also
    # refuses to treat anything as removable while discovery is incomplete.
    config_clean = _config(tmp_path, scan_roots=[good_scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="good")])
    assert sync.rebuild(config_clean).outcome == "succeeded"
    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    shutil.rmtree(repo)

    result = sync.reconcile(config)  # now using the config with the broken scan root

    assert result.outcome == "partial"
    assert result.clean is False

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    # Nothing removed: discovery_complete is False for this run, so can_remove_vanished
    # is False even though the repo is gone and the scope is full (sources=None).
    assert dump_before["documents"] != []
    assert dump["documents"] == dump_before["documents"]
    assert dump["repos"] == dump_before["repos"]


def _dump(config) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def test_reconcile_with_a_failing_listed_root_never_removes_a_static_source_dropped_from_config(tmp_path):
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    _write(tmp_path / "a" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "b" / "b.md", b"---\nname: b\n---\nBody.\n")
    assert sync.rebuild(_config(tmp_path, roots=[root_a, root_b])).outcome == "succeeded"
    before = _dump(_config(tmp_path, roots=[root_a, root_b]))

    # root-b leaves the config while root-a, which is still configured, can no longer be
    # listed: without a complete listing nothing proves root-b's documents are gone.
    shutil.rmtree(tmp_path / "a")
    config = _config(tmp_path, roots=[root_a])

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("root-a",)
    assert result.clean is False
    assert result.documents_deleted == 0
    after = _dump(config)
    assert after["documents"] == before["documents"]
    assert {row["source_root_id"] for row in after["source_roots"]} == {"root-a", "root-b"}
    assert after["repos"] == before["repos"]


def test_reconcile_with_a_failing_listed_root_never_removes_a_vanished_repo_or_its_manifest(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    before = _dump(config)
    assert len(before["repos"]) == 1

    shutil.rmtree(repo)
    shutil.rmtree(tmp_path / "approved")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_deleted == 0
    after = _dump(config)
    assert after["documents"] == before["documents"]
    assert {row["source_root_id"] for row in after["source_roots"]} == {row["source_root_id"] for row in before["source_roots"]}
    assert after["repos"] == before["repos"]


def test_reconcile_locked_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.reconcile_locked(config, forged)

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["index_generation"] == 1


def test_reconcile_wrapper_returns_deferred_lock_busy_when_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    lock_path = config.local.state_dir / "writer.lock"
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    repo_src = Path(__file__).resolve().parent.parent.parent / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    holder = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), "1.0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        line = holder.stdout.readline()
        assert line.strip() == "locked"

        result = sync.reconcile(config)

        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        holder.wait(timeout=5)
        holder.stdout.close()
        holder.stderr.close()
        assert holder.returncode == 0
````


- [ ] **Step 2：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["28 failed", "AttributeError: module 'agent_context.store.sync' has no attribute 're"], "key": "t8_red"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_reconcile.py
````

Expected: FAIL（此時 `sync.reconcile` 尚不存在，屬「新函式在舊程式碼上本來就不存在」的可接受第一個失敗）：

```text
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_when_no_index
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_when_schema_is_older_or_newer
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_when_the_stored_schema_version_is_not_a_number
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes]
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[empty_file]
...（其餘 23 行略）

E       AttributeError: module 'agent_context.store.sync' has no attribute 'reconcile'
E           AttributeError: module 'agent_context.store.sync' has no attribute 'reconcile_locked'. Did you mean: 'rebuild_locked'?
E           AttributeError: module 'agent_context.store.sync' has no attribute 'reconcile'
28 failed
```

- [ ] **Step 3：最小骨架——`reconcile_locked`／`reconcile` 一律回報 `deferred`／`no_index`**

**找到（1/2）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
import sqlite3
````

**改成（1/2）：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
import sqlite3
from collections.abc import Sequence
````


**找到（2/2）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
        )

````

**改成（2/2）：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
        )



def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )
````


- [ ] **Step 4：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["27 failed", "AssertionError: assert 'no_index' == 'schema_mismatch'"], "key": "t8_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_reconcile.py
````

Expected: 只有碰巧與骨架行為一致的「無 index 時 deferred」測試 PASS，其餘 FAIL，原因是結果欄位與資料狀態不符（不是 `AttributeError`）：

```text
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_when_schema_is_older_or_newer
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_when_the_stored_schema_version_is_not_a_number
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes]
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[empty_file]
FAILED tests/store/test_sync_reconcile.py::test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[foreign_sqlite_without_meta]
...（其餘 22 行略）

E       AssertionError: assert 'no_index' == 'schema_mismatch'
E
E         - schema_mismatch
E         + no_index
27 failed, 1 passed
```

- [ ] **Step 5：完整實作——補上 import 並以完整的 reconcile 取代骨架**

**找到（1/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_context.config.models import AppConfig
````

**改成（1/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_context.adapters.base import SourceFile
from agent_context.config.models import AppConfig
from agent_context.fingerprint import fingerprint_for
````


**找到（2/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
    enumerate_source,
    ingest_document,
    path_normalizer,
    plan_run,
)
from agent_context.store import schema, writer
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy
````

**改成（2/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
    SourcePlan,
    enumerate_source,
    ingest_document,
    path_normalizer,
    persisted_ownership,
    plan_run,
)
from agent_context.store import schema, writer
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy
from agent_context.store.writer import StoredDocInfo
````


**找到（3/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python

def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )
````

**改成（3/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
class _TransactionFailed(RuntimeError):
    """Internal signal: one of reconcile's or index_paths' own transactions raised.
    Caught once at the top of reconcile_locked / index_paths_locked and mapped to
    outcome=failed/transaction_failed -- transactions already committed earlier in the
    same run stay committed (spec 6.5 point 5: each document is its own transaction),
    only the one that actually failed rolled back."""


@contextmanager
def _guarded_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """writer.transaction() whose failure is always reported as _TransactionFailed.
    Only the transaction section is wrapped: planning, enumeration and ingestion run
    outside it, so a bug in those still surfaces as the exception it is."""
    try:
        with writer.transaction(conn):
            yield
    except _TransactionFailed:
        raise
    except Exception as exc:
        raise _TransactionFailed(str(exc)) from exc


def _deferred_result(reason_code: ReasonCode, message: str | None = None) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code=reason_code, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message=message,
    )


def _deferred_schema_mismatch(db_path: Path, exc: Exception) -> RunResult:
    """reconcile and the incremental runs never migrate or replace an index: any version
    or journal mismatch, or an unreadable file, is deferred to rebuild (spec 6.2 point 4)."""
    return _deferred_result("schema_mismatch", _unreadable_index_message(db_path, exc))


def _select_reconcile_candidates(
    plan: SourcePlan, files: tuple[SourceFile, ...], stored: dict[str, StoredDocInfo], run: PlannedRun, config: AppConfig
) -> tuple[list[SourceFile], frozenset[str]]:
    """spec 6.5 step 3 candidate selection for one cleanly-enumerated source: new, or
    (mtime_ns, size) changed, or ingest_fingerprint changed, OR (spec 3.7's path-hint
    recompute gate) the adapter emits_path_hints -- that last group is unconditional,
    independent of mtime/size/fingerprint, so the gate below can compare its actual
    re-ingested result against what is stored. Vanished = stored but not in `files`;
    deleting those is unconditional for a cleanly-enumerated source (spec 6.5 point 6),
    never gated by can_remove_vanished -- that gate is about REMOVING A WHOLE SOURCE
    whose SourcePlan itself vanished, a different granularity entirely."""
    candidates: list[SourceFile] = []
    current_paths: set[str] = set()
    for f in files:
        current_paths.add(f.relative_path)
        if plan.adapter.emits_path_hints:
            candidates.append(f)
            continue
        info = stored.get(f.relative_path)
        if info is None or info.size != f.size or info.mtime_ns != f.mtime_ns:
            candidates.append(f)
            continue
        if info.ingest_fingerprint != fingerprint_for(plan, f, run, config):
            candidates.append(f)
    vanished = frozenset(stored) - current_paths
    return candidates, vanished


def _unchanged_path_hint_doc(doc: IngestedDocument, info: StoredDocInfo | None, normalizer: PathNormalizer) -> bool:
    """spec 3.7's write-skip half of the path-hint recompute gate: a freshly re-ingested
    emits_path_hints document is "unchanged" only if content_hash, ingest_fingerprint AND
    all three persisted_ownership() fields exactly match what's already stored --
    comparison must go through the SAME shared normalization writer.apply_document()
    uses, never a second, independently-drifting comparison rule."""
    if info is None:
        return False
    persisted = persisted_ownership(doc, normalizer)
    return (
        info.content_hash == doc.parsed.content_hash
        and info.ingest_fingerprint == doc.ingest_fingerprint
        and info.project_id == persisted.project_id
        and info.ownership_status == persisted.ownership_status
        and info.ownership_evidence == persisted.ownership_evidence
    )


def _apply_one_candidate(conn: sqlite3.Connection, doc: IngestedDocument | FailedDocument, plan: SourcePlan, normalizer: PathNormalizer) -> Literal["written", "error"]:
    """One document, one transaction, one generation bump (Global Constraints: every
    transaction that changes documents/chunks/policy_adjustments/derived_signals/
    ingest_errors bumps meta.index_generation before commit)."""
    with _guarded_transaction(conn):
        if isinstance(doc, FailedDocument):
            writer.apply_failed_document(conn, doc, normalizer=normalizer)
            writer.bump_generation(conn)
            return "error"
        writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)
        writer.bump_generation(conn)
        return "written"


def _delete_one_document(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> None:
    with _guarded_transaction(conn):
        writer.delete_document(conn, source_root_id, relative_path)
        writer.bump_generation(conn)


def _delete_one_vanished_source(conn: sqlite3.Connection, source_root_id: str) -> int:
    with _guarded_transaction(conn):
        (removed,) = conn.execute("SELECT COUNT(*) FROM documents WHERE source_root_id = ?", (source_root_id,)).fetchone()
        writer.delete_source(conn, source_root_id)
        writer.bump_generation(conn)
        return removed


def _run_incomplete(run: PlannedRun) -> bool:
    """Discovery or ownership resolution did not cover everything this run needed: the
    run can never be reported as a clean success, even when no enumerated source failed
    (e.g. a broken scan root that no discovered source happens to reference)."""
    return not run.discovery_complete or not run.ownership_complete


def _record_observed_manifest(
    conn: sqlite3.Connection, run: PlannedRun, plans: Sequence[SourcePlan], enum_results: dict[str, EnumerationResult]
) -> None:
    """Writes the manifest rows (source_roots for every source this run actually
    enumerated, and the repos it observed) in a transaction of their own BEFORE the first
    document transaction. They do not change searchable state, so they never bump the
    generation; writing them first means a later per-document failure cannot leave
    committed documents whose source or repo row is missing. Upsert only -- removals wait
    for the run's final transaction, once the whole run is known to be complete."""
    now = _now_iso()
    with _guarded_transaction(conn):
        writer.update_repos(conn, run.repos, complete=False, seen_at=now)
        for plan in plans:
            status = "ok" if enum_results[plan.source_root_id].error is None else "error"
            writer.upsert_source_root(conn, plan.source_root_id, plan.kind, status, now)


def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult:
    lease.ensure_active(_writer_lock_path(config))

    db_path = config.local.db_path
    if not db_path.exists():
        return RunResult(
            outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message=None,
        )
    try:
        # reconcile never migrates a schema (only rebuild does) -- allow_older_for_rebuild
        # stays False, so EITHER an older or a newer on-disk schema defers here.
        conn = schema.open_writer(db_path)
    except schema.SchemaMismatchError as exc:
        return _deferred_schema_mismatch(db_path, exc)

    started_at = _now_iso()
    documents_written = 0
    documents_deleted = 0
    ingest_errors_count = 0
    failed_sources: tuple[str, ...] = ()
    try:
        try:
            run = plan_run(config)
        except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
            conn.close()
            return _failed_result("identity_collision", str(exc))

        known_ids = {plan.source_root_id for plan in run.sources}
        if sources is not None:
            unknown = sorted(set(sources) - known_ids)
            if unknown:
                conn.close()
                return _failed_result("config_error", f"unknown source_root_id(s) requested: {unknown}")
            selected = [plan for plan in run.sources if plan.source_root_id in set(sources)]
        else:
            selected = list(run.sources)

        normalizer = path_normalizer(run, config)

        enum_results = {plan.source_root_id: enumerate_source(plan) for plan in selected}
        failed_source_ids = [sid for sid, result in enum_results.items() if result.error is not None]
        failed_sources = tuple(sorted({*failed_source_ids, *run.scan_root_errors}))
        _record_observed_manifest(conn, run, selected, enum_results)

        for plan in selected:
            enum_result = enum_results[plan.source_root_id]
            if enum_result.error is not None:
                continue

            stored = writer.stored_documents(conn, plan.source_root_id)
            candidates, vanished = _select_reconcile_candidates(plan, enum_result.files, stored, run, config)

            for f in candidates:
                doc = ingest_document(run, plan, f, config)
                if isinstance(doc, IngestedDocument) and plan.adapter.emits_path_hints and _unchanged_path_hint_doc(doc, stored.get(f.relative_path), normalizer):
                    continue
                kind = _apply_one_candidate(conn, doc, plan, normalizer)
                if kind == "written":
                    documents_written += 1
                else:
                    ingest_errors_count += 1

            for relative_path in sorted(vanished):
                _delete_one_document(conn, plan.source_root_id, relative_path)
                documents_deleted += 1

        incomplete = bool(failed_source_ids) or _run_incomplete(run)
        clean = sources is None and not incomplete
        # One definition on purpose: a source that is merely absent from this run's plan
        # is only provably gone when every other source was enumerated, so any listing
        # failure (not just discovery or repo errors) must keep removals off.
        can_remove_vanished = clean

        if can_remove_vanished:
            planned_ids = {plan.source_root_id for plan in run.sources}
            for stale_id in sorted(writer.stored_source_root_ids(conn) - planned_ids):
                documents_deleted += _delete_one_vanished_source(conn, stale_id)

        now = _now_iso()
        with _guarded_transaction(conn):
            if can_remove_vanished:
                writer.update_repos(conn, run.repos, complete=True, seen_at=now)
            if clean:
                current_generation = conn.execute("SELECT index_generation FROM meta").fetchone()[0]
                writer.set_meta(conn, "last_clean_generation", str(current_generation))
            writer.set_meta(conn, "last_reconcile_started_at", started_at)
            writer.set_meta(conn, "last_reconcile_completed_at", now)
            status_value = "succeeded" if not incomplete and ingest_errors_count == 0 else (
                "partial" if incomplete else "completed_with_errors"
            )
            writer.set_meta(conn, "last_reconcile_status", status_value)
    except _TransactionFailed as exc:
        result = _failed_result(
            "transaction_failed", str(exc), documents_written=documents_written, documents_deleted=documents_deleted,
            ingest_errors=ingest_errors_count, failed_sources=failed_sources, index_generation=_current_generation(conn),
        )
        conn.close()
        return result
    except Exception:
        conn.close()
        raise

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()

    if incomplete:
        outcome: RunOutcome = "partial"
    elif ingest_errors_count > 0:
        outcome = "completed_with_errors"
    else:
        outcome = "succeeded"

    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=documents_deleted,
        ingest_errors=ingest_errors_count, failed_sources=failed_sources, clean=clean,
        index_generation=new_generation, message=None,
    )


def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult:
    lock_path = _writer_lock_path(config)
    try:
        with WriterLock(lock_path, wait_seconds=wait_seconds) as lease:
            return reconcile_locked(config, lease, sources=sources)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )

````


- [ ] **Step 6：執行測試確認通過**

<!-- run: {"expect": "pass", "contains": ["54 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_reconcile.py tests/store/test_sync_rebuild.py
````

Expected: `54 passed`（28 個 reconcile + Task 7 的 26 個 rebuild 測試仍通過）。

- [ ] **Step 7：Commit**

<!-- exec -->
````bash
git add src/agent_context/store/sync.py tests/store/test_sync_reconcile.py
git commit -q -m "Add reconcile" -m "reconcile_locked/reconcile implement spec 6.5-6.6: per-document transactions that each bump the index generation, the emits_path_hints recompute gate, isolated per-source failures reported as partial, and whole-source removal gated by can_remove_vanished."
````

<!-- verify-task: 8 -->


---

### Task 9：`index --paths`

**Files：**
- Modify: `src/agent_context/store/sync.py`
- Modify: `src/agent_context/store/schema.py`（`open_reader` 先以 immutable 連線確認主檔身分，再以一般唯讀連線讀 `schema_version` 與 journal mode，並新增 `JournalModeError`）
- Test: `tests/store/test_sync_index_paths.py`

**Interfaces：**

- Consumes：Task 8 的 `_TransactionFailed`、`_apply_one_candidate`、`_delete_one_document`、`_unchanged_path_hint_doc`、`_record_observed_manifest`、`_deferred_result`、`_deferred_schema_mismatch`；Part A 的 `ownership.slug.canonical_path(path, strict=...)`、`pipeline.enumerate_source`、`schema.open_reader`（preflight）。
- Produces：兩層進入點，共用同一個處理核心。
  - raw path 層（hook 與手動 CLI）：`index_paths_locked(config, lease, paths, *, cwd)`、`index_paths(config, paths, *, cwd, wait_seconds=0.0)`；內部的 `_resolve_target_path(path, cwd)`、`_claim_raw_paths`。
  - identity 層（Plan 2b 處理已認領的 marker）：`index_identities_locked(config, lease, identities)`、`index_identities(config, identities, *, wait_seconds=0.0)`，`identities` 是 `Sequence[tuple[str, str]]`（`(source_root_id, relative_path)`）；內部的 `_claim_identities`。本計畫**不**新增對應的 CLI 子命令，Plan 2b 在程式內呼叫。
  - 共用：`_index_claim_locked`（處理核心）、`_preflight_existing_index`、`_index_with_preflight`；填寫 Task 7 新增的 `RunResult.processed`（兩個進入點都會填，結果分類見設計摘要與差異第 3 點）。
  - `schema.JournalModeError`（`RuntimeError` 的子類別；`open_reader` 在版本相符但 journal 不是 WAL 時 raise）。`schema.open_reader` 的兩階段開檔（差異第 6 點）。

**Interfaces（骨架原文）：**

```python
def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult
def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult
```

wrapper 先做唯讀 preflight（spec 6.2）：DB 不存在 → deferred／`no_index`、schema 不符 → deferred／`schema_mismatch`，兩者都**不嘗試取得 writer lock**；preflight 通過才取 lock。相對路徑依 `cwd` 解析（不使用 process cwd）。存在的路徑以 strict canonical 定位；不存在的路徑往上找最近一個仍存在、可 strict canonical 的祖先，再接回缺少的路徑段，之後才做 containment 與 glob 判定；任何一步無法驗證 → fail closed（不寫入、該路徑記為未處理，整體仍 exit 0）。來源對應：依本次 `plan_run` 的 `run.sources` 判定（包含 static root 與本次 discovery 到的 repo source），不從 DB 的 `repos` 表還原。一個路徑可能同時屬於多個 `SourcePlan`（例如兩個 static root 指向同一路徑或互相巢狀，或 static root 與 discovered repo 重疊）；document identity 是 `(source_root_id, relative_path)`（spec 5.1），所以必須處理**所有**符合條件的 `SourcePlan`，各自更新或刪除自己的 document，不得任選一個。符合條件：位於該 source 的 root 內，且相對路徑符合該 kind 的 include、不符合 exclude（segment-aware）。所屬 source 有 `planned_error` 或列舉錯誤 → 該 source 的這個路徑 fail closed（不寫入、不刪除，留給 reconcile），其他符合的 source 照常處理。

`index --paths` 的 meta 規則（spec 5.7）：不更新 `meta.last_reconcile_*`，也永遠不更新 `last_clean_generation`。不屬於任何來源 → succeeded、0 寫入。lock busy（wrapper）→ deferred／`lock_busy`。測試涵蓋：整個父目錄已刪除的路徑、symlink 祖先、root 外路徑、exclude 命中、同一路徑命中多個 source（兩個 static root 指向同一路徑、巢狀 root、static root 與 repo 重疊，各自的 document 都要更新或刪除）、preflight 不取鎖（以 subprocess 持鎖仍得到 no_index／schema_mismatch 而非 lock_busy）。檔案不存在且所屬 root 可正常列舉 → 刪除；root 不可列舉 → 不刪。


**設計摘要（實作以此為準）：**

- **兩層契約（Round 4 審查結論，spec 6.2 第 2 步與 6.6）。** Round 3 把「root 外的 raw path 一律回 `partial`、exit 1」，混淆了兩件事：還沒建立 marker 的輸入，與已經認領的 marker identity。審查者實測：一個 static root 與一個 discovered repo 都涵蓋同一個檔案，正常 rebuild 之後破壞 repo 的 HEAD，repo 的 plan 變成 `planned_error` 且 `root_path=None`；同一路徑仍由 static root 處理，`index_paths` 回 `succeeded`、`processed` 只有 static 的 identity、`failed_sources` 為空。如果 repo 的 marker 在破壞前就已被認領，這次執行回報 `succeeded` 等於替 repo 的 marker 重設了 incremental failure。兩層各自的規則：
  - **raw path 層（`index_paths`，hook 與手動 CLI）**：輸入是還沒有 marker 的原始路徑。spec 6.2 第 2 步規定，路徑不在 root 內、不符合白名單、或前置驗證無法解析時，hook 在建立 marker 之前就直接 exit 0；所以這一層同樣把它們當作 no-op：outcome `succeeded`、不列入 `processed`、CLI exit 0（恢復骨架原本的契約，取代 Round 3 的 `partial`）。只有「能對應到本次 plan 某個 source 的 identity」的路徑才成為處理目標，也就是這一層的 claimed 集合。
  - **identity 層（`index_identities`，Plan 2b 使用）**：輸入是呼叫端已經認領的 `(source_root_id, relative_path)`，claimed 集合由呼叫端決定。`partial` 若且唯若 `claimed − processed` 不為空：source 不在目前 plan、帶有 `planned_error`、`root_path` 為 `None`、或列舉失敗，該 identity 都不列入 `processed`；即使同一個實體路徑已經由另一個重疊的 source 成功處理，未完成的 claimed identity 仍然讓結果成為 `partial`，造成未處理的 `source_root_id` 記在 `failed_sources`。全部 claimed 都已處理就是 `succeeded`；DB 交易失敗是 `failed` 且 `processed` 為空。
  - **共用同一個處理核心 `_index_claim_locked`**：兩層只負責把輸入換成 claimed 集合（`_claim_raw_paths`、`_claim_identities`），列舉、寫入、刪除、manifest、交易失敗映射、`processed` 與 outcome 的判定都在核心裡，沒有第二份判定邏輯。
- 公開 wrapper 先做唯讀 preflight（`_preflight_existing_index`）：DB 不存在 → `deferred`／`no_index`；`schema.open_reader` 遇到 `SchemaMismatchError` 或 `JournalModeError` → `deferred`／`schema_mismatch`（版本無法讀取或不是 WAL 時，`message` 依 Task 7 差異第 9 點寫出檔案絕對路徑與人工移除指示）。兩者**都在建立 `WriterLock` 之前**回傳（鎖檔甚至不會被建立）。通過後才取鎖；`WriterLockBusy` → `deferred`／`lock_busy`。取鎖之後 DB 仍可能被別的程序換掉，所以 `*_locked` 核心開啟 DB 時同樣把「檔案消失」與 `SchemaMismatchError` 轉成 `deferred`（`no_index`／`schema_mismatch`），不是往外拋。`*_locked` 本身只在取得 lease 之後才會被呼叫，lease 檢查不通過依然直接 raise。
- `_resolve_target_path`：相對路徑以呼叫端的 `cwd` 解析；存在的路徑以 `canonical_path(strict=True)` 定位；不存在的路徑往上找最近仍存在的祖先，嚴格 canonical 後接回缺少的路徑段；每一步都無法驗證（直到檔案系統根目錄都不存在、或祖先無法 canonical）→ 回傳 `None`，該路徑不產生任何 claimed identity（raw path 層的 no-op）。
- raw path 層的來源對應依本次 `plan_run` 的 `run.sources`，**不是第一個符合就停**：對每個 `root_path` 不為 `None` 且路徑位於其 canonical root 內的 `SourcePlan` 各自認領一個 identity（兩個 static root 指向同一路徑、巢狀 root、static root 與 discovered repo 重疊，各自更新或刪除自己的 document）。有 `planned_error`（且 `root_path` 不為 `None`）→ 該 identity 已認領但無法處理，所屬 source 列入 `failed_sources`，結果為 `partial`，其餘符合的 source 照常。實際管線產生的 `planned_error` 計畫（git_error／ambiguous repo、scan root 錯誤）沒有 `root_path`，路徑對應不到它們，所以在 raw path 層是 no-op；真正帶 `root_path` 的 `planned_error` 以測試中替換 `plan_run` 結果的方式涵蓋。
- identity 層的 claimed 集合直接來自輸入（重複的 identity 只算一次）。核心以 `relative_path` 查 adapter 的列舉結果，不需要實際組出絕對路徑；`root_path` 在這一層只用來判斷「這個 source 能不能由目前的 plan 還原」（`None` 代表不能）。
- **依 document identity 去重。** 每個路徑解析成 canonical 之後對應到 `(source_root_id, relative_path)`，以這個 identity 為 key 收集目標；同一路徑重複輸入、或以 symlink 拼法與實際路徑各輸入一次，每個 identity 都只處理一次（只寫一份、只遞增一次 generation，刪除也只計一次）。兩個不同的 source 命中同一個實體檔案是不同的 identity，仍各自處理。
- include／exclude 不在 sync 層重做一份：對每個目標 source 以 `enumerate_source` 取得**該 adapter 認定**的檔案清單（同一 invocation 內以 `source_root_id` 快取，多個目標不重複列舉），再用相對路徑查表。找得到 → ingest 並套用（`emits_path_hints` 沿用 Task 8 的 gate）；找不到且 DB 有該列 → 刪除；列舉出錯 → fail closed、不寫不刪。找不到、DB 也沒有該列時分兩種：raw path 在磁碟上存在（exclude 命中、include 不符，或不是一般檔案）→ 白名單外，沒有 document identity，不列入 `processed`（spec 6.2 第 2 步）；磁碟上不存在（已刪除的檔案或目錄）→ 沒有事可做，列入 `processed`。identity 層沒有「白名單外」的概念：已認領的 marker 必須能被關閉，所以同樣的狀態一律視為已處理。
- 先收集所有目標、對命中的 source 列舉，再以 Task 8 的 `_record_observed_manifest` 在**第一份文件的 transaction 之前**，用一個獨立交易對**實際列舉過**的 source `upsert_source_root`（列舉失敗記為 `error`，沒列舉就不寫），並 `update_repos(complete=False)` upsert 本次觀察到的 repo；完全沒有可列舉的目標時不寫任何東西。不更新 `meta.last_reconcile_*`，永遠不更新 `last_clean_generation`，`clean` 恆為假。每份文件的 transaction 與 Task 8 相同（逐筆 bump generation），任何交易失敗都映射成 `failed`／`transaction_failed`，並回報已 commit 的計數與 DB 當下的 `index_generation`。
- **結果分類只依 claimed identity 判定（spec 6.6 incremental 的契約）。** 「已處理」＝這次確定完成、可以放心清掉 marker：內容未變而不寫入（`emits_path_hints` gate 判定相同，或沒有事可做）、刪除、寫入成功、寫入 `ingest_errors` 都算。所有 claimed 都已處理 → `succeeded`（單一文件的 ingest error 照實計入 `ingest_errors`，但 outcome 不是 `completed_with_errors`）。有任何 claimed 沒有處理 → `partial`：所屬 source 列舉失敗、帶 `planned_error`、`root_path` 為 `None`、或不在目前 plan（這些 source 列入 `failed_sources`）；`message` 說明有幾個 claimed 文件未處理。DB 交易失敗 → `failed`／`transaction_failed`，`processed` 為空 tuple（本次認領的 marker 全部放回，重跑是安全的），計數仍如實回報已 commit 的部分。
- **`processed` 欄位**：依 identity 排序、不重複的 `(source_root_id, relative_path)`，只列確定處理完成的 identity。兩個 source 命中同一路徑時各自獨立判定：一個成功、一個列舉失敗時，只有成功的 identity 在 `processed`，失敗的 source 在 `failed_sources`。與 claimed 無關的全域 `discovery_complete`／`ownership_complete` 不完整（沒有被任何目標引用的壞 scan root、slug index 錯誤）屬於 reconcile 的責任，不影響 outcome，也不列入 `failed_sources`；被指定的文件仍照常處理（ownership 不完整時依 Plan 1 規則降為 unknown／manual-only，fingerprint 已包含拓撲錯誤，修好之後會自動重新 ingest）。
- 效能：目前每次呼叫都對命中的 source 做一次完整 `enumerate_source`。依前置文件第 5 項，量測之前不做任何最佳化；是否需要 invocation-local 快取待 Task 11 的量測後由 owner 決定。

**與骨架的差異：**

1. **「檔案不存在且所屬 root 可正常列舉 → 刪除；root 不可列舉 → 不刪」以「這次對該 source 的 `enumerate_source` 是否成功」判定。** 骨架另有「`planned_error` 或列舉錯誤」兩種寫法，兩者在實作中分別對應 `plan.planned_error`（列舉前就知道的錯誤）與 `enumerate_source(...).error`（列舉時發生的錯誤）。沒有另外的檔案系統存在性檢查來決定刪除，因為 adapter 的列舉結果同時已經反映 include／exclude 與檔案是否存在。
2. **include／exclude 判定交給 adapter 的列舉結果，而不是 sync 層另寫 glob 比對。** 結果與骨架描述的「位於 root 內、符合 include、不符合 exclude（segment-aware）」一致，且避免兩份 glob 規則漂移。唯一用到檔案系統存在性的地方是 raw path 的「白名單外」判定（見設計摘要），它只決定要不要把 identity 列入 `processed`，不影響寫入與刪除。
3. **結果分類改為兩層契約，取代骨架中的三句話、Round 2 與 Round 3 的做法（審查結論）。** 骨架寫「任何一步無法驗證 → fail closed（……整體仍 exit 0）」與「不屬於任何來源 → succeeded、0 寫入」；Round 2 為了避免全域不完整被當成成功，讓 `index_paths` 在 `discovery_complete`／`ownership_complete` 為假時回報 `partial`；Round 3 依 spec 6.6 新增的 incremental `partial` 列，把「路徑無法解析、不屬於任何 source」也改成 `partial`。Round 4 的審查結論指出 Round 3 混淆了還沒建立 marker 的輸入與已認領的 marker identity：
   - **raw path 層回到骨架原本的契約**（依 spec 6.2 第 2 步：路徑在 root 外、不符合白名單、或前置驗證無法解析時，hook 在建立 marker 之前就以 exit 0 結束）：這些路徑是 no-op，`succeeded`、不列入 `processed`、CLI exit 0。Round 3 對應的測試（root 外路徑、git_error repo 底下的路徑、無法解析的路徑）已改回新契約，並把 exclude 命中與 include 不符分開驗證；既有的 raw path 契約測試（新增／修改／刪除、父目錄不存在、symlink 祖先、同一路徑命中多個 source、`planned_error`、列舉失敗、path-hint 未變、ingest error、交易失敗、重複路徑去重）不變。
   - **identity 層承接 spec 6.6 的 incremental `partial` 契約**：source 不在目前 plan、帶有 `planned_error`、`root_path` 為 `None`、列舉失敗的 claimed identity，都不列入 `processed` 並讓結果成為 `partial`（`claimed − processed` 不為空），即使同一個實體路徑已由另一個重疊的 source 處理成功。
   - 與目標無關的全域不完整不影響 outcome（推翻 Round 2 第 4 點中對 `index_paths` 的部分，reconcile 維持 `partial`）；單一文件的 ingest error 不是 `completed_with_errors`（已寫入 `ingest_errors` 就算處理完成）。
4. **`processed` 只是執行結果的一部分；marker 的認領、刪除與放回屬於 Plan 2b。** sync 層只負責誠實列出已處理的 identity，並在 `failed` 時回傳空 tuple；Plan 2b 以 `index_identities` 傳入它認領的 identity，對照 `processed` 處理 marker，沒有列出的一律保留。本計畫沒有為 identity 層新增 CLI 子命令。
5. **`*_locked` 核心開啟 DB 失敗時回報 `deferred`，不再 raise。** 骨架與先前版本寫「違反前提時 `open_writer` 的例外往外拋」。wrapper 的 preflight 與取鎖之間，DB 可能被別的程序換掉（取鎖之前它不受保護），Plan 2b 又會直接呼叫 `*_locked`，所以把「檔案已消失」與 `SchemaMismatchError` 轉成 `deferred`（`no_index`／`schema_mismatch`）。lease 檢查仍是直接 raise。
6. **修改 Part A 檔案 `schema.py` 的 `open_reader`。** 原本先檢查 journal mode，再讀版本：任意非 SQLite 的檔案在 `PRAGMA journal_mode` 就拋 `sqlite3.DatabaseError`；空檔與沒有 meta 表的外來 SQLite（journal 為 DELETE）則拋 `RuntimeError`，讓 `index --paths` 在 preflight 就崩潰。改成先讀 `schema_version`（Task 7 已讓 `_read_schema_version` 把 `DatabaseError` 當作無法讀取），版本不符或無法讀取一律 `SchemaMismatchError`；版本相符才檢查 journal mode，不是 WAL 時 raise `JournalModeError`（仍是 `RuntimeError` 的子類別，Part A 既有的 `test_open_reader_verifies_wal_journal_mode` 不用改）。選擇「先讀版本」而不是「把 journal 不符一律當作 schema_mismatch」：前者保留 Part A 對「我們的 DB 卻不是 WAL」的獨立例外，也讓外來檔案先被認出是外來的；兩個步驟都只是讀取，reader 不改寫 DB。preflight 同時接住兩種例外。

   **第二個修正：外來的 WAL 模式 SQLite 不得留下 sidecar（Round 5 審查結論）。** 審查者在 `8f5a44d` 實測：沒有 `meta` 表的外來 WAL 模式 SQLite（建立端關閉後目錄裡只有 8192 bytes 的 `index.db`）經過 `open_reader` 會正確拋出 `SchemaMismatchError`，目錄卻多出 `index.db-shm`（32768 bytes）與 `index.db-wal`（0 bytes）；`index_paths` 與 `index_identities` 的 preflight 走同一條路徑，回傳 `deferred`／`schema_mismatch` 之後一樣留下這兩個檔案。依 SQLite 官方文件（<https://www.sqlite.org/wal.html>），唯讀的 WAL 連線在目錄可寫時仍會建立 `-shm`／`-wal`；只有 `immutable=1` 不會（<https://www.sqlite.org/uri.html>）。這違反 `open_reader` 唯讀與 preflight 不改動檔案的契約。但 immutable 不能用在一般 reader：它會忽略 WAL，審查者實測，對有效的 DB 做未 checkpoint 的 WAL 更新後，immutable 讀到的是主檔的舊 `schema_version`，只有 `mode=ro` 才讀得到 WAL 裡的新值。所以 `open_reader` 改成兩階段：
   1. **身分檢查（immutable）。** 以 `mode=ro&immutable=1` 開一個連線，只確認主檔的 `meta.schema_version` 能否讀成整數（沿用 `_read_schema_version` 的規則，任何 `sqlite3.DatabaseError` 也算讀不出來）。讀不出來就關閉連線並 raise `SchemaMismatchError(found=None)`，這條路徑從頭到尾不以一般模式開啟，外來檔案不會多出任何檔案。這一步只比對「是不是我們的資料庫」，不比對版本值，所以主檔版本較舊、WAL 裡已經重建為新版的 DB 仍會進入第二階段。
   2. **正式讀取（`mode=ro`）。** 身分成立後關閉 immutable 連線，改以一般的 `mode=ro` 開啟，重新讀取 `schema_version` 與 journal mode，套用上面的規則（版本不符 → `SchemaMismatchError`，較新者由呼叫端判定為 `schema_newer`；不是 WAL → `JournalModeError`），並回傳這條一般連線，讓呼叫端讀得到尚未 checkpoint 的 WAL。immutable 連線永遠不會被回傳。

   取捨：身分只看主檔，所以一個資料全在 WAL、主檔還沒有 `meta` 的資料庫會被判成外來檔案；從 `create_temp_database`／`publish_temp_database` 的流程判斷，我們的寫入端不會產生這種狀態（首次建置先 checkpoint，且 WAL 檔還在就拒絕發布），這是依程式碼的推論，沒有另外的測試。另外，immutable 連線讀取時不持有任何鎖；推測若同一時間有 checkpoint 正在改寫主檔，可能讀到不一致的頁面而被誤判為讀不出來，後果是 preflight 多回報一次 `deferred`／`schema_mismatch`，下一次執行會恢復，這個情境沒有實測。writer 端已逐一檢查（`open_writer`、rebuild 讀版用的 `open_writer(..., allow_older_for_rebuild=True)`、reconcile 與 `*_locked` 核心）：它們都是讀寫連線，在外來 WAL 檔上讀完版本後關閉，SQLite 會移除自己建立的 `-wal`／`-shm`、主檔位元組不變，所以不需要改動，測試只新增 `foreign_wal_sqlite_without_meta` 這個檔案種類固定。

- [ ] **Step 1：寫 `tests/store/test_sync_index_paths.py`（新檔案，完整內容）**

涵蓋骨架點名的全部情境與兩層契約。

**raw path 層（`index_paths`）：** preflight 的 `no_index`／`schema_mismatch` 且不建立鎖檔；**以 subprocess 持鎖時 preflight 仍得到 `no_index`（不是 `lock_busy`）**；DB 存在時 subprocess 持鎖 → `lock_busy`；新增／修改／刪除單一路徑且 `last_reconcile_*`、`last_clean_generation` 不變；整個父目錄已刪除的路徑（不崩潰，沒有東西可更新，仍算已處理）；經 symlink 祖先定位；root 外路徑是 no-op（`succeeded`、不在 `processed`、generation 不變，spec 6.2 第 2 步）；exclude 命中與 include 不符都是白名單外的 no-op，已索引文件因設定新增 exclude 而成為 stale row 時則刪除並列入 `processed`；同一路徑命中多個 source 的三種設定（兩個 static root 指向同一路徑、巢狀 root、static root 與 repo 重疊）；git_error repo 底下的路徑（plan 沒有 `root_path`）與無法解析的路徑（`canonical_path(strict=True)` 失敗）都是 no-op，同一次呼叫的其他路徑照常處理；static root 與 repo 重疊、repo 被破壞後，raw path 由 static root 處理（`succeeded`、`processed` 只有 static 的 identity）；帶 `root_path` 的 `planned_error` 與目標 source 列舉失敗時 `partial`、既有文件保留；兩個重疊 source 一個列舉失敗時依 identity 分開；內容未變的 path-hint 文件不寫入但列在 `processed`；已索引文件改成 invalid UTF-8 後 `succeeded`、`ingest_errors=1`、該 identity 在 `processed`；新 repo（新 source）加上第二份文件失敗時 manifest 已寫入、計數與 generation 和 DB 一致；manifest 交易（`update_repos`、`upsert_source_root`）注入失敗都回報 `failed`／`transaction_failed`；部分文件已 commit 之後交易失敗時 `failed` 且 `processed` 為空；沒有 source 引用的壞 scan root 與 slug index 錯誤都不影響結果；`schema_version` 不是數字時 preflight 回報 `deferred`／`schema_mismatch`；同一路徑重複輸入、以 symlink 拼法與實際路徑各輸入一次、已消失的路徑重複輸入，都只處理一次；偽造 lease 不寫 DB。

**identity 層（`index_identities`）：** static root 與 repo 重疊，先正常 rebuild，再破壞 repo 的 HEAD 並修改檔案，傳入兩個 identity：static 的在 `processed`、repo 的不在、`partial`、`failed_sources` 含 repo 的 `source_root_id`、repo 的既有文件保留；no-op、刪除、寫入、`ingest_errors` 都列入 `processed` 且 `succeeded`；白名單外但存在的檔案在 identity 層仍算已處理；重複 identity 只處理一次；空輸入 `succeeded` 不寫入；source 不在目前 plan、source 列舉失敗、plan 帶 `planned_error` 或 `root_path` 為 `None`（參數化）都是 `partial` 且該 identity 不在 `processed`；部分文件已 commit 後交易失敗時 `failed` 且 `processed` 為空；no_index 時不取鎖就 `deferred`、持鎖時 `lock_busy`、偽造 lease 不寫 DB。

**無法讀取或不屬於我們的 DB（兩個進入點）：** 任意 bytes、空檔、沒有 meta 表的外來 SQLite（journal 為 DELETE 與 WAL 各一）四種情況乘上 `index_paths`／`index_identities`，都回報受控的 `deferred`／`schema_mismatch`、`message` 含 DB 的絕對路徑與「手動移除再 rebuild」的指示、檔案位元組（含 `-wal`／`-shm`／`-journal` 是否存在）不變、不建立鎖檔；版本相符但 journal 不是 WAL 同樣處理；`*_locked` 核心在 preflight 之後才發現 DB 不可用時，回報 `deferred` 而不是 raise。

**`open_reader` 本身（兩階段開檔）：** 四種外來檔案各自 raise `SchemaMismatchError(found=None)`，且 `index.db*` 的檔案集合與每個檔案的位元組不變（外來 WAL 檔的 fixture 在建立端關閉後確認沒有 sidecar）；有效 DB 的主檔 `index_generation` 是舊值、未 checkpoint 的 WAL 裡是新值（writer 連線保持開啟，且關閉自動 checkpoint）時，回傳的 reader 讀到新值，證明它不是 immutable 連線；同樣的情境把 `schema_version` 在 WAL 裡改成 `SCHEMA_VERSION + 1`，`open_reader` 以 WAL 的值判定為版本不符（`found == SCHEMA_VERSION + 1`），而不是用主檔的值放行。後兩個測試在兩階段修正之前就會通過（Part A 的 `open_reader` 本來就是一般 `mode=ro`），它們的作用是擋住「把整個 reader 改成 immutable」這種修法，有效性由 Task 10 的 M7 證明。

<!-- write: tests/store/test_sync_index_paths.py -->
````python
import dataclasses
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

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
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import EnumerationResult
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease, WriterLock


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=("drafts/**",), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=(), policy_overrides=None):
    policies = {
        "approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy(),
        "codex_rollout_summaries": _codex_policy(),
    }
    policies.update(policy_overrides or {})
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies=policies, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _one_root_config(tmp_path, *, source_root_id="approved-memory", root_dir="approved"):
    root = SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / root_dir, canonical=True, required=True)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump_documents(db_path: Path) -> list[dict]:
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)["documents"]
    finally:
        conn.close()


def _meta(db_path: Path) -> dict:
    conn = schema.open_reader(db_path)
    try:
        return dict(schema.read_meta(conn))
    finally:
        conn.close()


def test_index_paths_defers_without_lock_when_no_index(tmp_path):
    config = _one_root_config(tmp_path)
    lock_path = config.local.state_dir / "writer.lock"

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    # The read-only preflight never even calls WriterLock -- the lock file is never
    # created by a deferred-before-locking call (spec 6.2 point 4).
    assert not lock_path.exists()


def test_index_paths_defers_without_lock_when_schema_mismatch(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()
    lock_path = config.local.state_dir / "writer.lock"

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    assert not lock_path.exists()


def test_index_paths_defers_when_the_stored_schema_version_is_not_a_number(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 'abc'")
    conn.close()

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta", "foreign_wal_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        journal_mode = "WAL" if kind == "foreign_wal_sqlite_without_meta" else "DELETE"
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.execute("INSERT INTO notes VALUES ('data that belongs to someone else')")
        conn.close()
        # Closing the last connection of a WAL database removes -wal/-shm; a foreign file
        # at rest has no sidecars, so any sidecar a later test sees was created by the code under test.
        assert [p.name for p in db_path.parent.glob(db_path.name + "*")] == [db_path.name]


def _index_files(db_path: Path) -> dict[str, bytes]:
    """Every byte of the index and of its -wal/-shm/-journal companions, so that a reader
    which merely opened the file (and thereby created or rewrote anything) shows up."""
    return {p.name: p.read_bytes() for p in sorted(db_path.parent.glob(db_path.name + "*"))}


def _assert_names_the_file_and_the_manual_removal(message, db_path: Path) -> None:
    assert message is not None
    assert str(db_path) in message
    assert "remove" in message
    assert "rebuild" in message


def _incremental_call(entry: str, config, tmp_path):
    if entry == "index_paths":
        return sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
    return sync.index_identities(config, [("approved-memory", "a.md")])


@pytest.mark.parametrize("entry", ["index_paths", "index_identities"])
@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind, entry):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = _incremental_call(entry, config, tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before
    assert not (config.local.state_dir / "writer.lock").exists()


@pytest.mark.parametrize("entry", ["index_paths", "index_identities"])
def test_incremental_run_defers_a_non_wal_index_that_carries_our_schema_version(tmp_path, entry):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    schema.create_schema(conn)
    conn.close()
    before = _index_files(config.local.db_path)

    result = _incremental_call(entry, config, tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_incremental_locked_entry_points_defer_instead_of_raising_when_the_index_became_unusable(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    # The wrapper's preflight ran earlier; the file may have been swapped before the lock.
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        by_path = sync.index_paths_locked(config, lease, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        by_identity = sync.index_identities_locked(config, lease, [("approved-memory", "a.md")])

    for result in (by_path, by_identity):
        assert result.outcome == "deferred"
        assert result.reason_code == "schema_mismatch"
        _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_open_reader_rejects_a_foreign_file_without_creating_or_changing_anything(tmp_path, kind):
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = _index_files(db_path)

    with pytest.raises(schema.SchemaMismatchError) as excinfo:
        schema.open_reader(db_path)

    assert excinfo.value.found is None
    assert _index_files(db_path) == before


def _open_index_whose_wal_is_ahead_of_its_main_image(db_path: Path) -> sqlite3.Connection:
    """A valid index with every later change left in the WAL: the returned writer connection
    must stay open, because closing the last connection would checkpoint the WAL away."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    writer = sqlite3.connect(str(db_path), isolation_level=None)
    writer.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(writer)
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    return writer


def _main_image_meta(db_path: Path, column: str):
    """Reads the database file alone, as an immutable connection does: the WAL is ignored."""
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        return conn.execute(f"SELECT {column} FROM meta").fetchone()[0]
    finally:
        conn.close()


def test_open_reader_returns_a_reader_that_sees_changes_still_in_the_wal(tmp_path):
    db_path = tmp_path / "state" / "index.db"
    writer = _open_index_whose_wal_is_ahead_of_its_main_image(db_path)
    try:
        writer.execute("UPDATE meta SET index_generation = 41")
        assert _main_image_meta(db_path, "index_generation") == 0

        reader = schema.open_reader(db_path)
        try:
            assert schema.read_meta(reader)["index_generation"] == 41
        finally:
            reader.close()
    finally:
        writer.close()


def test_open_reader_judges_the_schema_version_by_the_wal_not_by_the_main_image(tmp_path):
    db_path = tmp_path / "state" / "index.db"
    writer = _open_index_whose_wal_is_ahead_of_its_main_image(db_path)
    try:
        writer.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        assert _main_image_meta(db_path, "schema_version") == schema.SCHEMA_VERSION

        with pytest.raises(schema.SchemaMismatchError) as excinfo:
            schema.open_reader(db_path)

        assert excinfo.value.found == schema.SCHEMA_VERSION + 1
    finally:
        writer.close()


_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""


def _spawn_lock_holder(lock_path: Path, hold_seconds: float) -> subprocess.Popen:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    repo_src = Path(__file__).resolve().parent.parent.parent / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    proc = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), str(hold_seconds)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    line = proc.stdout.readline()
    assert line.strip() == "locked"
    return proc


def _reap(holder: subprocess.Popen) -> None:
    holder.wait(timeout=5)
    holder.stdout.close()
    holder.stderr.close()
    assert holder.returncode == 0


def test_index_paths_preflight_ignores_lock_contention_when_no_index(tmp_path):
    # Task 9's required test: preflight must defer on no_index/schema_mismatch WITHOUT
    # ever attempting the lock -- proven here by holding the lock in a subprocess and
    # confirming the result is still no_index (not lock_busy), and returns immediately.
    config = _one_root_config(tmp_path)
    lock_path = config.local.state_dir / "writer.lock"
    holder = _spawn_lock_holder(lock_path, hold_seconds=2.0)
    try:
        result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        assert result.outcome == "deferred"
        assert result.reason_code == "no_index"
    finally:
        _reap(holder)


def test_index_paths_wrapper_returns_lock_busy_when_db_exists_and_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    lock_path = config.local.state_dir / "writer.lock"
    holder = _spawn_lock_holder(lock_path, hold_seconds=1.0)
    try:
        result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        _reap(holder)


def test_index_paths_writes_a_new_file_updates_an_existing_one_and_deletes_a_vanished_one(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    meta_after_rebuild = _meta(config.local.db_path)

    # New file.
    _write(tmp_path / "approved" / "c.md", b"---\nname: c\n---\nBody three.\n")
    result_new = sync.index_paths(config, [tmp_path / "approved" / "c.md"], cwd=tmp_path)
    assert result_new.outcome == "succeeded"
    assert result_new.documents_written == 1
    assert result_new.processed == (("approved-memory", "c.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "b.md", "c.md"}

    # Updated file.
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    result_update = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
    assert result_update.outcome == "succeeded"
    assert result_update.documents_written == 1
    assert result_update.processed == (("approved-memory", "a.md"),)

    # Vanished file: deleted because its root (approved-memory) enumerates cleanly.
    (tmp_path / "approved" / "b.md").unlink()
    result_delete = sync.index_paths(config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)
    assert result_delete.outcome == "succeeded"
    assert result_delete.documents_deleted == 1
    assert result_delete.processed == (("approved-memory", "b.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "c.md"}

    # index --paths never touches last_reconcile_*/last_clean_generation: all three
    # index_paths calls above must leave them exactly as the initial rebuild left them.
    meta = _meta(config.local.db_path)
    assert meta["last_reconcile_started_at"] == meta_after_rebuild["last_reconcile_started_at"]
    assert meta["last_reconcile_completed_at"] == meta_after_rebuild["last_reconcile_completed_at"]
    assert meta["last_clean_generation"] == meta_after_rebuild["last_clean_generation"] == 1


def test_index_paths_missing_parent_directory_is_fail_closed_not_a_crash(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    # The whole subdirectory the path would have lived under was removed.
    result = sync.index_paths(config, [tmp_path / "approved" / "gone-dir" / "gone.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.documents_deleted == 0
    assert result.processed == (("approved-memory", "gone-dir/gone.md"),)  # nothing stored, nothing to do


def test_index_paths_resolves_through_a_symlinked_ancestor(tmp_path):
    # The configured root itself stays a real directory (Part A's secure dir-fd walker
    # opens the root with O_NOFOLLOW and rejects a symlinked root outright -- unrelated
    # to Task 9). What Task 9 must get right is resolving a HOOK-supplied path that
    # addresses the same file through a DIFFERENT, symlinked ancestor.
    real_root = tmp_path / "approved"
    real_root.mkdir()
    _write(real_root / "a.md", b"---\nname: a\n---\nBody.\n")
    alias = tmp_path / "alias-to-approved"
    alias.symlink_to(real_root, target_is_directory=True)

    config = _one_root_config(tmp_path)
    assert sync.rebuild(config).outcome == "succeeded"

    _write(real_root / "b.md", b"---\nname: b\n---\nBody two.\n")
    # Address the new file THROUGH the symlinked alias -- canonical resolution must
    # still land it inside the real, configured root.
    result = sync.index_paths(config, [alias / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "b.md"}


def test_index_paths_writes_a_document_once_when_the_same_path_is_given_twice(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2


def test_index_paths_writes_a_document_once_when_a_symlink_spelling_names_the_same_file(tmp_path):
    real_root = tmp_path / "approved"
    _write(real_root / "a.md", b"---\nname: a\n---\nBody.\n")
    alias = tmp_path / "alias-to-approved"
    alias.symlink_to(real_root, target_is_directory=True)
    config = _one_root_config(tmp_path)
    assert sync.rebuild(config).index_generation == 1
    (real_root / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_paths(config, [real_root / "a.md", alias / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2


def test_index_paths_deletes_a_vanished_document_once_when_the_same_path_is_given_twice(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    (tmp_path / "approved" / "a.md").unlink()

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.documents_deleted == 1
    assert result.index_generation == 2


def test_index_paths_path_outside_any_root_is_a_no_op(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    outside = tmp_path / "elsewhere" / "x.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"---\nname: x\n---\nBody.\n")

    result = sync.index_paths(config, [outside], cwd=tmp_path)

    # spec 6.2 point 2: the hook ends with exit 0 for a path outside every root before any
    # marker exists, so there is no claimed identity that could be left unprocessed.
    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.documents_deleted == 0
    assert result.processed == ()
    assert result.failed_sources == ()
    assert result.message is None
    assert result.index_generation == 1


def test_index_paths_exclude_glob_hit_is_a_no_op_outside_the_whitelist(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    excluding = dataclasses.replace(_recursive_approved_policy(), exclude_globs=("drafts/**",))
    config = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": excluding})
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    excluded = tmp_path / "approved" / "drafts" / "wip.md"
    _write(excluded, b"---\nname: wip\n---\nBody.\n")

    result = sync.index_paths(config, [excluded], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.processed == ()
    assert result.failed_sources == ()
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}
    assert result.index_generation == 1


def test_index_paths_include_mismatch_is_a_no_op_outside_the_whitelist(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    not_markdown = tmp_path / "approved" / "notes.txt"
    _write(not_markdown, b"plain text\n")

    result = sync.index_paths(config, [not_markdown], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.processed == ()
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}
    assert result.index_generation == 1


def test_index_paths_removes_a_stale_row_when_the_path_is_now_excluded(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    including_drafts = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": _recursive_approved_policy()})
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "drafts" / "wip.md", b"---\nname: wip\n---\nBody.\n")
    assert sync.rebuild(including_drafts).outcome == "succeeded"
    excluding = dataclasses.replace(_recursive_approved_policy(), exclude_globs=("drafts/**",))
    config = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": excluding})

    result = sync.index_paths(config, [tmp_path / "approved" / "drafts" / "wip.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 1
    assert result.processed == (("approved-memory", "drafts/wip.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


def test_index_paths_same_path_hits_two_equal_static_roots(tmp_path):
    shared_dir = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    _write(shared_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(config, [shared_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 2  # one per matching SourcePlan
    assert result.processed == (("root-a", "b.md"), ("root-b", "b.md"))

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path FROM documents WHERE relative_path = 'b.md'").fetchall()
    finally:
        conn.close()
    assert set(rows) == {("root-a", "b.md"), ("root-b", "b.md")}


def _recursive_approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("**/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def test_index_paths_same_path_hits_a_nested_root_pair(tmp_path):
    outer_dir = tmp_path / "outer"
    inner_dir = outer_dir / "inner"
    outer_root = SourceRoot(source_root_id="outer", kind="approved_memory", path=outer_dir, canonical=True, required=True)
    inner_root = SourceRoot(source_root_id="inner", kind="approved_memory", path=inner_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[outer_root, inner_root], policy_overrides={"approved_memory": _recursive_approved_policy()})
    _write(outer_dir / "top.md", b"---\nname: top\n---\nBody.\n")
    _write(inner_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    _write(inner_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(config, [inner_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    # "inner/b.md" is inside BOTH roots (outer's relative path is "inner/b.md",
    # inner's relative path is "b.md") -- both must get their own document row.
    assert result.documents_written == 2
    assert result.processed == (("inner", "b.md"), ("outer", "inner/b.md"))

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path FROM documents ORDER BY source_root_id").fetchall()
    finally:
        conn.close()
    assert ("inner", "b.md") in rows
    assert ("outer", "inner/b.md") in rows


def test_index_paths_same_path_hits_a_static_root_overlapping_a_discovered_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    # approved_memory (a plain static-root kind, unlike superpowers_docs which asserts
    # ctx.repo is not None) configured to recursively cover the SAME directory a repo is
    # ALSO discovered under -- a path inside it is claimed by both SourcePlans at once.
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(
        tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered,
        policy_overrides={"approved_memory": _recursive_approved_policy()},
    )

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.documents_written == 2  # once via the static root, once via the discovered repo

    _write(repo / "docs" / "superpowers" / "specs" / "s.md", b"---\nname: s\n---\nBody.\n")
    result = sync.index_paths(config, [repo / "docs" / "superpowers" / "specs" / "s.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 2

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute(
            "SELECT source_root_id, relative_path FROM documents WHERE relative_path = 'docs/superpowers/specs/s.md'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    assert {r[0] for r in rows} == {"static-over-repo"} | {sid for sid, _ in rows if sid != "static-over-repo"}
    # One row is the static root; the other is whatever repo_source_root_id() the
    # discovery layer assigned -- just confirm it is NOT the static root's own id twice.
    assert len({r[0] for r in rows}) == 2


def test_index_paths_ignores_a_path_under_a_git_error_repo_and_processes_the_others(tmp_path, gitutil, monkeypatch):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    # Corrupt the repo's HEAD so git itself refuses to recognize it -> discovery
    # classifies it "git_error", which plan_run() turns into a SourcePlan.planned_error.
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(
        config,
        [repo / "docs" / "superpowers" / "plans" / "new.md", tmp_path / "approved" / "b.md"],
        cwd=tmp_path,
    )

    # A git_error repo plan has no root path, so the repo's file maps to no identity of this
    # plan and the raw path layer ignores it (spec 6.2 point 2); the other target is processed.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.documents_written == 1  # only approved-memory's b.md
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}
    assert "docs/superpowers/plans/new.md" not in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def test_index_paths_failure_after_a_new_source_keeps_its_manifest_and_reports_the_commits(tmp_path, gitutil, monkeypatch):
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    (tmp_path / "scan").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plans = repo / "docs" / "superpowers" / "plans"
    _write(plans / "1.md", b"---\nname: one\n---\nBody.\n")
    _write(plans / "2.md", b"---\nname: two\n---\nBody.\n")

    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path.endswith("2.md"):
            raise RuntimeError("simulated failure on 2.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_paths(config, [plans / "1.md", plans / "2.md"], cwd=tmp_path)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert [d["relative_path"] for d in dump["documents"]] == ["docs/superpowers/plans/1.md"]
    assert {r["source_root_id"] for r in dump["source_roots"]} == {d["source_root_id"] for d in dump["documents"]}
    assert len(dump["repos"]) == 1
    assert result.documents_written == 1
    assert result.index_generation == generation == 2
    assert result.processed == ()


@pytest.mark.parametrize("failing", ["update_repos", "upsert_source_root"])
def test_index_paths_maps_a_manifest_transaction_failure_to_transaction_failed(tmp_path, monkeypatch, failing):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    hash_before = _dump_documents(config.local.db_path)[0]["content_hash"]
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    def _boom(*args, **kwargs):
        raise RuntimeError("manifest-boom")

    monkeypatch.setattr(sync.writer, failing, _boom)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 0
    assert result.processed == ()
    assert _dump_documents(config.local.db_path)[0]["content_hash"] == hash_before
    assert result.index_generation == _meta(config.local.db_path)["index_generation"] == 1


def test_index_paths_ignores_an_unreferenced_broken_scan_root_when_every_target_is_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_config = _config(tmp_path, roots=config.local.roots, scan_roots=[broken])
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.index_paths(broken_config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # Discovery is incomplete, but not for this target: that is reconcile's job to report.
    assert result.outcome == "succeeded"
    assert result.clean is False
    assert result.failed_sources == ()
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.documents_written == 1
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def test_index_paths_ignores_a_slug_index_error_when_every_target_is_processed(tmp_path, monkeypatch):
    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == tmp_path / "scan" / "blocked":
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    result = sync.index_paths(config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.clean is False
    assert result.processed == (("approved-memory", "b.md"),)
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def _codex_rollout_config(tmp_path):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    return _config(tmp_path, roots=[root])


def test_index_paths_lists_an_unchanged_path_hint_document_as_processed_without_writing(tmp_path):
    config = _codex_rollout_config(tmp_path)
    cwd_dir = tmp_path / "some-project"
    cwd_dir.mkdir()
    _write(tmp_path / "rollouts" / "a.md", f"thread_id: t1\ncwd: {cwd_dir}\ngit_branch: main\n\nSummary.\n".encode())
    assert sync.rebuild(config).index_generation == 1

    result = sync.index_paths(config, [tmp_path / "rollouts" / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.index_generation == 1
    assert result.processed == (("codex-rollouts", "a.md"),)


def test_index_paths_counts_a_document_that_became_invalid_utf8_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nBroken \xff\xfe bytes.\n")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    # The error is recorded in ingest_errors, so the target is done: not completed_with_errors.
    assert result.outcome == "succeeded"
    assert result.ingest_errors == 1
    assert result.documents_written == 0
    assert result.processed == (("approved-memory", "a.md"),)
    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path, error_kind FROM ingest_errors").fetchall()
    finally:
        conn.close()
    assert rows == [("approved-memory", "a.md", "utf8_decode")]


def test_index_paths_leaves_a_target_unprocessed_when_its_source_cannot_be_listed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.processed == ()
    assert result.documents_deleted == 0
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


def test_index_paths_reports_a_source_with_a_planned_error_as_unprocessed(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    hash_before = _dump_documents(config.local.db_path)[0]["content_hash"]
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    real_plan_run = sync.plan_run

    def _plan_run_with_a_planned_error(cfg):
        run = real_plan_run(cfg)
        sources = tuple(dataclasses.replace(plan, planned_error="simulated planned_error") for plan in run.sources)
        return dataclasses.replace(run, sources=sources)

    monkeypatch.setattr(sync, "plan_run", _plan_run_with_a_planned_error)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.processed == ()
    assert result.documents_written == 0
    assert _dump_documents(config.local.db_path)[0]["content_hash"] == hash_before


def test_index_paths_separates_overlapping_sources_by_identity_when_one_cannot_be_listed(tmp_path, monkeypatch):
    shared_dir = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(shared_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_enumerate = sync.enumerate_source

    def _enumerate(plan):
        if plan.source_root_id == "root-b":
            return EnumerationResult(files=(), error="simulated listing failure", optional_missing=False)
        return real_enumerate(plan)

    monkeypatch.setattr(sync, "enumerate_source", _enumerate)

    result = sync.index_paths(config, [shared_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.processed == (("root-a", "b.md"),)
    assert result.failed_sources == ("root-b",)
    assert result.documents_written == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id FROM documents WHERE relative_path = 'b.md'").fetchall()
    finally:
        conn.close()
    assert rows == [("root-a",)]


def test_index_paths_treats_an_unresolvable_path_as_a_no_op_and_still_processes_the_others(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    (tmp_path / "approved" / "locked").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_canonical = sync.canonical_path

    def _canonical(path, *, strict=False):
        if strict and Path(path).name == "locked":
            raise OSError("simulated: ancestor cannot be resolved")
        return real_canonical(path, strict=strict)

    monkeypatch.setattr(sync, "canonical_path", _canonical)

    result = sync.index_paths(config, [tmp_path / "approved" / "locked" / "x.md", tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # An unresolvable path never maps to an identity, so nothing was claimed for it.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.failed_sources == ()


def test_index_paths_failure_after_a_partial_commit_reports_no_processed_identity(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # a.md really was committed, yet nothing is reported as processed: the caller puts every
    # claimed marker back, and re-running is safe.
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 1
    assert result.processed == ()


def test_index_paths_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.index_paths_locked(config, forged, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert _meta(config.local.db_path)["index_generation"] == 1


def _static_over_repo_config(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(
        tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered,
        policy_overrides={"approved_memory": _recursive_approved_policy()},
    )
    return config, repo


def _repo_source_root_id(db_path: Path) -> str:
    conn = schema.open_reader(db_path)
    try:
        (source_root_id,) = conn.execute("SELECT source_root_id FROM source_roots WHERE source_root_id != 'static-over-repo'").fetchone()
    finally:
        conn.close()
    return source_root_id


def test_index_identities_keeps_a_claimed_repo_identity_unprocessed_while_the_static_root_covers_the_same_file(tmp_path, gitutil):
    config, repo = _static_over_repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    repo_id = _repo_source_root_id(config.local.db_path)
    relative = "docs/superpowers/plans/p.md"
    # Break the repo after the normal rebuild: its plan becomes a planned_error without a
    # root_path, yet the static root still lists the very same file.
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    (repo / relative).write_bytes(b"---\nname: p\n---\nChanged body.\n")

    result = sync.index_identities(config, [("static-over-repo", relative), (repo_id, relative)])

    assert result.outcome == "partial"
    assert result.processed == (("static-over-repo", relative),)
    assert result.failed_sources == (repo_id,)
    assert result.documents_written == 1
    assert (repo_id, relative) in {(d["source_root_id"], d["relative_path"]) for d in _dump_documents(config.local.db_path)}


def test_index_paths_lets_the_static_root_handle_a_path_whose_overlapping_repo_is_broken(tmp_path, gitutil):
    config, repo = _static_over_repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    relative = "docs/superpowers/plans/p.md"
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    (repo / relative).write_bytes(b"---\nname: p\n---\nChanged body.\n")

    result = sync.index_paths(config, [repo / relative], cwd=tmp_path)

    # The raw path layer only claims identities the current plan can name (spec 6.2 point
    # 2); the broken repo no longer names one, so this is a clean run for the static root.
    # Whoever claimed the repo's identity must use index_identities to see it stay open.
    assert result.outcome == "succeeded"
    assert result.processed == (("static-over-repo", relative),)
    assert result.failed_sources == ()


def test_index_identities_reports_noop_delete_write_and_ingest_error_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    for name in ("a", "b", "c"):
        _write(tmp_path / "approved" / f"{name}.md", f"---\nname: {name}\n---\nBody.\n".encode())
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    (tmp_path / "approved" / "b.md").unlink()
    (tmp_path / "approved" / "c.md").write_bytes(b"---\nname: c\n---\nBroken \xff\xfe bytes.\n")
    claimed = [("approved-memory", name) for name in ("a.md", "b.md", "c.md", "never-existed.md")]

    result = sync.index_identities(config, claimed)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.documents_deleted == 1
    assert result.ingest_errors == 1
    assert result.processed == tuple(claimed)
    assert result.failed_sources == ()
    assert result.clean is False


def test_index_identities_counts_a_claimed_identity_outside_the_whitelist_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "notes.txt", b"plain text\n")

    result = sync.index_identities(config, [("approved-memory", "notes.txt")])

    # Unlike a raw path, a claimed marker must be closable: the file is not a document of
    # this source, so there is nothing left to do and the identity is listed as processed.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "notes.txt"),)
    assert result.documents_written == 0


def test_index_identities_counts_a_repeated_identity_once(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_identities(config, [("approved-memory", "a.md"), ["approved-memory", "a.md"]])

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2
    assert result.processed == (("approved-memory", "a.md"),)


def test_index_identities_with_nothing_claimed_succeeds_without_writing(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    result = sync.index_identities(config, [])

    assert result.outcome == "succeeded"
    assert result.processed == ()
    assert result.index_generation == 1


def test_index_identities_leaves_an_identity_unprocessed_when_its_source_is_not_in_the_plan(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.index_identities(config, [("removed-source", "x.md"), ("approved-memory", "b.md")])

    assert result.outcome == "partial"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.failed_sources == ("removed-source",)
    assert result.documents_written == 1


def test_index_identities_leaves_an_identity_unprocessed_when_its_source_cannot_be_listed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "partial"
    assert result.processed == ()
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_deleted == 0
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


@pytest.mark.parametrize("damage", ["planned_error", "no_root_path"])
def test_index_identities_leaves_an_identity_unprocessed_when_its_plan_cannot_restore_it(tmp_path, monkeypatch, damage):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    real_plan_run = sync.plan_run
    change = {"planned_error": {"planned_error": "simulated planned_error"}, "no_root_path": {"root_path": None}}[damage]

    def _plan_run_with_a_damaged_plan(cfg):
        run = real_plan_run(cfg)
        return dataclasses.replace(run, sources=tuple(dataclasses.replace(plan, **change) for plan in run.sources))

    monkeypatch.setattr(sync, "plan_run", _plan_run_with_a_damaged_plan)

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "partial"
    assert result.processed == ()
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_written == 0


def test_index_identities_failure_after_a_partial_commit_reports_no_processed_identity(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_identities(config, [("approved-memory", "a.md"), ("approved-memory", "b.md")])

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 1
    assert result.processed == ()


def test_index_identities_defers_without_lock_when_no_index(tmp_path):
    config = _one_root_config(tmp_path)

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    assert not (config.local.state_dir / "writer.lock").exists()


def test_index_identities_wrapper_returns_lock_busy_when_db_exists_and_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    holder = _spawn_lock_holder(config.local.state_dir / "writer.lock", hold_seconds=1.0)
    try:
        result = sync.index_identities(config, [("approved-memory", "a.md")])
        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        _reap(holder)


def test_index_identities_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.index_identities_locked(config, forged, [("approved-memory", "a.md")])

    assert _meta(config.local.db_path)["index_generation"] == 1
````


- [ ] **Step 2：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["64 failed", "AttributeError: module 'agent_context.store.sync' has no attribute 'in"], "key": "t9_red"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_index_paths.py
````

Expected: FAIL（`sync.index_paths` 尚不存在）：

```text
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_without_lock_when_no_index
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_without_lock_when_schema_mismatch
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_when_the_stored_schema_version_is_not_a_number
FAILED tests/store/test_sync_index_paths.py::test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes-index_paths]
FAILED tests/store/test_sync_index_paths.py::test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes-index_identities]
...（其餘 59 行略）

E       AttributeError: module 'agent_context.store.sync' has no attribute 'index_paths'
E           AttributeError: module 'agent_context.store.sync' has no attribute 'index_paths'
E       AttributeError: module 'agent_context.store.sync' has no attribute 'index_identities'
E           AttributeError: module 'agent_context.store.sync' has no attribute 'index_paths_locked'
64 failed, 2 passed
```

- [ ] **Step 3：最小骨架——兩個進入點一律回報 `succeeded` 且 0 寫入**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
            return reconcile_locked(config, lease, sources=sources)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )

````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
            return reconcile_locked(config, lease, sources=sources)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )



def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_identities_locked(config: AppConfig, lease: WriterLease, identities: Sequence[tuple[str, str]]) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_identities(config: AppConfig, identities: Sequence[tuple[str, str]], *, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )
````


- [ ] **Step 4：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["64 failed", "AssertionError: assert 'succeeded' == 'deferred'"], "key": "t9_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_index_paths.py
````

Expected: 66 個測試中 64 個 FAIL、2 個通過。骨架永遠回報 `succeeded`、`processed` 為空、不寫也不刪，所以 preflight、寫入、刪除、多 source 命中、結果分類、`processed` 內容、lease 檢查等行為測試都因語意不符而失敗（沒有任何一個 sync 行為測試碰巧與骨架一致）。通過的 2 個是 `open_reader` 的 WAL 可見性測試：此時 `schema.py` 還是 Part A 的一般 `mode=ro` 版本，本來就讀得到 WAL；它們存在是為了擋住改成 immutable 的修法，見 Task 10 的 M7。外來 WAL 檔的 `open_reader` 測試則因多出 `index.db-shm`／`index.db-wal` 而失敗。失敗的測試中有一個例外是需要 monkeypatch `sync.canonical_path` 的那一個測試：骨架階段 `sync` 還沒有 import 這個名稱，所以是 `AttributeError`，完整實作補上 import 後才有語意上的斷言：

```text
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_without_lock_when_no_index
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_without_lock_when_schema_mismatch
FAILED tests/store/test_sync_index_paths.py::test_index_paths_defers_when_the_stored_schema_version_is_not_a_number
FAILED tests/store/test_sync_index_paths.py::test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes-index_paths]
FAILED tests/store/test_sync_index_paths.py::test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched[arbitrary_bytes-index_identities]
...（其餘 59 行略）

E       AssertionError: assert 'succeeded' == 'deferred'
E
E         - deferred
E         + succeeded
64 failed, 2 passed
```

- [ ] **Step 5：完整實作——補上 import 並以完整的兩層進入點取代骨架，並修改 `schema.open_reader`**

**找到（1/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
from collections.abc import Iterator, Sequence
````

**改成（1/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
from collections.abc import Callable, Iterator, Sequence
````


**找到（2/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
from agent_context.ownership.identity import RepoIdentityCollisionError
````

**改成（2/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.ownership.slug import canonical_path
````


**找到（3/3）：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python

def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_identities_locked(config: AppConfig, lease: WriterLease, identities: Sequence[tuple[str, str]]) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )


def index_identities(config: AppConfig, identities: Sequence[tuple[str, str]], *, wait_seconds: float = 0.0) -> RunResult:
    return RunResult(
        outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="not implemented",
    )
````

**改成（3/3）：**

<!-- replace-new: src/agent_context/store/sync.py -->
````python
def _resolve_target_path(path: Path, cwd: Path) -> Path | None:
    """Resolves a hook-supplied path relative to the hook's OWN `cwd` (never this
    process's cwd, spec 6.2 point 2). An existing path is located with a strict
    canonical resolution; a path that does not exist walks up to the nearest ancestor
    that still exists and canonicalizes THAT strictly, then reattaches the missing
    suffix segments (spec: "依最近仍存在的祖先canonical位置接回缺少的路徑段"). Returns
    None (fail closed) if no step can be verified -- e.g. every ancestor up to the
    filesystem root is also missing, or an ancestor cannot be stat'd/resolved at all."""
    absolute = path if path.is_absolute() else (cwd / path)
    current = absolute
    missing_segments: list[str] = []
    while True:
        try:
            current.lstat()
            break
        except OSError:
            parent = current.parent
            if parent == current:
                return None
            missing_segments.append(current.name)
            current = parent
    try:
        resolved_ancestor = canonical_path(current, strict=True)
    except OSError:
        return None
    for segment in reversed(missing_segments):
        resolved_ancestor = resolved_ancestor / segment
    return resolved_ancestor


Identity = tuple[str, str]


@dataclass(frozen=True)
class _Claim:
    """What one incremental run is answerable for. `claimed` holds every document identity
    the caller handed over (index_identities) or that the given paths map to under the
    current plan (index_paths); the run is `succeeded` only when all of them end up
    processed. `targets` are the claimed identities whose source can be enumerated this
    run, `blocked_sources` the sources that already make a claimed identity unprocessable.
    `found_at` is filled for raw paths only: where each identity's path really is."""

    claimed: frozenset[Identity]
    targets: dict[Identity, SourcePlan]
    blocked_sources: frozenset[str]
    found_at: dict[Identity, Path]


def _claim_raw_paths(run: PlannedRun, paths: Sequence[Path], cwd: Path) -> _Claim:
    """Raw path layer (spec 6.2 point 2): a path that cannot be resolved, or that lies
    outside every root of this plan, claims nothing -- the hook never creates a marker for
    it, so it is a no-op here too. Only a path that maps to an identity of the current plan
    becomes a claim. One path can map to several sources (equal or nested roots, a static
    root over a discovered repo); every identity is claimed once, however many spellings
    (repeats, symlinks) name the same file."""
    claimed: set[Identity] = set()
    targets: dict[Identity, SourcePlan] = {}
    blocked: set[str] = set()
    found_at: dict[Identity, Path] = {}
    for raw_path in paths:
        resolved = _resolve_target_path(Path(raw_path), cwd)
        if resolved is None:
            continue
        for plan in run.sources:
            if plan.root_path is None:
                continue
            canonical_root = canonical_path(plan.root_path, strict=False)
            try:
                relative = resolved.relative_to(canonical_root).as_posix()
            except ValueError:
                continue  # this path is not under this plan's root at all
            identity = (plan.source_root_id, relative)
            claimed.add(identity)
            found_at[identity] = resolved
            if plan.planned_error is not None:
                blocked.add(plan.source_root_id)  # fail closed for THIS plan only
            else:
                targets.setdefault(identity, plan)
    return _Claim(frozenset(claimed), targets, frozenset(blocked), found_at)


def _claim_identities(run: PlannedRun, identities: Sequence[Identity]) -> _Claim:
    """Identity layer (spec 6.6): the caller already owns these identities (Plan 2b's
    claimed markers), so every one of them is a claim, and one whose source cannot be
    restored from the current plan -- gone, planned_error, or no root_path -- stays
    unprocessed even when another overlapping source covers the same file on disk."""
    plans = {plan.source_root_id: plan for plan in run.sources}
    claimed: set[Identity] = set()
    targets: dict[Identity, SourcePlan] = {}
    blocked: set[str] = set()
    for source_root_id, relative_path in identities:
        identity = (source_root_id, relative_path)
        claimed.add(identity)
        plan = plans.get(source_root_id)
        if plan is None or plan.planned_error is not None or plan.root_path is None:
            blocked.add(source_root_id)
        else:
            targets[identity] = plan
    return _Claim(frozenset(claimed), targets, frozenset(blocked), {})


def _exists_on_disk(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path.lstat()
    except OSError:
        return False
    return True


def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callable[[PlannedRun], _Claim]) -> RunResult:
    """The one processing core behind index_paths_locked and index_identities_locked
    (spec 6.6, incremental). The outcome depends only on the claim: `succeeded` when every
    claimed identity was processed -- written, deleted, left alone because nothing changed,
    or recorded in ingest_errors -- and `partial` when some could not be (its source failed
    to list, has a planned_error, or is not in this plan). Global discovery/ownership gaps
    that do not touch a claim are reconcile's business and never change the outcome here.

    The DB was checked by the wrapper's preflight before the lock was taken, but another
    process may have rebuilt it in between, so a missing or unusable DB is still reported
    as deferred instead of raising."""
    lease.ensure_active(_writer_lock_path(config))
    db_path = config.local.db_path
    try:
        conn = schema.open_writer(db_path)
    except FileNotFoundError:
        return _deferred_result("no_index")
    except schema.SchemaMismatchError as exc:
        return _deferred_schema_mismatch(db_path, exc)

    documents_written = 0
    documents_deleted = 0
    ingest_errors_count = 0
    try:
        try:
            run = plan_run(config)
        except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
            conn.close()
            return _failed_result("identity_collision", str(exc))

        normalizer = path_normalizer(run, config)
        claim = claim_for(run)

        enum_cache: dict[str, EnumerationResult] = {}
        plans_by_id: dict[str, SourcePlan] = {}
        for plan in claim.targets.values():
            if plan.source_root_id not in enum_cache:
                enum_cache[plan.source_root_id] = enumerate_source(plan)
                plans_by_id[plan.source_root_id] = plan
        if enum_cache:
            _record_observed_manifest(conn, run, list(plans_by_id.values()), enum_cache)

        processed: set[Identity] = set()
        not_a_document: set[Identity] = set()
        unlistable_sources: set[str] = set()
        stored_cache: dict[str, dict[str, StoredDocInfo]] = {}
        for identity, plan in claim.targets.items():
            _, relative = identity
            enum_result = enum_cache[plan.source_root_id]
            if enum_result.error is not None:
                unlistable_sources.add(plan.source_root_id)  # fail closed: root could not be listed right now
                continue

            if plan.source_root_id not in stored_cache:
                stored_cache[plan.source_root_id] = writer.stored_documents(conn, plan.source_root_id)
            stored = stored_cache[plan.source_root_id]

            match = next((f for f in enum_result.files if f.relative_path == relative), None)
            if match is None:
                if relative in stored:
                    _delete_one_document(conn, plan.source_root_id, relative)
                    documents_deleted += 1
                elif _exists_on_disk(claim.found_at.get(identity)):
                    # A raw path that is on disk but that the adapter neither lists nor
                    # stored (exclude hit, include mismatch): outside the whitelist, so it
                    # has no document identity to report (spec 6.2 point 2).
                    not_a_document.add(identity)
                    continue
                processed.add(identity)
                continue

            doc = ingest_document(run, plan, match, config)
            if isinstance(doc, IngestedDocument) and plan.adapter.emits_path_hints and _unchanged_path_hint_doc(doc, stored.get(relative), normalizer):
                processed.add(identity)
                continue
            kind = _apply_one_candidate(conn, doc, plan, normalizer)
            if kind == "written":
                documents_written += 1
            else:
                ingest_errors_count += 1
            processed.add(identity)
    except _TransactionFailed as exc:
        result = _failed_result(
            "transaction_failed", str(exc), documents_written=documents_written, documents_deleted=documents_deleted,
            ingest_errors=ingest_errors_count, index_generation=_current_generation(conn),
        )
        conn.close()
        return result
    except Exception:
        conn.close()
        raise

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()

    unprocessed = claim.claimed - processed - not_a_document
    return RunResult(
        outcome="partial" if unprocessed else "succeeded", reason_code=None,
        documents_written=documents_written, documents_deleted=documents_deleted, ingest_errors=ingest_errors_count,
        failed_sources=tuple(sorted(claim.blocked_sources | unlistable_sources)), clean=False, index_generation=new_generation,
        message=f"{len(unprocessed)} claimed document(s) could not be processed" if unprocessed else None,
        processed=tuple(sorted(processed)),
    )


def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult:
    """Raw path layer: maps hook-supplied paths to identities of the current plan, then
    hands them to the shared core. Requires the DB to exist with a matching schema -- the
    public wrapper's read-only preflight (spec 6.2 point 4) checks that BEFORE even
    attempting the lock."""
    return _index_claim_locked(config, lease, lambda run: _claim_raw_paths(run, paths, cwd))


def index_identities_locked(config: AppConfig, lease: WriterLease, identities: Sequence[Identity]) -> RunResult:
    """Identity layer for callers that already own claimed markers (Plan 2b): the same
    core, but every identity handed over is a claim, so `processed` is a positive
    statement about exactly those identities."""
    return _index_claim_locked(config, lease, lambda run: _claim_identities(run, identities))


def _preflight_existing_index(config: AppConfig) -> RunResult | None:
    """Read-only check BEFORE attempting the writer lock (spec 6.2 point 4): a missing DB,
    or one whose schema or journal mode does not match, is full-sync's job (rebuild),
    never something an incremental run tries to fix. Returns None when the DB is usable."""
    db_path = config.local.db_path
    if not db_path.exists():
        return _deferred_result("no_index")
    try:
        probe = schema.open_reader(db_path)
    except (schema.SchemaMismatchError, schema.JournalModeError) as exc:
        return _deferred_schema_mismatch(db_path, exc)
    probe.close()
    return None


def _index_with_preflight(config: AppConfig, wait_seconds: float, run_locked: Callable[[WriterLease], RunResult]) -> RunResult:
    deferred = _preflight_existing_index(config)
    if deferred is not None:
        return deferred
    try:
        with WriterLock(_writer_lock_path(config), wait_seconds=wait_seconds) as lease:
            return run_locked(lease)
    except WriterLockBusy:
        return _deferred_result("lock_busy", "writer lock busy")


def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult:
    return _index_with_preflight(config, wait_seconds, lambda lease: index_paths_locked(config, lease, paths, cwd=cwd))


def index_identities(config: AppConfig, identities: Sequence[Identity], *, wait_seconds: float = 0.0) -> RunResult:
    return _index_with_preflight(config, wait_seconds, lambda lease: index_identities_locked(config, lease, identities))
````


`schema.open_reader` 先以 immutable 連線確認主檔身分、再以一般唯讀連線讀版本並檢查 journal mode，並新增 `JournalModeError`（見差異第 6 點）：

**找到（1/2）：**

<!-- replace-old: src/agent_context/store/schema.py -->
````python
        super().__init__(f"index schema_version mismatch: found {found!r}, expected {expected}")
````

**改成（1/2）：**

<!-- replace-new: src/agent_context/store/schema.py -->
````python
        super().__init__(f"index schema_version mismatch: found {found!r}, expected {expected}")


class JournalModeError(RuntimeError):
    """The database carries our schema_version but is not in WAL journal mode, so it was
    not left in the state our writer always leaves it in."""
````


**找到（2/2）：**

<!-- replace-old: src/agent_context/store/schema.py -->
````python
    Verifies the on-disk journal is WAL (writer's responsibility to have created) and that
    schema_version matches exactly -- any mismatch, older or newer, is SchemaMismatchError;
    this module never migrates a reader's view of the schema.

    Uses the same Path.resolve().as_uri() encoding as open_writer(): db_path is never
    interpolated into the URI string raw.
    """
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    conn.execute("PRAGMA query_only=ON")
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if str(journal_mode).lower() != "wal":
        conn.close()
        raise RuntimeError(f"index database is not in WAL journal mode (found {journal_mode!r})")
    found = _read_schema_version(conn)
    if found != SCHEMA_VERSION:
        conn.close()
        raise SchemaMismatchError(found, SCHEMA_VERSION)
````

**改成（2/2）：**

<!-- replace-new: src/agent_context/store/schema.py -->
````python
    Verifies that schema_version matches exactly -- any mismatch, older, newer or unreadable
    (including a file that is not an SQLite database), is SchemaMismatchError; this module
    never migrates a reader's view of the schema. Only then does it verify the on-disk
    journal is WAL (writer's responsibility to have created), else JournalModeError.

    Opens in two phases. The first, on an immutable connection, only decides whether the
    main database image is one of ours, so a foreign file is rejected without this module
    leaving anything next to it. The second is the mode=ro connection that is returned.

    Uses the same Path.resolve().as_uri() encoding as open_writer(): db_path is never
    interpolated into the URI string raw.
    """
    base_uri = db_path.resolve().as_uri()
    # A mode=ro connection to a WAL-mode file creates -shm and -wal beside it whenever the
    # directory is writable, even if it only reads, and a rejected foreign file must be left
    # exactly as found. An immutable connection never creates or consults sidecars, but it
    # also ignores the WAL, so it can only answer "does the main image carry our meta?" --
    # never which schema_version is current -- and is never the connection returned.
    identity_probe = sqlite3.connect(f"{base_uri}?mode=ro&immutable=1", uri=True, isolation_level=None)
    try:
        carries_our_meta = _read_schema_version(identity_probe) is not None
    finally:
        identity_probe.close()
    if not carries_our_meta:
        raise SchemaMismatchError(None, SCHEMA_VERSION)

    conn = sqlite3.connect(f"{base_uri}?mode=ro", uri=True, isolation_level=None)
    conn.execute("PRAGMA query_only=ON")
    # The version comes first: a file that is not ours must be reported as such, not as a
    # journal problem. Neither step writes to the file.
    found = _read_schema_version(conn)
    if found != SCHEMA_VERSION:
        conn.close()
        raise SchemaMismatchError(found, SCHEMA_VERSION)
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if str(journal_mode).lower() != "wal":
        conn.close()
        raise JournalModeError(f"index database is not in WAL journal mode (found {journal_mode!r})")
````


- [ ] **Step 6：執行測試確認通過**

<!-- run: {"expect": "pass", "contains": ["150 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_index_paths.py tests/store/test_sync_reconcile.py tests/store/test_sync_rebuild.py tests/store/test_schema.py
````

Expected: `150 passed`（66 個 index --paths／index_identities／open_reader + 54 個前面 Task 的 reconcile／rebuild 測試 + Part A 的 30 個 schema 測試，確認 `open_reader` 的修改沒有破壞 Part A 既有的斷言）。

- [ ] **Step 7：Commit**

<!-- exec -->
````bash
git add src/agent_context/store/sync.py src/agent_context/store/schema.py tests/store/test_sync_index_paths.py
git commit -q -m "Add index --paths and index_identities" -m "index_paths implements spec 6.2: a read-only preflight that defers without touching the writer lock, hook-cwd path resolution with a nearest-existing-ancestor fallback, and per-SourcePlan handling; paths outside every root or whitelist are no-ops. index_identities shares the same core and reports partial unless every claimed identity was processed (spec 6.6). open_reader checks the main image on an immutable connection before opening mode=ro, so a foreign WAL database is rejected without leaving -shm/-wal beside it."
````

<!-- verify-task: 9 -->


---

### Task 10：等價性與 fault oracle

**Files：**
- Test: `tests/store/test_sync_equivalence.py`
- Test: `tests/store/test_sync_fault_oracle.py`

**Interfaces：**

- Consumes：Task 7–9 的 `sync.rebuild`／`reconcile`／`index_paths`／`index_identities`、`sync.RunResult`；Part A 的 `store.dump.canonical_dump`、`schema.open_reader`／`read_meta`。
- Produces：只有測試，沒有新的正式程式碼介面。

**骨架原文：**

- 等價性：腳本化變更序列（新增、修改、刪除、搬移、修改 slug alias、修改 policy、修改 override、chunk 常數、adapter version、parser version、repo 消失（乾淨）、static root 移除）每一步後比對「增量（reconcile 或 index --paths）」與「從頭 rebuild」的 `canonical_dump()` 完全一致；`ingest_fingerprint` 每個組成項（spec 3.7 共 7 項，含 slug index 拓撲與 root `canonical` 設定）至少一個腳本。path hint（spec 8.2）另需三個腳本：codex rollout 的 `cwd` 由不存在變成目錄、由目錄變成 git repo、scan root 外的路徑 identity 改變（例如該目錄被 `git init` 或換成另一個 repo）；每步後增量與 rebuild 的 dump 一致。
- 多重來源命中的等價性：equal-root、nested-root、static root 與 discovered repo 重疊三種設定，各自以 `index --paths` 修改、刪除檔案後，與 rebuild 的 dump 一致。
- fault oracle（table-driven）：root 列舉失敗、單一文件 parse 失敗、寫入交易中途失敗、既有 DB 的 rebuild 遇不乾淨執行、首次建置遇必要 root 失敗（不發布、無正式檔）、首次建置只有單一文件錯誤（發布為 completed_with_errors 並設 last_clean）、`index --paths` 交易失敗、repo 變 ambiguous／git_error、repo 消失但 discovery 不完整（PRESERVE）、repo 乾淨消失（DELETE）、較舊 schema 經 rebuild 恢復、較新 schema fail closed。每列斷言 DB 內容、`RunResult`（outcome、reason_code、clean）、是否發布新 generation。


**與骨架的差異：**

1. **這個 Task 沒有新的實作，所以「預期 FAIL」改以 mutation 取得。** 等價性與 fault oracle 測試驗證的是 Task 7–9 已完成的行為，新增測試當下就會通過；為了證明它們不是空洞的（邏輯寫錯就會失敗），Step 4 會對 `sync.py`（M7 為 `schema.py`）暫時植入七種邏輯錯誤，逐一確認對應測試因語意缺陷而失敗，再以 `git checkout` 還原。
2. **fault oracle 只含 Part B 擁有的欄位。** spec 8.3 表中的 request、`consecutive_failures`、狀態檔欄位屬 Plan 2b；這裡每一列斷言 DB 內容、`RunResult` 的 `outcome`／`reason_code`／`clean`，以及「是否發布新的 generation」（既有 DB：`index_generation` 是否增加；首次建置：正式檔是否存在）。
3. **「root 列舉失敗」一列的 `outcome` 是 `partial`**（見 Task 8 差異第 2 點）。
4. **`index --paths` 等價性的適用範圍。** `index --paths` 只刷新目標路徑所屬的文件。會改變全域 fingerprint 輸入的變更（例如在 scan root 下新增目錄而改變 slug index 拓撲、修改 alias／policy／override、版本常數）會影響其他文件的 fingerprint，這類變更只保證在下一次 reconcile 之後與 rebuild 等價；這符合 spec 6.2「PostToolUse 只是加速，完整性由 reconciliation 保證」。因此以 `index --paths` 作為增量步驟的腳本，只用於不改變全域 fingerprint 輸入的變更；改變全域輸入的腳本一律以 reconcile 作為增量步驟。

**七項 `ingest_fingerprint` 組成項（spec 3.7）與對應的腳本：**

| # | 組成項 | 腳本（`tests/store/test_sync_equivalence.py`） |
|---|---|---|
| 1 | adapter 版本 | `test_equivalence_adapter_version_change` |
| 2 | chunker 版本與設定 | `test_equivalence_chunker_version_change`、`test_equivalence_chunk_max_chars_change` |
| 3 | policy hash | `test_equivalence_policy_change` |
| 4 | override hash | `test_equivalence_override_change` |
| 5 | ownership resolver 指紋（alias 集合與 slug index 拓撲） | `test_equivalence_slug_alias_change`、`test_equivalence_repo_vanishes_cleanly`（repo 消失改變 slug index 拓撲） |
| 6 | schema parser 版本 | `test_equivalence_parser_version_change` |
| 7 | root `canonical` 設定 | `test_equivalence_root_canonical_flag_change` |

其餘腳本：新增／修改／刪除／搬移（`test_equivalence_add_modify_delete_move`）、static root 從設定移除、path hint 三個腳本（cwd 由不存在變成目錄、由目錄變成 git repo、scan root 外的路徑 identity 改變）、「連續兩次無變更 reconcile 第二次 0 寫入且 generation 不變」的回歸測試（cwd 位於 scan root 下，使 `ownership_evidence` 真的含有會被正規化的絕對路徑）、三種多重來源命中設定（equal-root、nested-root、static root 與 discovered repo 重疊）各自以 `index --paths` 修改再刪除檔案後與 rebuild 比對。

**撰寫腳本時發現的行為（已寫進測試註解）：** `build_slug_index` 會索引 scan root 下的**目錄**，所以在 scan root 底下新增一個**全新的子目錄**本身就會改變 slug index 拓撲與全域 `ownership_fingerprint`；這個變化只有完整 reconcile 會傳播到其他文件，`index --paths` 依設計只處理指定路徑（spec 6.2：「PostToolUse 只是加速，完整性由 reconciliation 保證」）。因此「static root 與 repo 重疊」腳本把新檔案放在**既有**目錄內，等價性斷言才對 `index --paths` 有意義。

- [ ] **Step 1：寫 `tests/store/test_sync_equivalence.py`（新檔案，完整內容）**

比對方式：每一步變更後，對同一份來源目錄另建一個全新、拋棄式的 DB 做 `rebuild`，要求它的 `canonical_dump()` 與增量更新後的 DB 完全相等。

<!-- write: tests/store/test_sync_equivalence.py -->
````python
"""Task 10: equivalence between a from-scratch rebuild and an incremental update
(reconcile or index --paths) after one scripted change, for every ingest_fingerprint
component (spec 3.7, 7 items) plus the path-hint and multi-source-overlap cases spec 8.2
calls out by name. Each step compares canonical_dump() of the incrementally-updated DB
against a FRESH rebuild (into a separate, disposable DB) of the exact same source trees.
"""
from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    DocumentOverride,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, Lifecycle, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


def _approved_policy(**overrides):
    base = dict(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, *, label="main", roots=(), scan_roots=(), discovered_sources=(), overrides=None, approved_policy=None):
    policies = {
        "approved_memory": approved_policy or _approved_policy(), "superpowers_docs": _superpowers_policy(),
        "codex_rollout_summaries": _codex_policy(),
    }
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / f"state-{label}", db_path=tmp_path / f"state-{label}" / "index.db",
    )
    return AppConfig(policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}), local=local)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump(db_path: Path) -> dict:
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _assert_matches_fresh_rebuild(config: AppConfig, tmp_path: Path, step_label: str) -> None:
    """The equivalence oracle: rebuild the SAME source trees from scratch into a brand
    new, disposable DB, and require its canonical_dump() to equal the incrementally
    updated one byte-for-byte (dict-for-dict -- canonical_dump() already returns
    deterministically ordered lists)."""
    control = dataclasses.replace(
        config, local=dataclasses.replace(config.local, state_dir=tmp_path / f"control-{step_label}", db_path=tmp_path / f"control-{step_label}" / "index.db")
    )
    result = sync.rebuild(control)
    assert result.outcome in ("succeeded", "completed_with_errors"), (step_label, result)
    assert _dump(config.local.db_path) == _dump(control.local.db_path), step_label


def test_equivalence_add_modify_delete_move(tmp_path):
    config = _config(tmp_path, roots=[SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "initial")

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")  # add
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "add")

    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")  # modify
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "modify")

    (tmp_path / "approved" / "b.md").unlink()  # delete
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "delete")

    (tmp_path / "approved" / "a.md").rename(tmp_path / "approved" / "a-renamed.md")  # move = delete+add
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "move")


def test_equivalence_slug_alias_change(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-alias")

    config_with_alias = _config(
        tmp_path, scan_roots=[scan_root], discovered_sources=discovered,
        overrides=Overrides(documents={}, claude_slug_aliases={"myproject": "repo-a"}),
    )
    assert sync.reconcile(config_with_alias).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_with_alias, tmp_path, "after-alias")


def test_equivalence_policy_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-policy")

    changed_config = _config(tmp_path, roots=[root], approved_policy=_approved_policy(default_scope=Scope.PROJECT))
    assert sync.reconcile(changed_config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(changed_config, tmp_path, "after-policy")


def test_equivalence_override_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-override")

    override = DocumentOverride(source_root_id="approved-memory", relative_path="a.md", authority=Authority.APPROVED, lifecycle=Lifecycle.ACTIVE, scope=None, retrieval_policy=None)
    overridden_config = _config(tmp_path, roots=[root], overrides=Overrides(documents={("approved-memory", "a.md"): override}, claude_slug_aliases={}))
    assert sync.reconcile(overridden_config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(overridden_config, tmp_path, "after-override")


def test_equivalence_chunk_max_chars_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", ("---\nname: a\n---\n" + "word " * 500 + "\n").encode())
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-chunkchars")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "DEFAULT_CHUNK_MAX_CHARS", fingerprint_module.DEFAULT_CHUNK_MAX_CHARS // 2)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-chunkchars")


def test_equivalence_chunker_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-chunkver")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "CHUNKER_VERSION", fingerprint_module.CHUNKER_VERSION + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-chunkver")


def test_equivalence_adapter_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-adapterver")

    from agent_context.adapters import ADAPTERS

    adapter = ADAPTERS["approved_memory"]
    monkeypatch.setattr(adapter, "version", adapter.version + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-adapterver")


def test_equivalence_parser_version_change(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-parserver")

    import agent_context.fingerprint as fingerprint_module

    monkeypatch.setattr(fingerprint_module, "FRONTMATTER_PARSER_VERSION", fingerprint_module.FRONTMATTER_PARSER_VERSION + "-test")
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-parserver")


def test_equivalence_root_canonical_flag_change(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-canonical")

    non_canonical_root = dataclasses.replace(root, canonical=False)
    config_flipped = _config(tmp_path, roots=[non_canonical_root])
    assert sync.reconcile(config_flipped).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_flipped, tmp_path, "after-canonical")


def test_equivalence_repo_vanishes_cleanly(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-repo-vanish")

    shutil.rmtree(repo)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "after-repo-vanish")


def test_equivalence_static_root_removed_from_config(tmp_path):
    root_a = SourceRoot(source_root_id="a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(tmp_path / "a" / "x.md", b"---\nname: x\n---\nBody.\n")
    _write(tmp_path / "b" / "y.md", b"---\nname: y\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "before-root-removed")

    config_without_b = _config(tmp_path, roots=[root_a])
    assert sync.reconcile(config_without_b).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config_without_b, tmp_path, "after-root-removed")


# ---------------------------------------------------------------------------
# Path-hint equivalence scenarios (spec 8.2)
# ---------------------------------------------------------------------------


def _write_codex_rollout(path: Path, cwd: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"thread_id: t1\ncwd: {cwd}\ngit_branch: main\n\n{body}\n", encoding="utf-8")


def test_equivalence_path_hint_cwd_goes_from_missing_to_a_directory(tmp_path):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "project-a"
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-missing")

    target_cwd.mkdir()
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-now-a-directory")


def test_equivalence_path_hint_cwd_goes_from_directory_to_git_repo(tmp_path, gitutil):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "project-a"
    target_cwd.mkdir()
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-directory")

    gitutil.init_repo(target_cwd)
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-now-a-repo")


def test_equivalence_path_hint_identity_changes_outside_any_scan_root(tmp_path, gitutil):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    target_cwd = tmp_path / "somewhere-else"
    gitutil.init_repo(target_cwd)
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(target_cwd), "Summary.")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-repo-one")

    shutil.rmtree(target_cwd)
    gitutil.init_repo(target_cwd)  # a DIFFERENT repo identity at the same path
    assert sync.reconcile(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "cwd-repo-two")


def test_equivalence_path_hint_two_clean_reconciles_in_a_row_do_not_rewrite(tmp_path):
    # spec 8.2's explicit regression case: evidence containing a known absolute path
    # (the cwd, which lives under a configured scan root so path_normalizer() actually
    # tokenizes it in ownership_evidence) must settle after one reconcile -- a second,
    # back-to-back reconcile with nothing changed must write 0 documents and leave
    # index_generation untouched.
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    project_cwd = tmp_path / "scan" / "project-a"
    project_cwd.mkdir(parents=True)
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(project_cwd), "Summary referencing an absolute path.")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    gen_after_rebuild = first.index_generation

    once = sync.reconcile(config)
    assert once.documents_written == 0
    assert once.index_generation == gen_after_rebuild

    twice = sync.reconcile(config)
    assert twice.documents_written == 0
    assert twice.index_generation == gen_after_rebuild


# ---------------------------------------------------------------------------
# Multi-source-overlap equivalence (index --paths vs. rebuild)
# ---------------------------------------------------------------------------


def _recursive_approved_policy():
    return _approved_policy(include_globs=("**/*.md",))


def test_equivalence_index_paths_equal_static_roots(tmp_path):
    shared = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-initial")

    _write(shared / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.index_paths(config, [shared / "b.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-added")

    (shared / "a.md").unlink()
    assert sync.index_paths(config, [shared / "a.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "equalroot-deleted")


def test_equivalence_index_paths_nested_roots(tmp_path):
    outer_dir = tmp_path / "outer"
    inner_dir = outer_dir / "inner"
    outer_root = SourceRoot(source_root_id="outer", kind="approved_memory", path=outer_dir, canonical=True, required=True)
    inner_root = SourceRoot(source_root_id="inner", kind="approved_memory", path=inner_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[outer_root, inner_root], approved_policy=_recursive_approved_policy())
    _write(outer_dir / "top.md", b"---\nname: top\n---\nBody.\n")
    _write(inner_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-initial")

    _write(inner_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.index_paths(config, [inner_dir / "b.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-added")

    (inner_dir / "a.md").unlink()
    assert sync.index_paths(config, [inner_dir / "a.md"], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "nested-deleted")


def test_equivalence_index_paths_static_root_overlapping_discovered_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered, approved_policy=_recursive_approved_policy())
    assert sync.rebuild(config).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-initial")

    # The new file goes into the SAME directory p.md already lives in (not a brand new
    # subdirectory): build_slug_index() indexes DIRECTORIES under the scan root, so a new
    # subdirectory would itself change the slug index topology -- a scan-root-wide
    # ownership_fingerprint change that only a full reconcile (not index --paths, by
    # design -- spec 6.2's "完整性由reconciliation保證") propagates to OTHER documents.
    # Keeping this step inside an existing directory isolates the thing index --paths
    # actually promises: equivalence for the one path it was given.
    new_file = repo / "docs" / "superpowers" / "plans" / "s.md"
    _write(new_file, b"---\nname: s\n---\nBody.\n")
    assert sync.index_paths(config, [new_file], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-added")

    new_file.unlink()
    assert sync.index_paths(config, [new_file], cwd=tmp_path).outcome == "succeeded"
    _assert_matches_fresh_rebuild(config, tmp_path, "overlap-deleted")
````


- [ ] **Step 2：執行測試確認通過（驗證 Task 7–9 的既有行為）**

<!-- run: {"expect": "pass", "contains": ["18 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_equivalence.py
````

Expected: `18 passed`。

- [ ] **Step 3：寫 `tests/store/test_sync_fault_oracle.py`（新檔案，完整內容）並執行**

以 `_Fault` 資料列 + `pytest.mark.parametrize` 的 table-driven 形式，共 12 列：root 列舉失敗（reconcile）、單一文件 parse 失敗、reconcile 寫入交易中途失敗、既有 DB 的 rebuild 遇不乾淨執行、首次建置遇必要 root 失敗（不發布、無正式檔）、首次建置只有單一文件錯誤（發布為 `completed_with_errors` 並設 `last_clean_generation`）、`index --paths` 交易失敗、repo 變 git_error、repo 消失但 discovery 不完整（PRESERVE）、repo 乾淨消失（DELETE）、較舊 schema 經 rebuild 恢復、較新 schema fail closed。

<!-- write: tests/store/test_sync_fault_oracle.py -->
````python
"""Task 10: table-driven fault oracle (spec 8.3, restricted to the rows Part B owns --
request/marker/wake-token/status-file columns belong to Plan 2b). Every row declares the
expected RunResult (outcome, reason_code, clean), whether a new index generation was
published, and a data assertion over the DB before/after the faulty run.
"""
from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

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
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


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


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=()):
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@dataclass(frozen=True)
class _Snapshot:
    dump: dict
    meta: dict


def _snapshot(db_path: Path) -> _Snapshot | None:
    if not db_path.exists():
        return None
    # A plain read-only connection, not schema.open_reader(): the schema-version rows of
    # the table must still be inspectable when the on-disk version is older or newer.
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return _Snapshot(dump=canonical_dump(conn), meta=dict(schema.read_meta(conn)))
    finally:
        conn.close()


@dataclass(frozen=True)
class _Prepared:
    config: AppConfig
    act: Callable[[], sync.RunResult]
    check: Callable[[_Snapshot | None, _Snapshot | None], None]


@dataclass(frozen=True)
class _Fault:
    name: str
    prepare: Callable[..., _Prepared]
    outcome: str
    reason_code: str | None
    clean: bool
    published: bool
    """True iff the run must leave a NEW index generation visible to readers: for an
    existing DB, meta.index_generation grew; for a first build, the DB file now exists."""


def _approved_root(tmp_path, source_root_id="approved-memory", dirname="approved", required=True):
    return SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / dirname, canonical=True, required=required)


def _repo_config(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    return repo, _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)


def _old_schema_db(config):
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    return conn


def _prepare_root_enumeration_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path), _approved_root(tmp_path, "second", "second")])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "second" / "s.md", b"---\nname: s\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "second")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    def check(before, after):
        paths = {(d["source_root_id"], d["relative_path"]) for d in after.dump["documents"]}
        assert ("second", "s.md") in paths  # the failed root's old data is kept
        assert ("approved-memory", "b.md") in paths  # the healthy root still updates

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_single_document_parse_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"\xff\xfe not utf-8")

    def check(before, after):
        assert after.dump["documents"] == []  # the stale good version is removed
        assert [e["relative_path"] for e in after.dump["ingest_errors"]] == ["a.md"]

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_reconcile_write_transaction_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nChanged.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    def check(before, after):
        assert after.dump == before.dump  # rolled back: the old version is untouched

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_rebuild_existing_db_not_clean(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    def check(before, after):
        assert after.dump == before.dump
        assert after.meta == before.meta

    return _Prepared(config, lambda: sync.rebuild(config), check)


def _prepare_first_build_required_root_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])

    def check(before, after):
        assert before is None and after is None  # no formal DB file was ever published
        leftovers = [p.name for p in config.local.state_dir.iterdir() if ".build-" in p.name] if config.local.state_dir.exists() else []
        assert leftovers == []

    return _Prepared(config, lambda: sync.rebuild(config), check)


def _prepare_first_build_single_document_error(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "good.md", b"---\nname: good\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")

    def check(before, after):
        assert before is None
        assert after.meta["last_clean_generation"] == after.meta["index_generation"]
        assert len(after.dump["ingest_errors"]) == 1

    return _Prepared(config, lambda: sync.rebuild(config), check)


def _prepare_index_paths_transaction_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nChanged.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    def check(before, after):
        assert after.dump == before.dump

    return _Prepared(config, lambda: sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path), check)


def _prepare_repo_becomes_git_error(tmp_path, gitutil, monkeypatch):
    repo, config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")

    def check(before, after):
        assert after.dump["documents"] == before.dump["documents"]
        assert {r["source_root_id"] for r in before.dump["source_roots"]} <= {r["source_root_id"] for r in after.dump["source_roots"]}
        assert {r["repo_identity"] for r in before.dump["repos"]} <= {r["repo_identity"] for r in after.dump["repos"]}

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_repo_vanishes_with_incomplete_discovery(tmp_path, gitutil, monkeypatch):
    repo, clean_config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(clean_config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(
        tmp_path, scan_roots=[*clean_config.local.scan_roots, broken],
        discovered_sources=[*clean_config.local.discovered_sources, DiscoveredSource(kind="superpowers_docs", scan_root_id="broken")],
    )
    shutil.rmtree(repo)

    def check(before, after):
        assert after.dump["documents"] == before.dump["documents"]  # PRESERVE
        # The broken scan root adds its own "scan-root-error" source row; every row that
        # existed before must still be there.
        assert all(row in after.dump["source_roots"] for row in before.dump["source_roots"])
        assert after.dump["repos"] == before.dump["repos"]

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_repo_vanishes_cleanly(tmp_path, gitutil, monkeypatch):
    repo, config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(repo)

    def check(before, after):
        assert before.dump["documents"] != []
        assert after.dump["documents"] == []  # DELETE: documents, source_roots and repos go together
        assert after.dump["source_roots"] == []
        assert after.dump["repos"] == []

    return _Prepared(config, lambda: sync.reconcile(config), check)


def _prepare_older_schema_recovers_through_rebuild(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    conn = _old_schema_db(config)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def check(before, after):
        assert after.meta["schema_version"] == schema.SCHEMA_VERSION
        assert [d["relative_path"] for d in after.dump["documents"]] == ["a.md"]

    return _Prepared(config, lambda: sync.rebuild(config), check)


def _prepare_newer_schema_fails_closed(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    conn = _old_schema_db(config)
    conn.execute(f"UPDATE meta SET schema_version = {schema.SCHEMA_VERSION + 1}")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def check(before, after):
        raw = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            assert raw.execute("SELECT schema_version FROM meta").fetchone()[0] == schema.SCHEMA_VERSION + 1
            assert raw.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        finally:
            raw.close()

    return _Prepared(config, lambda: sync.rebuild(config), check)


_FAULTS = (
    _Fault("root_enumeration_failure_reconcile", _prepare_root_enumeration_failure, "partial", None, False, True),
    _Fault("single_document_parse_failure", _prepare_single_document_parse_failure, "completed_with_errors", None, True, True),
    _Fault("reconcile_write_transaction_failure", _prepare_reconcile_write_transaction_failure, "failed", "transaction_failed", False, False),
    _Fault("rebuild_existing_db_not_clean", _prepare_rebuild_existing_db_not_clean, "failed", "incomplete_run", False, False),
    _Fault("first_build_required_root_failure", _prepare_first_build_required_root_failure, "failed", "incomplete_run", False, False),
    _Fault("first_build_single_document_error", _prepare_first_build_single_document_error, "completed_with_errors", None, True, True),
    _Fault("index_paths_transaction_failure", _prepare_index_paths_transaction_failure, "failed", "transaction_failed", False, False),
    _Fault("repo_becomes_git_error", _prepare_repo_becomes_git_error, "partial", None, False, False),
    _Fault("repo_vanishes_with_incomplete_discovery", _prepare_repo_vanishes_with_incomplete_discovery, "partial", None, False, False),
    _Fault("repo_vanishes_cleanly", _prepare_repo_vanishes_cleanly, "succeeded", None, True, True),
    _Fault("older_schema_recovers_through_rebuild", _prepare_older_schema_recovers_through_rebuild, "succeeded", None, True, True),
    _Fault("newer_schema_fails_closed", _prepare_newer_schema_fails_closed, "failed", "schema_newer", False, False),
)


@pytest.mark.parametrize("fault", _FAULTS, ids=lambda fault: fault.name)
def test_fault_oracle(fault, tmp_path, gitutil, monkeypatch):
    prepared = fault.prepare(tmp_path, gitutil, monkeypatch)
    before = _snapshot(prepared.config.local.db_path)

    result = prepared.act()
    after = _snapshot(prepared.config.local.db_path)

    assert result.outcome == fault.outcome
    assert result.reason_code == fault.reason_code
    assert result.clean is fault.clean
    if before is None:
        assert (after is not None) is fault.published
    elif after is not None and after.meta["schema_version"] == before.meta["schema_version"]:
        assert (after.meta["index_generation"] > before.meta["index_generation"]) is fault.published
    prepared.check(before, after)
````


<!-- run: {"expect": "pass", "contains": ["12 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_fault_oracle.py
````

Expected: `12 passed`。

- [ ] **Step 4：Mutation 驗證——邏輯寫錯就必須失敗**

以下七組各自：對 `src/agent_context/store/sync.py`（M7 為 `src/agent_context/store/schema.py`）套用一個邏輯錯誤 → 執行對應測試確認 FAIL → `git checkout` 還原。

**M1：停用「`ingest_fingerprint` 改變就重新 ingest」的候選條件（fingerprint 七個組成項的腳本都靠它）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
        if info.ingest_fingerprint != fingerprint_for(plan, f, run, config):
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
        if False:
````


<!-- run: {"expect": "fail", "contains": ["8 failed", "AssertionError: after-alias"], "key": "t10_M1"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_equivalence.py -k "policy_change or override_change or chunk or adapter_version or parser_version or root_canonical or slug_alias"
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_equivalence.py::test_equivalence_slug_alias_change
FAILED tests/store/test_sync_equivalence.py::test_equivalence_policy_change
FAILED tests/store/test_sync_equivalence.py::test_equivalence_override_change
FAILED tests/store/test_sync_equivalence.py::test_equivalence_chunk_max_chars_change
FAILED tests/store/test_sync_equivalence.py::test_equivalence_chunker_version_change
...（其餘 3 行略）

E       AssertionError: after-alias
E       assert {'meta': [{'s...', ...}], ...} == {'meta': [{'s...', ...}], ...}
E
E         Omitting 7 identical items, use -vv to show
8 failed, 10 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M2：讓 `emits_path_hints` gate 永遠判定「有變」（連續兩次無變更 reconcile 會一直重寫）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
    if info is None:
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
    if info is None or True:
````


<!-- run: {"expect": "fail", "contains": ["1 failed", "AssertionError: assert 1 == 0"], "key": "t10_M2"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_equivalence.py -k two_clean_reconciles
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_equivalence.py::test_equivalence_path_hint_two_clean_reconciles_in_a_row_do_not_rewrite

E       AssertionError: assert 1 == 0
E        +  where 1 = RunResult(outcome='succeeded', reason_code=None, documents_written=1, documents_deleted=0, ingest_errors=0, failed_sources=(), clean=True, index_generation=2, message=None, processed=()).documents_written
1 failed, 17 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M3：讓 `can_remove_vanished` 恆為真（部分範圍、不完整 discovery，或某個仍在規劃中的 root 列舉失敗時也會刪除）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
        can_remove_vanished = clean
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
        can_remove_vanished = True
````


<!-- run: {"expect": "fail", "contains": ["5 failed", "AssertionError: assert (2 > 1) is False"], "key": "t10_M3"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_fault_oracle.py tests/store/test_sync_reconcile.py -k "incomplete_discovery or git_error or failing_listed_root"
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_fault_oracle.py::test_fault_oracle[repo_becomes_git_error]
FAILED tests/store/test_sync_fault_oracle.py::test_fault_oracle[repo_vanishes_with_incomplete_discovery]
FAILED tests/store/test_sync_reconcile.py::test_reconcile_incomplete_discovery_never_removes_a_vanished_source
FAILED tests/store/test_sync_reconcile.py::test_reconcile_with_a_failing_listed_root_never_removes_a_static_source_dropped_from_config
FAILED tests/store/test_sync_reconcile.py::test_reconcile_with_a_failing_listed_root_never_removes_a_vanished_repo_or_its_manifest

E           AssertionError: assert (2 > 1) is False
E            +  where False = _Fault(name='repo_becomes_git_error', prepare=<function _prepare_repo_becomes_git_error at 0x…>, outcome='partial', reason_code=None, clean=False, published=False).published
E            +  where False = _Fault(name='repo_vanishes_with_incomplete_discovery', prepare=<function _prepare_repo_vanishes_with_incomplete_discovery at 0x…>, outcome='partial', reason_code=None, clean=False, published=False).published
E       AssertionError: assert [] == [{'source_roo...72a9a1', ...}]
5 failed, 35 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M4：讓 `_is_clean` 恆為真（不乾淨的 rebuild 也會發布／覆寫）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
    if not run.discovery_complete or not run.ownership_complete:
        return False
    return all(result.error is None for result in enum_results.values())
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
    return True
````


<!-- run: {"expect": "fail", "contains": ["2 failed", "AssertionError: assert 'succeeded' == 'failed'"], "key": "t10_M4"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_fault_oracle.py -k "first_build_required_root_failure or rebuild_existing_db_not_clean"
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_fault_oracle.py::test_fault_oracle[rebuild_existing_db_not_clean]
FAILED tests/store/test_sync_fault_oracle.py::test_fault_oracle[first_build_required_root_failure]

E       AssertionError: assert 'succeeded' == 'failed'
E
E         - failed
E         + succeeded
2 failed, 10 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M5：讓 `index --paths` 命中第一個 source 就停（多重來源命中只更新其中一個）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
                targets.setdefault(identity, plan)
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
                targets.setdefault(identity, plan)
                break
````


<!-- run: {"expect": "fail", "contains": ["3 failed", "AssertionError: equalroot-added"], "key": "t10_M5"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_equivalence.py -k index_paths
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_equivalence.py::test_equivalence_index_paths_equal_static_roots
FAILED tests/store/test_sync_equivalence.py::test_equivalence_index_paths_nested_roots
FAILED tests/store/test_sync_equivalence.py::test_equivalence_index_paths_static_root_overlapping_discovered_repo

E       AssertionError: equalroot-added
E       assert {'meta': [{'s...', ...}], ...} == {'meta': [{'s...', ...}], ...}
E
E         Omitting 6 identical items, use -vv to show
3 failed, 15 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M6：讓 incremental 只對「可處理的目標」判定結果（claimed 但來源無法還原的 identity 不再讓結果變成 `partial`）**

**找到：**

<!-- replace-old: src/agent_context/store/sync.py -->
````python
    unprocessed = claim.claimed - processed - not_a_document
````

**改成：**

<!-- replace-new: src/agent_context/store/sync.py | transient -->
````python
    unprocessed = (claim.claimed - processed - not_a_document) & set(claim.targets)
````


<!-- run: {"expect": "fail", "contains": ["5 failed", "AssertionError: assert 'succeeded' == 'partial'"], "key": "t10_M6"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_index_paths.py -k "index_identities or planned_error"
````

Expected: FAIL：

```text
FAILED tests/store/test_sync_index_paths.py::test_index_paths_reports_a_source_with_a_planned_error_as_unprocessed
FAILED tests/store/test_sync_index_paths.py::test_index_identities_keeps_a_claimed_repo_identity_unprocessed_while_the_static_root_covers_the_same_file
FAILED tests/store/test_sync_index_paths.py::test_index_identities_leaves_an_identity_unprocessed_when_its_source_is_not_in_the_plan
FAILED tests/store/test_sync_index_paths.py::test_index_identities_leaves_an_identity_unprocessed_when_its_plan_cannot_restore_it[planned_error]
FAILED tests/store/test_sync_index_paths.py::test_index_identities_leaves_an_identity_unprocessed_when_its_plan_cannot_restore_it[no_root_path]

E       AssertionError: assert 'succeeded' == 'partial'
E
E         - partial
E         + succeeded
5 failed, 14 passed, 47 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/sync.py
````

**M7：讓 `open_reader` 回傳 immutable 連線（連 journal 檢查一併拿掉，否則 immutable 連線只會先以 `JournalModeError` 失敗，看不出 WAL 被忽略）**

**找到（1/2）：**

<!-- replace-old: src/agent_context/store/schema.py -->
````python
    conn = sqlite3.connect(f"{base_uri}?mode=ro", uri=True, isolation_level=None)
````

**改成（1/2）：**

<!-- replace-new: src/agent_context/store/schema.py | transient -->
````python
    conn = sqlite3.connect(f"{base_uri}?mode=ro&immutable=1", uri=True, isolation_level=None)
````


**找到（2/2）：**

<!-- replace-old: src/agent_context/store/schema.py -->
````python
    if str(journal_mode).lower() != "wal":
````

**改成（2/2）：**

<!-- replace-new: src/agent_context/store/schema.py | transient -->
````python
    if False:
````


<!-- run: {"expect": "fail", "contains": ["2 failed", "assert 0 == 41"], "key": "t10_M7"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/store/test_sync_index_paths.py -k "still_in_the_wal or judges_the_schema_version"
````

Expected: FAIL（兩個 WAL 可見性測試在修正前就會通過，只有這個 mutation 能證明它們真的擋得住「整個 reader 改成 immutable」）：

```text
FAILED tests/store/test_sync_index_paths.py::test_open_reader_returns_a_reader_that_sees_changes_still_in_the_wal
FAILED tests/store/test_sync_index_paths.py::test_open_reader_judges_the_schema_version_by_the_wal_not_by_the_main_image

E               assert 0 == 41
E           Failed: DID NOT RAISE SchemaMismatchError
2 failed, 64 deselected
```

<!-- exec -->
````bash
git checkout -- src/agent_context/store/schema.py
````

- [ ] **Step 5：還原後重跑兩個檔案確認通過，並 Commit**

<!-- run: {"expect": "pass", "contains": ["30 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/store/test_sync_equivalence.py tests/store/test_sync_fault_oracle.py
````

Expected: `30 passed`（`sync.py` 已還原，與 Task 9 commit 相同）。

<!-- exec -->
````bash
git add tests/store/test_sync_equivalence.py tests/store/test_sync_fault_oracle.py
git commit -q -m "Add equivalence scripts and fault oracle" -m "Incremental reconcile/index --paths must match a from-scratch rebuild after every scripted change, for each ingest_fingerprint component, the path-hint cases and the multi-source overlaps. A table-driven oracle pins outcome, reason and generation behavior for every Part B fault row."
````

<!-- verify-task: 10 -->


---

### Task 11：CLI 與效能量測工具

**Files：**
- Modify: `src/agent_context/cli.py`
- Create: `scripts/bench_sync.py`
- Test: `tests/test_cli_sync.py`
- Test: `tests/test_bench_sync.py`

**Interfaces：**

- Consumes：`config.loader.load_config`／`ConfigError`、`sync.rebuild`／`reconcile`／`index_paths`／`RunResult`、`ownership.identity.RepoIdentityCollisionError`、`pipeline.DuplicateSourceRootIdError`（Task 7 已改 import）；bench 另用 `schema.open_reader`（讀 DB 取文件路徑）。
- Produces：子命令 `rebuild`、`reconcile [--source ID ...]`、`index --paths P ... [--cwd DIR]`（共通 `--config-dir`、`--local-config`、`--wait N`；`--wait` 必須是有限且不小於 0 的數，否則 argparse 錯誤、exit 2）；`scripts/bench_sync.py` 的 `main(argv)`、`percentile`、`build_synthetic_config`、`run_synthetic`、`run_real_source`、`render_report`。

**骨架原文：**

CLI：`rebuild`、`reconcile [--source ID ...]`、`index --paths P ... [--cwd DIR]`（`--cwd` 預設 process cwd，僅供手動呼叫；hook 由 Plan 4 傳入 payload cwd）；共通 `--config-dir`、`--local-config`、`--wait N`。每個子命令在 stdout 輸出一行 JSON（`RunResult` 欄位）。exit code：succeeded／completed_with_errors／deferred → 0；partial／failed → 1；ConfigError → 2；身分碰撞（reason `identity_collision`，含重複 `source_root_id` 與 `RepoIdentityCollisionError`）→ 3。

`scripts/bench_sync.py`，兩種模式：
- **synthetic-fixture 模式（預設）**：只使用腳本內建產生的 fixture 語料，或複製 repo 內的測試 fixture，絕不複製使用者設定指向的真實語料（那屬於下方需授權的唯讀模式）；語料放在暫存目錄，並把複製後設定中的 `roots`、`scan_roots`、`db_path`、`state_dir` 全部指向暫存目錄；所有變更都只發生在暫存目錄。量測首次 rebuild、無變更 reconcile、少量變更 reconcile、`index --paths` 有／無內容變更各 ≥100 次的 p50／p95。
- **real-source 唯讀模式（需使用者當次授權）**：`roots`、`scan_roots` 指向真實語料，只把 `db_path`、`state_dir` 改到暫存目錄；只量測首次 rebuild、無變更 reconcile、`index --paths` 無內容變更，**不做任何變更類 case**，不寫入真實語料。

兩種模式都輸出 Python／git／OS 版本、規模、wall time 與 cProfile 摘要到 `eval/local/bench-<date>-<mode>.md`。只產生數據，不設門檻、不加快取。


**與骨架的差異：**

1. **`reason_code == "config_error"` 的 exit code 是 2。** 骨架只列「ConfigError → 2」；`reconcile --source` 指向不存在的 source 是同一類（使用者輸入的設定／範圍無效），所以與 `ConfigError` 同為 exit 2。其餘對應不變：`succeeded`／`completed_with_errors`／`deferred` → 0、`partial`／`failed` → 1、`identity_collision` → 3。
2. **real-source 模式多了兩道護欄。** 必須明確給 `--local-config`（不讀預設的 `~/.config/...`）並加上 `--authorized-by-user`（代表使用者當次授權）；synthetic 模式反過來**拒絕** `--local-config`，確保絕不複製使用者設定指向的真實語料。
3. **預設 iterations：synthetic 100、real-source 5。** 骨架要求 synthetic 各 case ≥100 次；真實語料的首次 rebuild 約數十秒，預設 100 次不實際，real-source 的次數由使用者以 `--iterations` 決定。
4. **cProfile 只對每個 case 額外跑一次**（不計入 p50／p95 樣本），避免 profiler 的額外負擔汙染量測。
5. **real-source 模式在本計畫只做到「程式碼＋參數驗證＋以 `tmp_path` 假語料驗證只跑唯讀 case 且不改動語料」，沒有對使用者的真實資料實際執行。**
6. **`--wait` 以自訂的 argparse type 驗證。** 骨架只說「`--wait N`」。`type=float` 會接受 `nan` 與 `inf`（Task 6 的 `WriterLock` 對這兩個值也會拒絕，但那時已經過了載入設定與規劃）；負數同樣沒有意義。`_wait_seconds` 在解析階段就對非數字、負數、`nan`、`inf` 顯示使用者錯誤，由 argparse 以 exit 2 結束，完全不會嘗試取得鎖。
7. **`index` 的 JSON 多了 `processed`，exit code 規則不變，兩個情境依兩層契約固定。** 骨架說「stdout 輸出一行 JSON（`RunResult` 欄位）」，沒有特別提 `index` 的結果分類。`dataclasses.asdict` 自然輸出 `processed`，`_sync_exit_code` 的既有規則（`partial`／`failed` → 1）涵蓋 `index`，CLI 不另寫對應邏輯。依 Task 9 的兩層契約（spec 6.2 第 2 步、6.6），`index --paths` 是 raw path 層：root 外與白名單外的路徑是 no-op，**exit 0**、不在 `processed`（Round 3 曾讓它 exit 1，已更正）；只有路徑對應到某個 source、卻因為該 source 無法列舉等原因而沒處理時才是 `partial`、exit 1。測試固定四件事：`rebuild` 的欄位集合含 `processed` 且為空陣列、`index` 成功時 `processed` 列出該 identity、帶一個 root 外路徑時 exit 0 且只列出已處理的目標、目標 source 無法列舉時 exit 1 且 `processed` 為空。
8. **索引檔無法讀取或不屬於我們時，CLI 的結果是受控的 JSON，不是 traceback（Task 7 差異第 9 點）。** 任意 bytes、空檔、沒有 `meta` 表的外來 SQLite 三種情況：`rebuild` 輸出 `failed`／`schema_mismatch`、exit 1；`index --paths` 輸出 `deferred`／`schema_mismatch`、exit 0；兩者的 `message` 都含 DB 的絕對路徑，stderr 為空，檔案位元組不變。exit code 對照表新增 `failed`／`schema_mismatch` → 1。

**CLI 輸出契約：** 每個子命令在 stdout 輸出**恰好一行** JSON（`dataclasses.asdict(RunResult)`，`sort_keys=True`；`failed_sources` 為陣列；`processed` 為 `[source_root_id, relative_path]` 陣列的陣列，只有 `index` 會填，其他子命令固定為 `[]`）。`index` 的 `partial`（有已對應到 source 的目標沒處理）與 `reconcile` 相同，exit 1；root 外與白名單外的路徑是 no-op，exit 0。`deferred` 一律 exit 0；呼叫端只依 `reason_code` 判斷。`ConfigError` 在 stderr 輸出一行 `agent-context: ...`、stdout 為空、exit 2。

#### 11.1　CLI

- [ ] **Step 1：寫 `tests/test_cli_sync.py`（新檔案，完整內容）**

涵蓋：JSON 一行且欄位完整（含 `processed`）；no_index 的 deferred 為 exit 0；`--source` 可重複且 `--wait` 傳遞；未知 source → exit 2；列舉失敗 → `partial` exit 1；rebuild 不乾淨 → exit 1；`index --paths` 依 `--cwd` 解析相對路徑（JSON 的 `processed` 列出該 identity）、預設為 process cwd；帶 root 外路徑時被忽略、exit 0；目標 source 無法列舉時 `partial` exit 1；任意 bytes、空檔、沒有 `meta` 表的外來 SQLite 三種索引檔，`rebuild` 為 `failed`／`schema_mismatch` exit 1、`index` 為 `deferred`／`schema_mismatch` exit 0，`message` 含路徑、stderr 為空、檔案不變；`ConfigError` → exit 2 且 stdout 為空；`RepoIdentityCollisionError` 經 `plan_run` → `identity_collision` exit 3；outcome／reason 對 exit code 的完整對照表（參數化）；以及 `--wait` 為 `nan`、`inf`、`-1` 時三個子命令都以 exit 2 結束、stderr 指出 `--wait`、且完全不嘗試取得鎖（以 `WriterLock` 被呼叫就失敗的 monkeypatch 驗證）。

<!-- write: tests/test_cli_sync.py -->
````python
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
import yaml

from agent_context.cli import main
from agent_context.store import sync


def _write_project_config(tmp_path):
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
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


def _run(tmp_path, capsys, command, *extra):
    config_dir, local_path = tmp_path / "config", tmp_path / "sources.local.yaml"
    if not config_dir.exists():
        _write_project_config(tmp_path)
    exit_code = main([command, "--config-dir", str(config_dir), "--local-config", str(local_path), *extra])
    captured = capsys.readouterr()
    return exit_code, captured


def _json_line(captured):
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, captured.out
    return json.loads(lines[0])


def test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 0
    payload = _json_line(captured)
    assert set(payload) == {
        "outcome", "reason_code", "documents_written", "documents_deleted", "ingest_errors",
        "failed_sources", "clean", "index_generation", "message", "processed",
    }
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 1
    assert payload["index_generation"] == 1
    assert payload["failed_sources"] == []
    assert payload["processed"] == []


def test_cli_reconcile_without_an_index_is_deferred_and_exits_0(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "deferred"
    assert payload["reason_code"] == "no_index"


def test_cli_reconcile_after_rebuild_writes_nothing(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")

    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 0
    assert payload["index_generation"] == 1


def test_cli_reconcile_unknown_source_exits_2(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")

    exit_code, captured = _run(tmp_path, capsys, "reconcile", "--source", "nope")

    assert exit_code == 2
    payload = _json_line(captured)
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "config_error"


def test_cli_reconcile_source_option_is_repeatable(tmp_path, capsys, monkeypatch):
    seen = {}

    def _fake_reconcile(config, *, sources=None, wait_seconds=0.0):
        seen["sources"] = sources
        seen["wait_seconds"] = wait_seconds
        return sync.RunResult("succeeded", None, 0, 0, 0, (), True, 1, None)

    monkeypatch.setattr(sync, "reconcile", _fake_reconcile)

    exit_code, _ = _run(tmp_path, capsys, "reconcile", "--source", "a", "--source", "b", "--wait", "2.5")

    assert exit_code == 0
    assert seen == {"sources": ["a", "b"], "wait_seconds": 2.5}


def test_cli_reconcile_partial_exits_1(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "partial"
    assert payload["failed_sources"] == ["approved-memory"]


def test_cli_rebuild_not_clean_exits_1(tmp_path, capsys):
    _write_project_config(tmp_path)
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["reason_code"] == "incomplete_run"


def test_cli_index_resolves_relative_paths_against_cwd_option(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", "b.md", "--cwd", str(tmp_path / "approved"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 1
    assert payload["processed"] == [["approved-memory", "b.md"]]


def test_cli_index_ignores_a_path_outside_every_root_and_exits_0(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")
    outside = tmp_path / "elsewhere" / "x.md"

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "b.md"), str(outside))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]


def test_cli_index_with_an_unprocessed_target_is_partial_and_exits_1(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "partial"
    assert payload["failed_sources"] == ["approved-memory"]
    assert payload["processed"] == []


def test_cli_index_defaults_cwd_to_the_process_cwd(tmp_path, capsys, monkeypatch):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", "b.md")

    assert exit_code == 0
    assert _json_line(captured)["documents_written"] == 1


def test_cli_index_without_an_index_is_deferred_and_exits_0(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "deferred"
    assert payload["reason_code"] == "no_index"


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.close()


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_cli_rebuild_reports_an_unusable_index_file_as_failed_and_exits_1_without_a_traceback(tmp_path, capsys, kind):
    _write_project_config(tmp_path)
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = db_path.read_bytes()

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "schema_mismatch"
    assert str(db_path) in payload["message"]
    assert captured.err == ""
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_cli_index_defers_an_unusable_index_file_and_exits_0_without_a_traceback(tmp_path, capsys, kind):
    _write_project_config(tmp_path)
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = db_path.read_bytes()

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "deferred"
    assert payload["reason_code"] == "schema_mismatch"
    assert str(db_path) in payload["message"]
    assert captured.err == ""
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("wait", ["nan", "inf", "-1"])
@pytest.mark.parametrize("command_args", [("rebuild",), ("reconcile",), ("index", "--paths", "a.md")])
def test_cli_wait_must_be_a_finite_non_negative_number_and_never_tries_the_lock(tmp_path, capsys, monkeypatch, command_args, wait):
    def _must_not_lock(*args, **kwargs):
        raise AssertionError("an invalid --wait must be rejected before any lock attempt")

    monkeypatch.setattr(sync, "WriterLock", _must_not_lock)

    with pytest.raises(SystemExit) as excinfo:
        _run(tmp_path, capsys, command_args[0], *command_args[1:], "--wait", wait)

    assert excinfo.value.code == 2
    assert "--wait" in capsys.readouterr().err
    assert not (tmp_path / "state" / "writer.lock").exists()


def test_cli_missing_config_exits_2_with_one_stderr_line_and_no_stdout(tmp_path, capsys):
    exit_code = main(["rebuild", "--config-dir", str(tmp_path / "nope"), "--local-config", str(tmp_path / "nope.yaml")])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith("agent-context: ")
    assert "Traceback" not in captured.err


def test_cli_repo_identity_collision_exits_3_with_identity_collision_reason(tmp_path, capsys, monkeypatch):
    from agent_context.ownership.identity import RepoIdentityCollisionError
    import agent_context.pipeline as pipeline_module

    def _boom(evidence):
        raise RepoIdentityCollisionError("repo-local:deadbeef", [Path("/a/.git"), Path("/b/.git")])

    monkeypatch.setattr(pipeline_module, "classify_repo_evidence", _boom)

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 3
    assert _json_line(captured)["reason_code"] == "identity_collision"


@pytest.mark.parametrize(
    ("outcome", "reason_code", "expected_exit"),
    [
        ("succeeded", None, 0),
        ("completed_with_errors", None, 0),
        ("deferred", "lock_busy", 0),
        ("deferred", "no_index", 0),
        ("deferred", "schema_mismatch", 0),
        ("partial", None, 1),
        ("failed", "transaction_failed", 1),
        ("failed", "incomplete_run", 1),
        ("failed", "schema_newer", 1),
        ("failed", "schema_mismatch", 1),
        ("failed", "config_error", 2),
        ("failed", "identity_collision", 3),
    ],
)
def test_cli_exit_code_table(tmp_path, capsys, monkeypatch, outcome, reason_code, expected_exit):
    monkeypatch.setattr(
        sync, "rebuild",
        lambda config, *, wait_seconds=0.0: sync.RunResult(outcome, reason_code, 0, 0, 0, (), False, None, None),
    )

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == expected_exit
    assert _json_line(captured)["outcome"] == outcome
````


- [ ] **Step 2：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["41 failed", "argparse.ArgumentError: argument command: invalid choice: 'rebuild' (c"], "key": "t11_cli_red"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_cli_sync.py
````

Expected: FAIL（子命令尚不存在，argparse 以 exit 2 結束）：

```text
FAILED tests/test_cli_sync.py::test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0
FAILED tests/test_cli_sync.py::test_cli_reconcile_without_an_index_is_deferred_and_exits_0
FAILED tests/test_cli_sync.py::test_cli_reconcile_after_rebuild_writes_nothing
FAILED tests/test_cli_sync.py::test_cli_reconcile_unknown_source_exits_2 - Sy...
FAILED tests/test_cli_sync.py::test_cli_reconcile_source_option_is_repeatable
...（其餘 36 行略）

E           argparse.ArgumentError: argument command: invalid choice: 'rebuild' (choose from 'inventory')
E       SystemExit: 2
E           argparse.ArgumentError: argument command: invalid choice: 'reconcile' (choose from 'inventory')
E           argparse.ArgumentError: argument command: invalid choice: 'index' (choose from 'inventory')
41 failed
```

- [ ] **Step 3：最小骨架——parser 與 `main` 的分派都接好，但 `_run_sync_command` 什麼都不做**

**找到（1/4）：**

<!-- replace-old: src/agent_context/cli.py -->
````python
import argparse
````

**改成（1/4）：**

<!-- replace-new: src/agent_context/cli.py | transient -->
````python
import argparse
import math
````


**找到（2/4）：**

<!-- replace-old: src/agent_context/cli.py -->
````python
    return parser
````

**改成（2/4）：**

<!-- replace-new: src/agent_context/cli.py | transient -->
````python
    rebuild_parser = subparsers.add_parser("rebuild", help="Full index rebuild (spec 5.5)")
    _add_sync_common_arguments(rebuild_parser)

    reconcile_parser = subparsers.add_parser("reconcile", help="Enumerate sources and apply differences (spec 6.5)")
    _add_sync_common_arguments(reconcile_parser)
    reconcile_parser.add_argument("--source", action="append", default=None, metavar="ID", help="Limit to this source_root_id; repeatable")

    index_parser = subparsers.add_parser("index", help="Incrementally update specific paths (spec 6.2)")
    _add_sync_common_arguments(index_parser)
    index_parser.add_argument("--paths", nargs="+", type=Path, required=True, metavar="P")
    index_parser.add_argument(
        "--cwd", type=Path, default=None,
        help="Directory relative --paths are resolved against; defaults to this process's cwd "
        "(manual use only -- hooks pass their payload cwd).",
    )

    return parser


def _wait_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    # float() accepts "nan" and "inf", which would make a contended lock wait forever.
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite number >= 0, got {text!r}")
    return value


def _add_sync_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
    parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    parser.add_argument("--wait", type=_wait_seconds, default=0.0, metavar="N", help="Wait up to N seconds for the writer lock (default: do not wait)")
````


**找到（3/4）：**

<!-- replace-old: src/agent_context/cli.py -->
````python

def main(argv: Sequence[str] | None = None) -> int:
````

**改成（3/4）：**

<!-- replace-new: src/agent_context/cli.py | transient -->
````python

def _run_sync_command(args: argparse.Namespace) -> int:
    return 0


def main(argv: Sequence[str] | None = None) -> int:
````


**找到（4/4）：**

<!-- replace-old: src/agent_context/cli.py -->
````python
    if args.command == "inventory":
        try:
            return _run_inventory_command(args)
````

**改成（4/4）：**

<!-- replace-new: src/agent_context/cli.py | transient -->
````python
    if args.command in ("inventory", "rebuild", "reconcile", "index"):
        try:
            if args.command == "inventory":
                return _run_inventory_command(args)
            return _run_sync_command(args)
````


- [ ] **Step 4：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["32 failed", "AssertionError:"], "key": "t11_cli_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_cli_sync.py
````

Expected: 子命令已被接受，但沒有任何 JSON 輸出、exit code 也不對，所以 41 個測試中 32 個 FAIL；`--wait` 的 9 個測試 PASS，因為驗證屬於 parser 建構的一部分，骨架保留了完整的 parser：

```text
FAILED tests/test_cli_sync.py::test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0
FAILED tests/test_cli_sync.py::test_cli_reconcile_without_an_index_is_deferred_and_exits_0
FAILED tests/test_cli_sync.py::test_cli_reconcile_after_rebuild_writes_nothing
FAILED tests/test_cli_sync.py::test_cli_reconcile_unknown_source_exits_2 - as...
FAILED tests/test_cli_sync.py::test_cli_reconcile_source_option_is_repeatable
...（其餘 27 行略）

E       AssertionError:
E       assert 0 == 1
E        +  where 0 = len([])
E       assert 0 == 2
32 failed, 9 passed
```

- [ ] **Step 5：完整實作——補上 import、`_sync_exit_code` 與 `_run_sync_command`**

**找到（1/2）：**

<!-- replace-old: src/agent_context/cli.py -->
````python
import math
import sys
from collections.abc import Sequence
from pathlib import Path
````

**改成（1/2）：**

<!-- replace-new: src/agent_context/cli.py -->
````python
import dataclasses
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_context.store.sync import RunResult
````


**找到（2/2）：**

<!-- replace-old: src/agent_context/cli.py -->
````python
def _run_sync_command(args: argparse.Namespace) -> int:
    return 0
````

**改成（2/2）：**

<!-- replace-new: src/agent_context/cli.py -->
````python
def _sync_exit_code(result: "RunResult") -> int:
    if result.reason_code == "identity_collision":
        return 3
    if result.reason_code == "config_error":
        return 2
    if result.outcome in ("partial", "failed"):
        return 1
    return 0


def _run_sync_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.store import sync

    config = load_config(args.config_dir, args.local_config)
    if args.command == "rebuild":
        result = sync.rebuild(config, wait_seconds=args.wait)
    elif args.command == "reconcile":
        result = sync.reconcile(config, sources=args.source, wait_seconds=args.wait)
    else:
        cwd = args.cwd if args.cwd is not None else Path.cwd()
        result = sync.index_paths(config, args.paths, cwd=cwd, wait_seconds=args.wait)

    print(json.dumps(dataclasses.asdict(result), sort_keys=True))
    return _sync_exit_code(result)
````


- [ ] **Step 6：執行測試確認通過（含既有 CLI 測試）**

<!-- run: {"expect": "pass", "contains": ["passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/test_cli_sync.py tests/test_cli.py
````

Expected: PASS（`tests/test_cli.py` 的 inventory 測試斷言未改）。

#### 11.2　`scripts/bench_sync.py`

**設計摘要：** 兩種模式都把 DB 與 state 放在 `tempfile.TemporaryDirectory`。synthetic（預設）在暫存目錄內自行產生 N 個 markdown 檔，量測首次 rebuild、無變更 reconcile、3 個檔案變更的 reconcile、`index --paths` 有內容變更、`index --paths` 無內容變更（每個 case `--iterations` 次，輸出 p50／p95／min／max／total）；real-source 只把 `db_path`／`state_dir` 改到暫存目錄，`roots`／`scan_roots` 維持真實語料，只量測首次 rebuild、無變更 reconcile、`index --paths` 無內容變更，**沒有任何會改動語料的 case**。報告輸出 Python／git／OS 版本、規模、各 case 數據與 cProfile 摘要到 `<output-dir>/bench-<date>-<mode>.md`（預設 `eval/local/`，已被 `.gitignore` 排除）。不設門檻、不加快取。

- [ ] **Step 7：寫 `tests/test_bench_sync.py`（新檔案，完整內容）**

涵蓋：nearest-rank 百分位；預設 iterations；synthetic 模式實際以小規模 fixture 跑完五個 case 並寫出報告（含版本資訊、n、p50／p95、cProfile 區段）；synthetic 不碰測試目錄內任何其他東西；synthetic 拒絕 `--local-config`；非正數的 `--iterations`／`--files` 被拒絕；real-source 缺 `--local-config`、缺 `--authorized-by-user` 被拒絕；real-source 設定錯誤時輸出 `bench_sync:` 並 exit 2、不產生報告；以 `tmp_path` 假語料驗證 real-source 只跑三個唯讀 case、語料位元組與 mtime 不變、原始 `state_dir` 沒有被建立。

<!-- write: tests/test_bench_sync.py -->
````python
import datetime
import importlib.util
import os
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bench_sync.py"


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location("bench_sync", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass resolves string annotations through sys.modules
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def _report_path(output_dir: Path, mode: str) -> Path:
    return output_dir / f"bench-{datetime.date.today().isoformat()}-{mode}.md"


def test_percentile_uses_nearest_rank(bench):
    samples = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    assert bench.percentile(samples, 0.5) == 5.0
    assert bench.percentile(samples, 0.95) == 10.0
    assert bench.percentile([7.0], 0.95) == 7.0


def test_default_iterations_are_100_for_synthetic_and_small_for_real_source(bench, monkeypatch, tmp_path):
    seen = []

    def _fake_synthetic(workdir, files, iterations):
        seen.append(("synthetic", iterations))
        return [], "fake"

    def _fake_real(config, workdir, iterations):
        seen.append(("real-source", iterations))
        return [], "fake"

    monkeypatch.setattr(bench, "run_synthetic", _fake_synthetic)
    monkeypatch.setattr(bench, "run_real_source", _fake_real)
    monkeypatch.setattr(bench, "load_config", lambda config_dir, local_config: None)

    assert bench.main(["--output-dir", str(tmp_path)]) == 0
    assert bench.main(["--mode", "real-source", "--authorized-by-user", "--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)]) == 0

    assert seen == [("synthetic", 100), ("real-source", 5)]


def test_synthetic_mode_runs_every_case_and_writes_a_report(bench, tmp_path, capsys):
    exit_code = bench.main(["--files", "4", "--iterations", "3", "--output-dir", str(tmp_path / "out")])

    assert exit_code == 0
    report = _report_path(tmp_path / "out", "synthetic").read_text(encoding="utf-8")
    assert "- Python: " in report and "- git: " in report and "- OS: " in report
    assert "4 generated markdown files" in report
    for case in (
        "first rebuild", "reconcile, no change", "reconcile, 3 files changed",
        "index --paths, content changed", "index --paths, content unchanged",
    ):
        row = next(line for line in report.splitlines() if line.startswith(f"| {case} |"))
        assert row.split("|")[2].strip() == "3"  # n == iterations
        assert f"## cProfile: {case}" in report
    assert "p50" in report and "p95" in report


def test_synthetic_mode_never_touches_the_directory_a_user_would_point_at(bench, tmp_path):
    out = tmp_path / "out"
    before = set(os.listdir(tmp_path))

    assert bench.main(["--files", "2", "--iterations", "1", "--output-dir", str(out)]) == 0

    assert set(os.listdir(tmp_path)) == before | {"out"}


def test_synthetic_mode_rejects_a_user_configuration(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


@pytest.mark.parametrize("flags", [["--iterations", "0"], ["--files", "0"]])
def test_non_positive_sizes_are_rejected(bench, tmp_path, flags):
    with pytest.raises(SystemExit) as excinfo:
        bench.main([*flags, "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_requires_an_explicit_local_config(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--mode", "real-source", "--authorized-by-user", "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_requires_per_run_authorization(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--mode", "real-source", "--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_reports_a_config_error_without_reading_anything(bench, tmp_path, capsys):
    exit_code = bench.main([
        "--mode", "real-source", "--authorized-by-user", "--local-config", str(tmp_path / "missing.yaml"),
        "--config-dir", str(tmp_path / "missing-config"), "--output-dir", str(tmp_path / "out"),
    ])

    assert exit_code == 2
    assert "bench_sync:" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_real_source_mode_only_runs_read_only_cases_and_leaves_the_corpus_alone(bench, tmp_path):
    # tmp_path stands in for the "real" corpus here -- the test never reads the user's own data.
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")
    original_state_dir = tmp_path / "original-state"
    local = {
        "roots": [{"source_root_id": "real", "kind": "approved_memory", "path": str(corpus), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(original_state_dir), "db_path": str(original_state_dir / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    corpus_before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.iterdir()}

    exit_code = bench.main([
        "--mode", "real-source", "--authorized-by-user", "--iterations", "2",
        "--config-dir", str(config_dir), "--local-config", str(local_path), "--output-dir", str(tmp_path / "out"),
    ])

    assert exit_code == 0
    report = _report_path(tmp_path / "out", "real-source").read_text(encoding="utf-8")
    table_rows = [line for line in report.split("## cProfile")[0].splitlines() if line.startswith("| ") and not line.startswith(("| case", "|---"))]
    assert [row.split("|")[1].strip() for row in table_rows] == [
        "first rebuild", "reconcile, no change", "index --paths, content unchanged",
    ]  # no case that mutates the corpus
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.iterdir()} == corpus_before
    assert not original_state_dir.exists()  # only the temp directory ever held a DB
````


- [ ] **Step 8：執行測試確認失敗**

<!-- run: {"expect": "fail", "contains": ["11 errors", "FileNotFoundError: [Errno 2] No such file or directory: "], "key": "t11_bench_red"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_bench_sync.py
````

Expected: FAIL（腳本尚不存在）：

```text
ERROR tests/test_bench_sync.py::test_percentile_uses_nearest_rank - FileNotFo...
ERROR tests/test_bench_sync.py::test_default_iterations_are_100_for_synthetic_and_small_for_real_source
ERROR tests/test_bench_sync.py::test_synthetic_mode_runs_every_case_and_writes_a_report
ERROR tests/test_bench_sync.py::test_synthetic_mode_never_touches_the_directory_a_user_would_point_at
ERROR tests/test_bench_sync.py::test_synthetic_mode_rejects_a_user_configuration
...（其餘 6 行略）

E   FileNotFoundError: [Errno 2] No such file or directory: '<worktree>/scripts/bench_sync.py'
11 errors
```

- [ ] **Step 9：最小骨架 `scripts/bench_sync.py`（不接受任何選項、不寫報告）**

<!-- write: scripts/bench_sync.py -->
````python
"""Measurement tool skeleton -- accepts no options and writes no report yet."""
from __future__ import annotations

import argparse
from collections.abc import Sequence


def percentile(sorted_samples: Sequence[float], q: float) -> float:
    return 0.0


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(prog="bench_sync")


def main(argv: Sequence[str] | None = None) -> int:
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
````


- [ ] **Step 10：執行測試確認因行為缺陷而失敗**

<!-- run: {"expect": "fail", "contains": ["11 failed", "AssertionError: assert 0.0 == 5.0"], "key": "t11_bench_stub"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_bench_sync.py
````

Expected: 腳本可載入、`main` 回傳 0，但百分位不對、沒有報告、參數驗證不存在，所以測試因行為缺陷 FAIL：

```text
FAILED tests/test_bench_sync.py::test_percentile_uses_nearest_rank - Assertio...
FAILED tests/test_bench_sync.py::test_default_iterations_are_100_for_synthetic_and_small_for_real_source
FAILED tests/test_bench_sync.py::test_synthetic_mode_runs_every_case_and_writes_a_report
FAILED tests/test_bench_sync.py::test_synthetic_mode_never_touches_the_directory_a_user_would_point_at
FAILED tests/test_bench_sync.py::test_synthetic_mode_rejects_a_user_configuration
...（其餘 6 行略）

E       AssertionError: assert 0.0 == 5.0
E        +  where 0.0 = <function percentile at 0x…>([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, ...], 0.5)
E        +    where <function percentile at 0x…> = <module 'bench_sync' from '<worktree>/scripts/bench_sync.py'>.percentile
E       AttributeError: <module 'bench_sync' from '<worktree>/scripts/bench_sync.py'> has no attribute 'run_synthetic'
11 failed
```

- [ ] **Step 11：完整實作——取代 `scripts/bench_sync.py` 全部內容**

<!-- write: scripts/bench_sync.py -->
````python
"""Measurement tool for rebuild / reconcile / index --paths (Plan 2a Task 11). It only
produces numbers -- no threshold, no cache (prerequisites item 5).

Two modes, both writing their database and state into a private temp directory:

* synthetic (default): generates its own fixture corpus inside the temp directory. It never
  reads or copies anything the user's own configuration points at.
* real-source: needs --local-config and --authorized-by-user. `roots` and `scan_roots` stay
  on the real corpus, only `db_path` and `state_dir` move to the temp directory, and only
  the read-only cases run (first rebuild, no-change reconcile, index --paths without a
  content change).
"""
from __future__ import annotations

import argparse
import cProfile
import dataclasses
import datetime
import io
import math
import platform
import pstats
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_context.config.loader import ConfigError, load_config
from agent_context.config.models import AppConfig, LocalConfig, Overrides, SourceKindPolicy, SourceRoot, WakeSettings
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync

_SUCCESS_OUTCOMES = ("succeeded", "completed_with_errors")
_REPO_ROOT = Path(__file__).resolve().parent.parent
_PROFILE_LINES = 12
SYNTHETIC_DEFAULT_ITERATIONS = 100
REAL_SOURCE_DEFAULT_ITERATIONS = 5


@dataclasses.dataclass(frozen=True)
class CaseResult:
    name: str
    samples: tuple[float, ...]
    profile: str


def percentile(sorted_samples: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    index = max(0, math.ceil(q * len(sorted_samples)) - 1)
    return sorted_samples[index]


def _check(result: sync.RunResult, case: str) -> None:
    if result.outcome not in _SUCCESS_OUTCOMES:
        raise RuntimeError(f"bench case {case!r} did not succeed: {result}")


def _profile_once(fn: Callable[[], object]) -> str:
    profiler = cProfile.Profile()
    profiler.enable()
    fn()
    profiler.disable()
    buffer = io.StringIO()
    pstats.Stats(profiler, stream=buffer).strip_dirs().sort_stats("cumulative").print_stats(_PROFILE_LINES)
    return buffer.getvalue()


def _measure(name: str, iterations: int, run: Callable[[int], object], setup: Callable[[int], None] | None = None) -> CaseResult:
    samples: list[float] = []
    for i in range(iterations):
        if setup is not None:
            setup(i)
        started = time.perf_counter()
        run(i)
        samples.append(time.perf_counter() - started)
    # One extra, separately profiled run so cProfile overhead never skews the samples.
    if setup is not None:
        setup(iterations)
    profile = _profile_once(lambda: run(iterations))
    return CaseResult(name=name, samples=tuple(samples), profile=profile)


def _approved_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _document_text(index: int, revision: int) -> str:
    paragraphs = "\n\n".join(f"Paragraph {n} of synthetic document {index}, revision {revision}. " * 4 for n in range(6))
    return f"---\nname: doc-{index}\ndescription: synthetic benchmark document {index}\n---\n# Document {index}\n\n{paragraphs}\n"


def build_synthetic_config(workdir: Path, files: int) -> AppConfig:
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    for index in range(files):
        (corpus / f"doc-{index:05d}.md").write_text(_document_text(index, 0), encoding="utf-8")
    root = SourceRoot(source_root_id="bench-approved", kind="approved_memory", path=corpus, canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=workdir / "state", db_path=workdir / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": _approved_policy()}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def run_synthetic(workdir: Path, files: int, iterations: int) -> tuple[list[CaseResult], str]:
    config = build_synthetic_config(workdir, files)
    corpus = workdir / "corpus"
    revision = {"n": 0}

    def edit(index: int) -> Path:
        revision["n"] += 1
        path = corpus / f"doc-{index % files:05d}.md"
        path.write_text(_document_text(index % files, revision["n"]), encoding="utf-8")
        return path

    def fresh_state(_: int) -> None:
        shutil.rmtree(config.local.state_dir, ignore_errors=True)

    def edit_few(i: int) -> None:
        for offset in range(3):
            edit(i * 3 + offset)

    results = [
        _measure("first rebuild", iterations, lambda i: _check(sync.rebuild(config), "first rebuild"), setup=fresh_state),
    ]
    _check(sync.rebuild(config), "prime")
    results.append(_measure("reconcile, no change", iterations, lambda i: _check(sync.reconcile(config), "reconcile no change")))
    results.append(
        _measure("reconcile, 3 files changed", iterations, lambda i: _check(sync.reconcile(config), "reconcile few"), setup=edit_few)
    )
    changed_paths: dict[int, Path] = {}

    def edit_one(i: int) -> None:
        changed_paths[i] = edit(i)

    results.append(
        _measure(
            "index --paths, content changed", iterations,
            lambda i: _check(sync.index_paths(config, [changed_paths[i]], cwd=workdir), "index changed"), setup=edit_one,
        )
    )
    results.append(
        _measure(
            "index --paths, content unchanged", iterations,
            lambda i: _check(sync.index_paths(config, [corpus / f"doc-{i % files:05d}.md"], cwd=workdir), "index unchanged"),
        )
    )
    return results, f"{files} generated markdown files in one approved_memory root"


def run_real_source(config: AppConfig, workdir: Path, iterations: int) -> tuple[list[CaseResult], str]:
    isolated = dataclasses.replace(
        config, local=dataclasses.replace(config.local, state_dir=workdir / "state", db_path=workdir / "state" / "index.db")
    )

    def fresh_state(_: int) -> None:
        shutil.rmtree(isolated.local.state_dir, ignore_errors=True)

    results = [
        _measure("first rebuild", iterations, lambda i: _check(sync.rebuild(isolated), "first rebuild"), setup=fresh_state),
    ]
    _check(sync.rebuild(isolated), "prime")
    results.append(_measure("reconcile, no change", iterations, lambda i: _check(sync.reconcile(isolated), "reconcile no change")))

    conn = schema.open_reader(isolated.local.db_path)
    try:
        document_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        paths = [Path(row[0]) for row in conn.execute("SELECT canonical_path FROM documents ORDER BY source_root_id, relative_path LIMIT ?", (iterations + 1,))]
    finally:
        conn.close()
    if paths:
        results.append(
            _measure(
                "index --paths, content unchanged", iterations,
                lambda i: _check(sync.index_paths(isolated, [paths[i % len(paths)]], cwd=workdir), "index unchanged"),
            )
        )
    return results, f"{len(isolated.local.roots)} roots, {len(isolated.local.scan_roots)} scan roots, {document_count} documents"


def _git_version() -> str:
    try:
        return subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


def render_report(mode: str, scale: str, iterations: int, results: Sequence[CaseResult]) -> str:
    lines = [
        f"# bench_sync ({mode})", "",
        f"- Python: {sys.version.split()[0]}", f"- git: {_git_version()}", f"- OS: {platform.platform()}",
        f"- Scale: {scale}", f"- Iterations per case: {iterations}", "",
        "| case | n | p50 (s) | p95 (s) | min (s) | max (s) | total (s) |", "|---|---|---|---|---|---|---|",
    ]
    for result in results:
        ordered = sorted(result.samples)
        lines.append(
            f"| {result.name} | {len(ordered)} | {percentile(ordered, 0.5):.4f} | {percentile(ordered, 0.95):.4f} | "
            f"{ordered[0]:.4f} | {ordered[-1]:.4f} | {sum(ordered):.4f} |"
        )
    for result in results:
        lines += ["", f"## cProfile: {result.name}", "", "```", result.profile.rstrip(), "```"]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench_sync")
    parser.add_argument("--mode", choices=("synthetic", "real-source"), default="synthetic")
    parser.add_argument(
        "--iterations", type=int, default=None,
        help=f"samples per case; default {SYNTHETIC_DEFAULT_ITERATIONS} (synthetic) or {REAL_SOURCE_DEFAULT_ITERATIONS} (real-source: a first rebuild of a real corpus can take tens of seconds)",
    )
    parser.add_argument("--files", type=int, default=200, help="synthetic mode: number of generated documents")
    parser.add_argument("--output-dir", type=Path, default=_REPO_ROOT / "eval" / "local")
    parser.add_argument("--config-dir", type=Path, default=_REPO_ROOT / "config", help="real-source mode only")
    parser.add_argument("--local-config", type=Path, default=None, help="real-source mode only; required there")
    parser.add_argument("--authorized-by-user", action="store_true", help="real-source mode only: the user authorized reading the real corpus this time")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.iterations is None:
        args.iterations = SYNTHETIC_DEFAULT_ITERATIONS if args.mode == "synthetic" else REAL_SOURCE_DEFAULT_ITERATIONS
    if args.iterations < 1 or args.files < 1:
        parser.error("--iterations and --files must be at least 1")
    if args.mode == "synthetic" and args.local_config is not None:
        parser.error("synthetic mode never reads a user configuration; drop --local-config or use --mode real-source")
    if args.mode == "real-source":
        if args.local_config is None:
            parser.error("real-source mode requires an explicit --local-config")
        if not args.authorized_by_user:
            parser.error("real-source mode reads the real corpus and needs --authorized-by-user (authorization for this run)")

    with tempfile.TemporaryDirectory(prefix="bench-sync-") as tmp:
        workdir = Path(tmp)
        if args.mode == "synthetic":
            results, scale = run_synthetic(workdir, args.files, args.iterations)
        else:
            try:
                config = load_config(args.config_dir, args.local_config)
            except ConfigError as exc:
                print(f"bench_sync: {exc}", file=sys.stderr)
                return 2
            results, scale = run_real_source(config, workdir, args.iterations)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.output_dir / f"bench-{datetime.date.today().isoformat()}-{args.mode}.md"
    report_path.write_text(render_report(args.mode, scale, args.iterations, results), encoding="utf-8")
    print(report_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
````


- [ ] **Step 12：執行測試確認通過，並以小規模 synthetic fixture 實際跑一次**

<!-- run: {"expect": "pass", "contains": ["11 passed"], "key": null} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error tests/test_bench_sync.py
````

Expected: `11 passed`。

<!-- exec -->
````bash
PYTHONPATH=src .venv/bin/python scripts/bench_sync.py --files 20 --iterations 5 --output-dir eval/local
````

Expected: 印出 `eval/local/bench-<date>-synthetic.md`；該檔包含五個 case 的 p50／p95 與 cProfile 區段。正式量測使用預設的 100 次與適當的 `--files`。**real-source 模式需要使用者當次授權，這份計畫不執行。**

- [ ] **Step 13：全套測試後 Commit**

<!-- run: {"expect": "pass", "contains": ["passed"], "key": "t11_full"} -->
````bash
PYTHONPATH=src .venv/bin/python -m pytest -q -W error
````

Expected: 全套 PASS。

<!-- exec -->
````bash
git add src/agent_context/cli.py scripts/bench_sync.py tests/test_cli_sync.py tests/test_bench_sync.py
git commit -q -m "Add rebuild/reconcile/index commands and bench tool" -m "Each sync command prints one RunResult JSON line with exit codes 0/1/2/3 per outcome; --wait rejects nan, inf and negative values at parse time. bench_sync measures rebuild, reconcile and index --paths against isolated temp state, either on a generated fixture or, with per-run authorization, read-only on the real corpus."
````

<!-- verify-task: 11 -->

Part B 驗收：Task 6–11 測試；兩個 Python 版本 `pytest -q -W error` 全綠；等價性與 fault oracle 全部列通過。
