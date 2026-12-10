from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from agent_context.evalkit.cases import load_cases


def _write(path: Path, cases: list[dict]) -> Path:
    path.write_text(yaml.safe_dump({"cases": cases}), encoding="utf-8")
    return path


def _case(**over) -> dict:
    base = {"id": "c1", "partition": "calibration", "prompt": "p", "baseline_terms": ["x"]}
    base.update(over)
    return base


def test_loads_a_valid_draft_case(tmp_path):
    path = _write(tmp_path / "c.yaml", [_case(cwd="/tmp", mode="manual", expected_paths=["/a"], must_not_inject_paths=["/b"])])
    (case,) = load_cases(path)
    assert case.id == "c1" and case.expected_paths == ["/a"] and case.must_not_inject_paths == ["/b"] and case.project_context is None


def test_cases_reject_unknown_fields_duplicate_ids_and_missing_baseline_terms(tmp_path):
    with pytest.raises(ValueError, match="unknown fields"):
        load_cases(_write(tmp_path / "a.yaml", [_case(surprise=1)]))
    with pytest.raises(ValueError, match="duplicate case id"):
        load_cases(_write(tmp_path / "b.yaml", [_case(), _case()]))
    missing = _case()
    del missing["baseline_terms"]
    with pytest.raises(ValueError, match="baseline_terms"):
        load_cases(_write(tmp_path / "c.yaml", [missing]))
    with pytest.raises(ValueError, match="partition"):
        load_cases(_write(tmp_path / "d.yaml", [_case(partition="train")]))
    with pytest.raises(ValueError, match="baseline_terms"):
        load_cases(_write(tmp_path / "e.yaml", [_case(baseline_terms=[])]))
