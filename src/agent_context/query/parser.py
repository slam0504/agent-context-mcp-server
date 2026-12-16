"""Split a free-text query into FTS phrases, LIKE fragments and coverage grams (pure, no DB access).

Fixed by Plan 3 Task 1 (the spec leaves the splitting rules open). Bump PARSER_VERSION when any rule changes.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

PARSER_VERSION = "p2"
MAX_QUERY_CHARS = 1000
MAX_FRAGMENTS = 16
MAX_COVERAGE_GRAMS = 64

_CJK_NAME_PREFIXES = ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH", "HIRAGANA", "KATAKANA", "HANGUL")


@dataclass(frozen=True)
class Fragment:
    text: str
    kind: Literal["cjk", "word"]
    route: Literal["fts", "like", "skipped"]


@dataclass(frozen=True)
class ParsedQuery:
    normalized: str
    fragments: tuple[Fragment, ...]
    fts_match: str | None
    like_patterns: tuple[str, ...]
    coverage_grams: tuple[str, ...]
    truncated: bool
    fragments_truncated: bool = False
    searchable_count: int = 0


@lru_cache(maxsize=4096)
def _is_cjk(ch: str) -> bool:
    # Han characters are str.isalnum(), so this must be decided before the "word" rule.
    return unicodedata.name(ch, "").startswith(_CJK_NAME_PREFIXES)


def _normalize(text: str) -> tuple[str, bool]:
    text = unicodedata.normalize("NFKC", text)
    # Whitespace controls (\n, \t, ...) are category Cc; turn them into separators before dropping C* so words don't fuse.
    text = "".join(" " if ch.isspace() else ch for ch in text)
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith("C"))
    text = " ".join(text.split())
    truncated = len(text) > MAX_QUERY_CHARS
    if truncated:
        text = text[:MAX_QUERY_CHARS].rstrip()
    return text, truncated


def _split(normalized: str) -> list[tuple[str, Literal["cjk", "word"]]]:
    pieces: list[tuple[str, Literal["cjk", "word"]]] = []
    current: list[str] = []
    kind: Literal["cjk", "word"] | None = None

    def flush() -> None:
        if current and kind is not None:
            pieces.append(("".join(current), kind))
        current.clear()

    for ch in normalized:
        if _is_cjk(ch):
            ch_kind: Literal["cjk", "word"] | None = "cjk"
        elif ch.isalnum() or ch == "_":
            ch_kind = "word"
        else:
            ch_kind = None
        if ch_kind != kind:
            flush()
            kind = ch_kind
        if ch_kind is not None:
            current.append(ch)
    flush()
    return pieces


def _route(text: str, kind: str, mode: str) -> Literal["fts", "like", "skipped"]:
    if len(text) >= 3:
        return "fts"
    if kind == "cjk" and mode == "manual":
        return "like"
    return "skipped"


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _grams(text: str) -> list[str]:
    text = text.casefold()
    if len(text) < 3:
        return [text]
    return [text[i : i + 3] for i in range(len(text) - 2)]


def _sample_grams(fragments: tuple[Fragment, ...]) -> tuple[str, ...]:
    per_fragment = [_grams(f.text) for f in fragments if f.route != "skipped"]
    taken: dict[str, None] = {}
    r = 0
    while len(taken) < MAX_COVERAGE_GRAMS and any(r < len(g) for g in per_fragment):
        for grams in per_fragment:
            if r < len(grams):
                taken.setdefault(grams[r], None)
                if len(taken) >= MAX_COVERAGE_GRAMS:
                    break
        r += 1
    return tuple(taken)


def parse_query(text: str, mode: Literal["auto", "manual"]) -> ParsedQuery:
    normalized, truncated = _normalize(text)
    seen: dict[tuple[str, str], None] = {}
    for piece in _split(normalized):
        seen.setdefault(piece, None)
    all_routed = [Fragment(text=t, kind=k, route=_route(t, k, mode)) for t, k in seen]
    searchable = [f for f in all_routed if f.route != "skipped"]
    fragments_truncated = len(searchable) > MAX_FRAGMENTS
    searchable_count = min(len(searchable), MAX_FRAGMENTS)
    skipped_budget = MAX_FRAGMENTS - searchable_count
    kept: list[Fragment] = []
    searchable_seen = 0
    skipped_seen = 0
    for f in all_routed:
        if f.route != "skipped":
            if searchable_seen < searchable_count:
                kept.append(f)
                searchable_seen += 1
        elif skipped_seen < skipped_budget:
            kept.append(f)
            skipped_seen += 1
    fragments = tuple(kept)
    fts = [f.text.replace('"', '""') for f in fragments if f.route == "fts"]
    return ParsedQuery(
        normalized=normalized,
        fragments=fragments,
        fts_match=" OR ".join(f'"{t}"' for t in fts) or None,
        like_patterns=tuple(_like_pattern(f.text) for f in fragments if f.route == "like"),
        coverage_grams=_sample_grams(fragments),
        truncated=truncated,
        fragments_truncated=fragments_truncated,
        searchable_count=searchable_count,
    )
