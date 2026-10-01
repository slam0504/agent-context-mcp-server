"""Claude Code project slug derivation (spec 2.1, 3.4). Forward-only, exact matching."""
from __future__ import annotations

import re
import stat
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
    """
    return p.resolve(strict=strict)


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
    # too. Instead, record the failure visibly (both iterdir() and lstat()/resolve() errors)
    # and keep walking the rest of the tree; build_slug_index() wraps these (path, message)
    # pairs into SlugIndexError with the owning scan_root_id, collected into
    # SlugDirectoryIndex.errors, which inventory surfaces at the report level.
    #
    # entry.is_symlink()/entry.is_dir() are deliberately NOT used here: on Python 3.14 both
    # catch OSError internally and return False, so a PermissionError on stat() while
    # classifying an entry would silently look identical to "this entry doesn't exist" or
    # "this isn't a directory" — the entry would just vanish from the index with no error.
    # entry.lstat() + stat.S_ISLNK/S_ISDIR classify from one explicit stat() call whose
    # OSError we control directly.
    found: set[Path] = set()
    errors: list[tuple[Path, str]] = []

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(current.iterdir())
        except OSError as exc:
            errors.append((current, str(exc)))
            return
        for entry in entries:
            if entry.name in exclude_dirs:
                continue
            try:
                st = entry.lstat()
            except FileNotFoundError:
                # Race: entry was listed by iterdir() but is gone by the time we stat it.
                # Not an enumeration failure — the entry simply no longer exists.
                continue
            except OSError as exc:
                errors.append((entry, str(exc)))
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            try:
                # strict=True: Path.resolve()'s own default silently swallows a
                # PermissionError (or any other OSError) from an intermediate path
                # component — see canonical_path()'s own docstring — which would index
                # this entry under a best-effort, possibly-wrong resolved identity instead
                # of surfacing the failure.
                resolved = canonical_path(entry, strict=True)
            except OSError as exc:
                errors.append((entry, str(exc)))
                continue
            found.add(resolved)
            _walk(entry, depth + 1)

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
