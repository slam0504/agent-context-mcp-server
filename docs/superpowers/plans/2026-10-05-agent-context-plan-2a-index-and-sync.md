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

### Task 6：writer lock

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

### Task 7：`rebuild`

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

流程依 spec 5.5：不開交易先完成規劃、列舉、ingest。**DB 已存在**時，只要執行不乾淨（任何必要 root 列舉錯誤、scan-root error、ambiguous／git_error repo、slug index error）就 abort（outcome failed、reason `incomplete_run`、DB 不變），不發布缺資料的新索引。**DB 不存在**時：同樣要求乾淨執行，不乾淨就 abort（outcome failed、reason `incomplete_run`），刪除暫存 DB、不留下正式檔；乾淨時依上述流程建立暫存 DB、寫入、checkpoint、關閉後以 `publish_temp_database` 不覆蓋地發布。乾淨但有單一文件 ingest error 時可發布為 `completed_with_errors`，並依 spec 5.7 設定 `last_clean_generation`。首次建置過程失敗則以 `discard_temp_database` 刪除暫存檔（只刪身分相符的自己的檔案）。DB 已存在的成功路徑：單一 `BEGIN IMMEDIATE`：`drop_fts_triggers` → 清空 → 寫入 → FTS `'rebuild'` → `create_fts_triggers` → `update_repos(complete=True)` → 遞增 generation → 設 `last_clean_generation` → 更新 `meta.last_reconcile_*`；checkpoint best effort。較舊 schema：`open_writer(allow_older_for_rebuild=True)` 後在同一交易 `drop_all` + `create_schema`；較新 schema：outcome failed、reason `schema_newer`，DB 不動。

### Task 8：`reconcile`

```python
def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult
def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult
```

DB 不存在 → deferred／`no_index`；schema 不符 → deferred／`schema_mismatch`。候選（spec 6.5）＝`(mtime_ns, size)` 或 fingerprint 變更、新增、消失，**加上** adapter 宣告 `emits_path_hints` 的 source kind 的全部文件；讀 snapshot 比對 hash，hash 與 fingerprint 都未變則不寫；每份文件各自交易。

path-hint 重算 gate（spec 3.7）：`emits_path_hints` kind 的文件即使 hash 與 fingerprint 都未變也重新 ingest，然後比對 `content_hash`、`ingest_fingerprint` 與 `pipeline.persisted_ownership(doc, normalizer)` 的三個欄位是否等於 `stored_documents()` 回傳的 `StoredDocInfo`；全部相同 → 不寫入、不計入 `documents_written`。比對只能透過 `persisted_ownership()`，不得另寫正規化或比較規則。若整次執行沒有任何寫入或刪除，不遞增 `index_generation`（spec 5.7）。回歸測試：evidence 含已知絕對路徑（位於 scan root 下的 cwd）的 codex rollout 文件，連續兩次無變更 reconcile，第二次 `documents_written == 0` 且 `index_generation` 不變。

刪除規則：
- `EnumerationResult.error is None` 的 source：刪除本次未列舉到的文件。
- 有 `error`／`planned_error` 的 source：一律保留。
- 單一全域判定 `can_remove_vanished = sources is None and discovery_complete and ownership_complete and not any(p.planned_error for p in run.sources if p.repo is not None)`。部分範圍執行（`sources` 有值）時，未選取的 DB source 不是「已消失」。
- DB 有、本次規劃中沒有的 source（repo 消失或 static root 從設定移除）：只有 `can_remove_vanished` 為真才 `delete_source`；否則保留。
- `update_repos(complete=can_remove_vanished)` 與 `delete_source` 使用同一個 gate；不完整時保留舊 repo rows，使 `index_paths` 仍能由 DB 還原 root。
- fault test：full reconcile 遇 git_error／ambiguous repo → documents、source_roots、舊 repos rows 全保留；partial reconcile → 未選取來源與完整 repo manifest 都保留；full clean reconcile → 三者才一起刪除。

結果分類依 spec 6.6；只有完整範圍（`sources is None`）且乾淨時更新 `last_clean_generation`。

### Task 9：`index --paths`

```python
def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult
def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult
```

wrapper 先做唯讀 preflight（spec 6.2）：DB 不存在 → deferred／`no_index`、schema 不符 → deferred／`schema_mismatch`，兩者都**不嘗試取得 writer lock**；preflight 通過才取 lock。相對路徑依 `cwd` 解析（不使用 process cwd）。存在的路徑以 strict canonical 定位；不存在的路徑往上找最近一個仍存在、可 strict canonical 的祖先，再接回缺少的路徑段，之後才做 containment 與 glob 判定；任何一步無法驗證 → fail closed（不寫入、該路徑記為未處理，整體仍 exit 0）。來源對應：static root 或 DB `repos` 表中 ok repo 的主要 checkout（由 `scan_root_paths` 與 `main_checkout_relative` 還原）；必須位於 root 內，且相對路徑符合該 kind 的 include 且不符合 exclude（segment-aware）。不屬於任何來源 → succeeded、0 寫入。lock busy（wrapper）→ deferred／`lock_busy`。測試涵蓋：整個父目錄已刪除的路徑、symlink 祖先、root 外路徑、exclude 命中、preflight 不取鎖（以 subprocess 持鎖仍得到 no_index／schema_mismatch 而非 lock_busy）。檔案不存在且所屬 root 可正常列舉 → 刪除；root 不可列舉 → 不刪。

### Task 10：等價性與 fault oracle

- 等價性：腳本化變更序列（新增、修改、刪除、搬移、修改 slug alias、修改 policy、修改 override、chunk 常數、adapter version、parser version、repo 消失（乾淨）、static root 移除）每一步後比對「增量（reconcile 或 index --paths）」與「從頭 rebuild」的 `canonical_dump()` 完全一致；`ingest_fingerprint` 每個組成項（spec 3.7 共 7 項，含 slug index 拓撲與 root `canonical` 設定）至少一個腳本。path hint（spec 8.2）另需三個腳本：codex rollout 的 `cwd` 由不存在變成目錄、由目錄變成 git repo、scan root 外的路徑 identity 改變（例如該目錄被 `git init` 或換成另一個 repo）；每步後增量與 rebuild 的 dump 一致。
- fault oracle（table-driven）：root 列舉失敗、單一文件 parse 失敗、寫入交易中途失敗、既有 DB 的 rebuild 遇不乾淨執行、首次建置遇必要 root 失敗（不發布、無正式檔）、首次建置只有單一文件錯誤（發布為 completed_with_errors 並設 last_clean）、`index --paths` 交易失敗、repo 變 ambiguous／git_error、repo 消失但 discovery 不完整（PRESERVE）、repo 乾淨消失（DELETE）、較舊 schema 經 rebuild 恢復、較新 schema fail closed。每列斷言 DB 內容、`RunResult`（outcome、reason_code、clean）、是否發布新 generation。

### Task 11：CLI 與效能量測工具

CLI：`rebuild`、`reconcile [--source ID ...]`、`index --paths P ... [--cwd DIR]`（`--cwd` 預設 process cwd，僅供手動呼叫；hook 由 Plan 4 傳入 payload cwd）；共通 `--config-dir`、`--local-config`、`--wait N`。每個子命令在 stdout 輸出一行 JSON（`RunResult` 欄位）。exit code：succeeded／completed_with_errors／deferred → 0；partial／failed → 1；ConfigError → 2；身分碰撞 → 3。

`scripts/bench_sync.py`：讀取使用者設定後**複製** `LocalConfig`，把 `db_path`、`state_dir` 改到暫存目錄；量測首次 rebuild、無變更 reconcile、少量變更 reconcile（在暫存 fixture 語料上變更，不碰真實檔案）、`index --paths` 有／無內容變更各 ≥100 次的 p50／p95；輸出 Python／git／OS 版本、規模、wall time 與 cProfile 摘要到 `eval/local/bench-<date>.md`。讀真實來源的步驟需當次授權。只產生數據，不設門檻、不加快取。

Part B 驗收：Task 6–11 測試；兩個 Python 版本 `pytest -q -W error` 全綠；等價性與 fault oracle 全部列通過。
