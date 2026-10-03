"""Repo identity: a closed tagged union, and its one mapping to project_id (spec 3.3, 3.4).

Every repo identity string is exactly one of:
- "remote:<canonical remote>"    (canonical_remote_payload(normalize_remote(origin URL));
  non-empty, and parse_repo_identity() accepts only canonical payloads)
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


def canonical_remote_payload(text: str) -> str:
    """The canonical form of a remote identity payload (wave 6 X1).

    Split at the FIRST "/" into host and path. host -> host.strip().lower(). path -> repeat
    {strip surrounding whitespace, strip surrounding "/", drop one trailing ".git"} until
    nothing changes. Result: host + "/" + path, or host alone if path is empty.

    The remote constructor applies this to normalize_remote()'s output, so a remote
    identity's payload is always canonical_remote_payload(something). The function is
    idempotent: the canonical host contains no "/" (it is the text before the first "/"),
    so re-splitting the result yields the same (host, path); host.strip().lower() is
    idempotent; and the path is already a fixed point of the loop (each changing iteration
    strictly shortens it, so the loop terminates). Hence every constructor output p
    satisfies canonical_remote_payload(p) == p — the exact predicate parse_repo_identity()
    checks — while a payload the constructor could never emit (scheme prefix, ".git"
    suffix, uppercase host, surrounding whitespace, trailing "/") does not.

    This also canonicalizes the few normalize_remote() outputs that were not fixed points
    themselves, e.g. "https://github.com/acme/repo.git/" used to give
    "github.com/acme/repo.git" and now gives "github.com/acme/repo".
    """
    host, _, path = text.partition("/")
    host = host.strip().lower()
    while True:
        trimmed = path.strip().strip("/")
        if trimmed.endswith(".git"):
            trimmed = trimmed[: -len(".git")]
        if trimmed == path:
            break
        path = trimmed
    return f"{host}/{path}" if path else host


def identity_for_git_info(info: GitInfo) -> str:
    """A remote whose canonical payload is empty carries no identity; such a repo is treated
    exactly like one with no remote (repo-local hash of its canonical common_dir)."""
    payload = canonical_remote_payload(normalize_remote(info.remote)) if info.remote else ""
    if payload:
        return f"{REMOTE_TAG}:{payload}"
    return f"{LOCAL_TAG}:{_path_hash(info.common_dir)}"


def parse_repo_identity(identity: str) -> ParsedRepoIdentity:
    tag, sep, payload = identity.partition(":")
    if not sep:
        raise InvalidRepoIdentity(f"untagged repo identity {identity!r}")
    if tag == REMOTE_TAG:
        if not payload:
            raise InvalidRepoIdentity(f"empty remote in repo identity {identity!r}")
        if canonical_remote_payload(payload) != payload:
            # Not something the constructor can emit, so it can never equal a discovered
            # identity: as an alias key it would silently never match (wave 6 X1).
            raise InvalidRepoIdentity(
                f"non-canonical remote in repo identity {identity!r}; "
                f"the canonical form is {REMOTE_TAG + ':' + canonical_remote_payload(payload)!r}"
            )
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
