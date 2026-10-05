"""Combine ownership hints/claims from adapters into a resolved, unknown or conflicting project id (spec 3.4).

Hint resolution (for_claude_slug, for_path, for_repo_identity, resolve_hints) may do I/O
(git_info, directory_project_id) and is only ever called by an orchestrator (Task 11's
inventory, later Plan 2's reconcile) *after* an adapter's parse() has already returned —
never from inside parse() itself, which must stay a pure function.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from functools import cached_property
from typing import Any

from agent_context.config.models import Overrides
from agent_context.ownership.git import GitInfo, git_info
from agent_context.ownership.identity import InvalidRepoIdentity, identity_for_git_info, project_id_for_identity
from agent_context.ownership.slug import SlugDirectoryIndex, canonical_path, claude_slug


@dataclass(frozen=True)
class OwnershipClaim:
    rule: str
    project_id: str | None
    evidence: str


@dataclass(frozen=True)
class OwnershipHint:
    kind: Literal["claude_slug", "path", "repo_identity"]
    value: str
    evidence: str


@dataclass(frozen=True)
class OwnershipResult:
    status: Literal["resolved", "unknown", "conflict"]
    project_id: str | None
    claims: tuple[OwnershipClaim, ...]


@dataclass(frozen=True)
class SessionContext:
    # trusted=False means project_ids is ALWAYS frozenset() — never a partial set. Spec
    # 3.4 ("cannot resolve → unknown") / spec 7.5 ("no trustworthy project context → search
    # global only") require a caller to treat "some ancestors resolved, one didn't" exactly
    # like "none resolved" — a partial set would look like a complete, trustworthy answer
    # and silently narrow a search that should have stayed global.
    project_ids: frozenset[str]
    trusted: bool
    error: str | None


# Bump when the ownership rules change. ownership_resolver_fingerprint() combines it with
# the claude_project_slug alias set, so Plan 2 knows that a changed alias (or rule) means
# every document's ownership must be resolved again (spec 3.7, ingest_fingerprint item 5).
OWNERSHIP_RESOLVER_VERSION = "2"


def _resolve_directory_uncached(d: Path) -> tuple[str | None, str | None]:
    """Default, uncached directory_project_id(d) call: returns (project_id, None) on
    success or (None, error_message) on OSError. The default `resolve` for both
    _slug_index_topology() and ownership_resolver_fingerprint() when called standalone
    (no ProjectResolver instance) -- there is nothing to share a cache with in that case."""
    try:
        return directory_project_id(d), None
    except OSError as exc:
        return None, str(exc)


def _slug_index_topology(
    slug_index: SlugDirectoryIndex,
    resolve: Callable[[Path], tuple[str | None, str | None]] = _resolve_directory_uncached,
) -> list[list[Any]]:
    """spec 3.7 item 5's second half: for each slug (sorted) and each directory the slug
    index currently maps it to (already sorted by build_slug_index()), the resolved
    project identity (or None) and status -- independent of claude_project_slug aliases
    (the sibling component above already covers those) and NOT the same computation as
    for_claude_slug()/for_path(): for_path() resolves a single given path directly via
    git/directory identity and never consults the slug index at all. A repo appearing
    under, disappearing from, or changing status in a scan root changes this list, which
    is exactly what must invalidate every affected document's ingest_fingerprint.

    `resolve` defaults to an uncached single call, but ProjectResolver.fingerprint passes
    its own cached resolver (see ProjectResolver._resolve_directory) so that this topology
    and for_claude_slug()'s forward-match claims observe the exact same per-directory
    outcome within one resolver instance, instead of two independent directory_project_id()
    calls that could diverge (code review: fingerprint must match the ownership it
    characterizes)."""
    topology: list[list[Any]] = []
    for slug in sorted(slug_index.dirs_by_slug):
        for d in slug_index.dirs_by_slug[slug]:
            project_id, error = resolve(d)
            if project_id is None:
                # Keep the SAME error string for_claude_slug() writes into
                # OwnershipClaim.evidence (both come from the same resolve(d) call, cached
                # per directory by ProjectResolver._resolve_directory) -- not a reformatted
                # copy. Two resolvers that hit different OSErrors for the same directory
                # must fingerprint differently, or a content-stable incremental reconcile
                # would keep stale persisted evidence while a full rebuild overwrites it
                # with new evidence, breaking canonical_dump() equivalence (code review).
                topology.append([slug, "error", error])
            else:
                topology.append([slug, "resolved", project_id])
    return topology


def ownership_resolver_fingerprint(
    overrides: Overrides,
    slug_index: SlugDirectoryIndex | None = None,
    *,
    resolve: Callable[[Path], tuple[str | None, str | None]] = _resolve_directory_uncached,
) -> str:
    index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})
    payload = json.dumps(
        {
            "version": OWNERSHIP_RESOLVER_VERSION,
            "claude_project_slug": sorted(overrides.claude_slug_aliases.items()),
            "slug_index_topology": _slug_index_topology(index, resolve=resolve),
        },
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def repo_project_id(info: GitInfo) -> str:
    # Same constructor and mapping as discovery and for_repo_identity() (ownership.identity),
    # so a repo entered from its GitInfo and from its RepoRecord identity gets one project_id.
    return project_id_for_identity(identity_for_git_info(info))


def directory_project_id(d: Path) -> str:
    # strict=True: ownership identity must be TRUSTWORTHY, not a best-effort guess — a
    # PermissionError on an intermediate path component must never silently produce a
    # (possibly wrong) "dir:<hash>" identity. May raise OSError; every public
    # ProjectResolver method that calls this (directly or via git_info) now catches it and
    # converts it into a fail-closed "unknown" OwnershipResult / global-only SessionContext
    # (spec 3.4 / 7.5) — see for_path(), for_claude_slug(), session_context() below.
    # discover_repos() is the one caller that does NOT go through ProjectResolver (it calls
    # git_info() directly) and keeps propagating, per its own whole-source-failure contract.
    #
    # Resolve once and use the SAME resolved path for both the git-identity branch and the
    # hash fallback — the two must never see different (raw vs resolved) forms of `d`.
    resolved = canonical_path(d, strict=True)
    info = git_info(resolved)
    if info is not None:
        return repo_project_id(info)
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    return f"dir:{digest}"


def _self_and_ancestor_dirs(path: Path) -> list[Path]:
    # strict=True — see directory_project_id()'s docstring; session_context() (the only
    # caller) catches OSError here and treats it identically to a failure resolving any
    # individual ancestor's project id: fail closed to SessionContext(trusted=False).
    current = canonical_path(path, strict=True)
    result: list[Path] = []
    while current.parent != current:
        result.append(current)
        current = current.parent
    return result


class ProjectResolver:
    def __init__(self, overrides: Overrides, slug_index: SlugDirectoryIndex | None = None) -> None:
        self._overrides = overrides
        self._slug_index = slug_index if slug_index is not None else SlugDirectoryIndex(dirs_by_slug={})
        # Shared between the fingerprint's slug-index-topology component and
        # for_claude_slug()'s forward-match claims -- see _resolve_directory() below.
        self._directory_resolution_cache: dict[Path, tuple[str | None, str | None]] = {}

    def _resolve_directory(self, d: Path) -> tuple[str | None, str | None]:
        """Resolve directory_project_id(d) at most once per ProjectResolver instance.
        Without this cache, the fingerprint property and for_claude_slug() each made their
        own independent directory_project_id() call for the same directory; if that
        underlying resolution is not perfectly stable across calls (the directory changes
        between the two calls, a flaky filesystem/git lookup, ...), the fingerprint could
        describe a different ownership than what for_claude_slug() actually returned for
        the same slug in the same run -- defeating the fingerprint's purpose of
        invalidating exactly when the ownership it characterizes changes (spec 3.7 item 5).
        Returns (project_id, None) on success or (None, error_message) on OSError."""
        if d not in self._directory_resolution_cache:
            self._directory_resolution_cache[d] = _resolve_directory_uncached(d)
        return self._directory_resolution_cache[d]

    @cached_property
    def fingerprint(self) -> str:
        # Cached: spec 3.7 item 5's slug-index-topology component resolves every directory
        # the slug index maps (via directory_project_id(), which can touch the filesystem/
        # git), and fingerprint_for() reads this property once per document in a run --
        # recomputing it from scratch per document would redo that work for every single
        # file. A PlannedRun's ProjectResolver instance (and its slug index) is fixed for
        # the lifetime of one run, so this value never needs to change after first access.
        # Passing self._resolve_directory makes the topology share its per-directory cache
        # with for_claude_slug() (see that method and _resolve_directory() above).
        return ownership_resolver_fingerprint(self._overrides, self._slug_index, resolve=self._resolve_directory)

    def for_claude_slug(self, slug: str) -> OwnershipResult:
        # An alias must not silently override forward evidence: gather every applicable
        # claim (the alias, if any, plus one claim per matching directory, including a
        # resolution_error claim for any directory whose identity couldn't be confirmed)
        # and let merge() decide. merge()'s precedence (see its own docstring) is:
        #   1. ANY resolution_error claim present -> unknown, regardless of what the other
        #      claims say (a resolved alias or an agreeing sibling directory must not
        #      outvote a claim that couldn't even be gathered).
        #   2. Otherwise, by distinct project_id count among the claims that DO carry one:
        #        - alias only (no directory)        -> 1 claim  -> resolved
        #        - alias + 1 matching dir, agree     -> 2 claims, 1 distinct id -> resolved
        #        - alias + 1 matching dir, disagree  -> 2 claims, 2 distinct ids -> conflict
        #        - 0 matching dirs, no alias         -> unknown
        #        - >=2 matching dirs, no alias        -> conflict
        #        - alias + >=2 matching dirs         -> conflict regardless (the directories
        #          disagree with each other even if one happens to agree with the alias)
        claims: list[OwnershipClaim] = []
        alias = self._overrides.claude_slug_aliases.get(slug)
        if alias is not None:
            claims.append(OwnershipClaim(rule="claude_slug_alias", project_id=alias, evidence=slug))
        for d in self._slug_index.dirs_by_slug.get(slug, ()):
            # _resolve_directory() is strict and may report an OSError — e.g. the race
            # where an indexed directory disappears or becomes unreadable between
            # build_slug_index() and this call. Appending a resolution_error claim here
            # (rather than skipping the directory) is what lets merge() step 1 above see
            # it and fail closed instead of letting the alias or another matching
            # directory silently win. Routing through _resolve_directory() (rather than
            # calling directory_project_id() directly) means this observes the exact same
            # outcome the fingerprint property already baked in for this directory.
            project_id, error = self._resolve_directory(d)
            if error is not None:
                claims.append(OwnershipClaim(rule="resolution_error", project_id=None, evidence=error))
                continue
            claims.append(
                OwnershipClaim(rule="claude_slug_forward_match", project_id=project_id, evidence=f"forward slug match: {d}")
            )
        return self.merge(claims)

    def for_path(self, path: Path) -> OwnershipResult:
        # M2: an existing non-git directory must resolve to the SAME "dir:<hash>" id that
        # session_context()/for_claude_slug() already give it via directory_project_id() —
        # not "unknown". Spec 3.4 step 1 makes no git-vs-plain-directory distinction; the
        # old early "not path.exists()" check (replaced by directory_project_id()'s own
        # strict canonicalization below) conflated "doesn't exist" with "exists but isn't a
        # git repo", collapsing both to unknown.
        try:
            info = git_info(path)
            if info is not None:
                project_id = repo_project_id(info)
                claim = OwnershipClaim(rule="git_repo", project_id=project_id, evidence=str(info.common_dir))
                return OwnershipResult(status="resolved", project_id=project_id, claims=(claim,))
            project_id = directory_project_id(path)
            claim = OwnershipClaim(rule="directory", project_id=project_id, evidence=str(path))
            return OwnershipResult(status="resolved", project_id=project_id, claims=(claim,))
        except OSError as exc:
            # Fail closed (spec 3.4 "cannot resolve → unknown"): a missing path, or any
            # OSError from git_info()'s/directory_project_id()'s now-strict .resolve()
            # calls, lands here. A visible resolution_error claim, not a crash — this
            # result still flows through resolve_hints()/_accumulate_inventory as an
            # ordinary "unknown" ownership outcome.
            return OwnershipResult(
                status="unknown", project_id=None,
                claims=(OwnershipClaim(rule="resolution_error", project_id=None, evidence=str(exc)),),
            )

    def for_repo_identity(self, repo_identity: str) -> OwnershipResult:
        # repo_identity is "repo-local:<hash>" (ownership.identity). A git-error, malformed
        # or unknown identity never resolves: fail closed to unknown with a visible
        # resolution_error claim.
        try:
            project_id = project_id_for_identity(repo_identity)
        except InvalidRepoIdentity as exc:
            return OwnershipResult(
                status="unknown", project_id=None,
                claims=(OwnershipClaim(rule="resolution_error", project_id=None, evidence=str(exc)),),
            )
        claim = OwnershipClaim(rule="repo_identity", project_id=project_id, evidence=repo_identity)
        return OwnershipResult(status="resolved", project_id=project_id, claims=(claim,))

    def resolve_hints(self, hints: Sequence[OwnershipHint]) -> OwnershipResult | None:
        if not hints:
            return None
        claims: list[OwnershipClaim] = []
        for hint in hints:
            if hint.kind == "claude_slug":
                claims.extend(self.for_claude_slug(hint.value).claims)
            elif hint.kind == "path":
                claims.extend(self.for_path(Path(hint.value)).claims)
            elif hint.kind == "repo_identity":
                claims.extend(self.for_repo_identity(hint.value).claims)
        return self.merge(claims)

    def merge(self, claims: Sequence[OwnershipClaim]) -> OwnershipResult:
        # Precedence (spec 3.4 "cannot resolve → unknown"): a "resolution_error" claim means
        # some evidence couldn't even be gathered — the claims that DID resolve are not
        # trustworthy enough to let that error be silently outvoted (that was exactly the
        # fail-open bug: an alias or another matching directory would win over a sibling
        # directory whose identity couldn't be confirmed). resolution_error -> unknown
        # takes precedence over EVERYTHING else, including a would-be conflict among the
        # OTHER claims: "two different ids disagree" and "one id might be wrong because a
        # sibling couldn't be checked" both already map to the SAME effective policy
        # (PolicyResolver's ownership_cap applies manual-only for both unknown and
        # conflict), so collapsing to unknown instead of conflict when resolution_error is
        # present loses no actionable signal — it's simply the more conservative of two
        # equally-capped outcomes, and keeps the rule a single, simple precedence check
        # instead of a 2D table of (error present?) x (ids agree/conflict?).
        if any(c.rule == "resolution_error" for c in claims):
            return OwnershipResult(status="unknown", project_id=None, claims=tuple(claims))
        project_ids = {c.project_id for c in claims if c.project_id is not None}
        if not project_ids:
            return OwnershipResult(status="unknown", project_id=None, claims=tuple(claims))
        if len(project_ids) > 1:
            return OwnershipResult(status="conflict", project_id=None, claims=tuple(claims))
        (project_id,) = project_ids
        return OwnershipResult(status="resolved", project_id=project_id, claims=tuple(claims))

    def session_context(self, cwd: Path) -> SessionContext:
        try:
            # Canonicalize cwd ONCE (strict, inside _self_and_ancestor_dirs) and derive
            # BOTH project ids and slug strings from that SAME verified list — the alias
            # phase does not re-resolve. The previous version built `context` inside this
            # try block but then called ancestor_slugs(cwd) OUTSIDE it for the alias
            # lookup, which re-resolves cwd non-strictly from scratch — a second,
            # unprotected resolution that could silently swallow a PermissionError and
            # still add an alias even though the (supposedly fail-closed) context was
            # otherwise untrustworthy. claude_slug() itself is pure (regex on a string, no
            # I/O), so computing it from each already-canonicalized `d` is free.
            dirs = _self_and_ancestor_dirs(cwd)
            project_ids = {directory_project_id(d) for d in dirs}
            for d in dirs:
                alias = self._overrides.claude_slug_aliases.get(claude_slug(d))
                if alias is not None:
                    project_ids.add(alias)
        except OSError as exc:
            # Fail closed, per spec 3.4 / 7.5 — see SessionContext's docstring. Deliberately
            # NOT a partial set: if cwd itself or ANY ancestor (including the alias lookup,
            # now inside this same boundary) can't be resolved, the whole context is
            # untrustworthy, not just the one broken link in the chain.
            return SessionContext(project_ids=frozenset(), trusted=False, error=str(exc))
        return SessionContext(project_ids=frozenset(project_ids), trusted=True, error=None)
