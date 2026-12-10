"""Evaluation case file: loading and validation (spec 8.5; field notes in eval/schema/cases.schema.md).

One loader serves both the author's draft (paths) and the frozen file (content groups), so a
frozen file can be re-read with the same validation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PARTITIONS = ("calibration", "holdout")
MODES = ("auto", "manual")
_LIST_FIELDS = (
    "expected_paths", "must_not_return_paths", "must_not_inject_paths", "expected_content_groups",
    "must_not_return", "must_not_inject", "rank_constraints", "baseline_terms",
)
_KNOWN_FIELDS = frozenset({"id", "partition", "prompt", "cwd", "mode", "project_context", *_LIST_FIELDS})


@dataclass(frozen=True)
class Case:
    id: str
    partition: str
    prompt: str
    baseline_terms: list[str]
    cwd: str | None = None
    mode: str = "manual"
    expected_paths: list[str] = field(default_factory=list)
    must_not_return_paths: list[str] = field(default_factory=list)
    must_not_inject_paths: list[str] = field(default_factory=list)
    expected_content_groups: list[str] = field(default_factory=list)
    must_not_return: list[str] = field(default_factory=list)
    must_not_inject: list[str] = field(default_factory=list)
    # Each item is {"before": <path or content group>, "after": <path or content group>}.
    rank_constraints: list[dict[str, str]] = field(default_factory=list)
    project_context: dict[str, Any] | None = None


def load_cases(path: Path) -> list[Case]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("cases file must be a mapping with a 'cases' list")
    cases: list[Case] = []
    seen: set[str] = set()
    for index, raw in enumerate(data["cases"]):
        if not isinstance(raw, dict):
            raise ValueError(f"cases[{index}] must be a mapping")
        label = f"cases[{index}]"
        unknown = sorted(set(raw) - _KNOWN_FIELDS)
        if unknown:
            raise ValueError(f"{label}: unknown fields {unknown}")
        for required in ("id", "partition", "prompt", "baseline_terms"):
            if required not in raw:
                raise ValueError(f"{label}: missing {required}")
        case_id = raw["id"]
        if not isinstance(case_id, str) or not case_id:
            raise ValueError(f"{label}: id must be a non-empty string")
        if case_id in seen:
            raise ValueError(f"duplicate case id {case_id!r}")
        seen.add(case_id)
        if raw["partition"] not in PARTITIONS:
            raise ValueError(f"{case_id}: partition must be one of {PARTITIONS}")
        if not isinstance(raw["prompt"], str) or not raw["prompt"]:
            raise ValueError(f"{case_id}: prompt must be a non-empty string")
        if raw.get("mode", "manual") not in MODES:
            raise ValueError(f"{case_id}: mode must be one of {MODES}")
        if raw.get("cwd") is not None and not isinstance(raw["cwd"], str):
            raise ValueError(f"{case_id}: cwd must be a string")
        for name in _LIST_FIELDS:
            value = raw.get(name, [])
            if not isinstance(value, list):
                raise ValueError(f"{case_id}: {name} must be a list")
            if name == "rank_constraints":
                if not all(isinstance(i, dict) and set(i) == {"before", "after"} for i in value):
                    raise ValueError(f"{case_id}: rank_constraints items need exactly 'before' and 'after'")
            elif not all(isinstance(i, str) for i in value):
                raise ValueError(f"{case_id}: {name} must be a list of strings")
        if not raw["baseline_terms"]:
            raise ValueError(f"{case_id}: baseline_terms must not be empty")
        context = raw.get("project_context")
        if context is not None and not (isinstance(context, dict) and set(context) == {"source", "project_ids", "trusted"}):
            raise ValueError(f"{case_id}: project_context needs source, project_ids and trusted")
        cases.append(Case(**raw))
    return cases
