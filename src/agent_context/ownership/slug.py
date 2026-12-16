"""Claude Code project slug derivation (spec 2.1, 3.4). Forward-only, exact matching."""
from __future__ import annotations

import errno
import fcntl
import os
import re
import stat
import unicodedata
from pathlib import Path

_SLUG_INVALID_RE = re.compile(r"[^A-Za-z0-9-]")


def canonical_path(p: Path, *, strict: bool = False) -> Path:
    """The single, shared notion of "the real path" used by every path -> slug entry point
    (ancestor_slugs, build_slug_index, session_context, directory_project_id). A path reached
    through a symlink (e.g. macOS's /var, itself a symlink to /private/var) and the same path
    already in resolved form must converge to one identity — never index or hash both forms.

    `strict` defaults to False to match ancestor_slugs()'s tolerance for a path that
    doesn't (yet, or ever) fully exist — it resolves ancestor directories of an arbitrary
    cwd purely to derive slug STRINGS, with no claim that those directories are readable or
    even present. session_context() is NOT in that category despite also walking cwd's
    ancestors: it calls directory_project_id() for cwd and every ancestor (producing real
    dir:/repo: project identities, not just strings) and folds in alias matches — a wrong
    silently-swallowed identity there would corrupt ownership resolution, not just a slug
    string, so session_context() canonicalizes with strict=True (see its own docstring) and
    fails closed on OSError instead of inheriting this default. Pass `strict=True` wherever
    the caller needs a TRUSTWORTHY identity for an enumeration/indexing/ownership decision:
    Path.resolve()'s own default (`strict=False`) sets `ignored_error = OSError` internally
    (see posixpath.realpath) and silently swallows ANY OSError — including PermissionError,
    not just "path doesn't exist" — from the underlying lstat() of any path component,
    falling back to a best-effort (and possibly WRONG) resolved path instead of raising.
    `strict=True` raises that OSError instead, so callers like build_slug_index()/
    _descendant_dirs() can convert it into a visible SlugIndexError, and directory_project_id()
    callers (ProjectResolver's public methods) into a fail-closed "unknown"/global-only
    result, instead of indexing or attributing a path whose true identity was never
    actually confirmed.

    Wave 8 (Y1): after resolve(), every existing component is replaced by the name its
    directory actually stores (_on_disk_spelling). On a case- or normalization-insensitive
    filesystem (macOS APFS by default) resolve() keeps the caller's spelling, so `Repo` and
    `repo` -- one directory -- used to give two "real paths", two slugs, two dir:/repo-local
    hashes. Every identity built from a path (slugs, the slug index, dir:<hash>,
    session_context ancestors, git toplevel/common-dir, git-error hashes) goes through this
    function, so the same filesystem object always yields the same identity, whatever
    spelling it was reached by. With strict=True a spelling that cannot be proven raises
    UnverifiableSpellingError (wave 9 Z1); only strict=False (ancestor_slugs) is best
    effort.
    """
    return _on_disk_spelling(p.resolve(strict=strict), strict=strict)


_F_GETPATH = getattr(fcntl, "F_GETPATH", None)  # macOS: the kernel's own path for an open fd
_MAXPATHLEN = 1024


class UnverifiableSpellingError(PermissionError):
    """Strict canonicalization could not prove the stored spelling of a path component (no
    kernel path, and the parent directory cannot be listed). A PermissionError subclass, so
    every identity boundary that already fails closed on OSError (for_path, for_claude_slug,
    session_context, the slug index, discovery) treats it the same way: no trusted identity
    is produced from an unverified spelling (wave 9 Z1)."""


# Open a directory for F_GETPATH: O_SEARCH needs only search (x) permission, so it also
# works on a search-only (mode 0100) directory where O_RDONLY is denied.
_DIRECTORY_OPEN_FLAGS = tuple(
    flags for flags in (getattr(os, "O_SEARCH", None), os.O_RDONLY | os.O_NONBLOCK) if flags is not None
)


def _kernel_spelling(directory: Path, st: os.stat_result) -> Path | None:
    """macOS fast path: the path the kernel records for an open directory fd -- symlinks
    resolved and every component in its stored spelling -- accepted only if it names the
    same (st_dev, st_ino) and is already symlink-free. One open() per call instead of one
    listdir() per component (a temp directory can hold tens of thousands of entries).
    None means "fall back to listing"."""
    if _F_GETPATH is None:
        return None
    for flags in _DIRECTORY_OPEN_FLAGS:
        try:
            fd = os.open(directory, flags | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            raw = fcntl.fcntl(fd, _F_GETPATH, bytes(_MAXPATHLEN))
        except OSError:
            continue
        finally:
            os.close(fd)
        kernel = Path(os.fsdecode(raw.split(b"\0", 1)[0]))
        try:
            kst = os.lstat(kernel)
        except OSError:
            return None
        if (kst.st_dev, kst.st_ino) != (st.st_dev, st.st_ino) or os.path.realpath(kernel) != str(kernel):
            return None
        return kernel
    return None


def _on_disk_spelling(path: Path, *, strict: bool) -> Path:
    """`path` (already resolved, so no symlink components) with each existing component in
    the spelling its directory actually stores for that (st_dev, st_ino). A directory gets
    its kernel path on macOS (_kernel_spelling, opened with O_SEARCH so search-only
    directories work too) when that is available and verifiable; otherwise -- other
    platforms, an unopenable directory, or a non-directory last component -- the parent is
    respelled first and the last component is matched against the parent's listing. The
    given name is kept when it is listed exactly, so on a case-sensitive filesystem
    nothing changes; a directory has exactly one entry in its parent (no directory hard
    links), so the respelling is unique.

    strict=True (every identity-bearing caller) never returns a spelling it could not
    prove: a missing component re-raises its OSError, and a parent that cannot be listed
    or that lists no entry for this (st_dev, st_ino) raises UnverifiableSpellingError.
    strict=False (ancestor_slugs, which only derives slug strings) is best effort: from
    the first component it cannot verify onward it keeps the given spelling."""
    if path.parent == path:
        return path
    try:
        st = os.lstat(path)
    except OSError:
        if strict:
            raise
        return _on_disk_spelling(path.parent, strict=False) / path.name
    if stat.S_ISDIR(st.st_mode):
        kernel = _kernel_spelling(path, st)
        if kernel is not None:
            return kernel
    parent = _on_disk_spelling(path.parent, strict=strict)
    try:
        names = os.listdir(parent)
    except OSError as exc:
        if strict:
            raise UnverifiableSpellingError(
                exc.errno, f"cannot verify the stored spelling of {path.name!r}: {exc.strerror}", str(parent)
            ) from exc
        return parent / path.name
    if path.name in names:
        return parent / path.name
    folded = unicodedata.normalize("NFC", path.name).casefold()
    likely = sorted(n for n in names if unicodedata.normalize("NFC", n).casefold() == folded)
    for listed in likely + sorted(set(names) - set(likely)):
        try:
            candidate = os.lstat(parent / listed)
        except OSError:
            continue
        if (candidate.st_dev, candidate.st_ino) == (st.st_dev, st.st_ino):
            return parent / listed
    if strict:
        raise UnverifiableSpellingError(
            errno.ENOENT, f"no entry in the parent listing matches {path.name!r}", str(parent)
        )
    return parent / path.name


def claude_slug(path: Path) -> str:
    return _SLUG_INVALID_RE.sub("-", str(path))


def ancestor_slugs(cwd: Path) -> tuple[str, ...]:
    current = canonical_path(cwd)
    result: list[str] = []
    path = current
    while path.parent != path:
        result.append(claude_slug(path))
        path = path.parent
    return tuple(result)


from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_context.config.models import ScanRoot


@dataclass(frozen=True)
class SlugIndexError:
    scan_root_id: str
    path: Path
    message: str


@dataclass(frozen=True)
class SlugDirectoryIndex:
    dirs_by_slug: Mapping[str, tuple[Path, ...]]
    errors: tuple[SlugIndexError, ...] = ()


def _descendant_dirs(root_path: Path, max_depth: int, exclude_dirs: Sequence[str]) -> tuple[set[Path], list[tuple[Path, str]]]:
    # Unlike safe_walk() (which fails its WHOLE source on any nested enumeration error, per
    # spec 3.8), a single unreadable subdirectory here must not blank out the entire
    # cross-source slug index — scan_roots are merged together, so one bad directory under
    # one scan_root would otherwise erase ownership resolution for every OTHER directory
    # too. Instead, record the failure visibly (both scandir() and stat()/resolve() errors)
    # and keep walking the rest of the tree; build_slug_index() wraps these (path, message)
    # pairs into SlugIndexError with the owning scan_root_id, collected into
    # SlugDirectoryIndex.errors, which inventory surfaces at the report level.
    #
    # Path.is_symlink()/Path.is_dir() catch OSError internally on Python 3.14 and return
    # False, while DirEntry.is_symlink()/DirEntry.is_dir() rely on cached readdir d_type
    # without calling lstat — either way a PermissionError on stat() while classifying an
    # entry could vanish silently with no error. entry.stat(follow_symlinks=False) +
    # stat.S_ISLNK/S_ISDIR classify from one explicit lstat call whose OSError we control
    # directly, discarding regular files on the fly without Path allocation or sorting.
    # The ScandirIterator is closed before sorting surviving directories/errors or recursing
    # so at most one directory descriptor is open at any depth.
    found: set[Path] = set()
    errors: list[tuple[Path, str]] = []
    exclude_set = frozenset(exclude_dirs)

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        events: list[tuple[str, Path, str | None]] = []
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    if name in exclude_set:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        # Race: entry was listed by scandir() but is gone by the time we stat it.
                        # Not an enumeration failure — the entry simply no longer exists.
                        continue
                    except OSError as exc:
                        events.append((name, Path(entry.path), str(exc)))
                        continue
                    if stat.S_ISLNK(st.st_mode):
                        continue
                    if not stat.S_ISDIR(st.st_mode):
                        continue
                    events.append((name, Path(entry.path), None))
        except OSError as exc:
            errors.append((current, str(exc)))
            return
        events.sort(key=lambda item: item[0])
        for _, entry_path, stat_error in events:
            if stat_error is not None:
                errors.append((entry_path, stat_error))
                continue
            try:
                # strict=True: Path.resolve()'s own default silently swallows a
                # PermissionError (or any other OSError) from an intermediate path
                # component — see canonical_path()'s own docstring — which would index
                # this entry under a best-effort, possibly-wrong resolved identity instead
                # of surfacing the failure.
                resolved = canonical_path(entry_path, strict=True)
            except OSError as exc:
                errors.append((entry_path, str(exc)))
                continue
            found.add(resolved)
            _walk(entry_path, depth + 1)

    _walk(root_path, 0)
    return found, errors


def build_slug_index(scan_roots: Sequence[ScanRoot]) -> SlugDirectoryIndex:
    all_dirs: set[Path] = set()
    errors: list[SlugIndexError] = []
    for scan_root in scan_roots:
        try:
            # strict=True for the same reason as _descendant_dirs(): the non-strict default
            # would silently swallow a PermissionError walking up to scan_root.path and
            # return a best-effort (possibly wrong) resolved path instead of raising.
            root_path = canonical_path(scan_root.path, strict=True)
        except OSError as exc:
            # A scan_root.path that can't even be resolve()d (e.g. permission denied
            # walking up to it) would otherwise crash run_inventory() entirely for every
            # source, not just fail this one scan_root's contribution to the slug index.
            errors.append(SlugIndexError(scan_root_id=scan_root.scan_root_id, path=scan_root.path, message=str(exc)))
            continue
        # Reuses the same "append then step to parent, stop before root" walk as
        # ancestor_slugs() above, just over Path objects instead of slug strings.
        current = root_path
        while current.parent != current:
            all_dirs.add(current)
            current = current.parent
        descendants, descendant_errors = _descendant_dirs(scan_root.path, scan_root.max_depth, scan_root.exclude_dirs)
        all_dirs.update(descendants)
        errors.extend(
            SlugIndexError(scan_root_id=scan_root.scan_root_id, path=path, message=message)
            for path, message in descendant_errors
        )

    grouped: dict[str, list[Path]] = {}
    for d in all_dirs:
        grouped.setdefault(claude_slug(d), []).append(d)

    dirs_by_slug = {slug: tuple(sorted(set(dirs), key=str)) for slug, dirs in grouped.items()}
    return SlugDirectoryIndex(dirs_by_slug=dirs_by_slug, errors=tuple(errors))
