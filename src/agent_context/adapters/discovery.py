"""Bounded repo discovery under a scan root, grouped by canonical git-common-dir (spec 3.3)."""
from __future__ import annotations

import dataclasses
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.config.models import ScanRoot
from agent_context.ownership.git import GitInfo, git_info
from agent_context.ownership.identity import git_error_identity, identity_for_git_info


@dataclass(frozen=True)
class RepoRecord:
    """One repo per canonical common_dir.

    repo_identity is a tagged identity (agent_context.ownership.identity) used for display,
    the source row id and the ownership hint. candidate_identities is EVERY identity any
    observation of this common_dir produced (wave 5 V1), sorted, unique, and always
    containing repo_identity: a common_dir whose worktrees report different remotes has
    several. Status "ok" implies exactly one candidate. Collision marking and source rows
    work on candidate_identities, never on repo_identity alone, so no candidate is
    suppressed: run_inventory() emits a non-success row for every candidate of every
    non-ok repo, and a later reconcile can never read a missing row as a deletion.
    """
    repo_identity: str
    common_dir: Path
    main_checkout: Path | None
    status: Literal["ok", "ambiguous", "git_error"]
    scan_root_id: str
    candidate_identities: tuple[str, ...]

    def __post_init__(self) -> None:
        candidates = self.candidate_identities
        if list(candidates) != sorted(set(candidates)) or self.repo_identity not in candidates:
            raise ValueError(f"candidate_identities {candidates!r} must be sorted, unique and contain {self.repo_identity!r}")
        if self.status == "ok" and len(candidates) != 1:
            raise ValueError(f"an ok repo has exactly one candidate identity, got {candidates!r}")


def repo_source_root_id(kind: str, repo_identity: str) -> str:
    """source_root_id of a discovered repo's row (and of every SourceFile/IngestError in it).

    Wave 4 W1 -- why the generated id families are disjoint by construction:
    every generated id is "{kind}:{tag}:{payload}", where kind is one of KNOWN_KINDS (none
    contains ":"), and tag is a constant chosen here -- "repo" for this family,
    "scan-root-error" for scan_root_error_source_root_id() -- that contains no ":" either.
    So for any generated id, the text before the first ":" is exactly the kind and the text
    between the first and second ":" is exactly the tag, whatever the payload contains
    (a repo identity is itself tagged and may contain ":" via host:port, e.g.
    "remote:scan-root-error:443/acme/repo"; a scan_root_id may contain anything).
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
    """F3 / wave 5 V1: mark ambiguous every record ANY of whose candidate identities also
    belongs to another DISTINCT common_dir among `records` (spec 3.3
    「無法唯一判定時標成 ambiguous，不自行選擇」) — e.g. two independent clones of the same remote,
    or a repo whose worktree reports a remote that is another repo's identity. None of them
    is uniquely "the" checkout for that identity: main_checkout=None, status="ambiguous";
    repo_identity, candidate_identities and scan_root_id are preserved. Collisions are
    counted as identity -> set of common_dirs over ALL candidate identities, so the same
    common_dir appearing twice is never a collision with itself, and a candidate that is
    not a record's display identity still counts.

    A git_error record is never reclassified ("git rejected this directory" is its own
    non-success status), but its candidates still count, so a non-error record sharing one
    is fail-closed to ambiguous.
    """
    common_dirs_by_identity: dict[str, set[Path]] = {}
    for record in records:
        for identity in record.candidate_identities:
            common_dirs_by_identity.setdefault(identity, set()).add(record.common_dir)
    return [
        dataclasses.replace(record, main_checkout=None, status="ambiguous")
        if record.status != "git_error"
        and any(len(common_dirs_by_identity[identity]) > 1 for identity in record.candidate_identities)
        else record
        for record in records
    ]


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
      "git-error:<hash(canonical path)>"; never upgraded to ok, never reclassified by
      mark_identity_collisions(). Identities of any checkouts also observed there stay in
      its candidate_identities.
    - otherwise "ok" iff the checkouts observed anywhere include exactly one distinct main
      checkout AND agree on exactly one identity (with extensions.worktreeConfig, checkouts
      of one common_dir can report different remotes); anything else -> "ambiguous"
      (spec 3.3), main_checkout=None.
    Every identity observed for a common_dir is kept in candidate_identities (wave 5 V1);
    repo_identity is the lowest one, for display only. scan_root_id is the lowest observing
    scan_root_id (informational only). mark_identity_collisions() then runs over the whole
    classified set using every candidate, never only the display identity.
    """
    groups: dict[Path, list[RepoEvidence]] = {}
    for item in evidence:
        groups.setdefault(item.common_dir, []).append(item)

    records: list[RepoRecord] = []
    for common_dir in sorted(groups, key=str):
        group = groups[common_dir]
        scan_root_id = min(item.scan_root_id for item in group)
        checkouts = {item.checkout for item in group if item.checkout is not None}
        identities = {identity_for_git_info(info) for info in checkouts}
        if any(item.checkout is None for item in group):
            error_identity = git_error_identity(common_dir)
            records.append(RepoRecord(
                repo_identity=error_identity, common_dir=common_dir, main_checkout=None,
                status="git_error", scan_root_id=scan_root_id,
                candidate_identities=tuple(sorted(identities | {error_identity})),
            ))
            continue
        main_checkouts = {info.toplevel for info in checkouts if info.is_main_checkout}
        candidates = tuple(sorted(identities))
        if len(main_checkouts) == 1 and len(identities) == 1:
            (main_checkout,) = main_checkouts
            records.append(RepoRecord(
                repo_identity=candidates[0], common_dir=common_dir, main_checkout=main_checkout,
                status="ok", scan_root_id=scan_root_id, candidate_identities=candidates,
            ))
        else:
            records.append(RepoRecord(
                repo_identity=candidates[0], common_dir=common_dir, main_checkout=None,
                status="ambiguous", scan_root_id=scan_root_id, candidate_identities=candidates,
            ))
    return mark_identity_collisions(records)


def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
    return classify_repo_evidence(observe_repos(scan_root))
