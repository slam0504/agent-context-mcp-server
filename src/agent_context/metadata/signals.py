"""Derived signals: version-pinned deterministic rules over frontmatter and body text (spec 2.7)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from agent_context.metadata.frontmatter import Frontmatter, field_line_span

SignalEffect = Literal["policy", "rank", "quality"]

STALE_MARKER = "【已失效】"

_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.*))?$")
_FENCE_RE = re.compile(r"^(```|~~~)")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s", re.MULTILINE)
_LIFECYCLE_WORDS = ("已完成", "deprecated", "superseded")


@dataclass(frozen=True)
class Evidence:
    start_line: int
    end_line: int
    matched_text: str


@dataclass(frozen=True)
class DerivedSignal:
    signal: str
    value: str
    rule_version: str
    effect: SignalEffect
    evidence: Evidence | None


def atx_headings(body: str, body_start_line: int) -> list[tuple[int, str]]:
    headings: list[tuple[int, str]] = []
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
        text = (match.group(2) or "").strip()
        text = re.sub(r"\s+#+$", "", text).strip()
        headings.append((body_start_line + offset, text))
    return headings


def explicit_stale_marker_v1(fm: Frontmatter) -> DerivedSignal | None:
    for field in ("description", "name"):
        value = fm.data.get(field)
        if isinstance(value, str) and STALE_MARKER in value:
            span = field_line_span(fm, field) or (fm.start_line, fm.start_line)
            return DerivedSignal(
                signal="explicit_stale_marker", value="true", rule_version="v1",
                effect="policy",
                evidence=Evidence(start_line=span[0], end_line=span[1], matched_text=STALE_MARKER),
            )
    for line_no, heading_text in atx_headings(fm.body, fm.body_start_line):
        if STALE_MARKER in heading_text:
            return DerivedSignal(
                signal="explicit_stale_marker", value="true", rule_version="v1",
                effect="policy",
                evidence=Evidence(start_line=line_no, end_line=line_no, matched_text=STALE_MARKER),
            )
    return None


def checkbox_progress_v1(body: str) -> DerivedSignal | None:
    matches = _CHECKBOX_RE.findall(body)
    if not matches:
        return None
    total = len(matches)
    checked = sum(1 for m in matches if m.lower() == "x")
    return DerivedSignal(
        signal="checkbox_progress", value=f"{checked}/{total}", rule_version="v1",
        effect="rank", evidence=None,
    )


def lifecycle_words_v1(body: str) -> DerivedSignal | None:
    lowered = body.lower()
    for word in _LIFECYCLE_WORDS:
        if word.lower() in lowered:
            return DerivedSignal(
                signal="lifecycle_words", value=word, rule_version="v1",
                effect="quality", evidence=None,
            )
    return None
