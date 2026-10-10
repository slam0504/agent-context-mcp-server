"""Pending work: dirty markers and reconcile requests (spec 6.3, C1/C8/C9/C15/C21).

The writer's life cycle is claim -> run -> decide -> apply_dispositions. decide() is a pure
function computed BEFORE the final status is written and apply_dispositions() touches the
files only AFTER it succeeded, so a crash between the two leaves every claimed file in
processing/ for the next writer to put back.

Only files whose names follow the protocol (`<sha256>.json` markers, `<request_id>.yaml`
requests, `<run_id>--<kind>--<id>` processing files) are pending work. A processing file
whose NAME is unrecognizable is the one exception: it is reported as `unknown` instead of
being ignored, because nothing else would ever look at it again. Dot-prefixed entries are
never protocol files (valid names do not start with a dot), so they are ignored everywhere.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml

from agent_context.runtime.statefiles import (
    Clock,
    StateLayout,
    atomic_write_json,
    format_utc,
    link_new,
    list_entries,
    parse_utc,
    require_utc,
    synced_dirs,
)

RequestOperation = Literal["reconcile", "rebuild"]
RequestScope = Literal["all", "sources"]
Disposition = Literal["delete", "restore", "keep"]
SynthesizedKind = Literal["no_index", "schema_older"]

# The wire format of request_id / run_id: YYYYMMDDTHHMMSSffffffZ-<16 lowercase hex>. Invalid
# names are ignored by the protocol, so the pattern is ASCII-only ([0-9], not \d) and every
# match uses fullmatch (a `$` would also accept a trailing newline).
_ID = r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}"
_MARKER_FILE = re.compile(r"(?P<key>[0-9a-f]{64})\.json")
_REQUEST_FILE = re.compile(rf"(?P<id>{_ID})\.yaml")
_PROCESSING_FILE = re.compile(
    rf"(?P<run_id>{_ID})--(?:dirty--(?P<key>[0-9a-f]{{64}})\.json|request--(?P<request_id>{_ID})\.yaml)"
)
_ID_ATTEMPTS = 8
# Reading every pending request is the cost of each census; libyaml is about an order of
# magnitude faster than the pure-Python loader. Deliberately, request parsing takes the C
# loader's semantics whenever libyaml is present: it accepts some inputs the pure-Python loader
# rejects (a raw tab after a colon, for one). Requests the writer produced (yaml.safe_dump)
# read the same either way; only a hand-edited or damaged file can be corrupt on one
# installation and valid on another, so how corrupt requests are handled may differ by
# environment. A test pins the C-loader behavior.
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _new_id(clock: Clock) -> str:
    return f"{require_utc(clock.now()).strftime('%Y%m%dT%H%M%S%f')}Z-{secrets.token_hex(8)}"


def new_request_id(clock: Clock) -> str:
    return _new_id(clock)


def new_run_id(clock: Clock) -> str:
    return _new_id(clock)


def marker_key(canonical_path: Path) -> str:
    return hashlib.sha256(str(canonical_path).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PathMarker:
    key: str
    path: Path
    reason: str
    tool: str | None
    created_at: datetime


@dataclass(frozen=True)
class Request:
    request_id: str
    operation: RequestOperation
    scope: RequestScope
    sources: tuple[str, ...]
    reasons: tuple[str, ...]
    created_at: datetime


@dataclass(frozen=True)
class ClaimedMarker:
    processing_path: Path
    key: str
    marker: PathMarker | None


@dataclass(frozen=True)
class ClaimedRequest:
    processing_path: Path
    request: Request
    corrupt: bool


@dataclass(frozen=True)
class UnknownProcessing:
    processing_path: Path


@dataclass(frozen=True)
class Claimed:
    run_id: str
    requests: tuple[ClaimedRequest, ...]
    markers: tuple[ClaimedMarker, ...]
    unknown: tuple[UnknownProcessing, ...]


@dataclass(frozen=True)
class RecoveryReport:
    restored_requests: tuple[Path, ...]
    restored_markers: tuple[Path, ...]
    dropped_superseded_markers: tuple[Path, ...]
    unknown: tuple[UnknownProcessing, ...]


@dataclass(frozen=True)
class MergedRequest:
    operation: RequestOperation
    scope: RequestScope
    sources: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class FullSyncVerdict:
    operation: RequestOperation
    full_scope: bool
    succeeded: bool


@dataclass(frozen=True)
class PendingSummary:
    full_sync_work: int
    incremental_work: int
    corrupt: int
    processing: int
    oldest_created_at: datetime | None
    # Request files (parsable or corrupt) in requests/pending/ and processing/; markers and
    # unknown-name processing files are not requests.
    requests: int


def new_marker(canonical_path: Path, *, reason: str, tool: str | None, clock: Clock) -> PathMarker:
    return PathMarker(marker_key(canonical_path), canonical_path, reason, tool, clock.now())


def write_marker(layout: StateLayout, marker: PathMarker) -> None:
    if not marker.path.is_absolute() or marker.key != marker_key(marker.path):
        raise ValueError(f"marker key {marker.key!r} does not belong to path {marker.path!r}")
    atomic_write_json(
        layout.dirty_dir / f"{marker.key}.json",
        {
            "path": str(marker.path), "reason": marker.reason, "tool": marker.tool,
            "created_at": format_utc(marker.created_at),
        },
    )


def _parse_marker(raw: bytes, key: str) -> PathMarker | None:
    try:
        data = json.loads(raw)
        path, reason, tool = data["path"], data["reason"], data["tool"]
        if not (isinstance(path, str) and isinstance(reason, str) and (tool is None or isinstance(tool, str))):
            return None
        marker = PathMarker(key, Path(path), reason, tool, parse_utc(data["created_at"]))
        # The file name is the identity; a payload for a different path is not this marker.
        # marker_key() can raise on a path that is not UTF-8 encodable (a ValueError).
        if not marker.path.is_absolute() or marker_key(marker.path) != key:
            return None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return marker


def _string_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("expected a list of non-empty strings")
    return tuple(value)


def _parse_request(raw: bytes, request_id: str) -> Request | None:
    try:
        data = yaml.load(raw, Loader=_YAML_LOADER)  # noqa: S506 -- a safe loader
        operation, scope = data["operation"], data["scope"]
        sources, reasons = _string_list(data["sources"]), _string_list(data["reasons"])
        if operation not in ("reconcile", "rebuild") or scope not in ("all", "sources"):
            return None
        if (scope == "sources") != bool(sources) or (operation == "rebuild" and scope != "all"):
            return None
        return Request(request_id, operation, scope, sources, reasons, parse_utc(data["created_at"]))
    except (yaml.YAMLError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _corrupt_request(request_id: str, reason: str, path: Path) -> Request:
    return Request(request_id, "rebuild", "all", (), (reason,), _mtime_utc(path))


def _mtime_utc(path: Path) -> datetime:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except (OSError, OverflowError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc)


def _read_or_gone(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        # Unreadable content is handled exactly like unparseable content.
        return b""


def create_request(
    layout: StateLayout, *, operation: RequestOperation, scope: RequestScope,
    sources: tuple[str, ...], reasons: tuple[str, ...], clock: Clock,
) -> Request:
    # The Literal annotations are not enforced at runtime, and _parse_request refuses any other value.
    if operation not in ("reconcile", "rebuild") or scope not in ("all", "sources"):
        raise ValueError(f"invalid request: operation={operation!r} scope={scope!r}")
    if (scope == "sources") != bool(sources) or (operation == "rebuild" and scope != "all"):
        raise ValueError(f"invalid request: operation={operation!r} scope={scope!r} sources={sources!r}")
    # _parse_request refuses anything else, so publishing it would read back as corrupt.
    for name, items in (("sources", sources), ("reasons", reasons)):
        if not all(isinstance(item, str) and item for item in items):
            raise ValueError(f"invalid request: {name} must be non-empty strings, got {items!r}")
    for _ in range(_ID_ATTEMPTS):
        request = Request(
            new_request_id(clock), operation, scope, tuple(sorted(set(sources))), tuple(sorted(set(reasons))), clock.now(),
        )
        payload = yaml.safe_dump(
            {
                "operation": request.operation, "scope": request.scope, "sources": list(request.sources),
                "reasons": list(request.reasons), "created_at": format_utc(request.created_at),
            },
            sort_keys=False,
        )
        if link_new(layout.requests_pending_dir / f"{request.request_id}.yaml", payload.encode("utf-8")):
            return request
    raise RuntimeError("could not allocate a unique request id")


def _request_is_claimable(
    request: Request, *, corrupt: bool, full_scope: bool, sources: frozenset[str] | None, allow_rebuild: bool,
) -> bool:
    if corrupt or request.operation == "rebuild":
        return allow_rebuild
    if full_scope:
        return True
    return request.scope == "sources" and sources is not None and set(request.sources) <= sources


def claim(
    layout: StateLayout, run_id: str, *, claim_requests: bool, full_scope: bool, sources: frozenset[str] | None,
    allow_rebuild: bool, claim_markers: bool, unknown: tuple[UnknownProcessing, ...],
) -> Claimed:
    """Move eligible pending files into processing/ (spec 6.3 steps 1 and 3). The parameters
    come from the C21 claim matrix; claiming is deliberately separate from which phases will
    run, so a stage that does not run simply puts its files back (see decide())."""
    requests: list[ClaimedRequest] = []
    markers: list[ClaimedMarker] = []
    with synced_dirs() as touched:
        if claim_requests:
            for entry in list_entries(layout.requests_pending_dir):
                match = _REQUEST_FILE.fullmatch(entry.name)
                if match is None or not entry.is_file():
                    continue
                request_id = match["id"]
                raw = _read_or_gone(entry)
                if raw is None:
                    continue
                parsed = _parse_request(raw, request_id)
                request = parsed or _corrupt_request(request_id, "corrupt_request", entry)
                if not _request_is_claimable(
                    request, corrupt=parsed is None, full_scope=full_scope, sources=sources, allow_rebuild=allow_rebuild,
                ):
                    continue
                target = layout.processing_dir / f"{run_id}--request--{request_id}.yaml"
                touched.update((layout.requests_pending_dir, layout.processing_dir))
                os.rename(entry, target)
                requests.append(ClaimedRequest(target, request, corrupt=parsed is None))
        if claim_markers:
            for entry in list_entries(layout.dirty_dir):
                match = _MARKER_FILE.fullmatch(entry.name)
                if match is None or not entry.is_file():
                    continue
                key = match["key"]
                target = layout.processing_dir / f"{run_id}--dirty--{key}.json"
                touched.update((layout.dirty_dir, layout.processing_dir))
                try:
                    os.rename(entry, target)
                except FileNotFoundError:
                    continue
                raw = _read_or_gone(target)
                markers.append(ClaimedMarker(target, key, None if raw is None else _parse_marker(raw, key)))
    return Claimed(run_id, tuple(requests), tuple(markers), unknown if allow_rebuild else ())


def synthesize_full_sync(kind: SynthesizedKind) -> MergedRequest:
    if kind == "no_index":
        return MergedRequest("reconcile", "all", (), ("no_index",))
    return MergedRequest("rebuild", "all", (), ("schema_mismatch",))


def merge_claimed(
    claimed: Claimed, *, full_sync_eligible: bool, synthesized: MergedRequest | None = None,
) -> MergedRequest | None:
    """Spec 6.3 step 2 plus the C8 conversions. Returns None when this run owes no full sync."""
    if not full_sync_eligible:
        return None
    parts = [
        MergedRequest(item.request.operation, item.request.scope, item.request.sources, item.request.reasons)
        for item in claimed.requests
    ]
    parts += [MergedRequest("reconcile", "all", (), ("corrupt_marker",)) for item in claimed.markers if item.marker is None]
    parts += [MergedRequest("rebuild", "all", (), ("corrupt_processing",)) for _ in claimed.unknown]
    if synthesized is not None:
        parts.append(synthesized)
    if not parts:
        return None
    operation: RequestOperation = "rebuild" if any(part.operation == "rebuild" for part in parts) else "reconcile"
    scope: RequestScope = "all" if operation == "rebuild" or any(part.scope == "all" for part in parts) else "sources"
    sources = () if scope == "all" else tuple(sorted({source for part in parts for source in part.sources}))
    return MergedRequest(operation, scope, sources, tuple(sorted({reason for part in parts for reason in part.reasons})))


def decide(
    claimed: Claimed, *, full_sync: FullSyncVerdict | None, completed_marker_keys: frozenset[str],
) -> Mapping[Path, Disposition]:
    full_ok = full_sync is not None and full_sync.succeeded
    rebuilt = full_ok and full_sync.operation == "rebuild"
    full_scope_ok = full_ok and full_sync.full_scope
    result: dict[Path, Disposition] = {}
    for item in claimed.requests:
        deleted = rebuilt if item.corrupt else full_ok
        result[item.processing_path] = "delete" if deleted else "restore"
    for marker in claimed.markers:
        if marker.marker is None:
            result[marker.processing_path] = "delete" if full_scope_ok else "restore"
        else:
            result[marker.processing_path] = "delete" if marker.key in completed_marker_keys else "restore"
    for item in claimed.unknown:
        result[item.processing_path] = "delete" if rebuilt else "keep"
    return result


def _restore_marker(layout: StateLayout, processing_path: Path, key: str) -> bool:
    """Put a marker back unless dirty/ already holds a newer one for the same key. link()
    refuses to overwrite, so a marker written after the check can never be clobbered."""
    try:
        os.link(processing_path, layout.dirty_dir / f"{key}.json")
    except FileExistsError:
        processing_path.unlink()
        return False
    processing_path.unlink()
    return True


def apply_dispositions(layout: StateLayout, dispositions: Mapping[Path, Disposition]) -> None:
    with synced_dirs() as touched:
        for path in sorted(dispositions):
            action = dispositions[path]
            if action == "keep":
                continue
            touched.add(layout.processing_dir)
            if action == "delete":
                path.unlink(missing_ok=True)
                continue
            match = _PROCESSING_FILE.fullmatch(path.name)
            if match is None:
                raise ValueError(f"cannot restore unrecognized processing file {path.name!r}")
            if match["key"] is not None:
                touched.add(layout.dirty_dir)
                _restore_marker(layout, path, match["key"])
            else:
                touched.add(layout.requests_pending_dir)
                os.rename(path, layout.requests_pending_dir / f"{match['request_id']}.yaml")


def pending_request_covers(layout: StateLayout, operation: RequestOperation) -> bool:
    """True if requests/pending/ already holds a request that makes a new `operation`/all
    request redundant: a `scope: all` request of that operation, or any rebuild (a rebuild
    covers a reconcile). A damaged request counts as a rebuild: that is what the writer will
    turn it into (C8). Read-only; requests held in processing/ by a running writer do not count."""
    for entry in list_entries(layout.requests_pending_dir):
        match = _REQUEST_FILE.fullmatch(entry.name)
        if match is None or not entry.is_file():
            continue
        raw = _read_or_gone(entry)
        if raw is None:
            continue
        request = _parse_request(raw, match["id"])
        if request is None or request.operation == "rebuild":
            return True
        if request.scope == "all" and request.operation == operation:
            return True
    return False


def _is_processing_candidate(entry: Path) -> bool:
    # Valid protocol names never start with a dot, so ".DS_Store" and ".tmp-*" are somebody
    # else's files, not corrupt protocol files.
    return not entry.name.startswith(".") and entry.is_file()


def recover_orphans(layout: StateLayout, *, current_run_id: str) -> RecoveryReport:
    """Put processing files left behind by an earlier run back into pending (spec 6.3 step 6).
    Only call while holding the writer lease."""
    restored_requests: list[Path] = []
    restored_markers: list[Path] = []
    dropped: list[Path] = []
    unknown: list[UnknownProcessing] = []
    with synced_dirs() as touched:
        for entry in list_entries(layout.processing_dir):
            if not _is_processing_candidate(entry):
                continue
            match = _PROCESSING_FILE.fullmatch(entry.name)
            if match is None:
                unknown.append(UnknownProcessing(entry))
            elif match["run_id"] == current_run_id:
                continue
            elif match["key"] is not None:
                touched.update((layout.processing_dir, layout.dirty_dir))
                if _restore_marker(layout, entry, match["key"]):
                    restored_markers.append(layout.dirty_dir / f"{match['key']}.json")
                else:
                    dropped.append(entry)
            else:
                target = layout.requests_pending_dir / f"{match['request_id']}.yaml"
                touched.update((layout.processing_dir, layout.requests_pending_dir))
                os.rename(entry, target)
                restored_requests.append(target)
    return RecoveryReport(tuple(restored_requests), tuple(restored_markers), tuple(dropped), tuple(unknown))


def pending_summary(layout: StateLayout) -> PendingSummary:
    """Read-only census of pending work by track (C21). Takes no lock and tolerates files
    that a writer claims or removes while it is looking."""
    full_sync_work = incremental_work = corrupt = processing = requests = 0
    oldest: datetime | None = None

    def note(created_at: datetime) -> None:
        nonlocal oldest
        oldest = created_at if oldest is None or created_at < oldest else oldest

    def count_marker(path: Path, key: str) -> None:
        nonlocal full_sync_work, incremental_work, corrupt
        raw = _read_or_gone(path)
        if raw is None:
            return
        marker = _parse_marker(raw, key)
        if marker is None:
            full_sync_work += 1
            corrupt += 1
            note(_mtime_utc(path))
        else:
            incremental_work += 1
            note(marker.created_at)

    def count_request(path: Path, request_id: str) -> None:
        nonlocal full_sync_work, corrupt, requests
        raw = _read_or_gone(path)
        if raw is None:
            return
        request = _parse_request(raw, request_id)
        full_sync_work += 1
        requests += 1
        if request is None:
            corrupt += 1
            note(_mtime_utc(path))
        else:
            note(request.created_at)

    for entry in list_entries(layout.dirty_dir):
        match = _MARKER_FILE.fullmatch(entry.name)
        if match is not None and entry.is_file():
            count_marker(entry, match["key"])
    for entry in list_entries(layout.requests_pending_dir):
        match = _REQUEST_FILE.fullmatch(entry.name)
        if match is not None and entry.is_file():
            count_request(entry, match["id"])
    for entry in list_entries(layout.processing_dir):
        if not _is_processing_candidate(entry):
            continue
        processing += 1
        match = _PROCESSING_FILE.fullmatch(entry.name)
        if match is None:
            full_sync_work += 1
            corrupt += 1
            note(_mtime_utc(entry))
        elif match["key"] is not None:
            count_marker(entry, match["key"])
        else:
            count_request(entry, match["request_id"])
    return PendingSummary(full_sync_work, incremental_work, corrupt, processing, oldest, requests)
