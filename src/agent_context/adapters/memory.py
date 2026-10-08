"""approved_memory, review_memory and claude_auto_memory adapters (spec 3.5)."""
from __future__ import annotations

import datetime
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, enumerate_source_files, title_and_summary
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import DerivedSignal, explicit_stale_marker_v1, lifecycle_words_v1
from agent_context.ownership.resolver import OwnershipHint


def _enumerate_with_policy(ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
    assert ctx.root is not None
    yield from enumerate_source_files(root_path, ctx.root.source_root_id, ctx.policy.include_globs, ctx.policy.exclude_globs)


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
    # F8 (codex C4): verified_on only becomes doc_timestamp when it is an actual date — a
    # YAML datetime.date, or a str that date.fromisoformat() accepts. Any other value
    # (a list, int, non-ISO string, ...) used to pass straight through str(verified_on)
    # unconditionally, producing garbage like "[datetime.date(2026, 10, 2)]" for
    # `verified_on: [2026-10-02]`; inventory already counts those as invalid separately.
    verified_on = fm.data.get("verified_on")
    if isinstance(verified_on, datetime.date):
        return str(verified_on), "frontmatter.verified_on"
    if isinstance(verified_on, str):
        try:
            datetime.date.fromisoformat(verified_on)
        except ValueError:
            return None, None
        return verified_on, "frontmatter.verified_on"
    return None, None


class ApprovedMemoryAdapter:
    kind = "approved_memory"
    version = "v1"
    emits_path_hints = False

    def claude_slug_for(self, relative_path: str) -> str | None:
        return None

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = title_and_summary(fm)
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
    emits_path_hints = False

    def claude_slug_for(self, relative_path: str) -> str | None:
        return None

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = title_and_summary(fm)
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
    emits_path_hints = False

    def claude_slug_for(self, relative_path: str) -> str | None:
        return relative_path.split("/", 1)[0]

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        yield from _enumerate_with_policy(ctx, root_path)

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        fm = split_frontmatter(snap.data.decode("utf-8"))
        title, summary = title_and_summary(fm)
        doc_timestamp, doc_timestamp_source = _doc_timestamp(fm)

        slug = self.claude_slug_for(snap.file.relative_path)
        ownership_hints = (
            (OwnershipHint(kind="claude_slug", value=slug, evidence=snap.file.relative_path),) if slug is not None else ()
        )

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
