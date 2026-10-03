"""Repo identity: a closed tagged union, and its one mapping to project_id (spec 3.3, 3.4).

Every repo identity string is exactly one of:
- "remote:<normalized remote>"   (normalize_remote() of origin's URL; payload non-empty)
- "repo-local:<16 lowercase hex>" (sha256 of the canonical git-common-dir; no usable remote)
- "git-error:<16 lowercase hex>"  (sha256 of the canonical directory git rejected; discovery
  records only -- it names a directory, not a repo, so it never maps to a project_id)

The tag is everything before the FIRST ":" and is one of these three constants, none of
which contains ":", so every identity has exactly one parse and the three families are
disjoint whatever a remote URL contains (wave 5 V2: an untagged normalized remote could
equal "repo-local:<hash>" and take over an unrelated local repo's project_id). Any other
string -- untagged, unknown tag, malformed payload -- is not an identity, and resolving it
fails closed (InvalidRepoIdentity) instead of being guessed to be a remote.

Every producer and consumer goes through this module: discovery._repo_identity(),
resolver.repo_project_id() and ProjectResolver.for_repo_identity() all use
identity_for_git_info() / project_id_for_identity(), so the same repo yields the same
project_id whether it is entered from a GitInfo or from a RepoRecord's identity.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.ownership.git import GitInfo, normalize_remote

REMOTE_TAG: Literal["remote"] = "remote"
LOCAL_TAG: Literal["repo-local"] = "repo-local"
GIT_ERROR_TAG: Literal["git-error"] = "git-error"
_HASH_RE = re.compile(r"[0-9a-f]{16}")

IdentityTag = Literal["remote", "repo-local", "git-error"]


class InvalidRepoIdentity(ValueError):
    pass


@dataclass(frozen=True)
class ParsedRepoIdentity:
    tag: IdentityTag
    payload: str


def _path_hash(path: Path) -> str:
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]


def git_error_identity(canonical_dir: Path) -> str:
    return f"{GIT_ERROR_TAG}:{_path_hash(canonical_dir)}"


def identity_for_git_info(info: GitInfo) -> str:
    """A remote whose normalized form is empty carries no identity; such a repo is treated
    exactly like one with no remote (repo-local hash of its canonical common_dir)."""
    normalized = normalize_remote(info.remote) if info.remote else ""
    if normalized:
        return f"{REMOTE_TAG}:{normalized}"
    return f"{LOCAL_TAG}:{_path_hash(info.common_dir)}"


def parse_repo_identity(identity: str) -> ParsedRepoIdentity:
    tag, sep, payload = identity.partition(":")
    if not sep:
        raise InvalidRepoIdentity(f"untagged repo identity {identity!r}")
    if tag == REMOTE_TAG:
        if not payload:
            raise InvalidRepoIdentity(f"empty remote in repo identity {identity!r}")
        return ParsedRepoIdentity(REMOTE_TAG, payload)
    if tag in (LOCAL_TAG, GIT_ERROR_TAG):
        if not _HASH_RE.fullmatch(payload):
            raise InvalidRepoIdentity(f"malformed hash in repo identity {identity!r}")
        return ParsedRepoIdentity(LOCAL_TAG if tag == LOCAL_TAG else GIT_ERROR_TAG, payload)
    raise InvalidRepoIdentity(f"unknown repo identity tag in {identity!r}")


def project_id_for_identity(identity: str, repo_identity_aliases: Mapping[str, str]) -> str:
    """remote -> alias keyed by the full "remote:<normalized>" identity if configured, else
    "repo:<normalized>"; repo-local -> the identity itself. A git-error identity names a
    directory git rejected, not a repo, and anything unparsable is not an identity: both
    raise InvalidRepoIdentity (callers fail closed)."""
    parsed = parse_repo_identity(identity)
    if parsed.tag == REMOTE_TAG:
        alias = repo_identity_aliases.get(identity)
        return alias if alias is not None else f"repo:{parsed.payload}"
    if parsed.tag == LOCAL_TAG:
        return identity
    raise InvalidRepoIdentity(f"{identity!r} names a directory git rejected, not a repo")
