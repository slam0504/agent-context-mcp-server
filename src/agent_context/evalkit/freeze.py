"""Freeze an evaluation dataset: raw bytes, an index snapshot, the evaluation settings and the
cases, as separate layers under one new directory (Plan 3 Task 10).

The index is copied from one read snapshot, so the copy, the document count, the raw reads and
the snapshot hash all describe the same index_generation.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from agent_context.config.models import AppConfig
from agent_context.evalkit.cases import Case, load_cases
from agent_context.hooks.settings import load_hint_config
from agent_context.query.context import resolve_project_context
from agent_context.query.ranker import load_ranker_config, ranker_version
from agent_context.query.snapshot import read_snapshot
from agent_context.runtime.statefiles import Clock

CONFIG_FILES = ("source-policies.yaml", "metadata-overrides.yaml", "ranker.yaml", "auto-hint.yaml")
FROZEN_MARKER = "FROZEN.sha256"


@dataclass(frozen=True)
class Manifest:
    dataset_version: str
    created_at: str
    scored_at: str
    git_commit: str | None
    schema_version: int
    index_generation: int
    last_clean_generation: int | None
    ranker_version: str
    canonical_root_ids: list[str]
    source_snapshot_hash: str
    documents: int
    raw_mismatches: list[dict[str, str]]
    files: dict[str, str]
    case_count: int
    cases_draft_sha256: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git_commit(directory: Path) -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=directory, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def _check_draft_marker(draft: Path, draft_sha: str) -> None:
    marker = draft.parent / FROZEN_MARKER
    if not marker.is_file():
        return
    words = marker.read_text(encoding="utf-8").split()
    if not words or words[0] != draft_sha:
        raise ValueError(f"cases draft does not match {FROZEN_MARKER}; refusing to freeze")


def _copy_raw(conn: sqlite3.Connection, out_dir: Path) -> tuple[list[dict[str, str]], str, int]:
    """Returns (raw_mismatches, source_snapshot_hash, document_count)."""
    mismatches: list[dict[str, str]] = []
    digest = hashlib.sha256()
    count = 0
    rows = conn.execute(
        "SELECT source_root_id, relative_path, canonical_path, content_hash FROM documents "
        "ORDER BY source_root_id, relative_path"
    )
    for root_id, relative, canonical, content_hash in rows:
        count += 1
        digest.update(f"{root_id}\0{relative}\0{content_hash}\n".encode("utf-8"))

        def mismatch(reason: str) -> None:
            mismatches.append({"source_root_id": root_id, "relative_path": relative, "reason": reason})

        pure = PurePosixPath(relative)
        if pure.is_absolute() or ".." in pure.parts:
            mismatch("unsafe_path")
            continue
        if canonical is None:
            mismatch("unreadable")
            continue
        try:
            data = Path(canonical).read_bytes()
        except OSError:
            mismatch("unreadable")
            continue
        if _sha256(data) != content_hash:
            mismatch("content_changed")
            continue
        target = out_dir / "raw" / _sha256(root_id.encode("utf-8"))[:16] / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return mismatches, digest.hexdigest(), count


def _group_map(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        canonical: group
        for canonical, group in conn.execute(
            "SELECT canonical_path, content_group_id FROM documents WHERE canonical_path IS NOT NULL"
        )
    }


def _to_groups(case: Case, groups: dict[str, str], unmapped: list[str]) -> dict[str, Any]:
    known_groups = set(groups.values())

    def convert(paths: list[str]) -> list[str]:
        result = []
        for path in paths:
            if path in groups:
                result.append(groups[path])
            else:
                unmapped.append(f"{case.id}: {path}")
        return result

    def check_groups(ids: list[str]) -> list[str]:
        unknown = [g for g in ids if g not in known_groups]
        unmapped.extend(f"{case.id}: {g}" for g in unknown)
        return [g for g in ids if g in known_groups]

    def side(value: str) -> str:
        # An absolute path maps to its group; anything else must already be a known content group id.
        converted = convert([value]) if value.startswith("/") else check_groups([value])
        return converted[0] if converted else value

    def convert_mixed(items: list[str]) -> list[str]:
        result: list[str] = []
        for value in items:
            # Absolute or indexed paths map to their group; otherwise must already be a known content group id.
            converted = convert([value]) if (value.startswith("/") or value in groups) else check_groups([value])
            result.extend(converted)
        return result

    record = asdict(case)
    expected = check_groups(list(case.expected_content_groups)) + convert(case.expected_paths)
    banned = check_groups(list(case.must_not_return)) + convert(case.must_not_return_paths)
    banned_inject = convert_mixed(list(case.must_not_inject)) + convert(case.must_not_inject_paths)
    constraints = [{key: side(c[key]) for key in ("before", "after")} for c in case.rank_constraints]
    record.pop("expected_paths")
    record.pop("must_not_return_paths")
    record.pop("must_not_inject_paths")
    record.update(
        expected_content_groups=expected,
        must_not_return=banned,
        must_not_inject=banned_inject,
        rank_constraints=constraints,
    )
    return record


def _restrict_permissions(root: Path) -> None:
    os.chmod(root, 0o700)
    for path in root.rglob("*"):
        os.chmod(path, 0o700 if path.is_dir() else 0o600)


def freeze_dataset(
    config: AppConfig,
    repo_config_dir: Path,
    local_config_path: Path,
    cases_draft: Path,
    out_dir: Path,
    *,
    clock: Clock,
) -> Manifest:
    if out_dir.exists():
        raise ValueError("output directory already exists; freeze creates it")
    draft_bytes = cases_draft.read_bytes()
    draft_sha = _sha256(draft_bytes)
    _check_draft_marker(cases_draft, draft_sha)
    cases = load_cases(cases_draft)
    ranker_cfg = load_ranker_config(repo_config_dir)
    load_hint_config(repo_config_dir)
    created_at = clock.now().isoformat()

    # umask 077 for the whole build: every directory (including a missing eval/local parent) and
    # every file is created private from the start; the final chmod is only a safety net.
    # umask is process-wide, which is acceptable for this one-shot CLI step.
    previous_umask = os.umask(0o077)
    try:
        out_dir.mkdir(mode=0o700, parents=True)
        try:
            manifest = _build(
                config, repo_config_dir, local_config_path, cases, draft_sha, out_dir, created_at, ranker_version(ranker_cfg)
            )
        except BaseException:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise
    finally:
        os.umask(previous_umask)
    return manifest


def _build(
    config: AppConfig, repo_config_dir: Path, local_config_path: Path, cases: list[Case],
    draft_sha: str, out_dir: Path, created_at: str, version: str,
) -> Manifest:
    with read_snapshot(config.local.db_path) as (conn, meta):
        backup_target = sqlite3.connect(out_dir / "index.sqlite3")
        try:
            conn.backup(backup_target)
        finally:
            backup_target.close()
        mismatches, snapshot_hash, documents = _copy_raw(conn, out_dir)
        groups = _group_map(conn)
    unmapped: list[str] = []
    records = [_to_groups(case, groups, unmapped) for case in cases]
    if unmapped:
        raise ValueError("draft paths not found in the index snapshot: " + "; ".join(unmapped))
    for record in records:
        if record["project_context"] is None:
            ctx = resolve_project_context(cwd=record["cwd"], project=None, overrides=config.overrides)
            record["project_context"] = {
                "source": ctx.source, "project_ids": sorted(ctx.project_ids), "trusted": ctx.trusted,
            }

    config_out = out_dir / "config"
    config_out.mkdir()
    for name in CONFIG_FILES:
        shutil.copyfile(repo_config_dir / name, config_out / name)
    shutil.copyfile(local_config_path, config_out / "sources.local.yaml")
    (out_dir / "cases.yaml").write_text(
        yaml.safe_dump({"cases": records}, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    files = {
        str(p.relative_to(out_dir)): _sha256(p.read_bytes())
        for p in sorted(out_dir.rglob("*")) if p.is_file() and p.relative_to(out_dir).parts[0] != "raw"
    }
    manifest = Manifest(
        dataset_version=out_dir.name,
        created_at=created_at,
        scored_at=created_at,
        git_commit=_git_commit(repo_config_dir),
        schema_version=int(meta["schema_version"]),
        index_generation=int(meta["index_generation"]),
        last_clean_generation=None if meta["last_clean_generation"] is None else int(meta["last_clean_generation"]),
        ranker_version=version,
        canonical_root_ids=sorted(r.source_root_id for r in config.local.roots if r.canonical),
        source_snapshot_hash=snapshot_hash,
        documents=documents,
        raw_mismatches=mismatches,
        files=files,
        case_count=len(records),
        cases_draft_sha256=draft_sha,
    )
    (out_dir / "manifest.yaml").write_text(
        yaml.safe_dump(asdict(manifest), allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    _restrict_permissions(out_dir)
    return manifest
