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
