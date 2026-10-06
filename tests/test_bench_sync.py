import datetime
import importlib.util
import os
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "bench_sync.py"


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location("bench_sync", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass resolves string annotations through sys.modules
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def _report_path(output_dir: Path, mode: str) -> Path:
    return output_dir / f"bench-{datetime.date.today().isoformat()}-{mode}.md"


def test_percentile_uses_nearest_rank(bench):
    samples = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    assert bench.percentile(samples, 0.5) == 5.0
    assert bench.percentile(samples, 0.95) == 10.0
    assert bench.percentile([7.0], 0.95) == 7.0


def test_default_iterations_are_100_for_synthetic_and_small_for_real_source(bench, monkeypatch, tmp_path):
    seen = []

    def _fake_synthetic(workdir, files, iterations):
        seen.append(("synthetic", iterations))
        return [], "fake"

    def _fake_real(config, workdir, iterations):
        seen.append(("real-source", iterations))
        return [], "fake"

    monkeypatch.setattr(bench, "run_synthetic", _fake_synthetic)
    monkeypatch.setattr(bench, "run_real_source", _fake_real)
    monkeypatch.setattr(bench, "load_config", lambda config_dir, local_config: None)

    assert bench.main(["--output-dir", str(tmp_path)]) == 0
    assert bench.main(["--mode", "real-source", "--authorized-by-user", "--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)]) == 0

    assert seen == [("synthetic", 100), ("real-source", 5)]


def test_synthetic_mode_runs_every_case_and_writes_a_report(bench, tmp_path, capsys):
    exit_code = bench.main(["--files", "4", "--iterations", "3", "--output-dir", str(tmp_path / "out")])

    assert exit_code == 0
    report = _report_path(tmp_path / "out", "synthetic").read_text(encoding="utf-8")
    assert "- Python: " in report and "- git: " in report and "- OS: " in report
    assert "4 generated markdown files" in report
    for case in (
        "first rebuild", "reconcile, no change", "reconcile, 3 files changed",
        "index --paths, content changed", "index --paths, content unchanged",
    ):
        row = next(line for line in report.splitlines() if line.startswith(f"| {case} |"))
        assert row.split("|")[2].strip() == "3"  # n == iterations
        assert f"## cProfile: {case}" in report
    assert "p50" in report and "p95" in report


def test_synthetic_mode_never_touches_the_directory_a_user_would_point_at(bench, tmp_path):
    out = tmp_path / "out"
    before = set(os.listdir(tmp_path))

    assert bench.main(["--files", "2", "--iterations", "1", "--output-dir", str(out)]) == 0

    assert set(os.listdir(tmp_path)) == before | {"out"}


def test_synthetic_mode_rejects_a_user_configuration(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


@pytest.mark.parametrize("flags", [["--iterations", "0"], ["--files", "0"]])
def test_non_positive_sizes_are_rejected(bench, tmp_path, flags):
    with pytest.raises(SystemExit) as excinfo:
        bench.main([*flags, "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_requires_an_explicit_local_config(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--mode", "real-source", "--authorized-by-user", "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_requires_per_run_authorization(bench, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        bench.main(["--mode", "real-source", "--local-config", str(tmp_path / "x.yaml"), "--output-dir", str(tmp_path)])

    assert excinfo.value.code == 2


def test_real_source_mode_reports_a_config_error_without_reading_anything(bench, tmp_path, capsys):
    exit_code = bench.main([
        "--mode", "real-source", "--authorized-by-user", "--local-config", str(tmp_path / "missing.yaml"),
        "--config-dir", str(tmp_path / "missing-config"), "--output-dir", str(tmp_path / "out"),
    ])

    assert exit_code == 2
    assert "bench_sync:" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_real_source_mode_only_runs_read_only_cases_and_leaves_the_corpus_alone(bench, tmp_path):
    # tmp_path stands in for the "real" corpus here -- the test never reads the user's own data.
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")
    original_state_dir = tmp_path / "original-state"
    local = {
        "roots": [{"source_root_id": "real", "kind": "approved_memory", "path": str(corpus), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(original_state_dir), "db_path": str(original_state_dir / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    corpus_before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.iterdir()}

    exit_code = bench.main([
        "--mode", "real-source", "--authorized-by-user", "--iterations", "2",
        "--config-dir", str(config_dir), "--local-config", str(local_path), "--output-dir", str(tmp_path / "out"),
    ])

    assert exit_code == 0
    report = _report_path(tmp_path / "out", "real-source").read_text(encoding="utf-8")
    table_rows = [line for line in report.split("## cProfile")[0].splitlines() if line.startswith("| ") and not line.startswith(("| case", "|---"))]
    assert [row.split("|")[1].strip() for row in table_rows] == [
        "first rebuild", "reconcile, no change", "index --paths, content unchanged",
    ]  # no case that mutates the corpus
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.iterdir()} == corpus_before
    assert not original_state_dir.exists()  # only the temp directory ever held a DB
