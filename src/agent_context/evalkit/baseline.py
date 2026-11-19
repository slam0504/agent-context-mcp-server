"""rg baseline for the offline comparison (Plan 3 Task 11, decision D10).

It searches the same indexed text (every chunk of the eligible representative documents, written
out as one file per chunk) with the case's own `baseline_terms`, bypassing the query parser.
Eligibility reuses the engine's `_rep_cte`, so both systems see the same documents.
"""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
from pathlib import Path

from agent_context.evalkit.cases import Case
from agent_context.query.context import ProjectContext
from agent_context.query.engine import _rep_cte, document_segments


def rg_path() -> str:
    found = shutil.which("rg")
    if found is None:
        raise RuntimeError("rg (ripgrep) was not found on PATH; the rg baseline cannot run")
    return found


def rg_baseline(
    conn: sqlite3.Connection, case: Case, workdir: Path, limit: int, *, canonical_root_ids: frozenset[str] = frozenset()
) -> list[str]:
    """Top `limit` content_group_ids by total rg hits over the eligible representative documents.

    `workdir` must be an existing empty directory; chunk files are written under it.
    """
    rg = rg_path()
    if any(workdir.iterdir()):
        raise ValueError("rg baseline workdir must be empty")
    terms = list(case.baseline_terms)
    if any(not term for term in terms):
        raise ValueError(f"{case.id}: baseline_terms must not contain empty terms")
    raw = case.project_context or {"source": "none", "project_ids": [], "trusted": False}
    context = ProjectContext(raw["source"], frozenset(raw["project_ids"]), raw["trusted"])
    cte, params = _rep_cte(
        scope="default", mode="manual", source_kinds=None, project_ids=context.project_ids,
        canonical_root_ids=canonical_root_ids,
    )
    documents = conn.execute(
        f"{cte} SELECT source_root_id, relative_path, content_group_id FROM rep WHERE rn = 1 "
        "ORDER BY source_root_id, relative_path",
        params,
    ).fetchall()
    for number, (root, relative, _group) in enumerate(documents):
        folder = workdir / str(number)
        folder.mkdir()
        for segment in document_segments(conn, root, relative):
            (folder / f"{segment.ordinal}.txt").write_text(segment.text, encoding="utf-8")

    hits: dict[int, int] = {}
    for term in terms:
        done = subprocess.run(
            [rg, "--no-config", "--count-matches", "--with-filename", "--fixed-strings", "--ignore-case",
             "--no-ignore", "--hidden", "--", term, str(workdir)],
            capture_output=True, text=True, check=False,
        )
        if done.returncode not in (0, 1):  # 1 means no match
            raise RuntimeError(f"rg failed ({done.returncode}): {done.stderr.strip()}")
        for line in done.stdout.splitlines():
            path, _, count = line.rpartition(":")
            number = int(Path(path).parent.name)
            hits[number] = hits.get(number, 0) + int(count)
    ranked = sorted(hits, key=lambda n: (-hits[n], documents[n][0], documents[n][1]))
    return [documents[n][2] for n in ranked[:limit]]
