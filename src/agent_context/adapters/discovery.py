"""Bounded repo discovery under a scan root, grouped by canonical git-common-dir (spec 3.3)."""
from __future__ import annotations

import hashlib
import stat
from collections.abc import Iterable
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
    status: Literal["ok", "ambiguous", "git_error"]
    scan_root_id: str


def repo_source_root_id(kind: str, repo_identity: str) -> str:
    """source_root_id of a discovered repo's row (and of every SourceFile/IngestError in it).

    Wave 4 W1 -- why the generated id families are disjoint by construction:
    every generated id is "{kind}:{tag}:{payload}", where kind is one of KNOWN_KINDS (none
    contains ":"), and tag is a constant chosen here -- "repo" for this family,
    "scan-root-error" for scan_root_error_source_root_id() -- that contains no ":" either.
    So for any generated id, the text before the first ":" is exactly the kind and the text
    between the first and second ":" is exactly the tag, whatever the payload contains
    (a normalized remote may contain ":" via host:port, a scan_root_id may contain anything).
    Two ids from different families therefore differ at the tag; two ids from the same
    family are equal only if (kind, payload) are equal. Static roots' source_root_ids are
    rejected at config load if they contain ":", so they can never equal any generated id.
    The previous scheme put the payload directly after "{kind}:", which let a payload
    forge the other family's tag (e.g. remote host "scan-root-error:443").
    """
    return f"{kind}:repo:{repo_identity}"


def scan_root_error_source_root_id(kind: str, scan_root_id: str) -> str:
    """source_root_id of the row reporting that scan root `scan_root_id` could not be
    discovered at all; see repo_source_root_id() for the disjointness argument."""
    return f"{kind}:scan-root-error:{scan_root_id}"


def mark_identity_collisions(records: list[RepoRecord]) -> list[RepoRecord]:
    """F3: mark every record ambiguous whose repo_identity is shared by another DISTINCT
    common_dir among `records` (spec 3.3 「無法唯一判定時標成 ambiguous，不自行選擇」) — e.g.
    two independent clones of the same remote. Neither is uniquely "the" checkout for that
    identity, so both get main_checkout=None, status="ambiguous" here; repo_identity and
    scan_root_id are preserved. Used both within one discover_repos() call (records from a
    single scan root) and, cross-scan-root (wave 2), by run_inventory() over the globally
    deduped repo set spanning every scan root — the same rule applies at both scopes, so
    this is the single place it is ever computed.

    Wave 4 W2: a git_error record is never reclassified — "git rejected this directory" is
    its own non-success status, not an identity collision. It still COUNTS toward a
    collision, so any non-error record sharing its identity is fail-closed to ambiguous.
    Callers must pass records already deduped to one per canonical common_dir
    (classify_repo_evidence() does), or the same repo seen twice would be counted as a
    collision with itself.
    """
    identity_counts: dict[str, int] = {}
    for record in records:
        identity_counts[record.repo_identity] = identity_counts.get(record.repo_identity, 0) + 1
    return [
        RepoRecord(
            repo_identity=record.repo_identity, common_dir=record.common_dir,
            main_checkout=None, status="ambiguous", scan_root_id=record.scan_root_id,
        )
        if identity_counts[record.repo_identity] > 1 and record.status != "git_error"
        else record
        for record in records
    ]


def _repo_identity(info: GitInfo) -> str:
    # Must match repo_project_id()'s own rule exactly (spec: no-remote identity is never
    # a raw absolute path): normalized remote when there is one, else "repo-local:" plus a
    # hash of the canonical common_dir. ProjectResolver.for_repo_identity() special-cases
    # the "repo-local:" prefix so it is never re-wrapped as "repo:repo-local:...".
    if info.remote:
        return normalize_remote(info.remote)
    digest = hashlib.sha256(str(info.common_dir).encode("utf-8")).hexdigest()[:16]
    return f"repo-local:{digest}"


@dataclass(frozen=True)
class RepoEvidence:
    """One raw discovery observation: scan root `scan_root_id` found a checkout whose
    canonical git-common-dir is `common_dir` (`checkout` = what git reported for it), or
    found a `.git` marker in directory `common_dir` (canonical path) that git rejected
    (`checkout` is None). Unlike RepoRecord this carries no conclusion, so evidence from
    several scan roots can be unioned and classified once (wave 4 W2)."""
    scan_root_id: str
    common_dir: Path
    checkout: GitInfo | None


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
    evidence: list[RepoEvidence] = []

    def _observe(path: Path) -> None:
        info = git_info(path)
        if info is not None:
            evidence.append(RepoEvidence(scan_root.scan_root_id, info.common_dir, info))
            return
        # M5: `.git` exists but git itself rejected this directory (CalledProcessError —
        # safe.directory/dubious ownership, a corrupt repo, ...). Silently dropping it
        # would make it indistinguishable from "nothing here", and in Plan 2 a
        # disappearance from discovery must not be treated as a deletion. Wave 4 W2: keyed
        # by the CANONICAL path, the same strict resolve git_info() applies to every other
        # common_dir — otherwise one corrupt directory reached through two spellings (a scan
        # root configured via a symlink, another via the real path) became two "different"
        # repos. An OSError here propagates, per the whole-source-failure contract.
        evidence.append(RepoEvidence(scan_root.scan_root_id, path.resolve(strict=True), None))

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
    observation of it (wave 4 W2) — so the result is a function of the evidence SET: it
    cannot depend on input order or scan_root_id naming, and adding a scan root that only
    re-observes known checkouts cannot change it. Per common_dir:
    - git rejected it in any observation -> "git_error", identity
      "git-error:<hash(canonical path)>" (a hash, never the raw path, prefixed distinctly
      from "repo-local:"); never upgraded to ok, never reclassified by
      mark_identity_collisions().
    - otherwise "ok" iff the checkouts observed anywhere include exactly one distinct main
      checkout AND agree on exactly one identity (with extensions.worktreeConfig, checkouts
      of one common_dir can report different remotes); anything else -> "ambiguous"
      (spec 3.3), main_checkout=None, reporting the lowest identity.
    scan_root_id is the lowest observing scan_root_id (informational only).
    Then mark_identity_collisions() runs over the whole classified set.
    """
    groups: dict[Path, list[RepoEvidence]] = {}
    for item in evidence:
        groups.setdefault(item.common_dir, []).append(item)

    records: list[RepoRecord] = []
    for common_dir in sorted(groups, key=str):
        group = groups[common_dir]
        scan_root_id = min(item.scan_root_id for item in group)
        checkouts = {item.checkout for item in group if item.checkout is not None}
        if any(item.checkout is None for item in group):
            digest = hashlib.sha256(str(common_dir).encode("utf-8")).hexdigest()[:16]
            records.append(RepoRecord(
                repo_identity=f"git-error:{digest}", common_dir=common_dir, main_checkout=None,
                status="git_error", scan_root_id=scan_root_id,
            ))
            continue
        identities = {_repo_identity(info) for info in checkouts}
        main_checkouts = {info.toplevel for info in checkouts if info.is_main_checkout}
        if len(main_checkouts) == 1 and len(identities) == 1:
            (main_checkout,) = main_checkouts
            records.append(RepoRecord(
                repo_identity=min(identities), common_dir=common_dir, main_checkout=main_checkout,
                status="ok", scan_root_id=scan_root_id,
            ))
        else:
            records.append(RepoRecord(
                repo_identity=min(identities), common_dir=common_dir, main_checkout=None,
                status="ambiguous", scan_root_id=scan_root_id,
            ))
    return mark_identity_collisions(records)


def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
    return classify_repo_evidence(observe_repos(scan_root))
