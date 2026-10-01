"""approved_memory, review_memory and claude_auto_memory adapters (spec 3.5)."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import DerivedSignal, atx_headings, explicit_stale_marker_v1, lifecycle_words_v1
from agent_context.ownership.resolver import OwnershipHint


def _enumerate_with_policy(ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
    assert ctx.root is not None
    for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
        stat = path.stat()
        relative = path.relative_to(root_path).as_posix()
        yield SourceFile(
            source_root_id=ctx.root.source_root_id, relative_path=relative,
            canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
        )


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


def _common_signals(fm: Frontmatter) -> tuple[DerivedSignal, ...]:
    signals = []
    stale = explicit_stale_marker_v1(fm)
    if stale is not None:
        signals.append(stale)
    lifecycle_words = lifecycle_words_v1(fm.body)
    if lifecycle_words is not None:
        signals.append(lifecycle_words)
    return tuple(signals)


def _doc_timestamp(fm: Frontmatter) -> tuple[str | None, str | None]:
    verified_on = fm.data.get("verified_on")
    if verified_on is None:
        return None, None
    return str(verified_on), "frontmatter.verified_on"


class ApprovedMemoryAdapter:
    kind = "approved_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class ReviewMemoryAdapter:
    kind = "review_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class ClaudeAutoMemoryAdapter:
    kind = "claude_auto_memory"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = _title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)

        slug = snap.file.relative_path.split("/", 1)[0]
        ownership_hints = (OwnershipHint(kind="claude_slug", value=slug, evidence=snap.file.relative_path),)

        memory_type = None
        metadata_field = fm.data.get("metadata")
        if isinstance(metadata_field, dict):
            raw_type = metadata_field.get("type")
            if isinstance(raw_type, str):
                memory_type = raw_type
        if memory_type is None:
            raw_type = fm.data.get("type")
            if isinstance(raw_type, str):
                memory_type = raw_type

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=_common_signals(fm), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=memory_type,
        )
