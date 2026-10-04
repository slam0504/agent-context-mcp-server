"""The four metadata dimensions (spec 2.2) and the most_restrictive() comparator (spec 2.6)."""
from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any


class Authority(StrEnum):
    APPROVED = "approved"
    AUTO_MEMORY = "auto-memory"
    ARTIFACT = "artifact"
    UNKNOWN = "unknown"


AUTHORITY_TRUST: dict[Authority, int] = {
    Authority.APPROVED: 3,
    Authority.AUTO_MEMORY: 2,
    Authority.ARTIFACT: 1,
    Authority.UNKNOWN: 0,
}


def least_trusted(a: Authority, b: Authority) -> Authority:
    return a if AUTHORITY_TRUST[a] <= AUTHORITY_TRUST[b] else b


class Lifecycle(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    SUPERSEDED = "superseded"
    UNKNOWN = "unknown"


class Scope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"


class RetrievalPolicy(StrEnum):
    AUTO_BODY = "auto-body"
    AUTO_HINT = "auto-hint"
    MANUAL_ONLY = "manual-only"
    EXCLUDED = "excluded"


RESTRICTIVENESS: dict[RetrievalPolicy, int] = {
    RetrievalPolicy.AUTO_BODY: 0,
    RetrievalPolicy.AUTO_HINT: 1,
    RetrievalPolicy.MANUAL_ONLY: 2,
    RetrievalPolicy.EXCLUDED: 3,
}


def most_restrictive(*policies: RetrievalPolicy | None) -> RetrievalPolicy:
    present = [p for p in policies if p is not None]
    if not present:
        raise ValueError("most_restrictive() requires at least one non-None policy")
    return max(present, key=lambda p: RESTRICTIVENESS[p])


class MetadataLayer(StrEnum):
    FRONTMATTER = "frontmatter"
    OVERRIDE = "override"
    ADAPTER_RULE = "adapter_rule"


def classify_enum_value(
    raw: Any, enum_cls: type, aliases: Mapping[str, Any] | None = None
) -> tuple[Any | None, str | None]:
    """Shared classification rule for a frontmatter-or-override enum-valued field (spec
    2.5, 2.8). Used by BOTH `PolicyResolver` (`_resolve_dimension` / `_frontmatter_lifecycle`,
    Task 6) and `inventory._classify_field` (Task 11) so the two layers can never
    independently disagree about whether a bad raw value is "the wrong type entirely" vs
    "the right type but not a valid enum member" for the same field — before this helper
    existed, `_frontmatter_lifecycle()` did `str(raw)` unconditionally (never checking
    `isinstance(raw, str)` first) while inventory's own check DID check the type first, so
    e.g. `lifecycle: [active]` produced `type_error` from one layer and `enum_invalid` from
    the other for the same document.

    `aliases` maps a lowercased/stripped string to either an enum member or another string
    to retry classification with — used by "lifecycle": `{"deprecated": Lifecycle.SUPERSEDED}`
    (a synonym that is not itself a `Lifecycle` member).

    Returns `(parsed_value, None)` when `raw` is already an `enum_cls` instance or a
    matching string; `(None, "type_error")` when `raw` is neither a `str` nor an `enum_cls`
    instance (e.g. a list, dict, int); `(None, "enum_invalid")` when `raw` is a string that
    does not match any enum member after alias substitution.
    """
    if isinstance(raw, enum_cls):
        return raw, None
    if not isinstance(raw, str):
        return None, "type_error"
    text = raw.strip().lower()
    if aliases and text in aliases:
        aliased = aliases[text]
        if isinstance(aliased, enum_cls):
            return aliased, None
        text = aliased
    try:
        return enum_cls(text), None
    except ValueError:
        return None, "enum_invalid"
