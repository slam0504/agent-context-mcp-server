"""Frontmatter detection, strict YAML parsing and data-quality issue capture (spec 2.3, 2.8)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import yaml

QualityKind = Literal["yaml_parse_error", "type_error", "enum_invalid", "duplicate_key", "ceiling_clamped", "unknown_policy_signal", "invalid_date"]


@dataclass(frozen=True)
class QualityIssue:
    field: str | None
    kind: QualityKind
    detail: str


@dataclass(frozen=True)
class Frontmatter:
    present: bool
    data: Mapping[str, Any]
    raw_lines: tuple[str, ...]
    start_line: int
    body: str
    body_start_line: int
    issues: tuple[QualityIssue, ...]


def normalize_text(text: str) -> str:
    if text.startswith("\ufeff"):  # UTF-8 BOM: the six ASCII source characters backslash,u,f,e,f,f (M10) -- never the literal U+FEFF glyph, so grep/diff show readable text here.
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate key: {key!r}")


class _StrictUniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping_no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise _DuplicateKeyError(str(key))
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_StrictUniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


def split_frontmatter(text: str) -> Frontmatter:
    text = normalize_text(text)
    lines = text.split("\n")

    if not lines or lines[0] != "---":
        return Frontmatter(
            present=False, data={}, raw_lines=(), start_line=0,
            body=text, body_start_line=1, issues=(),
        )

    closing_index = None
    for i in range(1, len(lines)):
        if lines[i] == "---":
            closing_index = i
            break

    if closing_index is None:
        return Frontmatter(
            present=False, data={}, raw_lines=(), start_line=0,
            body=text, body_start_line=1, issues=(),
        )

    raw_lines = tuple(lines[1:closing_index])
    raw_text = "\n".join(raw_lines)
    issues: list[QualityIssue] = []
    data: Any = {}

    try:
        # YAML block literals (`description: |`) need a trailing newline to terminate
        # correctly; raw_lines was joined without one (the real closing "---" line was
        # dropped), which silently ate the literal block's final "\n".
        loaded = yaml.load(raw_text + "\n", Loader=_StrictUniqueKeyLoader)
    except _DuplicateKeyError as exc:
        issues.append(QualityIssue(field=exc.key, kind="duplicate_key", detail=str(exc)))
        loaded = {}
    except yaml.YAMLError as exc:
        issues.append(QualityIssue(field=None, kind="yaml_parse_error", detail=str(exc)))
        loaded = {}

    if loaded is None:
        loaded = {}
    if not isinstance(loaded, Mapping):
        issues.append(
            QualityIssue(
                field=None, kind="type_error",
                detail=f"frontmatter is {type(loaded).__name__}, not a mapping",
            )
        )
        loaded = {}

    data = loaded

    body = "\n".join(lines[closing_index + 1 :])
    start_line = 2
    body_start_line = closing_index + 2

    return Frontmatter(
        present=True, data=data, raw_lines=raw_lines, start_line=start_line,
        body=body, body_start_line=body_start_line, issues=tuple(issues),
    )


def field_line_span(fm: Frontmatter, key: str) -> tuple[int, int] | None:
    if not fm.present or not fm.raw_lines:
        return None
    raw_text = "\n".join(fm.raw_lines)
    try:
        node = yaml.compose(raw_text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return None
    if node is None or not isinstance(node, yaml.MappingNode):
        return None
    for key_node, value_node in node.value:
        if key_node.value != key:
            continue
        start = min(key_node.start_mark.line, value_node.start_mark.line)
        end_line = value_node.end_mark.line
        if value_node.end_mark.column == 0 and end_line > start:
            end_line -= 1
        end = max(key_node.end_mark.line, end_line)
        return (fm.start_line + start, fm.start_line + end)
    return None
