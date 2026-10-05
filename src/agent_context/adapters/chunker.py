"""Markdown chunking by ATX heading, independent of metadata/signals.py (spec 3.6)."""
from __future__ import annotations

import re
from dataclasses import dataclass

CHUNKER_VERSION = "v1"
# Shared with fingerprint.py (spec 3.7 item 2: "chunker 版本與設定") so ingest_fingerprint()
# reports the exact max_chars every adapter's chunk_markdown(...) call actually uses, rather
# than a second, independently-maintained copy of the literal 1500 drifting from this one.
DEFAULT_CHUNK_MAX_CHARS = 1500

_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.*))?$")
_FENCE_RE = re.compile(r"^(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading_path: tuple[str, ...]
    text: str
    start_line: int
    end_line: int


def _headings_with_level(body: str, body_start_line: int) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    for offset, line in enumerate(body.split("\n")):
        stripped = line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _ATX_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        text = (match.group(2) or "").strip()
        text = re.sub(r"\s+#+$", "", text).strip()
        headings.append((body_start_line + offset, level, text))
    return headings


def _split_segment(segment_lines: list[str], max_chars: int) -> list[tuple[int, int, str]]:
    parts: list[tuple[int, int, str]] = []
    buffer: list[str] = []
    buffer_start = 0
    idx = 0

    while idx < len(segment_lines):
        line = segment_lines[idx]

        if len(line) > max_chars:
            if buffer:
                parts.append((buffer_start, idx, "\n".join(buffer)))
                buffer = []
            for cut in range(0, len(line), max_chars):
                parts.append((idx, idx + 1, line[cut : cut + max_chars]))
            buffer_start = idx + 1
            idx += 1
            continue

        candidate = buffer + [line]
        if buffer and len("\n".join(candidate)) > max_chars:
            parts.append((buffer_start, idx, "\n".join(buffer)))
            buffer = [line]
            buffer_start = idx
        else:
            buffer = candidate
        idx += 1

    if buffer:
        parts.append((buffer_start, len(segment_lines), "\n".join(buffer)))

    return parts


def chunk_markdown(body: str, body_start_line: int, max_chars: int = DEFAULT_CHUNK_MAX_CHARS) -> tuple[Chunk, ...]:
    if not body.strip():
        return ()

    lines = body.split("\n")
    headings = _headings_with_level(body, body_start_line)
    heading_offsets = [(line_no - body_start_line, level, text) for line_no, level, text in headings]

    boundaries: list[tuple[int, tuple[str, ...]]] = []
    stack: list[str] = []
    if not heading_offsets or heading_offsets[0][0] > 0:
        boundaries.append((0, ()))
    for offset, level, text in heading_offsets:
        stack = stack[: level - 1]
        stack.append(text)
        boundaries.append((offset, tuple(stack)))

    segments: list[tuple[tuple[str, ...], int, int]] = []
    for i, (start_offset, heading_path) in enumerate(boundaries):
        end_offset = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(lines)
        segments.append((heading_path, start_offset, end_offset))

    chunks: list[Chunk] = []
    ordinal = 0
    for heading_path, start_offset, end_offset in segments:
        segment_lines = lines[start_offset:end_offset]
        for sub_start, sub_end, sub_text in _split_segment(segment_lines, max_chars):
            if not sub_text.strip():
                continue
            # Trailing "\n" is an artifact of "\n".join()-ing a trailing blank line from
            # body.split("\n") (e.g. a body ending in "\n"); it carries no content, so chunk
            # text always has trailing newlines stripped. Internal newlines are untouched.
            chunks.append(
                Chunk(
                    ordinal=ordinal,
                    heading_path=heading_path,
                    text=sub_text.rstrip("\n"),
                    start_line=body_start_line + start_offset + sub_start,
                    # sub_end is an exclusive (Python-slice-style) index into segment_lines,
                    # so the inclusive 1-based end line is one less.
                    end_line=body_start_line + start_offset + sub_end - 1,
                )
            )
            ordinal += 1

    return tuple(chunks)
