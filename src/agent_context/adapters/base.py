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
