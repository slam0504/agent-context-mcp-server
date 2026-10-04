"""Repo identity: local only (spec v3.3, 3.3 and 3.4).

A repo identity is exactly one of two tagged forms:
- "repo-local:<16 lowercase hex>": sha256 of the repo's canonical git-common-dir. Every
  checkout of one repo (main checkout and all worktrees) shares one common-dir, so they
  share one identity; independent clones have different common-dirs and different
  identities. No git remote or commit is ever part of an identity (user decision,
  2026-10-04): the system indexes files already on local disk.
- "git-error:<16 lowercase hex>": sha256 of the canonical directory where a `.git` marker
  exists but git failed. Discovery records only; it never maps to a project_id, is never
  aliased and is never merged with a repo-local identity.

The identity is stable only while the canonical common-dir stays where it is; moving a repo
gives it a new identity.

Every entry point goes through identity_for_git_info() and project_id_for_identity():
discovery, resolver.repo_project_id() (for_path, directory_project_id, session_context,
the Claude-slug forward mapping) and ProjectResolver.for_repo_identity() (the discovered
documents' repo_identity hint), so one repo yields one project_id everywhere.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.ownership.git import GitInfo

LOCAL_TAG: Literal["repo-local"] = "repo-local"
GIT_ERROR_TAG: Literal["git-error"] = "git-error"
# "dir:<16 lowercase hex>" (ownership/resolver.py's directory_project_id()) is the third
# reserved tag: a non-git directory's fallback identity. It is not a *repo* identity (no
# ParsedRepoIdentity/parse_repo_identity support for it -- those stay repo-local/git-error
# only), but it shares the exact same tag:<16 lowercase hex> shape, so config-time callers
# that must recognize any reserved tag (config/loader.py's alias value validation) use
# reserved_tag_of()/_HASH_RE below rather than duplicating this format rule.
DIR_TAG: Literal["dir"] = "dir"
RESERVED_PROJECT_ID_TAGS = frozenset({LOCAL_TAG, GIT_ERROR_TAG, DIR_TAG})
_HASH_RE = re.compile(r"[0-9a-f]{16}")


def reserved_tag_of(value: str) -> str | None:
    """The reserved tag `value` uses (one of RESERVED_PROJECT_ID_TAGS), or None if `value`
    is an untagged custom id. Centralizes tag recognition so callers outside this module
    (e.g. config/loader.py's project_aliases value validation) never hardcode the tag set."""
    tag, sep, _ = value.partition(":")
    if sep and tag in RESERVED_PROJECT_ID_TAGS:
        return tag
    return None


def is_canonical_hash_payload(payload: str) -> bool:
    """Whether `payload` is the canonical 16-lowercase-hex form every reserved tag's
    payload must take. Shares _HASH_RE with parse_repo_identity() so the hash format rule
    lives in exactly one place."""
    return bool(_HASH_RE.fullmatch(payload))


class InvalidRepoIdentity(ValueError):
    pass


class RepoIdentityCollisionError(RuntimeError):
    """Two different canonical locations produced the same identity hash. They are never
    merged; discovery fails loudly and names every location involved."""

    def __init__(self, identity: str, locations: Iterable[Path]) -> None:
        self.identity = identity
        self.locations = tuple(sorted(locations, key=str))
        super().__init__(
            f"repo identity hash collision: {identity} is produced by "
            + ", ".join(str(location) for location in self.locations)
        )


@dataclass(frozen=True)
class ParsedRepoIdentity:
    tag: Literal["repo-local", "git-error"]
    payload: str


def _path_hash(path: Path) -> str:
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]


def identity_for_git_info(info: GitInfo) -> str:
    return f"{LOCAL_TAG}:{_path_hash(info.common_dir)}"


def git_error_identity(canonical_dir: Path) -> str:
    return f"{GIT_ERROR_TAG}:{_path_hash(canonical_dir)}"


def parse_repo_identity(identity: str) -> ParsedRepoIdentity:
    tag, sep, payload = identity.partition(":")
    if not sep or tag not in (LOCAL_TAG, GIT_ERROR_TAG):
        raise InvalidRepoIdentity(f"not a repo identity: {identity!r}")
    if not _HASH_RE.fullmatch(payload):
        raise InvalidRepoIdentity(f"malformed hash in repo identity {identity!r}")
    return ParsedRepoIdentity(LOCAL_TAG if tag == LOCAL_TAG else GIT_ERROR_TAG, payload)


def project_id_for_identity(identity: str) -> str:
    """repo-local -> the identity itself. A git-error identity names a directory git
    rejected, not a repo, and anything unparsable is not an identity: both raise
    InvalidRepoIdentity, and callers fail closed."""
    if parse_repo_identity(identity).tag == LOCAL_TAG:
        return identity
    raise InvalidRepoIdentity(f"{identity!r} names a directory git rejected, not a repo")
