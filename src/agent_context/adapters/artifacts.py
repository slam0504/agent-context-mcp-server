"""superpowers_docs and remember_notes: discovered per-repo artifact adapters (spec 3.5)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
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


def _title_and_summary(fm: Frontmatter) -> tuple[str | None, str | None]:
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
    if ctx.repo is None or ctx.repo.status != "ok" or ctx.repo.main_checkout is None:
        return
    for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
        stat = path.stat()
        relative = path.relative_to(root_path).as_posix()
        yield SourceFile(
            source_root_id=source_root_id, relative_path=relative,
            canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
        )


class SuperpowersDocsAdapter:
    kind = "superpowers_docs"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, f"superpowers_docs:{ctx.repo.repo_identity}")

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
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

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.repo is not None
        yield from _enumerate_repo_files(ctx, root_path, f"remember_notes:{ctx.repo.repo_identity}")

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        assert ctx.repo is not None
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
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
