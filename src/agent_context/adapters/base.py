"""Adapter protocol, snapshot I/O and symlink/escape-safe directory walking (spec 3.1, 3.3, 3.8)."""
from __future__ import annotations

import errno
import fnmatch
import hashlib
import os
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from agent_context.adapters.chunker import Chunk
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.frontmatter import Frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import DerivedSignal, atx_headings
from agent_context.ownership.resolver import OwnershipHint

if TYPE_CHECKING:
    from agent_context.adapters.discovery import RepoRecord


@dataclass(frozen=True)
class SourceFile:
    source_root_id: str
    relative_path: str
    # source_path: the path enumeration actually found and the one read_snapshot() opens
    # (through os.open(..., O_NOFOLLOW)) at read time — the live, authoritative path.
    # canonical_path: the strict-resolved form taken once at enumerate() time, diagnostic
    # only (spec 5.1). It is NOT re-verified at read time; read_snapshot() re-checks
    # source_path itself instead of trusting this snapshot to still be accurate.
    source_path: Path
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
    error_kind: Literal["utf8_decode", "too_large", "parse_exception", "read_error", "path_changed"]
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


def _match_segments(pattern_segments: Sequence[str], path_segments: Sequence[str]) -> bool:
    if not pattern_segments:
        return not path_segments
    head, *rest = pattern_segments
    if head == "**":
        # Zero-or-more WHOLE segments: either stop consuming "**" here (zero segments), or
        # consume exactly one path segment and keep "**" in play for the rest.
        if _match_segments(rest, path_segments):
            return True
        return bool(path_segments) and _match_segments(pattern_segments, path_segments[1:])
    if not path_segments:
        return False
    # fnmatch WITHIN one segment only: pattern_segments/path_segments were split on "/"
    # before this function was ever called, so head and path_segments[0] cannot themselves
    # contain "/" — fnmatch's "*"/"?"/"[...]" have no opportunity to cross a path boundary.
    if not fnmatch.fnmatch(path_segments[0], head):
        return False
    return _match_segments(rest, path_segments[1:])


def _glob_matches(pattern: str, relative_posix: str) -> bool:
    """Segment-aware replacement for a bare fnmatch.fnmatch(relative_posix, pattern) (F1):
    fnmatch's "*" has no notion of path segments and silently matches across "/", so e.g.
    "docs/superpowers/plans/*.md" used to also match "docs/superpowers/plans/archive/x.md".
    Splitting both the pattern and the path on "/" first and matching segment-by-segment
    (via _match_segments, with "**" meaning zero-or-more WHOLE segments) restores the
    single-level semantics spec 3.5's glob list documents, while still allowing "**" where
    recursion is actually wanted.
    """
    return _match_segments(pattern.split("/"), relative_posix.split("/"))


def literal_glob_prefix(pattern: str) -> str:
    """The literal (wildcard-free) leading directory segments of an include glob (F2), used
    to bound a discovered repo's walk to only the subtrees its policy could ever select
    from (e.g. "docs/superpowers/plans/*.md" -> "docs/superpowers/plans"), instead of
    walking the whole checkout including .git/, node_modules/, etc. The final segment is
    always excluded even when it has no wildcard (it is the filename, not a directory);
    scanning stops at the first directory segment that itself contains a wildcard
    (including "**"), so patterns with no safe prefix bound to nothing (walk from the
    checkout root, same as before this fix).
    """
    directory_segments = pattern.split("/")[:-1]
    prefix_segments: list[str] = []
    for segment in directory_segments:
        if segment == "**" or any(ch in segment for ch in "*?["):
            break
        prefix_segments.append(segment)
    return "/".join(prefix_segments)


def safe_prefix_start_path(root_path: Path, prefix: str) -> Path | None:
    """Resolve a literal_glob_prefix() result into a safe start_path for safe_walk(),
    without ever traversing a symlink at ANY path component (wave 2 item 2 hardening).

    A single lstat() on the fully joined path only reveals whether the FINAL component is
    a symlink — every component BEFORE the last one is transparently followed by the OS
    during path resolution (this is true of both stat() and lstat(); only the treatment of
    the very last component differs between them), so e.g. "docs/superpowers/plans" with
    "superpowers" itself a symlink into ".git" would lstat() as a perfectly ordinary
    directory, silently handing safe_walk() a start_path that is really inside ".git".
    Each segment from root_path down to the prefix is therefore lstat'd individually, one
    directory at a time, with no intermediate resolve() that could paper over a symlink.

    Returns None when the prefix is unavailable: a missing component, OR any component
    (intermediate or final) being a symlink, are BOTH treated as "zero files for this
    prefix" — the same non-error outcome safe_walk() already gives a symlinked file or
    directory anywhere inside an already-entered tree (see its own S_ISLNK skip), not a
    whole-source failure. A symlinked prefix component is a refusal to traverse, not an
    unexpected I/O error. Any OTHER OSError (e.g. permission denied) propagates uncaught,
    matching spec 3.8's whole-source-failure contract used everywhere else in this module.
    """
    if not prefix:
        return root_path
    current = root_path
    for segment in prefix.split("/"):
        current = current / segment
        try:
            st = current.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(st.st_mode):
            return None
    return current


def safe_walk(
    root_path: Path, include_globs: Sequence[str], exclude_globs: Sequence[str], max_depth: int | None = None,
    start_path: Path | None = None,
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
    #
    # root_path.resolve(strict=True) runs regardless of start_path (F2's bounded-walk entry
    # point below): a missing/unreadable checkout root must still fail the whole source even
    # when the walk itself only ever starts inside a bounded subtree of it.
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
                if exclude_globs and any(_glob_matches(pattern, relative_posix) for pattern in exclude_globs):
                    continue
                if include_globs and not any(_glob_matches(pattern, relative_posix) for pattern in include_globs):
                    continue
                yield entry

    # start_path (F2) lets a caller begin iteration at a bounded subdirectory (e.g. a
    # glob's literal prefix) while relative_posix/containment checks above still use the
    # ORIGINAL root_path/root_resolved — relative paths stay repo-root-relative and the
    # escape check still protects the whole checkout, only the depth-0 starting point moves.
    yield from _walk(start_path if start_path is not None else root_path, 0)


def enumerate_source_files(
    root_path: Path, source_root_id: str, include_globs: Sequence[str], exclude_globs: Sequence[str],
    max_depth: int | None = None, start_path: Path | None = None,
) -> Iterator[SourceFile]:
    """Shared "walk -> stat -> SourceFile" loop (M4), replacing the three near-identical
    copies that used to live in adapters/artifacts.py, adapters/codex.py and
    adapters/memory.py. Uses lstat() (not stat(), which follows symlinks) for size/mtime —
    safe_walk() already guarantees every yielded entry is a non-symlink regular file, so
    this is a consistency guarantee rather than a behavior change. canonical_path is
    resolved once here (diagnostic only, spec 5.1); source_path is the raw walked path that
    read_snapshot() actually opens later (F9/F7 — the two must not be conflated). start_path
    (F2) bounds the walk to a subdirectory while relative_path stays root_path-relative.
    """
    for path in safe_walk(root_path, include_globs, exclude_globs, max_depth=max_depth, start_path=start_path):
        st = path.lstat()
        relative = path.relative_to(root_path).as_posix()
        yield SourceFile(
            source_root_id=source_root_id, relative_path=relative,
            source_path=path, canonical_path=path.resolve(strict=True),
            size=st.st_size, mtime_ns=st.st_mtime_ns,
        )


def title_and_summary(fm: Frontmatter) -> tuple[str | None, str | None]:
    """Consolidated title/summary derivation (F10), replacing the three previously
    independent copies in adapters/memory.py, adapters/artifacts.py and
    adapters/codex.py's `_title_and_summary_from_body`. Codex's adapters always build
    `Frontmatter(data={})`, so the name/description branches below are inert for them —
    behaviorally identical to the old codex-specific function.

    title: `name` if it is a non-blank str, else the first non-blank ATX heading.
    summary: the first line of a non-blank str `description` truncated to 200 chars, else
    the first non-blank, non-heading body line truncated to 200 chars.
    """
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


def _ingest_error(f: SourceFile, kind: Literal["read_error", "path_changed", "too_large"], message: str) -> IngestError:
    return IngestError(source_root_id=f.source_root_id, relative_path=f.relative_path, error_kind=kind, message=message)


def read_snapshot(f: SourceFile, root_path: Path, max_bytes: int, chunked: bool) -> SourceSnapshot | IngestError:
    # TOCTOU: f.size (and f.canonical_path) reflect enumerate()-time state and may be stale
    # by the time we actually read — a file can grow, or source_path can be replaced by a
    # symlink/FIFO/other non-regular file, in between. This function re-verifies identity
    # at read time against source_path itself (never trusting canonical_path, which is
    # diagnostic-only per SourceFile's docstring) and reads from a single fd opened with
    # O_NOFOLLOW, closing the lstat-vs-open race instead of doing a path-based check-then-
    # open (which still leaves a window between the check and a path-based open()).
    path = f.source_path
    try:
        pre_lstat = path.lstat()
    except OSError as exc:
        return _ingest_error(f, "read_error", f"failed to stat path before read: {exc}")
    if not stat.S_ISREG(pre_lstat.st_mode):
        return _ingest_error(f, "path_changed", "path is no longer a regular file (possibly a symlink)")

    try:
        # strict=True: the non-strict default would silently swallow a PermissionError from
        # an intermediate path component and return a best-effort (possibly wrong) resolved
        # path, defeating the whole point of this inside-root check.
        resolved = path.resolve(strict=True)
        resolved.relative_to(root_path.resolve(strict=True))
    except (OSError, ValueError) as exc:
        return _ingest_error(f, "path_changed", f"path no longer resolves inside root: {exc}")

    flags = os.O_RDONLY | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        # Prevents open() from blocking forever if source_path has become a FIFO with no
        # writer between the lstat() above and this call — the S_ISREG re-check on the
        # fstat() below then rejects it without ever attempting a read.
        flags |= os.O_NONBLOCK

    try:
        fd = os.open(path, flags)
    except OSError as exc:
        # ELOOP from O_NOFOLLOW means the final path component became a symlink in the
        # window between the lstat() above and this open() — the same "path_changed" kind
        # as every other path-identity-changed case, not a generic I/O failure.
        kind = "path_changed" if exc.errno == errno.ELOOP else "read_error"
        return _ingest_error(f, kind, f"failed to open file: {exc}")

    try:
        post_stat = os.fstat(fd)
        if not stat.S_ISREG(post_stat.st_mode) or (post_stat.st_dev, post_stat.st_ino) != (pre_lstat.st_dev, pre_lstat.st_ino):
            return _ingest_error(f, "path_changed", "path identity changed between check and open")
        with os.fdopen(fd, "rb", closefd=True) as handle:
            fd = -1  # ownership transferred to `handle`; the finally block must not close it again
            data = handle.read() if chunked else handle.read(max_bytes + 1)
    except OSError as exc:
        return _ingest_error(f, "read_error", f"failed to read file: {exc}")
    finally:
        if fd != -1:
            os.close(fd)

    if not chunked and len(data) > max_bytes:
        return _ingest_error(f, "too_large", f"file exceeds max_file_bytes={max_bytes}")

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
