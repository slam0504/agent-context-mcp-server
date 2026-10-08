"""superpowers_docs and remember_notes: discovered per-repo artifact adapters (spec 3.5)."""
from __future__ import annotations

import errno
import re
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import (
    AdapterContext,
    ParsedDocument,
    SourceFile,
    SourceSnapshot,
    enumerate_prefix_files_via_fd,
    literal_glob_prefix,
    title_and_summary,
)
from agent_context.adapters.chunker import chunk_markdown
from agent_context.adapters.discovery import repo_source_root_id
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import (
    DerivedSignal,
    atx_headings,
    checkbox_progress_v1,
    explicit_stale_marker_v1,
    lifecycle_words_v1,
)
from agent_context.ownership.resolver import OwnershipHint

_FILENAME_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_HEADING_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _doc_timestamp_from_filename(relative_path: str) -> tuple[str | None, str | None]:
    filename = relative_path.rsplit("/", 1)[-1]
    match = _FILENAME_DATE_RE.match(filename)
    if match:
        return match.group(1), "filename"
    return None, None


def _doc_timestamp_with_heading_fallback(fm: Frontmatter, relative_path: str) -> tuple[str | None, str | None]:
    timestamp, source = _doc_timestamp_from_filename(relative_path)
    if timestamp is not None:
        return timestamp, source
    for _, heading_text in atx_headings(fm.body, fm.body_start_line):
        match = _HEADING_DATE_RE.search(heading_text)
        if match:
            return match.group(1), "heading"
    return None, None


def _enumerate_repo_files(ctx: AdapterContext, root_path: Path, source_root_id: str) -> Iterator[SourceFile]:
    # F2: a discovered repo's checkout is walked ONLY under each include glob's literal
    # directory prefix (e.g. "docs/superpowers/plans", ".remember") — never the whole
    # checkout (.git/, node_modules/, build output, etc). R3 (wave 3): the walk itself is
    # entirely fd-based (enumerate_prefix_files_via_fd) — see its own docstring and
    # _open_dir_fd_chain's for the TOCTOU this closes versus wave 2's path-based design.
    if ctx.repo is None or ctx.repo.status != "ok" or ctx.repo.main_checkout is None:
        return
    # Checked BEFORE the per-prefix loop and deliberately uncaught here: a missing/
    # unreadable checkout root must raise (whole-source failure), never be absorbed into
    # the "missing prefix directory" skip below just because the checkout itself vanished.
    root_path.lstat()
    # Wave 4 W3: the walk is bounded to the include globs' literal prefixes and NOTHING
    # else. No include globs means an empty whitelist -- zero files -- never a fallback to
    # the "" prefix (the whole checkout, .git/ included, with no include filter at all);
    # and a glob with no literal prefix is refused here as an enumeration failure, not
    # walked from the checkout root. Config load rejects both for discovered kinds; this
    # keeps the adapter safe for a policy that did not come through the loader.
    prefixes = sorted({literal_glob_prefix(pattern) for pattern in ctx.policy.include_globs})
    if "" in prefixes:
        raise OSError(errno.EINVAL, "include glob without a literal directory prefix; refusing to walk the whole checkout")
    # Wave 2 item 2: overlapping literal prefixes (one a subdirectory of another) must not
    # yield the same repo-relative file twice.
    seen_relative_paths: set[str] = set()
    for prefix in prefixes:
        for source_file in enumerate_prefix_files_via_fd(
            root_path, prefix, source_root_id, ctx.policy.include_globs, ctx.policy.exclude_globs,
        ):
            if source_file.relative_path in seen_relative_paths:
                continue
            seen_relative_paths.add(source_file.relative_path)
            yield source_file


class SuperpowersDocsAdapter:
    kind = "superpowers_docs"
    version = "v1"
    emits_path_hints = False

    def claude_slug_for(self, relative_path: str) -> str | None:
        return None

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, repo_source_root_id(self.kind, ctx.repo.repo_identity))

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp_from_filename(snap.file.relative_path)

        signals: list[DerivedSignal] = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body), checkbox_progress_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        ownership_hints = (OwnershipHint(kind="repo_identity", value=ctx.repo.repo_identity, evidence=ctx.repo.repo_identity),)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class RememberNotesAdapter:
    kind = "remember_notes"
    version = "v1"
    emits_path_hints = False

    def claude_slug_for(self, relative_path: str) -> str | None:
        return None

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, repo_source_root_id(self.kind, ctx.repo.repo_identity))

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp_with_heading_fallback(fm, snap.file.relative_path)

        signals: list[DerivedSignal] = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        ownership_hints = (OwnershipHint(kind="repo_identity", value=ctx.repo.repo_identity, evidence=ctx.repo.repo_identity),)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )
