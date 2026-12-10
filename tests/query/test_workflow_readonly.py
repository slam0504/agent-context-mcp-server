"""Adversarial read-only side-effect tests for ``agent-context workflow`` (M6)."""
from __future__ import annotations

import hashlib
import io
import shutil
from pathlib import Path

from agent_context.workflow_adapter import entry
from agent_context.workflow_adapter.contract import EXIT_OK
from tests.query.conftest import SHIPPED_CONFIG


def _with_ranker(indexed_project):
    ranker_dst = indexed_project.config_dir / "ranker.yaml"
    if not ranker_dst.exists():
        shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ranker_dst)
    return indexed_project


def _recursive_snapshot(root: Path) -> dict[str, tuple[int, int, str] | None]:
    """Snapshot every entry under ``root`` as ``(mtime_ns, size, sha256)`` (dirs -> None)."""
    snap: dict[str, tuple[int, int, str] | None] = {}
    if not root.exists():
        return snap
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            snap[rel] = None
        else:
            st = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snap[rel] = (st.st_mtime_ns, st.st_size, digest)
    return snap


def _normalize_for_db_wal_shm(
    snap: dict[str, tuple[int, int, str] | None], *, db_shm_rel: str
) -> dict[str, tuple[int | None, int, str] | None]:
    # SQLite WAL readers touch the mtime of the DB's exact `-shm` sidecar when attaching
    # (see store/schema.py:227 and tests/query/test_snapshot.py:139). Only that exact
    # `<db_rel>-shm` entry exempts mtime_ns; its size/sha256 and full (mtime_ns, size, sha256)
    # of every other file (including index.db, -wal, and any unrelated *-shm) must be identical.
    return {
        k: ((None, v[1], v[2]) if k == db_shm_rel else v) if v is not None else None
        for k, v in snap.items()
    }


def test_four_roles_leave_state_dir_and_db_byte_identical_with_no_side_effect_files(
    indexed_project, tmp_path: Path
) -> None:
    _with_ranker(indexed_project)
    state_dir = indexed_project.config.local.state_dir
    db_path = indexed_project.config.local.db_path
    assert db_path.is_relative_to(state_dir)

    report = tmp_path / "audit-report.md"
    report.write_text("Verified [ac:approved-memory/deploy-active.md]\n", encoding="utf-8")

    cfg_args = [
        "--config-dir", str(indexed_project.config_dir),
        "--local-config", str(indexed_project.local_config),
    ]

    # Remove the pre-existing writer.lock left over from fixture `sync.rebuild` so we can
    # prove the read-only workflow roles never recreate any lock, request, marker, or wake file.
    pre_lock = state_dir / "writer.lock"
    if pre_lock.exists():
        pre_lock.unlink()

    before_snap = _recursive_snapshot(state_dir)

    role_invocations = [
        ["explorer", "--text", "reviewable commits", *cfg_args],
        ["planner", "--text", "deployment procedure", *cfg_args],
        ["builder", "--doc", "approved-memory/deploy-active.md", *cfg_args],
        ["auditor", "--report", str(report), *cfg_args],
    ]
    for argv in role_invocations:
        out, err = io.StringIO(), io.StringIO()
        code = entry.run(argv, stdout=out, stderr=err)
        assert code == EXIT_OK, f"argv={argv} failed: {err.getvalue()}"
        assert err.getvalue() == ""

    db_shm_rel = f"{db_path.relative_to(state_dir).as_posix()}-shm"
    after_snap = _recursive_snapshot(state_dir)
    norm_before = _normalize_for_db_wal_shm(before_snap, db_shm_rel=db_shm_rel)
    norm_after = _normalize_for_db_wal_shm(after_snap, db_shm_rel=db_shm_rel)
    assert norm_after == norm_before, (
        f"state_dir mutated by read-only workflow roles:\n"
        f"added={sorted(set(after_snap) - set(before_snap))}\n"
        f"removed={sorted(set(before_snap) - set(after_snap))}\n"
        f"changed={sorted(k for k in set(before_snap) & set(after_snap) if norm_before[k] != norm_after[k])}"
    )

    # Explicitly assert no lock, request, marker, or wake files appeared.
    forbidden_tokens = ("lock", "request", "marker", "wake")
    for rel, meta in after_snap.items():
        if meta is None:
            continue  # ignore pre-existing empty directories like requests/pending
        lowered = rel.lower()
        for token in forbidden_tokens:
            assert token not in lowered, f"unexpected side-effect file created: {rel}"
