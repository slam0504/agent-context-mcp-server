from __future__ import annotations

import json
from datetime import datetime, timedelta
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

from agent_context.evalkit import baseline as baseline_module
from agent_context.evalkit.baseline import rg_baseline
from agent_context.evalkit.cases import load_cases
from agent_context.evalkit.run import constraint_holds, run_eval
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, document_segments, run_search
from agent_context.query.ranker import load_ranker_config
from agent_context.query.snapshot import Freshness
from agent_context.store import schema, sync
from tests.evalkit.test_freeze import _case, _freeze, _row
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, clock, indexed_project  # noqa: F401  (fixtures reused)

CORPUS = Path(__file__).resolve().parent.parent.parent / "eval" / "synthetic" / "corpus"
FROZEN = Freshness("frozen_snapshot", None, 1, 1, None, None, False)


def _prepare(proj: IndexedProject) -> None:
    """Synthetic corpus into the approved root, a ranker whose deadline cannot truncate, one real reconcile."""
    for source in CORPUS.glob("*.md"):
        shutil.copy(source, proj.approved_dir / source.name)
    ranker = (SHIPPED_CONFIG / "ranker.yaml").read_text().replace("manual_deadline_ms: 1000", "manual_deadline_ms: 600000")
    assert "600000" in ranker
    (proj.config_dir / "ranker.yaml").write_text(ranker)
    assert sync.reconcile(proj.config).outcome == "succeeded"


def _group(proj: IndexedProject, name: str) -> str:
    return _row(proj, "approved-memory", name)[1]


def _dataset(proj, tmp_path, clock, cases, out="ds") -> Path:
    _prepare(proj)
    _freeze(proj, tmp_path, clock, cases, out=out)
    return tmp_path / out


def _run(ds: Path, tmp_path: Path, partition="calibration", **kw):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return run_eval(ds, partition=partition, workdir=work, **kw)


def _conn(ds: Path):
    """Open a copy: opening the frozen index in place would leave -wal/-shm that a later run rejects."""
    import tempfile

    copy_dir = Path(tempfile.mkdtemp(prefix="inspect-", dir=ds.parent))
    shutil.copyfile(ds / "index.sqlite3", copy_dir / "index.sqlite3")
    return schema.open_reader(copy_dir / "index.sqlite3")


def _search_groups(ds: Path, case: dict, limit: int = 20) -> tuple[list[str], bool]:
    response = _search_response(ds, case, limit)
    return [r.content_group_id for r in response.results], response.like_truncated


def _search_response(ds: Path, case: dict, limit: int = 20, shift_days: int = 0):
    ctx = case.get("project_context") or {"source": "none", "project_ids": [], "trusted": False}
    manifest = yaml.safe_load((ds / "manifest.yaml").read_text())
    conn = _conn(ds)
    try:
        conn.execute("BEGIN")
        response = run_search(
            conn, query=case["prompt"], project_context=ProjectContext(ctx["source"], frozenset(ctx["project_ids"]), ctx["trusted"]),
            scope="default", filters=SearchFilters(), limit=limit, mode="manual", freshness=FROZEN,
            canonical_root_ids=frozenset(manifest["canonical_root_ids"]), ranker=load_ranker_config(ds / "config"),
            now=datetime.fromisoformat(manifest["scored_at"]) + timedelta(days=shift_days),
        )
    finally:
        conn.close()
    return response


def _frozen_case(ds: Path, case_id: str) -> dict:
    return next(c for c in yaml.safe_load((ds / "cases.yaml").read_text())["cases"] if c["id"] == case_id)


def _baseline(ds: Path, tmp_path: Path, case_id: str, limit: int = 20) -> list[str]:
    case = next(c for c in load_cases(ds / "cases.yaml") if c.id == case_id)
    work = tmp_path / f"bwork-{len(list(tmp_path.glob('bwork-*')))}"
    work.mkdir()
    canonical = frozenset(yaml.safe_load((ds / "manifest.yaml").read_text())["canonical_root_ids"])
    conn = _conn(ds)
    try:
        conn.execute("BEGIN")
        return rg_baseline(conn, case, work, limit, canonical_root_ids=canonical)
    finally:
        conn.close()


def test_run_reports_both_systems_metrics_and_layers(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="deployment procedure", baseline_terms=["deployment"])])
    report = _run(ds, tmp_path)
    assert set(report.metrics) == {"new_search", "rg_baseline"}
    assert {"hit_rate@5", "group_recall@5", "must_not_return_violations"} <= set(report.metrics["new_search"])
    data = json.loads(report.json_path.read_text())
    manifest_bytes = (ds / "manifest.yaml").read_bytes()
    import hashlib

    assert data["manifest_sha256"] == hashlib.sha256(manifest_bytes).hexdigest()
    manifest = yaml.safe_load(manifest_bytes)
    assert data["ranker_version"] == manifest["ranker_version"] and data["scored_at"] == manifest["scored_at"]
    layers = {row["layer"]: row["verified"] for row in data["layers"]}
    assert len(layers) == 4 and sum(layers.values()) == 1  # only the query-core layer is verified
    text = report.md_path.read_text()
    assert "涵蓋的層" in text and "ownership resolver" in text and "hit@5" in text and manifest["ranker_version"] in text
    assert data["cases"][0]["id"] == "a" and "new_search" in data["cases"][0] and "rg_baseline" in data["cases"][0]


def test_hit_rate_and_group_recall_use_stated_denominators(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    cases = [
        _case(id="two", prompt="deployment procedure", baseline_terms=["deployment"],
              expected_paths=[_row(proj, "approved-memory", "deploy-active.md")[0], _row(proj, "approved-memory", "sync-cjk.md")[0]]),
        _case(id="miss", prompt="reviewable commits", baseline_terms=["reviewable"],
              expected_paths=[_row(proj, "approved-memory", "deploy-old.md")[0]]),
        _case(id="negative", prompt="reviewable commits", baseline_terms=["reviewable"]),
    ]
    _freeze(proj, tmp_path, clock, cases)
    report = _run(tmp_path / "ds", tmp_path)
    for system in ("new_search", "rg_baseline"):
        m = report.metrics[system]
        assert m["positives"] == 2 and m["hits"] == 1
        assert m["hit_rate@5"] == 0.5
        assert (m["expected_groups_found"], m["expected_groups_total"]) == (1, 3)
        assert m["group_recall@5"] == pytest.approx(1 / 3)
    md = report.md_path.read_text()
    assert "1/2" in md and "1/3" in md


def test_baseline_searches_short_terms_the_parser_skips(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="q", prompt="QZ", baseline_terms=["QZ"])])
    short = _group(indexed_project, "short-term.md")
    assert _baseline(ds, tmp_path, "q") == [short]
    found, _ = _search_groups(ds, _frozen_case(ds, "q"))
    assert found == []


def test_baseline_and_search_see_the_same_eligible_documents(indexed_project, tmp_path, clock):
    proj = indexed_project
    beta = {"source": "project", "project_ids": [proj.project_ids["beta"]], "trusted": True}
    cases = [
        _case(id="roll", prompt="rollout", baseline_terms=["rollout"], project_context=beta),
        _case(id="scratch", prompt="scratch", baseline_terms=["scratch"], project_context=beta),
    ]
    ds = _dataset(proj, tmp_path, clock, cases)
    alpha_group = _group_alpha(ds)
    roll_search, truncated = _search_groups(ds, _frozen_case(ds, "roll"))
    assert not truncated
    roll_baseline = _baseline(ds, tmp_path, "roll")
    assert roll_search and set(roll_search) == set(roll_baseline)
    assert alpha_group not in roll_baseline  # other project's memory: out of scope for both
    # excluded by retrieval policy: present in the index, absent from both
    excluded = _row(proj, "approved-memory", "excluded-note.md")[1]
    assert _search_groups(ds, _frozen_case(ds, "scratch"))[0] == [] == _baseline(ds, tmp_path, "scratch")
    conn = _conn(ds)
    try:
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE content_group_id = ?", (excluded,)).fetchone()[0] == 1
    finally:
        conn.close()


def _group_alpha(ds: Path) -> str:
    conn = _conn(ds)
    try:
        return conn.execute("SELECT content_group_id FROM documents WHERE relative_path LIKE '%alpha-hint.md'").fetchone()[0]
    finally:
        conn.close()


def test_baseline_reads_index_text_not_raw(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="fm", prompt="xylophone", baseline_terms=["xylophone"])])
    raw = [p for p in (ds / "raw").rglob("frontmatter-only.md")]
    assert raw and b"xylophone" in raw[0].read_bytes()  # the raw layer has the term ...
    assert _baseline(ds, tmp_path, "fm") == []  # ... the index text does not, for either system
    assert _search_groups(ds, _frozen_case(ds, "fm"))[0] == []


def test_baseline_counts_per_chunk_and_aggregates_per_document(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="m", prompt="marmalade", baseline_terms=["marmalade"])])
    heavy, light = _group(indexed_project, "chunk-heavy.md"), _group(indexed_project, "chunk-light.md")
    assert _baseline(ds, tmp_path, "m") == [heavy, light]  # 2 chunk hits beat 1; the lighter one is still found
    assert _baseline(ds, tmp_path, "m", limit=1) == [heavy]
    conn = _conn(ds)
    try:
        by_texts = {
            tuple(s.text for s in document_segments(conn, root, rel))
            for root, rel in conn.execute("SELECT source_root_id, relative_path FROM documents")
        }
    finally:
        conn.close()
    folders = sorted(p for p in (tmp_path / "bwork-0").iterdir() if p.is_dir())
    layouts = []
    for folder in folders:
        files = sorted(folder.glob("*.txt"), key=lambda p: int(p.stem))
        layouts.append(tuple(f.read_text(encoding="utf-8") for f in files))
    # Every document folder holds exactly one file per chunk, with that chunk's text.
    assert layouts and all(layout in by_texts for layout in layouts)
    assert any(len(layout) == 2 and "marmalade is kept" in layout[0] for layout in layouts)


def test_baseline_ties_break_by_source_root_and_relative_path(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="t", prompt="gooseberry", baseline_terms=["gooseberry"])])
    a, b = _group(indexed_project, "tie-a.md"), _group(indexed_project, "tie-b.md")
    assert _baseline(ds, tmp_path, "t") == [a, b]
    assert _baseline(ds, tmp_path, "t", limit=1) == [a]


def test_baseline_does_not_match_across_chunk_boundaries(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="b", prompt="quartz", baseline_terms=["quartz"])])
    raw = list((ds / "raw").rglob("boundary.md"))
    assert raw and b"quartz" in raw[0].read_bytes()  # contiguous in the source ...
    conn = _conn(ds)
    try:
        texts = [t for (t,) in conn.execute("SELECT text FROM chunks WHERE relative_path = 'boundary.md' ORDER BY ordinal")]
    finally:
        conn.close()
    assert len(texts) == 2 and texts[0].endswith("qua") and texts[1].startswith("rtz")  # ... cut inside the word
    assert _baseline(ds, tmp_path, "b") == []
    assert _search_groups(ds, _frozen_case(ds, "b"))[0] == []


def test_scores_are_identical_across_runs_at_different_times(indexed_project, tmp_path, clock):
    cases = [_case(id="a", prompt="deployment procedure", baseline_terms=["deployment"]),
             _case(id="b", prompt="marmalade", baseline_terms=["marmalade"])]
    ds = _dataset(indexed_project, tmp_path, clock, cases)
    first = _run(ds, tmp_path, clock=clock)
    # Sensitivity: scoring at a later "now" really does change the scores, so a run that used the
    # clock instead of manifest.scored_at could not produce identical results below.
    frozen = _frozen_case(ds, "a")
    now_scores = [r.score for r in _search_response(ds, frozen).results]
    later_scores = [r.score for r in _search_response(ds, frozen, shift_days=400).results]
    assert now_scores and now_scores != later_scores
    clock.advance(400 * 86400)
    second = _run(ds, tmp_path, clock=clock)
    assert first.json_path != second.json_path and first.run_at != second.run_at
    a, b = json.loads(first.json_path.read_text()), json.loads(second.json_path.read_text())
    assert a["cases"] == b["cases"] and a["metrics"] == b["metrics"] and a["scored_at"] == b["scored_at"]
    assert a["cases"][0]["new_search"]["top5"] and a["cases"][0]["new_search"]["scores"] == now_scores[:5]
    assert not any(c["new_search"]["like_truncated"] for c in a["cases"])  # the deadline never cut the run short
    assert a["run_at"] != b["run_at"]  # the run time is only in the header ...
    assert second.md_path.name.startswith(clock.now().strftime("%Y%m%dT%H%M%S"))  # ... and the file name


def test_holdout_and_calibration_are_reported_separately(indexed_project, tmp_path, clock):
    cases = [
        _case(id="cal", partition="calibration", prompt="marmalade", baseline_terms=["marmalade"]),
        _case(id="hold", partition="holdout", prompt="deployment", baseline_terms=["deployment"]),
        _case(id="auto1", partition="calibration", prompt="marmalade", baseline_terms=["marmalade"], mode="auto"),
    ]
    ds = _dataset(indexed_project, tmp_path, clock, cases)
    cal = _run(ds, tmp_path, "calibration", clock=clock)
    clock.advance(1)
    hold = _run(ds, tmp_path, "holdout", clock=clock)
    assert [c["id"] for c in json.loads(cal.json_path.read_text())["cases"]] == ["cal"]
    assert [c["id"] for c in json.loads(hold.json_path.read_text())["cases"]] == ["hold"]
    assert json.loads(cal.json_path.read_text())["not_evaluated"] == ["auto1"]
    assert cal.json_path.name.endswith("-calibration.json") and hold.md_path.name.endswith("-holdout.md")
    assert cal.partition == "calibration" and hold.partition == "holdout"


def test_must_not_return_violation_is_counted(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    old = _row(proj, "approved-memory", "deploy-old.md")[0]
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")[0]
    cases = [
        _case(id="bad", prompt="deployment procedure", baseline_terms=["deployment"], must_not_return_paths=[old]),
        _case(id="fine", prompt="deployment procedure", baseline_terms=["deployment"], must_not_return_paths=[heavy]),
    ]
    _freeze(proj, tmp_path, clock, cases)
    report = _run(tmp_path / "ds", tmp_path)
    for system in ("new_search", "rg_baseline"):
        assert report.metrics[system]["must_not_return_violations"] == 1
    by_id = {c["id"]: c for c in json.loads(report.json_path.read_text())["cases"]}
    assert by_id["bad"]["new_search"]["must_not_return_violations"] == [_group(proj, "deploy-old.md")]
    assert by_id["fine"]["rg_baseline"]["must_not_return_violations"] == []


def test_rank_constraints_are_checked_on_the_top5():
    assert constraint_holds(["a", "b"], {"before": "a", "after": "b"})
    assert constraint_holds(["a"], {"before": "a", "after": "b"})  # the later one is not in the top 5
    assert not constraint_holds(["b", "a"], {"before": "a", "after": "b"})
    assert not constraint_holds(["b"], {"before": "a", "after": "b"})  # the required earlier one is missing


def test_missing_rg_fails_loudly(indexed_project, tmp_path, clock, monkeypatch):
    ds = _dataset(indexed_project, tmp_path, clock, [_case()])
    monkeypatch.setattr(baseline_module.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="rg"):
        _run(ds, tmp_path)


def test_results_and_sidecars_are_private(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    old = os.umask(0o022)
    try:
        report = _run(ds, tmp_path)
        assert os.umask(0o022) == 0o022  # restored after the run
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(ds / "results").st_mode) == 0o700
    for path in (report.json_path, report.md_path):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    loose = [str(p) for p in (ds, *ds.rglob("*")) if stat.S_IMODE(os.stat(p).st_mode) & 0o077]
    assert loose == []


_AUDIT_SCRIPT = textwrap.dedent(
    """
    import json, os, sys
    dataset, workdir, src, repo = sys.argv[1:5]
    sys.path[:] = [src] + [p for p in sys.path[1:] if p not in ("", src)]
    allowed = [os.path.realpath(p) for p in (dataset, workdir, sys.prefix, sys.base_prefix, src)]
    seen, bad, popen = [], [], []

    def under(path):
        real = os.path.realpath(path)
        return any(real == a or real.startswith(a + os.sep) for a in allowed)

    def hook(event, args):
        if event == "subprocess.Popen":
            popen.append([os.path.basename(str(args[0])), *map(str, args[1][1:2])])
            if os.path.basename(str(args[0])) != "rg":
                bad.append((event, str(args[0])))
            return
        if event not in ("open", "sqlite3.connect", "os.listdir", "os.scandir"):
            return
        target = args[0]
        if isinstance(target, int):
            return
        target = os.fsdecode(target) if target is not None else os.getcwd()
        if event == "sqlite3.connect" and target.startswith("file:"):
            target = target[len("file:"):].split("?")[0]
            target = target[2:] if target.startswith("//") else target
        seen.append((event, target))
        if not under(target):
            bad.append((event, target))

    sys.addaudithook(hook)
    from pathlib import Path
    from agent_context.evalkit.run import run_eval
    run_eval(Path(dataset), partition="calibration", workdir=Path(workdir))
    print(json.dumps({"bad": bad, "popen": popen, "connects": [t for e, t in seen if e == "sqlite3.connect"], "count": len(seen)}))
    """
)


def test_run_touches_nothing_outside_dataset_and_workdir(indexed_project, tmp_path, clock):
    proj = indexed_project
    ds = _dataset(proj, tmp_path, clock, [_case(id="a", prompt="marmalade deployment", baseline_terms=["marmalade"])])
    work = tmp_path / "work"
    work.mkdir()
    # Second guard: the original sources and state directory are gone before the run.
    for name in ("approved", "mirror", "review", "auto-memory", "scan", "auto-plain", "auto-canon", "state", "config"):
        shutil.rmtree(tmp_path / name)
    script = tmp_path / "scripts" / "audit.py"
    script.parent.mkdir()
    script.write_text(_AUDIT_SCRIPT)
    src = Path(__file__).resolve().parent.parent.parent / "src"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(script), str(ds), str(work), str(src), str(src.parent)],
        capture_output=True, text=True, cwd=tmp_path / "work", env=env, check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["bad"] == []
    assert result["connects"] and all(Path(c).resolve().is_relative_to(work.resolve()) for c in result["connects"])
    assert result["popen"] and all(p[0] == "rg" for p in result["popen"])


def test_cli_run_scores_a_dataset(indexed_project, tmp_path, clock, capsys):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))
    try:
        import eval as eval_cli  # scripts/eval.py
    finally:
        sys.path.pop(0)
    assert eval_cli.main(["run", "--dataset", str(ds), "--partition", "calibration"]) == 0
    assert "scored 1 cases" in capsys.readouterr().out
    assert len(list((ds / "results").glob("*-calibration.md"))) == 1


def _eval_cli():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))
    try:
        import eval as eval_cli  # scripts/eval.py
    finally:
        sys.path.pop(0)
    return eval_cli


def test_like_truncation_is_counted_and_named_in_the_report(indexed_project, tmp_path, clock, monkeypatch):
    from agent_context.query import engine

    ds = _dataset(indexed_project, tmp_path, clock, [
        _case(id="cjk", prompt="資料同步 資料", baseline_terms=["資料"]),
        _case(id="plain", prompt="marmalade", baseline_terms=["marmalade"]),
    ])
    monkeypatch.setattr(engine._Deadline, "expired", lambda self: True)  # the LIKE pass is cut short
    report = _run(ds, tmp_path)
    assert report.metrics["new_search"]["like_truncated_cases"] == 1
    data = json.loads(report.json_path.read_text())
    assert data["metrics"]["new_search"]["like_truncated_cases"] == 1
    md = report.md_path.read_text()
    assert "LIKE" in md and "cjk" in md.split("LIKE", 1)[1]
    assert "不可重現" in md


def test_untruncated_run_reports_zero_truncated_cases(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    report = _run(ds, tmp_path)
    assert report.metrics["new_search"]["like_truncated_cases"] == 0


def test_markdown_shows_relative_paths_and_yes_no_cells(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    light = _row(proj, "approved-memory", "chunk-light.md")
    old = _row(proj, "approved-memory", "deploy-old.md")
    cases = [
        _case(id="pos", prompt="marmalade", baseline_terms=["marmalade"], expected_paths=[heavy[0]], must_not_return_paths=[old[0]]),
        _case(id="neg", prompt="marmalade", baseline_terms=["marmalade"]),
    ]
    _freeze(proj, tmp_path, clock, cases)
    ds = tmp_path / "ds"
    report = _run(ds, tmp_path)
    md = report.md_path.read_text()
    assert "approved-memory/chunk-heavy.md" in md and "approved-memory/chunk-light.md" in md
    assert heavy[1] not in md and light[1] not in md  # eligible groups are shown by path, not hash
    assert str(tmp_path) not in md  # never an absolute path
    assert "True" not in md and "False" not in md and "None" not in md
    row = next(line for line in md.splitlines() if line.startswith("| neg "))
    assert "—" in row  # no expected group: hit is undefined
    pos = next(line for line in md.splitlines() if line.startswith("| pos "))
    assert "| 是 |" in pos


def test_group_without_eligible_representative_falls_back_to_the_id(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    excluded = _row(proj, "approved-memory", "excluded-note.md")
    cases = [_case(id="x", prompt="marmalade", baseline_terms=["marmalade"], must_not_return_paths=[excluded[0]])]
    _freeze(proj, tmp_path, clock, cases)
    md = _run(tmp_path / "ds", tmp_path).md_path.read_text()
    assert excluded[1] in md and "excluded-note.md" not in md


def _tamper(path: Path, extra: bytes = b"\n# edited\n") -> None:
    path.write_bytes(path.read_bytes() + extra)


@pytest.mark.parametrize("name", ["cases.yaml", "config/ranker.yaml", "config/source-policies.yaml", "config/auto-hint.yaml", "index.sqlite3"])
def test_run_refuses_a_dataset_that_changed_after_freeze(indexed_project, tmp_path, clock, name):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    _tamper(ds / name)
    with pytest.raises(ValueError, match=name.replace(".", r"\.")):
        _run(ds, tmp_path)
    assert not (ds / "results").exists()


def test_run_refuses_a_missing_frozen_file(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case()])
    (ds / "config" / "ranker.yaml").unlink()
    with pytest.raises(ValueError, match=r"config/ranker\.yaml"):
        _run(ds, tmp_path)


def test_ranker_version_comes_from_the_loaded_config(indexed_project, tmp_path, clock):
    from agent_context.query.ranker import ranker_version

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    report = _run(ds, tmp_path)
    assert report.ranker_version == ranker_version(load_ranker_config(ds / "config"))


def test_run_leaves_the_frozen_index_unchanged(indexed_project, tmp_path, clock):
    import hashlib

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    before = hashlib.sha256((ds / "index.sqlite3").read_bytes()).hexdigest()
    _run(ds, tmp_path)
    assert hashlib.sha256((ds / "index.sqlite3").read_bytes()).hexdigest() == before
    manifest = yaml.safe_load((ds / "manifest.yaml").read_text())
    assert manifest["files"]["index.sqlite3"] == before
    _run(ds, tmp_path)  # a second run still passes verification (results/ and sidecars are not frozen files)


def test_cli_reports_known_failures_on_one_line(indexed_project, tmp_path, clock, capsys):
    cli = _eval_cli()
    assert cli.main(["run", "--dataset", str(tmp_path / "nope"), "--partition", "calibration"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("eval: ") and len(err.strip().splitlines()) == 1
    ds = _dataset(indexed_project, tmp_path, clock, [_case()])
    manifest = yaml.safe_load((ds / "manifest.yaml").read_text())
    del manifest["scored_at"]
    (ds / "manifest.yaml").write_text(yaml.safe_dump(manifest))
    assert cli.main(["run", "--dataset", str(ds), "--partition", "calibration"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("eval: ") and "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_cli_prints_a_failed_cleanup_after_the_original_error(indexed_project, tmp_path, clock, capsys, monkeypatch):
    from agent_context.evalkit import run as run_module

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    monkeypatch.setattr(run_module, "_score_case", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("scoring failed")))
    _failing_rmtree(monkeypatch)
    work = tmp_path / "cli-work"
    assert _eval_cli().main(["run", "--dataset", str(ds), "--partition", "calibration", "--workdir", str(work)]) == 1
    lines = capsys.readouterr().err.strip().splitlines()
    assert lines[0] == "eval: scoring failed"
    assert len(lines) == 2 and lines[1].startswith("eval: could not remove the temporary index copy")


def test_cli_freeze_with_missing_index_is_a_one_line_error(indexed_project, tmp_path, clock, capsys):
    proj = indexed_project
    proj.db_path.unlink()
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / "cases.yaml").write_text(yaml.safe_dump({"cases": [_case()]}))
    code = _eval_cli().main([
        "freeze", "--cases", str(draft / "cases.yaml"), "--out", str(tmp_path / "out"),
        "--config-dir", str(proj.config_dir), "--local-config", str(proj.local_config),
    ])
    err = capsys.readouterr().err
    assert code != 0 and err.startswith("eval: ") and len(err.strip().splitlines()) == 1
    assert not (tmp_path / "out").exists()


def test_cli_creates_the_workdir_private(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    work = tmp_path / "scratch" / "deep"
    old = os.umask(0o022)
    try:
        assert _eval_cli().main(["run", "--dataset", str(ds), "--partition", "calibration", "--workdir", str(work)]) == 0
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(work).st_mode) == 0o700


def _tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if "results" not in p.relative_to(root).parts}


def _hashes(root: Path) -> dict[str, str]:
    import hashlib

    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file() and "results" not in p.relative_to(root).parts}


def test_runs_leave_the_dataset_directory_exactly_as_frozen(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    tree, hashes = _tree(ds), _hashes(ds)
    _run(ds, tmp_path)
    _run(ds, tmp_path)
    assert _tree(ds) == tree
    assert not [n for n in _tree(ds) if n.endswith(("-wal", "-shm", "-journal"))]
    assert _hashes(ds) == hashes


@pytest.mark.parametrize("extra", ["index.sqlite3-wal", "index.sqlite3-shm", "index.sqlite3-journal", "stray.txt", "config/stray.yaml"])
def test_run_refuses_an_unlisted_file_in_the_dataset(indexed_project, tmp_path, clock, extra):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    (ds / extra).write_bytes(b"not frozen")
    with pytest.raises(ValueError, match="dataset files changed since freeze") as err:
        _run(ds, tmp_path)
    assert extra in str(err.value)
    assert not (ds / "results").exists()


def test_run_ignores_results_and_raw_subtrees_when_checking_the_file_list(indexed_project, tmp_path, clock):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    _run(ds, tmp_path)
    _run(ds, tmp_path)  # results/ from the first run is not an unlisted file
    assert (ds / "raw").is_dir()


def _spy_index_copy(monkeypatch, seen: dict) -> None:
    from agent_context.evalkit import run as run_module

    real = run_module._score_case

    def spy(conn, *args, **kwargs):
        main = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        seen["dir"] = main.parent
        seen["modes"] = {p.name: stat.S_IMODE(os.stat(p).st_mode) for p in main.parent.iterdir()}
        seen["dir_mode"] = stat.S_IMODE(os.stat(main.parent).st_mode)
        seen["main"] = main
        return real(conn, *args, **kwargs)

    monkeypatch.setattr(run_module, "_score_case", spy)


def test_run_scores_a_private_copy_and_removes_it_afterwards(indexed_project, tmp_path, clock, monkeypatch):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    seen: dict = {}
    _spy_index_copy(monkeypatch, seen)
    old = os.umask(0o022)
    try:
        _run(ds, tmp_path)
    finally:
        os.umask(old)
    work = (tmp_path / "work").resolve()
    assert seen["dir"].resolve().is_relative_to(work) and seen["dir"].resolve() != ds.resolve()
    assert seen["dir_mode"] == 0o700
    assert seen["main"].name == "index.sqlite3"
    print("observed modes during run:", seen["modes"])
    assert seen["modes"] and all(mode == 0o600 for mode in seen["modes"].values()), seen["modes"]
    assert not seen["dir"].exists()
    assert list(work.iterdir()) == []


def test_private_copy_is_removed_when_scoring_raises(indexed_project, tmp_path, clock, monkeypatch):
    from agent_context.evalkit import run as run_module

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    seen: dict = {}

    def boom(conn, *args, **kwargs):
        seen["dir"] = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent
        raise RuntimeError("scoring failed")

    monkeypatch.setattr(run_module, "_score_case", boom)
    with pytest.raises(RuntimeError, match="scoring failed"):
        _run(ds, tmp_path)
    assert seen["dir"].resolve().is_relative_to((tmp_path / "work").resolve())
    assert not seen["dir"].exists()
    assert not [n for n in _tree(ds) if n.endswith(("-wal", "-shm"))]


def _failing_rmtree(monkeypatch):
    from agent_context.evalkit import run as run_module

    attempts: list[Path] = []
    real_rmtree = shutil.rmtree

    def refuse(path, *args, **kwargs):
        # shutil is shared with the rg baseline's temp dirs; only the index copy's removal fails.
        if not Path(path).name.startswith("index-"):
            return real_rmtree(path, *args, **kwargs)
        attempts.append(Path(path))
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(run_module.shutil, "rmtree", refuse)
    return attempts


def test_run_reports_a_failed_cleanup_of_the_private_copy(indexed_project, tmp_path, clock, monkeypatch):
    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    attempts = _failing_rmtree(monkeypatch)
    with pytest.raises(OSError, match="could not remove the temporary index copy") as raised:
        _run(ds, tmp_path)
    assert len(attempts) == 1
    assert str(attempts[0]) in str(raised.value)
    assert (attempts[0] / "index.sqlite3").is_file()  # the copy really is still there, and the error says where


def test_failed_cleanup_after_a_scoring_error_keeps_the_original_error(indexed_project, tmp_path, clock, monkeypatch):
    from agent_context.evalkit import run as run_module

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])

    def boom(*args, **kwargs):
        raise RuntimeError("scoring failed")

    monkeypatch.setattr(run_module, "_score_case", boom)
    attempts = _failing_rmtree(monkeypatch)
    with pytest.raises(RuntimeError, match="scoring failed") as raised:
        _run(ds, tmp_path)
    notes = getattr(raised.value, "__notes__", [])
    assert len(notes) == 1
    assert "could not remove the temporary index copy" in notes[0] and str(attempts[0]) in notes[0]


def test_run_refuses_a_copy_whose_hash_differs_from_the_manifest(indexed_project, tmp_path, clock, monkeypatch):
    from agent_context.evalkit import run as run_module

    ds = _dataset(indexed_project, tmp_path, clock, [_case(id="a", prompt="marmalade", baseline_terms=["marmalade"])])
    real_copy = shutil.copyfile

    def corrupting_copy(src, dst, *a, **kw):
        out = real_copy(src, dst, *a, **kw)
        if Path(src).name == "index.sqlite3":
            with open(dst, "ab") as f:
                f.write(b"x")
        return out

    monkeypatch.setattr(run_module.shutil, "copyfile", corrupting_copy)
    with pytest.raises(ValueError, match=r"index\.sqlite3"):
        _run(ds, tmp_path)
    assert list((tmp_path / "work").iterdir()) == []


def test_run_modes_all_and_auto_with_baseline_and_cli_gates(indexed_project, tmp_path, clock, capsys):
    proj = indexed_project
    _prepare(proj)
    (proj.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump({
        "hint_version": "t-permissive", "min_score": 0.0, "min_coverage": 0.0, "min_authority": "auto-memory",
        "excluded_lifecycles": ["superseded"], "max_gap_from_top": 1000.0, "max_hints": 3, "max_total_chars": 1500,
        "max_excerpt_chars": 300, "max_summary_chars": 200, "min_prompt_chars": 4, "search_limit": 20,
    }), encoding="utf-8")
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    deploy = _row(proj, "approved-memory", "deploy-active.md")
    old = _row(proj, "approved-memory", "deploy-old.md")
    cases = [
        _case(id="m1", partition="holdout", mode="manual", prompt="marmalade", baseline_terms=["marmalade"], expected_paths=[heavy[0]]),
        _case(id="a1", partition="holdout", mode="auto", prompt="pipeline job", baseline_terms=["pipeline"], expected_paths=[deploy[0]], rank_constraints=[{"before": deploy[0], "after": old[0]}]),
        *[
            _case(id=f"a-neg-{i}", partition="holdout", mode="auto", prompt="unrelated zebra token", baseline_terms=["zebra"])
            for i in range(10)
        ],
    ]
    _freeze(proj, tmp_path, clock, cases)
    ds = tmp_path / "ds"

    # Default modes=("manual",) and baseline=None preserves exact legacy JSON/Markdown format.
    manual_only = _run(ds, tmp_path, partition="holdout", clock=clock)
    assert manual_only.auto is None
    assert manual_only.gates == []
    assert manual_only.not_evaluated == ["a1", *(f"a-neg-{i}" for i in range(10))]
    manual_data = json.loads(manual_only.json_path.read_text())
    assert "auto" not in manual_data and "gates" not in manual_data
    manual_md = manual_only.md_path.read_text()
    assert "## Auto 模式評估" not in manual_md and "## 門檻判定 (Gates)" not in manual_md
    assert "auto 案例本次不計分：" in manual_md

    # Providing baseline in manual mode emits gates (without auto section) and records baseline provenance.
    clock.advance(1)
    manual_with_base = _run(ds, tmp_path, partition="holdout", clock=clock, baseline=manual_only.json_path)
    assert manual_with_base.auto is None and len(manual_with_base.gates) == 5
    base_data = json.loads(manual_with_base.json_path.read_text())
    assert "gates" in base_data and "auto" not in base_data
    assert "## 門檻判定 (Gates)" in manual_with_base.md_path.read_text()

    # Passing prior manual report as baseline with modes=("manual", "auto") evaluates both and passes all gates.
    import hashlib

    baseline_sha = hashlib.sha256(manual_only.json_path.read_bytes()).hexdigest()
    clock.advance(1)
    both = _run(ds, tmp_path, partition="holdout", clock=clock, modes=("manual", "auto"), baseline=manual_only.json_path)
    assert both.not_evaluated == []
    assert both.auto is not None and len(both.auto["cases"]) == 11
    assert len(both.cases) == 1
    assert all(g["status"] == "pass" for g in both.gates), both.gates
    recall_gate = next(g for g in both.gates if g["name"] == "manual_recall_drop")
    assert f"baseline_sha256={baseline_sha}" in recall_gate["detail"]
    assert "baseline_partition=holdout" in recall_gate["detail"]
    assert "metric=group_recall@5" in recall_gate["detail"]

    # CLI: --modes all --baseline ... --gates returns 0 when all pass.
    cli = _eval_cli()
    code_ok = cli.main([
        "run", "--dataset", str(ds), "--partition", "holdout",
        "--modes", "all", "--baseline", str(manual_only.json_path), "--gates",
    ])
    assert code_ok == 0
    assert "scored 1 manual and 11 auto cases" in capsys.readouterr().out

    # Tampered baseline with high recall causes manual_recall_drop to fail -> CLI returns exit code 2 with --gates.
    bad_baseline = tmp_path / "high_baseline.json"
    bdata = json.loads(manual_only.json_path.read_text())
    bdata["metrics"]["new_search"]["group_recall@5"] = 1.0
    # Make a case where current recall is < 0.95 by testing a 0.0 recall baseline vs 1.0 -> actually 1.0 - 1.0 = 0.0.
    # Let's construct a dataset where current manual recall is 0.0 and baseline was 0.80 -> drop = 0.80 > 0.05.
    bad_baseline.write_text(json.dumps({**bdata, "metrics": {"new_search": {"group_recall@5": 1.0}}}), encoding="utf-8")
    ds_miss = _dataset(proj, tmp_path, clock, [
        _case(id="m-miss", partition="holdout", mode="manual", prompt="unrelated zebra", baseline_terms=["zebra"], expected_paths=[heavy[0]]),
    ], out="ds-miss")
    code_fail = cli.main([
        "run", "--dataset", str(ds_miss), "--partition", "holdout",
        "--modes", "manual", "--baseline", str(bad_baseline), "--gates",
    ])
    assert code_fail == 2
    # Without --gates, exit code remains 0.
    assert cli.main([
        "run", "--dataset", str(ds_miss), "--partition", "holdout",
        "--modes", "manual", "--baseline", str(bad_baseline),
    ]) == 0

    # CLI: --modes auto on a dataset with no manual evaluation prints auto count and keeps exit 0 without --gates.
    assert cli.main(["run", "--dataset", str(ds), "--partition", "holdout", "--modes", "auto"]) == 0
    assert "scored 11 auto cases" in capsys.readouterr().out

    # Only 1 auto negative case with 0 false injections must be n/a (below spec 8.6 10-case floor), not pass.
    ds_one_neg = _dataset(proj, tmp_path, clock, [
        _case(id="one-neg", partition="holdout", mode="auto", prompt="unrelated zebra token", baseline_terms=["zebra"]),
    ], out="ds-one-neg")
    one_neg_report = _run(ds_one_neg, tmp_path, partition="holdout", clock=clock, modes=("auto",))
    neg_gate = next(g for g in one_neg_report.gates if g["name"] == "negative_false_injection")
    assert neg_gate["status"] == "n/a"
    assert "不足 spec 8.6 要求的初始 10 個負例下限" in neg_gate["detail"]

    # Invalid baseline JSON, mismatched baseline partition, or invalid modes fail loudly with exit 1 / ValueError.
    corrupt_baseline = tmp_path / "corrupt.json"
    corrupt_baseline.write_text("{not-json", encoding="utf-8")
    assert cli.main([
        "run", "--dataset", str(ds), "--partition", "holdout", "--baseline", str(corrupt_baseline),
    ]) == 1
    assert "eval: invalid baseline report JSON" in capsys.readouterr().err
    cal_baseline = tmp_path / "cal.json"
    cal_baseline.write_text(json.dumps({"partition": "calibration", "metrics": {"new_search": {"group_recall@5": 1.0}}}), encoding="utf-8")
    assert cli.main([
        "run", "--dataset", str(ds), "--partition", "holdout", "--baseline", str(cal_baseline),
    ]) == 1
    assert "baseline report partition must be 'holdout'" in capsys.readouterr().err
    with pytest.raises(ValueError, match="modes must be"):
        _run(ds, tmp_path, partition="holdout", modes=("bogus",))

    # Auto gate failure with --modes auto --gates exits 2.
    ds_auto_fail = _dataset(proj, tmp_path, clock, [
        _case(id="af", partition="calibration", mode="auto", prompt="reviewable commits", baseline_terms=["reviewable"]),
    ], out="ds-auto-fail")
    assert cli.main(["run", "--dataset", str(ds_auto_fail), "--partition", "calibration", "--modes", "auto", "--gates"]) == 2
    assert "eval: gates failed: negative_false_injection" in capsys.readouterr().err


@pytest.mark.parametrize(
    "raw_recall_json",
    ["-1", "1.5", "true", '"0.8"', '"NaN"', "NaN", "Infinity", "-Infinity"],
)
def test_cli_rejects_invalid_baseline_recall_values(indexed_project, tmp_path, clock, capsys, raw_recall_json):
    ds = _dataset(indexed_project, tmp_path, clock, [
        _case(id="m1", partition="holdout", mode="manual", prompt="marmalade", baseline_terms=["marmalade"]),
    ])
    bad_baseline = tmp_path / "invalid_recall_baseline.json"
    bad_baseline.write_text(
        f'{{"partition": "holdout", "metrics": {{"new_search": {{"group_recall@5": {raw_recall_json}}}}}}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="group_recall@5 must be a finite number in \\[0, 1\\]"):
        _run(ds, tmp_path, partition="holdout", baseline=bad_baseline)
    assert _eval_cli().main([
        "run", "--dataset", str(ds), "--partition", "holdout", "--baseline", str(bad_baseline),
    ]) == 1
    assert "group_recall@5 must be a finite number in [0, 1]" in capsys.readouterr().err


def test_run_auto_and_all_touch_nothing_outside_dataset_and_workdir(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    (proj.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump({
        "hint_version": "t-permissive", "min_score": 0.0, "min_coverage": 0.0, "min_authority": "auto-memory",
        "excluded_lifecycles": ["superseded"], "max_gap_from_top": 1000.0, "max_hints": 3, "max_total_chars": 1500,
        "max_excerpt_chars": 300, "max_summary_chars": 200, "min_prompt_chars": 4, "search_limit": 20,
    }), encoding="utf-8")
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    deploy = _row(proj, "approved-memory", "deploy-active.md")
    cases = [
        _case(id="m", prompt="marmalade deployment", baseline_terms=["marmalade"], expected_paths=[heavy[0]]),
        _case(id="a", mode="auto", prompt="pipeline job", baseline_terms=["pipeline"], expected_paths=[deploy[0]]),
    ]
    _freeze(proj, tmp_path, clock, cases)
    ds = tmp_path / "ds"
    work = tmp_path / "work"
    work.mkdir()
    for name in ("approved", "mirror", "review", "auto-memory", "scan", "auto-plain", "auto-canon", "state", "config"):
        shutil.rmtree(tmp_path / name)

    audit_all = _AUDIT_SCRIPT.replace(
        'run_eval(Path(dataset), partition="calibration", workdir=Path(workdir))',
        'run_eval(Path(dataset), partition="calibration", workdir=Path(workdir), modes=("manual", "auto"))',
    )
    script = tmp_path / "scripts" / "audit_all.py"
    script.parent.mkdir()
    script.write_text(audit_all)
    src = Path(__file__).resolve().parent.parent.parent / "src"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(script), str(ds), str(work), str(src), str(src.parent)],
        capture_output=True, text=True, cwd=tmp_path / "work", env=env, check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["bad"] == []
    assert result["connects"] and all(Path(c).resolve().is_relative_to(work.resolve()) for c in result["connects"])
