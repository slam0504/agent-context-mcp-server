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
    "ambiguous" (spec 3.3), main_checkout=None. For "ok", scan_root_id and
    main_checkout_relative come from the lowest scan_root_id among observers that saw the
    main checkout itself; otherwise scan_root_id is the lowest observing scan_root_id and
    main_checkout_relative is None.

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


def blocked_repo_paths(evidence: Iterable[RepoEvidence], records: Iterable[RepoRecord]) -> tuple[Path, ...]:
    """Canonical paths a path-level verdict must treat as "inside a repo we could not
    resolve" (C2). RepoRecord drops them: an ambiguous repo has no main checkout and a
    git_error repo has only its common_dir, so they are recovered from the same evidence the
    records were classified from. ambiguous -> every observed checkout's toplevel; git_error
    -> the observed repo path (its common_dir). Sorted, unique."""
    status_by_common_dir = {record.common_dir: record.status for record in records if record.status != "ok"}
    paths: set[Path] = set()
    for item in evidence:
        status = status_by_common_dir.get(item.common_dir)
        if status == "git_error":
            paths.add(item.common_dir)
        elif status == "ambiguous" and item.checkout is not None:
            paths.add(item.checkout.toplevel)
    return tuple(sorted(paths, key=str))


def discover_repos(scan_root: ScanRoot) -> list[RepoRecord]:
    return classify_repo_evidence(observe_repos(scan_root))
