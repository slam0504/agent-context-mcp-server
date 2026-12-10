"""Tests for scripts/verify_mvp.py (Plan 5 M6 / C6)."""
from __future__ import annotations

import getpass
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_mvp.py"
USERS_PREFIX = "/" + "Users/"


def _load_verify_module():
    spec = importlib.util.spec_from_file_location("verify_mvp", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    return module


@pytest.fixture
def verify_mod():
    mod = _load_verify_module()
    yield mod
    sys.modules.pop("verify_mvp", None)


def _write_clean_repo_fixture(root: Path, *, mode: str = "off", log_prompt_text: bool = False) -> Path:
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    local_example = {
        "roots": [],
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
            "mode": mode,
            "log_prompt_text": log_prompt_text,
        },
        "state_dir": "/ABSOLUTE/PATH/TO/state",
        "db_path": "/ABSOLUTE/PATH/TO/state/index.db",
    }
    (config_dir / "sources.local.example.yaml").write_text(
        yaml.safe_dump(local_example, sort_keys=False),
        encoding="utf-8",
    )
    (root / "README.md").write_text("clean documentation with reason_code\n", encoding="utf-8")
    return root


def test_path_leak_scan_clean_and_excluded_dirs(tmp_path: Path, verify_mod):
    repo = _write_clean_repo_fixture(tmp_path)
    (repo / "src_file.py").write_text(
        "reason_code = 'reasoning'\n"
        f"example_path = '{USERS_PREFIX}example/workspace'\n"
        f"me_path = '{USERS_PREFIX}me/repo'\n"
        f"someone_path = '{USERS_PREFIX}someone/file.py'\n"
        f"x_path = '{USERS_PREFIX}x/y'\n",
        encoding="utf-8",
    )
    # Excluded directories must not be scanned in non-git walk mode.
    for excluded in (".git", ".venv", ".scratch", "__pycache__", ".pytest_cache", "eval/local"):
        d = repo / excluded
        d.mkdir(parents=True, exist_ok=True)
        (d / "ignored.txt").write_text(f"{USERS_PREFIX}alice/secret\n", encoding="utf-8")

    result = verify_mod.step_path_leak_scan(repo)
    assert result.status == "PASS"
    assert "scanned_files=" in result.summary
    assert result.detail["scanned_files"] == 3
    assert "既有基線歷史檔案" in result.summary


def test_path_leak_scan_fails_on_non_placeholder_users_path(tmp_path: Path, verify_mod):
    repo = _write_clean_repo_fixture(tmp_path)
    (repo / "leak.py").write_text(f"path = '{USERS_PREFIX}alice/secret'\n", encoding="utf-8")

    result = verify_mod.step_path_leak_scan(repo)
    assert result.status == "FAIL"
    assert "leak.py" in result.summary


def test_path_leak_scan_fails_on_current_home_boundary(tmp_path: Path, verify_mod):
    repo = _write_clean_repo_fixture(tmp_path)
    home_str = str(Path.home())
    (repo / "home_leak.txt").write_text(f"root={home_str}/foo\n", encoding="utf-8")

    result = verify_mod.step_path_leak_scan(repo)
    assert result.status == "FAIL"
    assert "home_leak.txt" in result.summary

    # Also fail when home_dir appears at end-of-line or before quote/backtick.
    repo2 = _write_clean_repo_fixture(tmp_path / "r2")
    (repo2 / "home_eol.txt").write_text(f"`{home_str}`\n", encoding="utf-8")
    result2 = verify_mod.step_path_leak_scan(repo2)
    assert result2.status == "FAIL"


def test_path_leak_scan_username_boundaries_and_reason_code(tmp_path: Path, verify_mod):
    username = getpass.getuser()

    # Composite words like reason_code must not false-positive even if username is a substring.
    clean_repo = _write_clean_repo_fixture(tmp_path / "clean")
    (clean_repo / "ok.py").write_text(
        "reason_code = 'ok'\n"
        "reasoning = True\n"
        "slug = '-Users-other-compound'\n",
        encoding="utf-8",
    )
    assert verify_mod.step_path_leak_scan(clean_repo, username=username).status == "PASS"

    # Standalone username, username@host, quoted username, and Users/<username>/ must all FAIL.
    samples = [
        f"owner = {username}\n",
        f"email = {username}@example.com\n",
        f'name = "{username}"\n',
        f"path = '{USERS_PREFIX}{username}/proj'\n",
    ]
    for idx, content in enumerate(samples):
        bad_repo = _write_clean_repo_fixture(tmp_path / f"bad_{idx}")
        (bad_repo / "bad.txt").write_text(content, encoding="utf-8")
        res = verify_mod.step_path_leak_scan(bad_repo, username=username)
        assert res.status == "FAIL", f"expected FAIL for {content!r}, got {res}"


def test_path_leak_scan_baseline_files_not_exempt_from_home_or_username(tmp_path: Path, verify_mod):
    username = getpass.getuser()
    home_str = str(Path.home())
    baseline_rel = "tests/adapters/test_codex.py"

    repo = _write_clean_repo_fixture(tmp_path / "base_home")
    target = repo / baseline_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"path = '{home_str}/real'\n", encoding="utf-8")
    assert verify_mod.step_path_leak_scan(repo, home_dir=Path(home_str), username=username).status == "FAIL"

    repo2 = _write_clean_repo_fixture(tmp_path / "base_user")
    target2 = repo2 / baseline_rel
    target2.parent.mkdir(parents=True, exist_ok=True)
    target2.write_text(f"author = {username}\n", encoding="utf-8")
    assert verify_mod.step_path_leak_scan(repo2, home_dir=Path(home_str), username=username).status == "FAIL"


@pytest.mark.parametrize(
    ("mode", "log_prompt_text", "expected_status"),
    [
        ("off", False, "PASS"),
        ("on", False, "FAIL"),
        ("shadow", False, "FAIL"),
        ("off", True, "FAIL"),
    ],
)
def test_auto_hint_default_off_variants(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    log_prompt_text: bool,
    expected_status: str,
):
    repo = _write_clean_repo_fixture(tmp_path, mode=mode, log_prompt_text=log_prompt_text)
    monkeypatch.setenv("AGENT_CONTEXT_AUTO_HINT", "on")
    result = verify_mod.step_auto_hint_default_off(repo)
    assert result.status == expected_status


def _fake_bench_payload(
    gate_status: str,
    *,
    deadline_gate_status: str = "n/a",
    reader_gate_status: str = "pass",
    hook_no_deadline_failed_runs: int = 0,
    hook_no_deadline_valid_runs: int = 5,
    hook_deadline_nonzero_exits: int = 0,
    reader_errors: int = 0,
    reader_overlapping_reads: int = 5,
) -> dict[str, Any]:
    return {
        "mode": "synthetic",
        "disclaimer": "合成資料量測，不代表真實語料",
        "suites": {
            "hook_no_deadline": {
                "runs": 5,
                "p50_ms": 40.0,
                "p95_ms": 310.0 if gate_status == "fail" else 90.0,
                "valid_runs": hook_no_deadline_valid_runs,
                "failed_runs": hook_no_deadline_failed_runs,
            },
            "hook_deadline": {
                "runs": 5,
                "p50_ms": 35.0,
                "p95_ms": 80.0,
                "valid_runs": max(0, 5 - hook_deadline_nonzero_exits),
                "nonzero_exits": hook_deadline_nonzero_exits,
            },
            "search_cold": {"runs": 5, "p50_ms": 12.0, "p95_ms": 20.0},
            "reader_under_writer": {
                "runs": 5,
                "p50_ms": 3.0,
                "p95_ms": 5.0,
                "valid_runs": max(0, 5 - reader_errors),
                "errors": reader_errors,
                "overlapping_reads": reader_overlapping_reads,
            },
        },
        "gates": [
            {
                "name": "hook_no_deadline_p95",
                "threshold": "<= 250.0 ms",
                "observed": 310.0 if gate_status == "fail" else 90.0,
                "status": gate_status,
                "detail": "synthetic",
            },
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": "<= 0.01",
                "observed": 0.0,
                "status": deadline_gate_status,
                "detail": "synthetic",
            },
            {
                "name": "reader_under_writer_validity",
                "threshold": "errors == 0 and overlapping_reads >= 1",
                "observed": f"overlapping_reads={reader_overlapping_reads}, errors={reader_errors}",
                "status": reader_gate_status,
                "detail": "synthetic",
            },
        ],
    }


def _patch_other_steps_pass(monkeypatch: pytest.MonkeyPatch, verify_mod, *, fail_step: str | None = None) -> None:
    def _maker(name: str):
        def _fn(*args: Any, **kwargs: Any):
            status = "FAIL" if name == fail_step else "PASS"
            return verify_mod.StepResult(name=name, status=status, summary=f"mocked {status}")
        return _fn

    for fn_name, step_name in (
        ("step_pytest", "pytest"),
        ("step_synthetic_freeze", "synthetic_freeze"),
        ("step_eval_manual_and_auto", "eval_manual_and_auto"),
        ("step_shadow_analyze", "shadow_analyze"),
        ("step_bench_sync", "bench_sync"),
        ("step_path_leak_scan", "path_leak_scan"),
        ("step_auto_hint_default_off", "auto_hint_default_off"),
    ):
        monkeypatch.setattr(verify_mod, fn_name, _maker(step_name))


def test_bench_latency_report_only_vs_strict(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    repo = _write_clean_repo_fixture(tmp_path)
    _patch_other_steps_pass(monkeypatch, verify_mod)

    observed_cmds: list[list[str]] = []

    def fake_run_subprocess(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed_cmds.append(list(cmd))
        payload = json.dumps(_fake_bench_payload("fail"))
        rc = 2 if "--enforce" in cmd else 0
        return subprocess.CompletedProcess(cmd, rc, stdout=payload, stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", fake_run_subprocess)

    # Default (report-only): gate failure returns REPORT-ONLY and overall exit code 0.
    rc_report = verify_mod.main(["--repo-root", str(repo), "--bench-runs", "5"])
    out_report = capsys.readouterr().out
    assert rc_report == 0
    assert "--enforce" not in observed_cmds[-1]
    assert "REPORT-ONLY" in out_report
    assert "hook_no_deadline" in out_report
    assert "hook_no_deadline_p95=fail" in out_report

    # --strict-latency: passes --enforce, gate fail returns FAIL and overall exit code 1.
    rc_strict = verify_mod.main(["--repo-root", str(repo), "--bench-runs", "5", "--strict-latency"])
    out_strict = capsys.readouterr().out
    assert rc_strict == 1
    assert "--enforce" in observed_cmds[-1]
    assert "FAIL" in out_strict

    # Pure deadline skip-rate timing gate fail (with valid measurements) is REPORT-ONLY by default, FAIL under --strict-latency.
    def fake_deadline_skip_fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed_cmds.append(list(cmd))
        payload = _fake_bench_payload("pass", deadline_gate_status="fail", reader_gate_status="pass")
        rc = 2 if "--enforce" in cmd else 0
        return subprocess.CompletedProcess(cmd, rc, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", fake_deadline_skip_fail)
    assert verify_mod.main(["--repo-root", str(repo), "--bench-runs", "100"]) == 0
    assert "REPORT-ONLY" in capsys.readouterr().out
    assert verify_mod.main(["--repo-root", str(repo), "--bench-runs", "100", "--strict-latency"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_bench_latency_crash_or_invalid_json_always_fails(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
):
    repo = _write_clean_repo_fixture(tmp_path)
    _patch_other_steps_pass(monkeypatch, verify_mod)

    def crash_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="not json", stderr="boom")

    monkeypatch.setattr(verify_mod, "_run_subprocess", crash_run)
    assert verify_mod.main(["--repo-root", str(repo)]) == 1


@pytest.mark.parametrize(
    "failing_step",
    [
        "pytest",
        "synthetic_freeze",
        "eval_manual_and_auto",
        "shadow_analyze",
        "bench_sync",
        "path_leak_scan",
        "auto_hint_default_off",
    ],
)
def test_any_step_failure_returns_exit_1_without_silent_skip(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failing_step: str,
):
    repo = _write_clean_repo_fixture(tmp_path)
    _patch_other_steps_pass(monkeypatch, verify_mod, fail_step=failing_step)
    monkeypatch.setattr(
        verify_mod,
        "step_bench_latency",
        lambda *args, **kwargs: verify_mod.StepResult(
            name="bench_latency", status="REPORT-ONLY", summary="mocked report-only"
        ),
    )
    json_out = tmp_path / "summary.json"
    rc = verify_mod.main(["--repo-root", str(repo), "--json-out", str(json_out)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "FAIL" in out
    for step_name in verify_mod.STEP_ORDER:
        assert step_name in out
    report = json.loads(json_out.read_text(encoding="utf-8"))
    assert report["exit_code"] == 1
    assert report["overall_status"] == "fail"
    assert [s["name"] for s in report["steps"]] == list(verify_mod.STEP_ORDER)


def test_verify_mvp_end_to_end_smoke(tmp_path: Path):
    scratch_verify = REPO_ROOT / ".scratch" / "verify-mvp"
    before_entries = set(scratch_verify.iterdir()) if scratch_verify.is_dir() else set()
    json_out = tmp_path / "verify-mvp-smoke.json"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--pytest-target",
            "tests/test_smoke.py",
            "--bench-runs",
            "2",
            "--sync-iterations",
            "1",
            "--json-out",
            str(json_out),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

    expected_steps = (
        "pytest",
        "synthetic_freeze",
        "eval_manual_and_auto",
        "shadow_analyze",
        "bench_latency",
        "bench_sync",
        "path_leak_scan",
        "auto_hint_default_off",
    )
    for step_name in expected_steps:
        assert step_name in proc.stdout, f"missing {step_name} in stdout:\n{proc.stdout}"
    assert "REPORT-ONLY" in proc.stdout
    assert "PASS" in proc.stdout
    assert "FAIL" not in proc.stdout

    report = json.loads(json_out.read_text(encoding="utf-8"))
    assert report["overall_status"] == "pass"
    assert report["exit_code"] == 0
    assert report["strict_latency"] is False
    assert "合成" in report["disclaimer"]
    assert "off" in report["disclaimer"]
    assert [s["name"] for s in report["steps"]] == list(expected_steps)
    status_by_name = {s["name"]: s["status"] for s in report["steps"]}
    assert status_by_name["bench_latency"] == "REPORT-ONLY"
    for name in expected_steps:
        if name != "bench_latency":
            assert status_by_name[name] == "PASS", f"{name} -> {status_by_name[name]}"
    after_entries = set(scratch_verify.iterdir()) if scratch_verify.is_dir() else set()
    assert after_entries == before_entries


def test_eval_step_fails_on_gate_exit_2_and_shadow_step_fails_on_loss(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
):
    repo = _write_clean_repo_fixture(tmp_path)
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    (frozen / "manifest.yaml").write_text("case_count: 1\n", encoding="utf-8")

    def eval_gate_fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        rc = 2 if "--gates" in cmd else 0
        return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="gate failed")

    monkeypatch.setattr(verify_mod, "_run_subprocess", eval_gate_fail)
    eval_res = verify_mod.step_eval_manual_and_auto(repo, frozen, tmp_path / "scratch_eval", {})
    assert eval_res.status == "FAIL"
    assert "exit=2" in eval_res.summary

    def shadow_loss(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        payload = json.dumps({"loss_detected": True, "unmatched_begins": 1, "begin_count": 2, "decision_count": 1})
        return subprocess.CompletedProcess(cmd, 2, stdout=payload, stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", shadow_loss)
    shadow_res = verify_mod.step_shadow_analyze(repo, tmp_path / "scratch_shadow", {})
    assert shadow_res.status == "FAIL"
    assert "loss_detected=True" in shadow_res.summary


def test_pytest_env_does_not_force_tmpdir_inside_repo_root(tmp_path: Path, verify_mod, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TMPDIR", raising=False)
    pytest_env = verify_mod._subprocess_env(tmp_path, None)
    assert "TMPDIR" not in pytest_env
    scratch_env = verify_mod._subprocess_env(tmp_path, tmp_path / ".scratch" / "verify-mvp" / "tmp")
    assert Path(scratch_env["TMPDIR"]).is_relative_to(tmp_path)


def test_path_leak_scan_baseline_file_rejects_new_non_placeholder_users_path(tmp_path: Path, verify_mod):
    baseline_rel = "tests/adapters/test_codex.py"
    real_baseline_content = (REPO_ROOT / baseline_rel).read_text(encoding="utf-8")

    # Exact historical baseline lines in tests/adapters/test_codex.py must pass.
    repo_ok = _write_clean_repo_fixture(tmp_path / "ok")
    ok_target = repo_ok / baseline_rel
    ok_target.parent.mkdir(parents=True, exist_ok=True)
    ok_target.write_text(real_baseline_content, encoding="utf-8")
    res_ok = verify_mod.step_path_leak_scan(repo_ok)
    assert res_ok.status == "PASS", res_ok

    # Appending a new non-placeholder Users-prefixed path to the same baseline file must FAIL.
    repo_bad = _write_clean_repo_fixture(tmp_path / "bad_append")
    bad_target = repo_bad / baseline_rel
    bad_target.parent.mkdir(parents=True, exist_ok=True)
    bad_target.write_text(
        real_baseline_content + f"\nnew_leak = '{USERS_PREFIX}alice/NEW_SECRET'\n",
        encoding="utf-8",
    )
    res_bad = verify_mod.step_path_leak_scan(repo_bad)
    assert res_bad.status == "FAIL"
    assert baseline_rel in res_bad.summary
    assert any(h["rule"] == "non_placeholder_users_path" and h["file"] == baseline_rel for h in res_bad.detail["hits"])

    # Standalone simulated tests/adapters/test_codex.py with a new non-placeholder path must FAIL.
    repo_only_new = _write_clean_repo_fixture(tmp_path / "only_new")
    only_new_target = repo_only_new / baseline_rel
    only_new_target.parent.mkdir(parents=True, exist_ok=True)
    only_new_target.write_text(f"path = '{USERS_PREFIX}alice/NEW_SECRET'\n", encoding="utf-8")
    res_only_new = verify_mod.step_path_leak_scan(repo_only_new)
    assert res_only_new.status == "FAIL"
    assert any(
        h["rule"] == "non_placeholder_users_path" and h["file"] == baseline_rel
        for h in res_only_new.detail["hits"]
    )


def _patch_non_pytest_steps_pass(monkeypatch: pytest.MonkeyPatch, verify_mod) -> None:
    def _maker(name: str):
        def _fn(*args: Any, **kwargs: Any):
            return verify_mod.StepResult(name=name, status="PASS", summary="mocked PASS")
        return _fn

    for fn_name, step_name in (
        ("step_synthetic_freeze", "synthetic_freeze"),
        ("step_eval_manual_and_auto", "eval_manual_and_auto"),
        ("step_shadow_analyze", "shadow_analyze"),
        ("step_bench_sync", "bench_sync"),
        ("step_path_leak_scan", "path_leak_scan"),
        ("step_auto_hint_default_off", "auto_hint_default_off"),
    ):
        monkeypatch.setattr(verify_mod, fn_name, _maker(step_name))
    monkeypatch.setattr(
        verify_mod,
        "step_bench_latency",
        lambda *args, **kwargs: verify_mod.StepResult(
            name="bench_latency", status="REPORT-ONLY", summary="mocked report-only"
        ),
    )


def test_step_pytest_fails_on_skipped_tests_or_missing_xml(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
):
    repo = _write_clean_repo_fixture(tmp_path / "repo")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    def run_with_skip(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "--junitxml" in cmd
        xml_path = Path(cmd[cmd.index("--junitxml") + 1])
        xml_path.parent.mkdir(parents=True, exist_ok=True)
        xml_path.write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuites><testsuite name="pytest" tests="2" errors="0" failures="0" skipped="1"/></testsuites>\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed, 1 skipped in 0.01s\n", stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_with_skip)
    res_skip = verify_mod.step_pytest(repo, "tests", {}, scratch_dir=scratch)
    assert res_skip.status == "FAIL"
    assert res_skip.detail["skipped"] == 1

    _patch_non_pytest_steps_pass(monkeypatch, verify_mod)
    assert verify_mod.main(["--repo-root", str(repo)]) == 1

    def run_without_xml(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed in 0.01s\n", stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_without_xml)
    res_missing = verify_mod.step_pytest(repo, "tests", {}, scratch_dir=scratch)
    assert res_missing.status == "FAIL"
    assert verify_mod.main(["--repo-root", str(repo)]) == 1

    def run_zero_tests(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        xml_path = Path(cmd[cmd.index("--junitxml") + 1])
        xml_path.write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<testsuites><testsuite name="pytest" tests="0" errors="0" failures="0" skipped="0"/></testsuites>\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="no tests ran in 0.01s\n", stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_zero_tests)
    assert verify_mod.step_pytest(repo, "tests", {}, scratch_dir=scratch).status == "FAIL"

    def run_corrupt_xml(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        xml_path = Path(cmd[cmd.index("--junitxml") + 1])
        xml_path.write_text("<testsuites><broken", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed in 0.01s\n", stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_corrupt_xml)
    assert verify_mod.step_pytest(repo, "tests", {}, scratch_dir=scratch).status == "FAIL"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"suites": {}, "gates": []},
        {
            "suites": {
                "hook_no_deadline": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
                "hook_deadline": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
                "search_cold": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
            },
            "gates": _fake_bench_payload("pass", deadline_gate_status="pass")["gates"],
        },
        {
            "suites": {
                "hook_no_deadline": {"runs": 5, "p50_ms": 10.0, "p95_ms": None},
                "hook_deadline": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
                "search_cold": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
                "reader_under_writer": {"runs": 5, "p50_ms": 10.0, "p95_ms": 20.0},
            },
            "gates": _fake_bench_payload("pass", deadline_gate_status="pass")["gates"],
        },
        {
            "suites": _fake_bench_payload("pass")["suites"],
            "gates": _fake_bench_payload("pass")["gates"][:2],
        },
    ],
)
def test_bench_latency_fails_on_empty_or_incomplete_json(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
    bad_payload: dict[str, Any],
):
    repo = _write_clean_repo_fixture(tmp_path)
    _patch_other_steps_pass(monkeypatch, verify_mod)

    def run_bad(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(bad_payload), stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_bad)
    assert verify_mod.main(["--repo-root", str(repo)]) == 1
    assert verify_mod.main(["--repo-root", str(repo), "--strict-latency"]) == 1


def test_bench_latency_strict_defaults_to_100_runs_and_fails_on_na_gate(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
):
    repo = _write_clean_repo_fixture(tmp_path)
    _patch_other_steps_pass(monkeypatch, verify_mod)

    observed_cmds: list[list[str]] = []

    def run_na_gate(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed_cmds.append(list(cmd))
        payload = _fake_bench_payload("pass", deadline_gate_status="n/a", reader_gate_status="pass")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_na_gate)
    rc_na = verify_mod.main(["--repo-root", str(repo), "--strict-latency"])
    assert rc_na == 1
    last_cmd = observed_cmds[-1]
    assert "--enforce" in last_cmd
    assert last_cmd[last_cmd.index("--runs") + 1] == "100"

    # When all 3 required gates pass, --strict-latency passes with exit 0.
    def run_all_pass(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed_cmds.append(list(cmd))
        payload = _fake_bench_payload("pass", deadline_gate_status="pass", reader_gate_status="pass")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_all_pass)
    rc_pass = verify_mod.main(["--repo-root", str(repo), "--strict-latency"])
    assert rc_pass == 0


@pytest.mark.parametrize(
    ("case_name", "payload_kwargs", "expected_marker"),
    [
        (
            "reader_errors_and_validity_fail",
            {"gate_status": "pass", "reader_gate_status": "fail", "reader_errors": 1},
            "reader_under_writer_validity=fail",
        ),
        (
            "reader_errors_even_if_gate_pass",
            {"gate_status": "pass", "reader_gate_status": "pass", "reader_errors": 1},
            "reader_under_writer.errors=1",
        ),
        (
            "reader_zero_overlaps_and_validity_fail",
            {"gate_status": "pass", "reader_gate_status": "fail", "reader_overlapping_reads": 0},
            "reader_under_writer.overlapping_reads=0",
        ),
        (
            "reader_zero_overlaps_even_if_gate_pass",
            {"gate_status": "pass", "reader_gate_status": "pass", "reader_overlapping_reads": 0},
            "reader_under_writer.overlapping_reads=0",
        ),
        (
            "reader_validity_gate_na",
            {"gate_status": "pass", "reader_gate_status": "n/a"},
            "reader_under_writer_validity=n/a",
        ),
        (
            "hook_no_deadline_failed_runs",
            {"gate_status": "fail", "hook_no_deadline_failed_runs": 1, "hook_no_deadline_valid_runs": 4},
            "hook_no_deadline.failed_runs=1",
        ),
        (
            "hook_no_deadline_zero_valid_runs",
            {"gate_status": "fail", "hook_no_deadline_failed_runs": 0, "hook_no_deadline_valid_runs": 0},
            "hook_no_deadline.valid_runs=0",
        ),
        (
            "hook_deadline_nonzero_exits",
            {"gate_status": "pass", "hook_deadline_nonzero_exits": 1},
            "hook_deadline.nonzero_exits=1",
        ),
    ],
)
def test_bench_latency_validity_failures_fail_in_default_mode(
    tmp_path: Path,
    verify_mod,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case_name: str,
    payload_kwargs: dict[str, Any],
    expected_marker: str,
):
    repo = _write_clean_repo_fixture(tmp_path / case_name)
    _patch_other_steps_pass(monkeypatch, verify_mod)

    payload = _fake_bench_payload(**payload_kwargs)

    def run_validity_fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(verify_mod, "_run_subprocess", run_validity_fail)

    step_res = verify_mod.step_bench_latency(repo, 5, False, {})
    assert step_res.status == "FAIL", f"{case_name}: expected FAIL, got {step_res}"
    assert expected_marker in step_res.summary
    assert any(expected_marker in item for item in step_res.detail["validity_failures"])

    step_res_strict = verify_mod.step_bench_latency(repo, 5, True, {})
    assert step_res_strict.status == "FAIL", f"{case_name}: expected strict FAIL, got {step_res_strict}"
    assert any(expected_marker in item for item in step_res_strict.detail["validity_failures"])

    json_out = tmp_path / f"{case_name}.json"
    rc = verify_mod.main(["--repo-root", str(repo), "--bench-runs", "5", "--json-out", str(json_out)])
    out = capsys.readouterr().out
    assert rc == 1, f"{case_name}: expected exit 1 in default mode, stdout:\n{out}"
    assert "bench_latency: FAIL" in out
    report = json.loads(json_out.read_text(encoding="utf-8"))
    assert report["overall_status"] == "fail"
    assert report["exit_code"] == 1
    bench_step = next(s for s in report["steps"] if s["name"] == "bench_latency")
    assert bench_step["status"] == "FAIL"
