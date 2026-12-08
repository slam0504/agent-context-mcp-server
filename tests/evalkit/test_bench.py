"""Tests for C5: synthetic latency and hook benchmark module and CLI."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SCRIPT = _REPO_ROOT / "scripts" / "bench_latency.py"


@pytest.fixture(scope="module")
def bench_cli():
    spec = importlib.util.spec_from_file_location("bench_latency", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules[spec.name]


def test_percentile_nearest_rank_and_validation():
    from agent_context.evalkit.bench import percentile

    assert percentile([7.0], 0.95) == 7.0
    assert percentile([10.0, 2.0, 6.0, 4.0, 8.0, 1.0, 3.0, 5.0, 7.0, 9.0], 0.5) == 5.0
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0], 0.95) == 10.0
    assert percentile([1.0, 2.0, 3.0], 0.0) == 1.0
    assert percentile([1.0, 2.0, 3.0], 1.0) == 3.0

    with pytest.raises(ValueError):
        percentile([], 0.5)
    for bad_q in (-0.01, 1.01, float("nan"), True):
        with pytest.raises(ValueError):
            percentile([1.0, 2.0], bad_q)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (None, "none"),
        ("", "none"),
        ("   ", "none"),
        ("short_prompt", "expected"),
        ("skip:short_prompt", "expected"),
        ("slash_command", "expected"),
        ("skip:slash_command", "expected"),
        ("not_clean", "expected"),
        ("stale", "expected"),
        ("notice_seen", "expected"),
        ("no_candidates", "expected"),
        ("no_hints", "expected"),
        ("no_hint", "expected"),
        ("mode_off", "expected"),
        ("off", "expected"),
        ("shadow", "expected"),
        ("seen", "expected"),
        ("no_session_id", "expected"),
        ("abort: off", "expected"),
        ("deadline:wake", "technical"),
        ("deadline:observe", "technical"),
        ("deadline:search", "technical"),
        ("deadline:adopt", "technical"),
        ("deadline:watchdog", "technical"),
        ("deadline:commit", "technical"),
        ("stdin_timeout", "technical"),
        ("timeout", "technical"),
        ("deadline_exceeded", "technical"),
        ("error:RuntimeError", "technical"),
        ("exception", "technical"),
        ("query:deadline_exceeded", "technical"),
        ("query:index_unavailable", "technical"),
        ("resource_exhausted", "technical"),
        ("no_output", "technical"),
        ("unexpected_unknown_failure", "technical"),
    ],
)
def test_classify_skip_reason_boundaries(reason: str | None, expected: str):
    from agent_context.evalkit.bench import classify_skip_reason

    assert classify_skip_reason(reason) == expected


def test_evaluate_latency_gates_boundaries_and_c1_shape():
    from agent_context.evalkit.bench import evaluate_latency_gates

    gates_pass = evaluate_latency_gates(
        hook_no_deadline_p95_ms=250.0,
        hook_no_deadline_valid_runs=100,
        hook_no_deadline_failed_runs=0,
        hook_deadline_runs=100,
        hook_deadline_technical_skips=1,
        reader_under_writer_runs=5,
        reader_under_writer_errors=0,
        reader_under_writer_overlapping_reads=5,
        reader_under_writer_writer_iterations=2,
    )
    assert [g["name"] for g in gates_pass] == [
        "hook_no_deadline_p95",
        "hook_deadline_technical_skip_rate",
        "reader_under_writer_validity",
    ]
    for gate in gates_pass:
        assert set(gate) == {"name", "threshold", "observed", "status", "detail"}
        assert gate["status"] == "pass"
        assert "合成資料量測，不代表真實語料" in gate["detail"]

    gates_fail = evaluate_latency_gates(
        hook_no_deadline_p95_ms=250.1,
        hook_deadline_runs=200,
        hook_deadline_technical_skips=3,
        reader_under_writer_runs=5,
        reader_under_writer_errors=1,
        reader_under_writer_overlapping_reads=0,
        reader_under_writer_writer_iterations=1,
    )
    assert gates_fail[0]["status"] == "fail"
    assert gates_fail[0]["observed"] == 250.1
    assert gates_fail[1]["status"] == "fail"
    assert gates_fail[1]["observed"] == pytest.approx(0.015)
    assert gates_fail[2]["status"] == "fail"

    gates_na = evaluate_latency_gates(
        hook_no_deadline_p95_ms=None,
        hook_deadline_runs=99,
        hook_deadline_technical_skips=5,
    )
    assert gates_na[0]["status"] == "n/a"
    assert gates_na[0]["observed"] is None
    assert gates_na[1]["status"] == "n/a"
    assert "100" in gates_na[1]["detail"]
    assert "8.6" in gates_na[1]["detail"]
    assert gates_na[2]["status"] == "n/a"
    assert gates_na[2]["observed"] is None

    # Failed runs or zero valid runs must fail hook_no_deadline_p95 even when p95 <= 250ms
    gates_partial_fail = evaluate_latency_gates(
        hook_no_deadline_p95_ms=120.0,
        hook_no_deadline_valid_runs=4,
        hook_no_deadline_failed_runs=1,
        hook_no_deadline_failure_reasons=["exit:1"],
    )
    assert gates_partial_fail[0]["status"] == "fail"
    assert "failed_runs=1" in gates_partial_fail[0]["detail"]
    assert "exit:1" in gates_partial_fail[0]["detail"]

    # All technical failures in hook_deadline must fail even when runs < 100
    gates_all_tech_fail = evaluate_latency_gates(
        hook_deadline_runs=3,
        hook_deadline_technical_skips=3,
    )
    assert gates_all_tech_fail[1]["status"] == "fail"
    assert gates_all_tech_fail[1]["observed"] == 1.0


def test_bench_module_does_not_import_mcp_or_scripts():
    probe = (
        "import json, sys; "
        "import agent_context.evalkit.bench; "
        "print(json.dumps(sorted(m for m in sys.modules if m == 'mcp' or m.startswith('mcp.') "
        "or m == 'agent_context.mcp_server' or m.startswith('scripts'))))"
    )
    env = {"PYTHONPATH": str(_REPO_ROOT / "src"), "PATH": ""}
    completed = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == []


def test_cli_all_suites_json_and_md_and_isolation(bench_cli, tmp_path: Path, capsys, monkeypatch):
    work_cwd = tmp_path / "cwd"
    work_cwd.mkdir()
    monkeypatch.chdir(work_cwd)

    fake_home = tmp_path / "isolated_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))

    exit_code = bench_cli.main(["--suite", "all", "--runs", "3", "--format", "json"])
    assert exit_code == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert report["mode"] == "synthetic"
    assert "合成資料量測，不代表真實語料" in report["disclaimer"]
    assert "bench_sync.py" in report["disclaimer"]
    assert report["complements"] == "scripts/bench_sync.py"
    assert set(report["suites"]) == {"hook_no_deadline", "hook_deadline", "search_cold", "reader_under_writer"}

    for name, suite in report["suites"].items():
        assert suite["runs"] == 3, name
        expected_samples = suite["overlapping_reads"] if name == "reader_under_writer" else 3
        assert len(suite["samples_ms"]) == expected_samples, name
        assert suite["min_ms"] <= suite["p50_ms"] <= suite["p95_ms"] <= suite["max_ms"]
        assert suite["min_ms"] <= suite["mean_ms"] <= suite["max_ms"]

    assert report["suites"]["hook_no_deadline"]["valid_runs"] == 3
    assert report["suites"]["hook_no_deadline"]["failed_runs"] == 0
    assert report["suites"]["hook_no_deadline"]["injected_count"] == 3
    assert report["suites"]["hook_deadline"]["deadline_ms"] == 300
    assert report["suites"]["hook_deadline"]["expected_skips"] == 0
    reader_suite = report["suites"]["reader_under_writer"]
    assert reader_suite["valid_runs"] == 3
    assert reader_suite["errors"] == 0
    assert reader_suite["writer_iterations"] >= 1
    assert reader_suite["overlapping_reads"] >= 1
    assert reader_suite["overlapping_reads"] + reader_suite["non_overlapping_reads"] == reader_suite["valid_runs"]
    assert len(reader_suite["samples_ms"]) == reader_suite["overlapping_reads"]
    assert "query.engine.search" in reader_suite["measurement_boundary"]
    assert "mcp_server.py" in reader_suite["measurement_boundary"]
    assert "JSON-RPC" in reader_suite["measurement_boundary"]

    gates = {g["name"]: g for g in report["gates"]}
    assert set(gates) == {
        "hook_no_deadline_p95",
        "hook_deadline_technical_skip_rate",
        "reader_under_writer_validity",
    }
    assert gates["hook_deadline_technical_skip_rate"]["status"] == "n/a"
    assert gates["reader_under_writer_validity"]["status"] == "pass"
    for gate in gates.values():
        assert set(gate) == {"name", "threshold", "observed", "status", "detail"}
        assert "合成資料量測，不代表真實語料" in gate["detail"]

    # Nothing touched inside fake_home
    assert list(fake_home.iterdir()) == []

    # Markdown output to file (including reader measurement_boundary)
    from agent_context.evalkit.bench import render_markdown

    all_md = render_markdown(report)
    assert "measurement_boundary" in all_md
    assert "query.engine.search" in all_md
    assert "overlapping_reads=" in all_md
    assert "non_overlapping_reads=" in all_md

    out_md = tmp_path / "sub" / "report.md"
    exit_md = bench_cli.main(["--suite", "search", "--runs", "2", "--format", "md", "--out", str(out_md)])
    assert exit_md == 0
    md_text = out_md.read_text(encoding="utf-8")
    assert "合成資料量測，不代表真實語料" in md_text
    assert "scripts/bench_sync.py" in md_text
    assert "search_cold" in md_text


def test_cli_enforce_returns_2_on_failed_gate_and_0_without_enforce(bench_cli, monkeypatch, capsys):
    fake_report: dict[str, Any] = {
        "mode": "synthetic",
        "disclaimer": "合成資料量測，不代表真實語料；與 scripts/bench_sync.py 互補",
        "complements": "scripts/bench_sync.py",
        "python_version": "3.13",
        "platform": "test",
        "runs_requested": 100,
        "suites": {
            "hook_no_deadline": {"runs": 100, "p50_ms": 120.0, "p95_ms": 280.0, "min_ms": 90.0, "max_ms": 300.0, "samples_ms": [280.0]},
        },
        "gates": [
            {
                "name": "hook_no_deadline_p95",
                "threshold": "<= 250.0 ms",
                "observed": 280.0,
                "status": "fail",
                "detail": "p95=280.00 ms; 合成資料量測，不代表真實語料",
            },
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": "<= 0.01",
                "observed": None,
                "status": "n/a",
                "detail": "未執行; 合成資料量測，不代表真實語料",
            },
        ],
    }
    monkeypatch.setattr("agent_context.evalkit.bench.run_benchmarks", lambda **kwargs: dict(fake_report))

    assert bench_cli.main(["--suite", "hook", "--runs", "100", "--format", "json"]) == 0
    capsys.readouterr()
    assert bench_cli.main(["--suite", "hook", "--runs", "100", "--format", "json", "--enforce"]) == 2
    capsys.readouterr()


def test_cli_execution_error_returns_1(bench_cli, monkeypatch, capsys):
    assert bench_cli.main(["--suite", "hook", "--runs", "0", "--format", "json"]) == 1
    assert capsys.readouterr().err

    def boom(**kwargs):
        raise RuntimeError("synthetic boom")

    monkeypatch.setattr("agent_context.evalkit.bench.run_benchmarks", boom)
    assert bench_cli.main(["--suite", "hook", "--runs", "2", "--format", "json"]) == 1
    assert "synthetic boom" in capsys.readouterr().err


def test_hook_deadline_shadow_mode_records_decisions(tmp_path: Path):
    from agent_context.evalkit.bench import run_benchmarks

    report = run_benchmarks(suites=("hook_deadline",), runs=2, hook_mode="shadow", workdir=tmp_path)
    suite = report["suites"]["hook_deadline"]
    assert suite["hook_mode"] == "shadow"
    assert suite["runs"] == 2
    assert suite["valid_runs"] == 2
    assert suite["nonzero_exits"] == 0
    assert suite["injected_count"] == 2
    assert suite["technical_skips"] == 0
    assert suite["expected_skips"] == 0


def test_hook_no_deadline_all_nonzero_exit_fails_gate_and_enforce(bench_cli, tmp_path: Path, monkeypatch, capsys):
    from agent_context.evalkit import bench

    monkeypatch.chdir(tmp_path)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, returncode=1, stdout=b"", stderr=b"boom")

    monkeypatch.setattr(bench.subprocess, "run", fake_run)

    exit_code = bench_cli.main(["--suite", "hook", "--runs", "3", "--format", "json", "--enforce"])
    assert exit_code == 2
    report = json.loads(capsys.readouterr().out)

    suite = report["suites"]["hook_no_deadline"]
    assert suite["runs"] == 3
    assert suite["valid_runs"] == 0
    assert suite["failed_runs"] == 3
    assert suite["injected_count"] == 0
    assert suite["samples_ms"] == []
    assert suite["p95_ms"] is None
    assert suite["unexpected_skips"] == ["exit:1", "exit:1", "exit:1"]

    gates = {g["name"]: g for g in report["gates"]}
    assert gates["hook_no_deadline_p95"]["status"] == "fail"
    assert gates["hook_no_deadline_p95"]["observed"] is None
    assert "failed_runs=3" in gates["hook_no_deadline_p95"]["detail"]


def test_hook_deadline_all_nonzero_exit_fails_gate_and_enforce(bench_cli, tmp_path: Path, monkeypatch, capsys):
    from agent_context.evalkit import bench

    monkeypatch.chdir(tmp_path)

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, returncode=1, stdout=b"", stderr=b"boom")

    monkeypatch.setattr(bench.subprocess, "run", fake_run)

    exit_code = bench_cli.main(["--suite", "deadline", "--runs", "3", "--format", "json", "--enforce"])
    assert exit_code == 2
    report = json.loads(capsys.readouterr().out)

    suite = report["suites"]["hook_deadline"]
    assert suite["runs"] == 3
    assert suite["valid_runs"] == 0
    assert suite["nonzero_exits"] == 3
    assert suite["technical_skips"] == 3
    assert suite["technical_skip_rate"] == 1.0
    assert suite["samples_ms"] == []

    gates = {g["name"]: g for g in report["gates"]}
    assert gates["hook_deadline_technical_skip_rate"]["status"] == "fail"


def test_reader_under_writer_delayed_writer_no_overlap_fails_enforce(bench_cli, tmp_path: Path, monkeypatch, capsys):
    from agent_context.evalkit import bench

    monkeypatch.chdir(tmp_path)
    delayed_writer_code = """
import sys
import time
from pathlib import Path

ready_file = Path(sys.argv[3])
stop_file = Path(sys.argv[4])
count_file = Path(sys.argv[6])
intervals_file = Path(sys.argv[7])

# Signal ready BEFORE doing any write, then wait until reader finishes (stop_file exists)
ready_file.write_text("ready", encoding="utf-8")
while not stop_file.exists():
    time.sleep(0.005)

start_ns = time.monotonic_ns()
time.sleep(0.01)
end_ns = time.monotonic_ns()
intervals_file.write_text(f"{start_ns},{end_ns}\\n", encoding="utf-8")
count_file.write_text("1", encoding="utf-8")
"""
    monkeypatch.setattr(bench, "_WRITER_LOOP_CODE", delayed_writer_code)

    exit_code = bench_cli.main(["--suite", "reader", "--runs", "3", "--format", "json", "--enforce"])
    assert exit_code == 2
    report = json.loads(capsys.readouterr().out)

    suite = report["suites"]["reader_under_writer"]
    assert suite["valid_runs"] == 3
    assert suite["errors"] == 0
    assert suite["writer_iterations"] == 1
    assert suite["overlapping_reads"] == 0
    assert suite["non_overlapping_reads"] == 3
    assert suite["samples_ms"] == []
    assert suite["p50_ms"] is None
    assert suite["p95_ms"] is None
    assert suite["min_ms"] is None
    assert suite["max_ms"] is None
    assert suite["mean_ms"] is None

    gates = {g["name"]: g for g in report["gates"]}
    assert gates["reader_under_writer_validity"]["status"] == "fail"


def test_reader_under_writer_partial_overlap_excludes_non_overlapping_samples(tmp_path: Path, monkeypatch):
    import io
    from types import SimpleNamespace
    from agent_context.evalkit import bench

    assert bench._overlaps_any(10, 20, [(0, 10), (20, 30)]) is False
    assert bench._overlaps_any(10, 20, [(15, 25)]) is True

    ws = bench._SyntheticWorkspace(
        root=tmp_path,
        home_dir=tmp_path / "home",
        project_dir=tmp_path / "project",
        corpus_dir=tmp_path / "project" / "docs",
        config_dir=tmp_path / "config",
        local_config_path=tmp_path / "sources.local.yaml",
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state" / "index.db",
        env={},
    )

    monkeypatch.setattr(bench, "load_config", lambda *_args, **_kwargs: SimpleNamespace(overrides={}))
    monkeypatch.setattr(bench, "load_ranker_config", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(bench.StateLayout, "for_config", staticmethod(lambda _cfg: object()))
    monkeypatch.setattr(bench, "resolve_project_context", lambda **_kwargs: object())
    monkeypatch.setattr(bench, "search", lambda *_args, **_kwargs: SimpleNamespace(results=[{"doc": "synthetic"}]))

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            self.ready_file = Path(cmd[5])
            self.count_file = Path(cmd[8])
            self.intervals_file = Path(cmd[9])
            self.returncode = 0
            self.stderr = io.BytesIO(b"")
            self.ready_file.write_text("ready", encoding="utf-8")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def poll(self):
            return None

        def communicate(self, timeout=None):
            # Single writer window [0ms, 150ms]
            self.intervals_file.write_text("0,150000000\n", encoding="utf-8")
            self.count_file.write_text("1", encoding="utf-8")
            return (b"", b"")

    monkeypatch.setattr(bench.subprocess, "Popen", FakePopen)

    # 1 overlapping read taking 100ms ([10ms, 110ms]) + 99 non-overlapping reads taking 1ms each (>= 200ms)
    timestamps = [10_000_000, 110_000_000]
    for i in range(99):
        start_ns = 200_000_000 + i * 2_000_000
        timestamps.extend([start_ns, start_ns + 1_000_000])
    ts_iter = iter(timestamps)
    monkeypatch.setattr(bench.time, "monotonic_ns", lambda: next(ts_iter))

    result = bench._bench_reader_under_writer(ws, runs=100)
    assert result["runs"] == 100
    assert result["valid_runs"] == 100
    assert result["errors"] == 0
    assert result["writer_iterations"] == 1
    assert result["overlapping_reads"] == 1
    assert result["non_overlapping_reads"] == 99
    assert result["samples_ms"] == [100.0]
    assert result["p50_ms"] == 100.0
    assert result["p95_ms"] == 100.0
    assert result["min_ms"] == 100.0
    assert result["max_ms"] == 100.0
    assert result["mean_ms"] == 100.0


@pytest.mark.parametrize("failure_mode", ["exception", "empty_results"])
def test_reader_under_writer_query_failures_fail_enforce(
    bench_cli, tmp_path: Path, monkeypatch, capsys, failure_mode: str
):
    from agent_context.evalkit import bench
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)

    def fake_search(*args, **kwargs):
        if failure_mode == "exception":
            raise RuntimeError("simulated reader failure")
        return SimpleNamespace(results=[])

    monkeypatch.setattr(bench, "search", fake_search)

    exit_code = bench_cli.main(["--suite", "reader", "--runs", "2", "--format", "json", "--enforce"])
    assert exit_code == 2
    report = json.loads(capsys.readouterr().out)

    suite = report["suites"]["reader_under_writer"]
    assert suite["errors"] == 2
    assert suite["valid_runs"] == 0
    assert suite["samples_ms"] == []
    assert suite["overlapping_reads"] == 0
    assert suite["non_overlapping_reads"] == 0

    gates = {g["name"]: g for g in report["gates"]}
    assert gates["reader_under_writer_validity"]["status"] == "fail"


def test_default_workdir_uses_project_scratch_and_cleans_up(tmp_path: Path, monkeypatch):
    from agent_context.evalkit import bench

    monkeypatch.chdir(tmp_path)
    forbidden_tmpdir = tmp_path / "forbidden-system-tmp"
    monkeypatch.setenv("TMPDIR", str(forbidden_tmpdir))

    observed_roots: list[Path] = []
    observed_env_tmpdirs: list[str] = []
    real_build = bench._build_synthetic_workspace

    def spy_build(root: Path, *, hook_mode="on"):
        ws = real_build(root, hook_mode=hook_mode)
        observed_roots.append(ws.root)
        observed_env_tmpdirs.append(ws.env["TMPDIR"])
        assert ws.root.exists()
        return ws

    monkeypatch.setattr(bench, "_build_synthetic_workspace", spy_build)

    report = bench.run_benchmarks(suites=("search_cold",), runs=1, workdir=None)
    assert report["suites"]["search_cold"]["runs"] == 1

    expected_base = (tmp_path / ".scratch" / "bench-latency").resolve()
    assert len(observed_roots) == 1
    assert observed_roots[0].resolve().parent == expected_base
    assert observed_env_tmpdirs[0].startswith(str(observed_roots[0]))
    assert not observed_roots[0].exists()
    assert expected_base.exists()
    assert list(expected_base.iterdir()) == []
    assert not forbidden_tmpdir.exists()
