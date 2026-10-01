"""Codex adapters: plain-text-header rollout summaries and the single raw_memories.md file (spec 3.5)."""
from __future__ import annotations

import re
import stat
from collections.abc import Iterator
from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, SourceSnapshot, safe_walk
from agent_context.adapters.chunker import chunk_markdown
from agent_context.metadata.frontmatter import Frontmatter, normalize_text
from agent_context.metadata.resolver import MetadataCandidates
from agent_context.metadata.signals import atx_headings, explicit_stale_marker_v1, lifecycle_words_v1
from agent_context.ownership.resolver import OwnershipHint

_HEADER_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s?(.*)$")
_FILENAME_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _parse_plain_header(text: str) -> tuple[dict[str, str], str, int]:
    lines = text.split("\n")
    header: dict[str, str] = {}
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            idx += 1
            break
        match = _HEADER_LINE_RE.match(line)
        if not match:
            break
        header[match.group(1)] = match.group(2).strip()
        idx += 1
    body = "\n".join(lines[idx:])
    return header, body, idx + 1


def _title_and_summary_from_body(fm: Frontmatter) -> tuple[str | None, str | None]:
    heading_lines = atx_headings(fm.body, fm.body_start_line)
    title = None
    for _, heading_text in heading_lines:
        if heading_text.strip():
            title = heading_text.strip()
            break
    summary = None
    heading_line_numbers = {line_no for line_no, _ in heading_lines}
    for offset, line in enumerate(fm.body.splitlines()):
        line_no = fm.body_start_line + offset
        if line_no in heading_line_numbers:
            continue
        if line.strip():
            summary = line.strip()[:200]
            break
    return title, summary


class CodexRolloutSummariesAdapter:
    kind = "codex_rollout_summaries"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.root is not None
        for path in safe_walk(root_path, ctx.policy.include_globs, ctx.policy.exclude_globs):
            stat = path.stat()
            relative = path.relative_to(root_path).as_posix()
            yield SourceFile(
                source_root_id=ctx.root.source_root_id, relative_path=relative,
                canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
            )

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        text = normalize_text(snap.data.decode("utf-8"))
        header, body, body_start_line = _parse_plain_header(text)
        fm = Frontmatter(present=False, data={}, raw_lines=(), start_line=0, body=body, body_start_line=body_start_line, issues=())
        title, summary = _title_and_summary_from_body(fm)

        doc_timestamp = header.get("updated_at") or None
        doc_timestamp_source = "header.updated_at" if doc_timestamp else None
        if doc_timestamp is None:
            match = _FILENAME_DATE_RE.search(snap.file.relative_path)
            if match:
                doc_timestamp, doc_timestamp_source = match.group(1), "filename"

        signals = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        header_cwd = header.get("cwd")
        ownership_hints = (OwnershipHint(kind="path", value=header_cwd, evidence="header cwd"),) if header_cwd else ()

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=ownership_hints,
            signals=tuple(signals), doc_timestamp=doc_timestamp, doc_timestamp_source=doc_timestamp_source,
            memory_type=None,
        )


class CodexRawMemoriesAdapter:
    kind = "codex_raw_memories"
    version = "v1"

    def enumerate(self, ctx: AdapterContext, root_path: Path) -> Iterator[SourceFile]:
        assert ctx.root is not None
        # root_path.is_file() is deliberately NOT used: on Python 3.14 it catches OSError
        # internally and returns False, so a PermissionError while stat'ing root_path would
        # silently yield zero files with no error instead of surfacing as an
        # enumeration_error. .stat() (follows symlinks, same as is_file()'s semantics) is
        # called directly instead; FileNotFoundError means "nothing to enumerate" (the
        # normal case when root_path isn't configured/created yet), any other OSError
        # propagates to the caller as a whole-source enumeration failure.
        try:
            st = root_path.stat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        yield SourceFile(
            source_root_id=ctx.root.source_root_id, relative_path=root_path.name,
            canonical_path=root_path, size=st.st_size, mtime_ns=st.st_mtime_ns,
        )

    def parse(self, snap: SourceSnapshot, ctx: AdapterContext) -> ParsedDocument:
        text = normalize_text(snap.data.decode("utf-8"))
        fm = Frontmatter(present=False, data={}, raw_lines=(), start_line=0, body=text, body_start_line=1, issues=())
        title, summary = _title_and_summary_from_body(fm)

        signals = []
        for signal in (explicit_stale_marker_v1(fm), lifecycle_words_v1(fm.body)):
            if signal is not None:
                signals.append(signal)

        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=title, summary=summary,
            chunks=chunk_markdown(fm.body, fm.body_start_line),
            candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=tuple(signals), doc_timestamp=None, doc_timestamp_source=None, memory_type=None,
        )
