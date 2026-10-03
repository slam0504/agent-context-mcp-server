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
    Callers must pass records already deduped to one per canonical common_dir (run_inventory
    does, via _merge_repo_observations_by_common_dir), or the same repo seen twice would be
    counted as a collision with itself.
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
    git_error_records: list[RepoRecord] = []

    def _git_error_record(path: Path) -> RepoRecord:
        # M5: `.git` exists but git itself rejected this directory (CalledProcessError —
        # safe.directory/dubious ownership, a corrupt repo, ...): git_info() already
        # returned None, so there is no GitInfo to group by common_dir. Silently dropping
        # this directory would make it indistinguishable from "nothing here", and in
        # Plan 2 a disappearance from discovery must not be treated as a deletion. The
        # repo_identity is a hash of this path, never the raw path itself (same rule as the
        # no-remote "repo-local:" case), prefixed distinctly so it can never collide with a
        # real repo-local hash.
        #
        # Wave 4 W2: common_dir (and so the identity hash) is the CANONICAL path, the same
        # strict resolve git_info() applies to every non-error record — otherwise one
        # corrupt directory reached through two spellings (e.g. a scan root configured via
        # a symlink and another via the real path) became two "different" repos. An
        # OSError here propagates, per this function's whole-source-failure contract.
        canonical = path.resolve(strict=True)
        digest = hashlib.sha256(str(canonical).encode("utf-8")).hexdigest()[:16]
        return RepoRecord(
            repo_identity=f"git-error:{digest}", common_dir=canonical, main_checkout=None,
            status="git_error", scan_root_id=scan_root.scan_root_id,
        )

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
                else:
                    git_error_records.append(_git_error_record(entry))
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
            git_error_records.append(_git_error_record(scan_root.path))
    else:
        entries = sorted(scan_root.path.iterdir())
        _process_entries(entries, 0)

    records: list[RepoRecord] = []
    for common_dir_key, infos in checkouts_by_common_dir.items():
        main_checkouts = [info for info in infos if info.is_main_checkout]
        # Wave 4 self-audit: with extensions.worktreeConfig, checkouts sharing one
        # common_dir can report different remotes. The identity used to be infos[0]'s,
        # i.e. whichever checkout's directory name sorted first. Conflicting identities
        # cannot be decided uniquely (spec 3.3): ambiguous, reporting the lowest identity
        # so the choice depends only on the evidence, never on directory naming.
        identities = {_repo_identity(info) for info in infos}
        main_checkout: Path | None
        status: Literal["ok", "ambiguous"]
        if len(main_checkouts) == 1 and len(identities) == 1:
            main_checkout, status = main_checkouts[0].toplevel, "ok"
        else:
            main_checkout, status = None, "ambiguous"
        records.append(
            RepoRecord(
                repo_identity=min(identities), common_dir=Path(common_dir_key),
                main_checkout=main_checkout, status=status, scan_root_id=scan_root.scan_root_id,
            )
        )
    records.extend(git_error_records)
    return mark_identity_collisions(records)
