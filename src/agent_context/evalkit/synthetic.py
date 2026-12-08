"""Isolated synthetic evaluation environment builder (Plan 5 M5 / C6)."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent_context.config.loader import load_config
from agent_context.config.models import AppConfig
from agent_context.evalkit.cases import load_cases
from agent_context.evalkit.freeze import CONFIG_FILES
from agent_context.ownership.slug import canonical_path
from agent_context.query.snapshot import read_snapshot
from agent_context.store import sync

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SYNTHETIC_DIR = _REPO_ROOT / "eval" / "synthetic"
_REPO_CONFIG_DIR = _REPO_ROOT / "config"
_SYNTHETIC_ROOT_ID = "synthetic-approved"


@dataclass(frozen=True)
class SyntheticEnv:
    """Self-contained synthetic evaluation workspace built under an isolated root."""

    root: Path
    config: AppConfig
    config_dir: Path
    local_config_path: Path
    cases_path: Path
    state_dir: Path
    corpus_dir: Path


def _write_local_config(local_config_path: Path, corpus_dir: Path, state_dir: Path) -> None:
    payload = {
        "roots": [
            {
                "source_root_id": _SYNTHETIC_ROOT_ID,
                "kind": "approved_memory",
                "path": str(corpus_dir),
                "canonical": True,
                "required": True,
            }
        ],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {
            "lock_wait_seconds": 10,
            "stale_seconds": 60,
            "guard_wait_ms": 50,
            "spawn_timeout_seconds": 5,
            "safety_margin_seconds": 30,
        },
        "auto_hint": {
            "mode": "off",
            "log_prompt_text": False,
        },
        "state_dir": str(state_dir),
        "db_path": str(state_dir / "index.db"),
    }
    local_config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _indexed_canonical_paths(db_path: Path) -> dict[str, str]:
    with read_snapshot(db_path) as (conn, _):
        rows = conn.execute(
            "SELECT relative_path, canonical_path FROM documents "
            "WHERE source_root_id = ? AND canonical_path IS NOT NULL",
            (_SYNTHETIC_ROOT_ID,),
        ).fetchall()
    return {relative: canonical for relative, canonical in rows}


def _resolve_ref(value: str, rel_to_canonical: dict[str, str], case_id: str) -> str:
    if value.startswith("/"):
        return value
    rel = value.removeprefix("corpus/")
    if rel in rel_to_canonical:
        return rel_to_canonical[rel]
    raise ValueError(f"synthetic case {case_id!r} references unknown corpus path {value!r}")


def _materialize_cases(source_cases: Path, target_cases: Path, rel_to_canonical: dict[str, str]) -> None:
    raw = yaml.safe_load(source_cases.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("cases"), list):
        raise ValueError(f"invalid synthetic cases file: {source_cases}")

    resolved_cases: list[dict[str, Any]] = []
    for entry in raw["cases"]:
        case = dict(entry)
        case_id = str(case.get("id", ""))
        for field_name in ("expected_paths", "must_not_return_paths", "must_not_inject_paths"):
            if field_name in case and case[field_name] is not None:
                case[field_name] = [_resolve_ref(v, rel_to_canonical, case_id) for v in case[field_name]]
        if "rank_constraints" in case and case["rank_constraints"] is not None:
            case["rank_constraints"] = [
                {
                    "before": _resolve_ref(item["before"], rel_to_canonical, case_id),
                    "after": _resolve_ref(item["after"], rel_to_canonical, case_id),
                }
                for item in case["rank_constraints"]
            ]
        resolved_cases.append(case)

    target_cases.write_text(
        yaml.safe_dump({"cases": resolved_cases}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    load_cases(target_cases)


def build_synthetic_env(root: Path) -> SyntheticEnv:
    """Copy synthetic corpus and repo configs into `root`, rebuild an isolated index, and resolve cases.yaml."""
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    resolved_root = canonical_path(root_path, strict=True)

    corpus_dir = resolved_root / "corpus"
    config_dir = resolved_root / "config"
    state_dir = resolved_root / "state"
    local_config_path = resolved_root / "sources.local.yaml"
    cases_path = resolved_root / "cases.yaml"

    shutil.copytree(_SYNTHETIC_DIR / "corpus", corpus_dir, dirs_exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    for filename in CONFIG_FILES:
        shutil.copyfile(_REPO_CONFIG_DIR / filename, config_dir / filename)
    state_dir.mkdir(parents=True, exist_ok=True)

    _write_local_config(local_config_path, corpus_dir, state_dir)
    config = load_config(config_dir, local_config_path)
    result = sync.rebuild(config)
    if result.outcome != "succeeded":
        raise RuntimeError(f"synthetic index rebuild did not succeed: {result}")

    rel_to_canonical = _indexed_canonical_paths(config.local.db_path)
    _materialize_cases(_SYNTHETIC_DIR / "cases.yaml", cases_path, rel_to_canonical)

    return SyntheticEnv(
        root=resolved_root,
        config=config,
        config_dir=config_dir,
        local_config_path=local_config_path,
        cases_path=cases_path,
        state_dir=state_dir,
        corpus_dir=corpus_dir,
    )
