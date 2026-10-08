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
    emits_path_hints: bool
    """True iff parse() can produce an OwnershipHint(kind="path", ...) -- a hint resolved
    directly against the given path (ProjectResolver.for_path()), never through the slug
    index, and therefore excluded from ingest_fingerprint (spec 3.7's concluding
    paragraph). Part B's reconcile re-ingests every document of a source kind that
    declares this True on every run, instead of trusting the fingerprint to detect a
    changed ownership outcome."""

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]: ...
    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument: ...

    def claude_slug_for(self, relative_path: str) -> str | None:
        """The ONLY source of a document's claude_slug (spec 3.7 item 5): decided from the
        relative path alone, before the file is read, so fingerprint_for() can scope the
        ownership fingerprint to that slug. parse() must derive its claude_slug hint from
        this same method and emit none when it returns None. Concrete adapters do not
        inherit this Protocol, so each one must define the method itself -- there is
        deliberately no default and no 'missing means None' fallback."""
        ...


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
    (including "**"). A pattern with no safe prefix returns "" (the checkout root), which
    artifacts._enumerate_repo_files() refuses rather than walks (wave 4).
    """
    directory_segments = pattern.split("/")[:-1]
    prefix_segments: list[str] = []
    for segment in directory_segments:
        if segment == "**" or any(ch in segment for ch in "*?["):
            break
        prefix_segments.append(segment)
    return "/".join(prefix_segments)


def _require_fd_component(name: str) -> None:
    """Wave 4 W3: refuse any path component that is not a single, plain directory-entry
    name BEFORE it reaches os.open(..., dir_fd=...). "" / "." / ".." / anything containing
    "/" would make that open resolve somewhere other than one entry of the parent fd --
    ".." in particular walks out of the checkout -- and NUL makes os.open() raise
    ValueError, which would escape every caller's OSError handling. Raised as
    OSError(EINVAL) so every caller treats it exactly like any other failure to open that
    component: an enumeration failure (enumerate) or a read_error (read_snapshot), never a
    traversal. Config load already rejects such globs (canonical relative POSIX patterns
    only); this is the walker's own guarantee, independent of where segments came from.
    """
    if name in ("", ".", "..") or "/" in name or "\x00" in name:
        raise OSError(errno.EINVAL, f"refusing non-canonical path component {name!r}")


def _open_dir_fd_chain(base_dir: Path, segments: Sequence[str]) -> int | None:
    """R3 (wave 3): open `base_dir`, then each of `segments`, as a directory file
    descriptor one component at a time via os.open(..., O_DIRECTORY | O_NOFOLLOW,
    dir_fd=parent) — never by resolving or opening a multi-segment PATH STRING, which
    would let the kernel transparently follow a symlink at any INTERMEDIATE component
    (O_NOFOLLOW only ever governs the FINAL component of whatever path string it is given;
    every earlier component is still resolved normally). This replaces wave 2's
    safe_prefix_start_path(), which lstat-checked components then returned a Path that
    safe_walk()/read_snapshot() re-resolved BY PATH afterward — a directory swapped for a
    symlink into the window between that check and the later path-based use was traversed,
    and the containment check could not catch it when the symlink's target (e.g. ".git")
    is itself inside the checkout. Opening each component as its own fd makes "check" and
    "use" the SAME atomic operation: a symlink at any component — ancestor or final — now
    fails that exact os.open() call (ELOOP or ENOTDIR, platform-dependent) with no window
    for it to be swapped in or out around a separate check.

    Returns the final directory fd (caller must os.close() it) or None when the LAST
    component simply does not exist yet (FileNotFoundError on that one component) — "zero
    files for this prefix", the same contract as wave 2. Any OTHER OSError on ANY component
    (ELOOP, ENOTDIR, permission denied, ...) propagates uncaught as a whole-source
    enumeration failure — a deliberate hardening from wave 2, where a symlinked prefix
    quietly produced zero files instead of a loud error: there is no longer a separate
    "static" case to treat more gently, since checking and using a component are now the
    same operation regardless of whether the symlink was there from the start or raced in.
    """
    for segment in segments:
        _require_fd_component(segment)
    fd = os.open(base_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    for segment in segments:
        try:
            next_fd = os.open(segment, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        except FileNotFoundError:
            os.close(fd)
            return None
        except OSError:
            os.close(fd)
            raise
        os.close(fd)
        fd = next_fd
    return fd


def enumerate_prefix_files_via_fd(
    root_path: Path, prefix: str, source_root_id: str,
    include_globs: Sequence[str], exclude_globs: Sequence[str],
) -> Iterator[SourceFile]:
    """R3 (wave 3): walk a bounded discovered-repo prefix entirely via directory file
    descriptors — replaces the safe_prefix_start_path() + safe_walk(start_path=...) combo,
    which still opened the walk's entries BY PATH after the prefix check (see
    _open_dir_fd_chain's docstring for the race this closes).

    The prefix directory is opened via _open_dir_fd_chain(); None means zero files for
    this prefix (missing), any raised OSError propagates uncaught (enumeration failure).
    The subtree is then walked with os.fwalk(dir_fd=..., follow_symlinks=False), so a
    symlinked subdirectory is listed but never descended into, and every file entry is
    lstat'd fd-relative (os.lstat(name, dir_fd=dirfd)) — never by a path string — before
    being trusted as a regular file. os.fwalk()'s own default (onerror=None) SILENTLY
    IGNORES a scandir()/stat() OSError partway through the walk instead of raising it —
    the exact "masquerades as a clean, complete walk" bug safe_walk()'s own comments warn
    about — so an onerror callback that re-raises is passed explicitly.
    """

    def _reraise(exc: OSError) -> None:
        raise exc

    prefix_segments = prefix.split("/") if prefix else []
    prefix_fd = _open_dir_fd_chain(root_path, prefix_segments)
    if prefix_fd is None:
        return
    try:
        for dirpath, _dirnames, filenames, dirfd in os.fwalk(".", onerror=_reraise, dir_fd=prefix_fd, follow_symlinks=False):
            dir_relative = "" if dirpath == "." else dirpath[2:]  # strip the leading "./"
            for filename in sorted(filenames):
                st = os.lstat(filename, dir_fd=dirfd)
                if not stat.S_ISREG(st.st_mode):
                    continue
                relative_path = "/".join(part for part in (prefix, dir_relative, filename) if part)
                if exclude_globs and any(_glob_matches(pattern, relative_path) for pattern in exclude_globs):
                    continue
                if include_globs and not any(_glob_matches(pattern, relative_path) for pattern in include_globs):
                    continue
                source_path = root_path.joinpath(*relative_path.split("/"))
                yield SourceFile(
                    source_root_id=source_root_id, relative_path=relative_path,
                    source_path=source_path, canonical_path=source_path,
                    size=st.st_size, mtime_ns=st.st_mtime_ns,
                )
    finally:
        os.close(prefix_fd)


def safe_walk(
    root_path: Path, include_globs: Sequence[str], exclude_globs: Sequence[str], max_depth: int | None = None,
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

    yield from _walk(root_path, 0)


def enumerate_source_files(
    root_path: Path, source_root_id: str, include_globs: Sequence[str], exclude_globs: Sequence[str],
    max_depth: int | None = None,
) -> Iterator[SourceFile]:
    """Shared "walk -> stat -> SourceFile" loop (M4), replacing the three near-identical
    copies that used to live in adapters/artifacts.py, adapters/codex.py and
    adapters/memory.py. Uses lstat() (not stat(), which follows symlinks) for size/mtime —
    safe_walk() already guarantees every yielded entry is a non-symlink regular file, so
    this is a consistency guarantee rather than a behavior change. canonical_path is
    resolved once here (diagnostic only, spec 5.1); source_path is the raw walked path that
    read_snapshot() actually opens later (F9/F7 — the two must not be conflated). Used by
    the non-prefix-bounded adapters (memory.py, codex.py's rollout summaries); the
    prefix-bounded discovered-repo case uses enumerate_prefix_files_via_fd() (R3) instead.
    """
    for path in safe_walk(root_path, include_globs, exclude_globs, max_depth=max_depth):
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
    # symlink/FIFO/other non-regular file, in between. R3 (wave 3): wave 2's single
    # os.open(path, flags) with O_NOFOLLOW only guarded the FINAL path component — an
    # INTERMEDIATE directory swapped for a symlink (e.g. into .git, still "inside" the
    # checkout, so the containment check below cannot catch it) was still transparently
    # followed by the kernel resolving the rest of that one multi-segment path string. The
    # file is now opened by walking root_path down to it one directory-fd at a time
    # (_open_dir_fd_chain, O_NOFOLLOW at every component), so no intermediate component can
    # ever be a symlink without that exact open() failing.
    path = f.source_path
    try:
        pre_lstat = path.lstat()
    except OSError as exc:
        return _ingest_error(f, "read_error", f"failed to stat path before read: {exc}")
    if not stat.S_ISREG(pre_lstat.st_mode):
        return _ingest_error(f, "path_changed", "path is no longer a regular file (possibly a symlink)")

    try:
        # Defense in depth only (kept from wave 2): this does NOT catch a symlink INSIDE
        # the checkout (e.g. an intermediate component swapped for a symlink to .git) —
        # the resolved target is still "inside root_path" and passes. The actual security
        # boundary is the fd-relative, component-by-component open below.
        resolved = path.resolve(strict=True)
        resolved.relative_to(root_path.resolve(strict=True))
    except (OSError, ValueError) as exc:
        return _ingest_error(f, "path_changed", f"path no longer resolves inside root: {exc}")

    # codex_raw_memories's SourceRoot.path IS the target file itself (not a containing
    # directory) — the one adapter kind that does not follow the "directory root,
    # relative_path relative to it" convention every other kind uses. This stat is purely
    # for ROUTING which base directory to open the fd chain from; it is not itself a
    # security boundary (the fd-relative opens below are), so a race here only ever
    # degrades to a normal open() failure, never a traversal.
    try:
        root_is_single_file = stat.S_ISREG(root_path.lstat().st_mode)
    except OSError:
        root_is_single_file = False
    base_dir = root_path.parent if root_is_single_file else root_path

    segments = f.relative_path.split("/")
    parent_segments, final_name = segments[:-1], segments[-1]
    try:
        parent_fd = _open_dir_fd_chain(base_dir, parent_segments)
    except OSError as exc:
        kind = "path_changed" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "read_error"
        return _ingest_error(f, kind, f"failed to open parent directory: {exc}")
    if parent_fd is None:
        return _ingest_error(f, "path_changed", "parent directory no longer exists")

    try:
        flags = os.O_RDONLY | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            # Prevents open() from blocking forever if source_path has become a FIFO with
            # no writer between the lstat() above and this call — the S_ISREG re-check on
            # the fstat() below then rejects it without ever attempting a read.
            flags |= os.O_NONBLOCK

        try:
            _require_fd_component(final_name)
            fd = os.open(final_name, flags, dir_fd=parent_fd)
        except OSError as exc:
            # ELOOP from O_NOFOLLOW means the final component became a symlink in the
            # window between the lstat() above and this open() — the same "path_changed"
            # kind as every other path-identity-changed case, not a generic I/O failure.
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
    finally:
        os.close(parent_fd)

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
