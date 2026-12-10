"""One-command end-to-end MVP automated verification script (Plan 5 M6 / C6).

Executes all 8 mandatory verification steps in an isolated scratch directory under
`<repo_root>/.scratch/verify-mvp` without touching `/tmp` or user configuration, and
returns exit code 0 when no step fails (or 1 if any step fails).
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Literal
import xml.etree.ElementTree as ET

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _DEFAULT_REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from agent_context.config.loader import ConfigError, _optional_mapping, _parse_auto_hint, load_yaml_strict
from agent_context.evalkit.synthetic import build_synthetic_env
from agent_context.hooks.settings import AUTO_HINT_ENV, effective_mode
from agent_context.hooks.shadowlog import append_shadow_record, shadow_dir
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

StepStatus = Literal["PASS", "FAIL", "REPORT-ONLY"]

STEP_ORDER: tuple[str, ...] = (
    "pytest",
    "synthetic_freeze",
    "eval_manual_and_auto",
    "shadow_analyze",
    "bench_latency",
    "bench_sync",
    "path_leak_scan",
    "auto_hint_default_off",
)

SYNTHETIC_DISCLAIMER = (
    "本驗收使用 eval/synthetic 合成資料與模擬 shadow log，僅驗證機制與流程端到端運作，"
    "不代表真實語料已達 spec 8.6 開啟門檻；出貨預設 auto_hint.mode 維持 \"off\"。"
)

HISTORICAL_USERS_PATH_LINE_SHA256: frozenset[tuple[str, str]] = frozenset(
    {
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "1ccc21d9e053e6873702ecd0373d2d3f8193280a63b9530b7004e4489993bb33"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "3ccc18a2b60438561098df16d64971a7fff56cb20edb48f068076b15b0f26918"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "21b47c5723ad4644ccb47381f5473a5bff2714cab2c59bb8b2f56cdccd7ba245"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "8dd97a8acfe7697a4cf0cc1be8233bab5d52b81f39305f10cdea87cfaaf46b49"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "bc034027beb977f7da091be39850a31298788082c94fc3828d792093644d041e"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "9de8270a86b5dd1c29eff997a0947376ac4dfc6343e966091de896700aa7185a"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "b4f569b127847c19cb1d0e8d6089021546cc5248ac6470d49e635279ebb5b11f"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "b7f748036fbb9f95812c6411dd76919da4ac5992c002356ead9ef60e63bfc2bc"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "46e033758ff5897f26d9502d946f222162dbcfbd4a80d11bd681a24aecce8155"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "e04d6b1cce07c27a57e893ca2ff5f0a1fad453f3b5df61851eb95e1bc66e3016"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "319955ad8011f8617cd9f9f48569d8a6f38911462837560ee467526c467ce70e"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "b180f4d4f16230edbd4a09ff366d1c7ee09b2c5be44fea8a2299a021bd6fc53a"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "85a6b7639befbec018960414e6eb9ae7663b0a0f90a0729fe81d9c18d28a2ade"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "099b8290920a03ae9360022dd32e6b10d65a29d44df1f4e7a3de5b1887eb3f49"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "8fe26895658eab8e3c33ec3bc7930d407fa8f2adb5310ca831061c83b287a280"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "69a6231506ab8dd7f6939b1f80e979297d21a490496168079e07c9d103b1dd2d"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "c1cc64739a30abee329ae96eed93848a1f642d68f5c6fcf6105fcd4b4fe9c87c"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "b558e41f6651befbe014d1e383c6b57a0344257e20cc999b2414ed0b6a482e57"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "9e2532f149e3f6db7cee6e4bd1a0bed7231898be4a7ca2436fddd1ab51a51219"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "35719f8a791ebded77eec6fe2ac2a3776521190220fe9bd2b53d7674030ef0fc"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "44e13f2a73e2d0b8c3ce118c4f8f96ff87212c60e70626d98da7f128c2918928"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "4c251695f92f6216f948f01db8d4dc1bc84d4558c747036e26c7bce069396d83"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "04e75f3d2f33608bb92cd1b9030a2ec3d8d10906ce54700a6dfed5355bfb8c4b"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "eadb89a84cc1e544a10b3efbaaa12b5034b9472636d7583cf84c3f530f21ae3a"),
        ("docs/superpowers/plans/2026-10-01-agent-context-plan-1-core-metadata.md", "69cb39e88c48d1bf9b7756d3704abf91b751d7077d8b73d80f436ba961bec567"),
        ("docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md", "de8177cf793aa66560ce1aad625bba4819fed14fac4c67b76ebe60ac05ccd455"),
        ("docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md", "f5a6ba233641dbe23ff0065263cb86a6bda03095ec9c0d59261654038c58862e"),
        ("docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md", "84d772980ed79a4c53be1cef59b7e5a09a5f53237e17973862e48ccc15866ead"),
        ("docs/superpowers/plans/2026-10-04-plan-2-prerequisites.md", "b7872fd2dbcdd2667f854ff66d8277dbb19d87f2aef673051b03d5ffe9cee6e0"),
        ("tests/adapters/test_codex.py", "85a6b7639befbec018960414e6eb9ae7663b0a0f90a0729fe81d9c18d28a2ade"),
        ("tests/adapters/test_codex.py", "099b8290920a03ae9360022dd32e6b10d65a29d44df1f4e7a3de5b1887eb3f49"),
        ("tests/adapters/test_codex.py", "8fe26895658eab8e3c33ec3bc7930d407fa8f2adb5310ca831061c83b287a280"),
        ("tests/adapters/test_codex.py", "69a6231506ab8dd7f6939b1f80e979297d21a490496168079e07c9d103b1dd2d"),
        ("tests/ownership/test_slug.py", "1ccc21d9e053e6873702ecd0373d2d3f8193280a63b9530b7004e4489993bb33"),
        ("tests/ownership/test_slug.py", "3ccc18a2b60438561098df16d64971a7fff56cb20edb48f068076b15b0f26918"),
        ("tests/ownership/test_slug.py", "21b47c5723ad4644ccb47381f5473a5bff2714cab2c59bb8b2f56cdccd7ba245"),
    }
)

REQUIRED_BENCH_SUITES: tuple[str, ...] = (
    "hook_no_deadline",
    "hook_deadline",
    "search_cold",
    "reader_under_writer",
)
REQUIRED_BENCH_GATES: tuple[str, ...] = (
    "hook_no_deadline_p95",
    "hook_deadline_technical_skip_rate",
    "reader_under_writer_validity",
)

_USERS_PREFIX = "/" + "Users/"
_USERS_PLACEHOLDER_RE = re.compile(
    re.escape(_USERS_PREFIX)
    + r"(?:example(?![A-Za-z0-9_-])|me(?![A-Za-z0-9_-])|someone(?![A-Za-z0-9_-])|x/)"
)
_WALK_EXCLUDED_NAMES = frozenset({".git", ".venv", ".scratch", "__pycache__", ".pytest_cache"})


@dataclass(frozen=True)
class StepResult:
    """Structured outcome of one verification step."""

    name: str
    status: StepStatus
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


def _run_subprocess(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def _subprocess_env(repo_root: Path, tmp_dir: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    src_path = str(repo_root / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    if tmp_dir is not None:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        env["TMPDIR"] = str(tmp_dir)
    return env


def _tail_output(proc: subprocess.CompletedProcess[str], limit: int = 400) -> str:
    combined = (proc.stderr or proc.stdout or "").strip()
    if len(combined) <= limit:
        return combined
    return "..." + combined[-limit:]


def _parse_junit_xml(junit_path: Path) -> tuple[int, int, int, int]:
    """Parse JUnit XML and sum (tests, failures, errors, skipped) across all <testsuite> elements."""
    tree = ET.parse(junit_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
    if not suites:
        raise ValueError("JUnit XML 缺少 <testsuite> 節點")
    total_tests = 0
    total_failures = 0
    total_errors = 0
    total_skipped = 0
    for suite in suites:
        if "tests" not in suite.attrib:
            raise ValueError("<testsuite> 缺少 tests 屬性")
        total_tests += int(suite.attrib["tests"])
        total_failures += int(suite.attrib.get("failures", "0"))
        total_errors += int(suite.attrib.get("errors", "0"))
        total_skipped += int(suite.attrib.get("skipped", "0"))
    return total_tests, total_failures, total_errors, total_skipped


def step_pytest(
    repo_root: Path,
    pytest_target: str,
    env: dict[str, str],
    *,
    scratch_dir: Path | None = None,
) -> StepResult:
    """Step 1: Run pytest with -W error and enforce zero skip/failure/error via JUnit XML."""
    fallback_tmp: tempfile.TemporaryDirectory[str] | None = None
    if scratch_dir is None:
        scratch_base = repo_root / ".scratch" / "verify-mvp"
        scratch_base.mkdir(parents=True, exist_ok=True)
        fallback_tmp = tempfile.TemporaryDirectory(prefix="pytest-", dir=str(scratch_base))
        active_scratch = Path(fallback_tmp.name)
    else:
        scratch_dir.mkdir(parents=True, exist_ok=True)
        active_scratch = scratch_dir

    junit_path = active_scratch / "pytest-step1.xml"
    junit_path.unlink(missing_ok=True)

    try:
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            pytest_target,
            "-q",
            "-W",
            "error",
            "--junitxml",
            str(junit_path),
        ]
        proc = _run_subprocess(cmd, cwd=repo_root, env=env)
        last_line = next((line.strip() for line in reversed(proc.stdout.splitlines()) if line.strip()), "")

        if not junit_path.is_file():
            return StepResult(
                name="pytest",
                status="FAIL",
                summary=f"{pytest_target} 失敗 (exit {proc.returncode})：缺少 JUnit XML 報告 ({junit_path.name})",
                detail={"target": pytest_target, "returncode": proc.returncode, "junit_missing": True},
            )

        try:
            tests, failures, errors, skipped = _parse_junit_xml(junit_path)
        except (ET.ParseError, OSError, ValueError) as exc:
            return StepResult(
                name="pytest",
                status="FAIL",
                summary=f"{pytest_target} 失敗 (exit {proc.returncode})：解析 JUnit XML 失敗 ({exc})",
                detail={"target": pytest_target, "returncode": proc.returncode, "junit_error": str(exc)},
            )

        detail = {
            "target": pytest_target,
            "returncode": proc.returncode,
            "tests": tests,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
            "summary_line": last_line,
        }
        if proc.returncode == 0 and tests > 0 and failures == 0 and errors == 0 and skipped == 0:
            return StepResult(
                name="pytest",
                status="PASS",
                summary=(
                    f"{pytest_target} 通過 ({last_line or 'exit 0'}; "
                    f"JUnit tests={tests}, failures=0, errors=0, skipped=0)"
                ),
                detail=detail,
            )

        reason = (
            f"tests={tests}, failures={failures}, errors={errors}, skipped={skipped}, "
            f"exit={proc.returncode}"
        )
        tail = _tail_output(proc, 240)
        suffix = f": {tail}" if tail and proc.returncode != 0 else ""
        return StepResult(
            name="pytest",
            status="FAIL",
            summary=f"{pytest_target} 未達零 skip／零失敗要求 ({reason}){suffix}",
            detail=detail,
        )
    finally:
        if fallback_tmp is not None:
            fallback_tmp.cleanup()
            _cleanup_empty_scratch_dirs(repo_root)


def step_synthetic_freeze(
    repo_root: Path,
    scratch_dir: Path,
    env: dict[str, str],
    *,
    frozen_dir: Path | None = None,
) -> StepResult:
    """Step 2: Build an isolated synthetic environment and freeze its dataset."""
    synth_root = scratch_dir / "synthetic_env"
    target_dir = scratch_dir / "frozen_dataset" if frozen_dir is None else frozen_dir
    try:
        synth_env = build_synthetic_env(synth_root)
    except Exception as exc:
        return StepResult(
            name="synthetic_freeze",
            status="FAIL",
            summary=f"build_synthetic_env 失敗: {exc}",
            detail={"error": str(exc)},
        )

    cmd = [
        sys.executable,
        str(repo_root / "scripts" / "eval.py"),
        "freeze",
        "--cases",
        str(synth_env.cases_path),
        "--out",
        str(target_dir),
        "--config-dir",
        str(synth_env.config_dir),
        "--local-config",
        str(synth_env.local_config_path),
    ]
    proc = _run_subprocess(cmd, cwd=repo_root, env=env)
    manifest_ok = (target_dir / "manifest.yaml").is_file()
    if proc.returncode == 0 and manifest_ok:
        msg = (proc.stdout or "").strip().splitlines()[-1] if proc.stdout.strip() else "frozen"
        return StepResult(
            name="synthetic_freeze",
            status="PASS",
            summary=msg,
            detail={"frozen_dir": str(target_dir)},
        )
    return StepResult(
        name="synthetic_freeze",
        status="FAIL",
        summary=f"freeze 失敗 (exit {proc.returncode}, manifest={manifest_ok}): {_tail_output(proc)}",
        detail={"returncode": proc.returncode, "manifest_exists": manifest_ok},
    )


def step_eval_manual_and_auto(
    repo_root: Path,
    frozen_dir: Path,
    scratch_dir: Path,
    env: dict[str, str],
) -> StepResult:
    """Step 3: Run manual and gated auto evaluation on calibration and holdout partitions."""
    if not (frozen_dir / "manifest.yaml").is_file():
        return StepResult(
            name="eval_manual_and_auto",
            status="FAIL",
            summary="凍結資料集不存在（前置 synthetic_freeze 失敗）",
            detail={"frozen_dir": str(frozen_dir)},
        )

    eval_script = str(repo_root / "scripts" / "eval.py")
    runs_detail: list[dict[str, Any]] = []
    failures: list[str] = []

    for partition in ("calibration", "holdout"):
        for modes, use_gates in (("manual", False), ("auto", True)):
            workdir = scratch_dir / "eval_work" / f"{partition}_{modes}"
            cmd = [
                sys.executable,
                eval_script,
                "run",
                "--dataset",
                str(frozen_dir),
                "--partition",
                partition,
                "--workdir",
                str(workdir),
                "--modes",
                modes,
            ]
            if use_gates:
                cmd.append("--gates")
            proc = _run_subprocess(cmd, cwd=repo_root, env=env)
            runs_detail.append(
                {
                    "partition": partition,
                    "modes": modes,
                    "gates": use_gates,
                    "returncode": proc.returncode,
                }
            )
            if proc.returncode != 0:
                failures.append(f"{partition}/{modes}(exit={proc.returncode}): {_tail_output(proc, 160)}")

    if failures:
        return StepResult(
            name="eval_manual_and_auto",
            status="FAIL",
            summary="; ".join(failures),
            detail={"runs": runs_detail},
        )
    return StepResult(
        name="eval_manual_and_auto",
        status="PASS",
        summary="calibration & holdout 的 manual + auto(--gates) 全數通過",
        detail={"runs": runs_detail},
    )


def step_shadow_analyze(repo_root: Path, scratch_dir: Path, env: dict[str, str]) -> StepResult:
    """Step 4: Write synthetic cross-UTC-midnight shadow logs and verify shadow_report.py."""
    state_root = scratch_dir / "shadow_state"
    layout = StateLayout(state_root)
    layout.ensure_dirs()

    day1 = date(2026, 12, 7)
    day2 = date(2026, 12, 8)
    ts_day1_begin = datetime(2026, 12, 7, 23, 58, 0, tzinfo=timezone.utc).isoformat()
    ts_day1_decision = datetime(2026, 12, 7, 23, 58, 0, 15000, tzinfo=timezone.utc).isoformat()
    ts_cross_begin = datetime(2026, 12, 7, 23, 59, 59, 900000, tzinfo=timezone.utc).isoformat()
    ts_cross_decision = datetime(2026, 12, 8, 0, 0, 0, 50000, tzinfo=timezone.utc).isoformat()

    records: list[tuple[date, dict[str, Any]]] = [
        (
            day1,
            {
                "ts": ts_day1_begin,
                "record_type": "begin",
                "invocation_id": "verify-inv-001",
                "session_hash": "synth-session-1",
                "mode": "shadow",
            },
        ),
        (
            day1,
            {
                "ts": ts_day1_decision,
                "record_type": "decision",
                "invocation_id": "verify-inv-001",
                "session_hash": "synth-session-1",
                "prompt_sha256": "a" * 64,
                "prompt_chars": 42,
                "mode": "shadow",
                "observed_state": "clean",
                "reason": "clean",
                "would_notify": False,
                "would_inject": True,
                "candidates": [
                    {
                        "source_root_id": "synthetic-approved",
                        "relative_path": "release-current.md",
                        "accepted": True,
                    }
                ],
                "dedup_applied": False,
                "skip_reason": None,
                "elapsed_ms": 15.0,
                "ranker_version": "r1",
                "hint_version": "h0-uncalibrated",
                "index_generation": 1,
                "truncated": False,
            },
        ),
        (
            day1,
            {
                "ts": ts_cross_begin,
                "record_type": "begin",
                "invocation_id": "verify-inv-midnight-002",
                "session_hash": "synth-session-2",
                "mode": "shadow",
            },
        ),
        (
            day2,
            {
                "ts": ts_cross_decision,
                "record_type": "decision",
                "invocation_id": "verify-inv-midnight-002",
                "session_hash": "synth-session-2",
                "prompt_sha256": "b" * 64,
                "prompt_chars": 36,
                "mode": "shadow",
                "observed_state": "clean",
                "reason": "clean",
                "would_notify": False,
                "would_inject": False,
                "candidates": [],
                "dedup_applied": False,
                "skip_reason": "no_hint",
                "elapsed_ms": 8.5,
                "ranker_version": "r1",
                "hint_version": "h0-uncalibrated",
                "index_generation": 1,
                "truncated": False,
            },
        ),
    ]
    for day, rec in records:
        append_shadow_record(layout, rec, day=day, clock=SYSTEM_CLOCK)

    sdir = shadow_dir(layout)
    cmd = [
        sys.executable,
        str(repo_root / "scripts" / "shadow_report.py"),
        "--shadow-dir",
        str(sdir),
        "--format",
        "json",
        "--fail-on-loss",
    ]
    proc = _run_subprocess(cmd, cwd=repo_root, env=env)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return StepResult(
            name="shadow_analyze",
            status="FAIL",
            summary=f"shadow_report 輸出非有效 JSON (exit {proc.returncode}): {exc}",
            detail={"returncode": proc.returncode},
        )

    if (
        proc.returncode == 0
        and isinstance(report, dict)
        and report.get("loss_detected") is False
        and report.get("unmatched_begins") == 0
        and report.get("begin_count") == 2
        and report.get("decision_count") == 2
    ):
        return StepResult(
            name="shadow_analyze",
            status="PASS",
            summary=(
                f"跨 UTC 午夜配對成功 (files={report.get('files_scanned')}, "
                f"begins=2, decisions=2, loss_detected=False)"
            ),
            detail={"report": report},
        )
    return StepResult(
        name="shadow_analyze",
        status="FAIL",
        summary=(
            f"shadow_report 驗證失敗 (exit={proc.returncode}, "
            f"loss_detected={report.get('loss_detected')}, unmatched={report.get('unmatched_begins')})"
        ),
        detail={"returncode": proc.returncode, "report": report},
    )


def _format_bench_summary(report: dict[str, Any]) -> str:
    suite_parts: list[str] = []
    for name, stats in report.get("suites", {}).items():
        if isinstance(stats, dict):
            p50 = stats.get("p50_ms")
            p95 = stats.get("p95_ms")
            p50_s = f"{p50:.2f}ms" if isinstance(p50, (int, float)) else "n/a"
            p95_s = f"{p95:.2f}ms" if isinstance(p95, (int, float)) else "n/a"
            suite_parts.append(f"{name}(p50={p50_s}, p95={p95_s})")
    gate_parts = [
        f"{g.get('name')}={g.get('status')}"
        for g in report.get("gates", [])
        if isinstance(g, dict)
    ]
    return f"suites=[{', '.join(suite_parts)}]; gates=[{', '.join(gate_parts)}]"


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_bench_report(report: Any) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Validate required suites and gates in bench_latency JSON output."""
    if not isinstance(report, dict):
        return "bench_latency JSON 根節點非 object", {}
    suites = report.get("suites")
    gates = report.get("gates")
    if not isinstance(suites, dict) or not isinstance(gates, list):
        return "bench_latency JSON 缺少 suites 或 gates 欄位", {}

    for suite_name in REQUIRED_BENCH_SUITES:
        suite_obj = suites.get(suite_name)
        if not isinstance(suite_obj, dict) or not suite_obj:
            return f"bench_latency 缺少必要 suite 或為空: {suite_name}", {}
        runs = suite_obj.get("runs")
        if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1:
            return f"bench_latency suite {suite_name} 缺少有效 runs (>0)", {}
        if not (_is_finite_number(suite_obj.get("p50_ms")) and _is_finite_number(suite_obj.get("p95_ms"))):
            return f"bench_latency suite {suite_name} 缺少數值摘要欄位 (p50_ms/p95_ms)", {}

    gate_by_name: dict[str, dict[str, Any]] = {}
    for gate in gates:
        if not isinstance(gate, dict):
            return "bench_latency gates 包含非 object 項目", {}
        name = gate.get("name")
        status = gate.get("status")
        if not isinstance(name, str) or not name or not isinstance(status, str) or not status:
            return "bench_latency gate 缺少有效 name 或 status", {}
        gate_by_name[name] = gate

    missing_gates = [name for name in REQUIRED_BENCH_GATES if name not in gate_by_name]
    if missing_gates:
        return f"bench_latency 缺少必要 gate: {', '.join(missing_gates)}", {}

    return None, gate_by_name


def _check_bench_validity(
    report: dict[str, Any],
    gate_by_name: dict[str, dict[str, Any]],
) -> list[str]:
    """Return measurement/execution validity failures that must fail even without --strict-latency."""
    failures: list[str] = []
    suites = report["suites"]

    reader_gate_status = gate_by_name["reader_under_writer_validity"].get("status")
    if reader_gate_status != "pass":
        failures.append(f"reader_under_writer_validity={reader_gate_status}")

    reader_suite = suites["reader_under_writer"]
    reader_errors = reader_suite.get("errors")
    if not _is_nonneg_int(reader_errors) or reader_errors > 0:
        failures.append(f"reader_under_writer.errors={reader_errors!r}")
    reader_overlaps = reader_suite.get("overlapping_reads")
    if not _is_nonneg_int(reader_overlaps) or reader_overlaps < 1:
        failures.append(f"reader_under_writer.overlapping_reads={reader_overlaps!r}")

    no_deadline_suite = suites["hook_no_deadline"]
    no_deadline_failed = no_deadline_suite.get("failed_runs")
    if not _is_nonneg_int(no_deadline_failed) or no_deadline_failed > 0:
        failures.append(f"hook_no_deadline.failed_runs={no_deadline_failed!r}")
    no_deadline_valid = no_deadline_suite.get("valid_runs")
    if not _is_nonneg_int(no_deadline_valid) or no_deadline_valid == 0:
        failures.append(f"hook_no_deadline.valid_runs={no_deadline_valid!r}")

    deadline_suite = suites["hook_deadline"]
    deadline_nonzero = deadline_suite.get("nonzero_exits")
    if not _is_nonneg_int(deadline_nonzero) or deadline_nonzero > 0:
        failures.append(f"hook_deadline.nonzero_exits={deadline_nonzero!r}")

    return failures


def step_bench_latency(
    repo_root: Path,
    bench_runs: int,
    strict_latency: bool,
    env: dict[str, str],
) -> StepResult:
    """Step 5: Run synthetic latency benchmarks (validity failures always FAIL; timing gates REPORT-ONLY unless --strict-latency)."""
    cmd = [
        sys.executable,
        str(repo_root / "scripts" / "bench_latency.py"),
        "--suite",
        "all",
        "--runs",
        str(bench_runs),
        "--format",
        "json",
    ]
    if strict_latency:
        cmd.append("--enforce")

    proc = _run_subprocess(cmd, cwd=repo_root, env=env)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=f"bench_latency 輸出非有效 JSON (exit {proc.returncode}): {exc}; {_tail_output(proc, 160)}",
            detail={"returncode": proc.returncode},
        )

    validation_error, gate_by_name = _validate_bench_report(report)
    if validation_error is not None:
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=f"{validation_error} (exit {proc.returncode})",
            detail={"returncode": proc.returncode, "report": report},
        )

    summary = _format_bench_summary(report)
    if proc.returncode == 1:
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=f"bench_latency 執行錯誤 (exit 1): {summary}",
            detail={"returncode": proc.returncode, "report": report},
        )

    validity_failures = _check_bench_validity(report, gate_by_name)
    if validity_failures:
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=(
                f"bench_latency 量測有效性／執行失敗 "
                f"(exit {proc.returncode}, validity={validity_failures}): {summary}"
            ),
            detail={
                "returncode": proc.returncode,
                "strict": strict_latency,
                "validity_failures": validity_failures,
                "report": report,
            },
        )

    if strict_latency:
        non_passing_gates = [
            f"{name}={gate_by_name[name].get('status')}"
            for name in REQUIRED_BENCH_GATES
            if gate_by_name[name].get("status") != "pass"
        ]
        extra_non_passing = [
            f"{g.get('name')}={g.get('status')}"
            for g in report["gates"]
            if isinstance(g, dict) and g.get("name") not in REQUIRED_BENCH_GATES and g.get("status") != "pass"
        ]
        all_non_passing = non_passing_gates + extra_non_passing
        if proc.returncode == 0 and not all_non_passing:
            return StepResult(
                name="bench_latency",
                status="PASS",
                summary=f"strict-latency 通過: {summary}",
                detail={"returncode": proc.returncode, "strict": True, "report": report},
            )
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=f"strict-latency 門檻未通過 (exit {proc.returncode}, non_pass={all_non_passing}): {summary}",
            detail={"returncode": proc.returncode, "strict": True, "non_passing_gates": all_non_passing, "report": report},
        )

    if proc.returncode != 0:
        return StepResult(
            name="bench_latency",
            status="FAIL",
            summary=f"bench_latency 非預期結束碼 (exit {proc.returncode}): {summary}",
            detail={"returncode": proc.returncode, "strict": False, "report": report},
        )

    return StepResult(
        name="bench_latency",
        status="REPORT-ONLY",
        summary=f"時序門檻僅供參考（未帶 --strict-latency）: {summary}",
        detail={"returncode": proc.returncode, "strict": False, "report": report},
    )


def step_bench_sync(
    repo_root: Path,
    sync_iterations: int,
    scratch_dir: Path,
    env: dict[str, str],
) -> StepResult:
    """Step 6: Run synthetic sync benchmark and confirm report creation."""
    out_dir = scratch_dir / "bench_sync_out"
    cmd = [
        sys.executable,
        str(repo_root / "scripts" / "bench_sync.py"),
        "--mode",
        "synthetic",
        "--files",
        "20",
        "--iterations",
        str(sync_iterations),
        "--output-dir",
        str(out_dir),
    ]
    proc = _run_subprocess(cmd, cwd=repo_root, env=env)
    reports = sorted(out_dir.glob("bench-*-synthetic.md")) if out_dir.is_dir() else []
    valid_report = any(p.is_file() and p.stat().st_size > 0 for p in reports)
    if proc.returncode == 0 and valid_report:
        return StepResult(
            name="bench_sync",
            status="PASS",
            summary=f"synthetic 20 files x {sync_iterations} iterations 報告已產出 ({reports[-1].name})",
            detail={"report_file": str(reports[-1])},
        )
    return StepResult(
        name="bench_sync",
        status="FAIL",
        summary=f"bench_sync 失敗 (exit={proc.returncode}, report_exists={valid_report}): {_tail_output(proc)}",
        detail={"returncode": proc.returncode, "report_exists": valid_report},
    )


def _list_repo_files(repo_root: Path) -> tuple[list[tuple[str, Path]], str]:
    """Return `(relative_posix, path)` pairs via `git ls-files` or a pruned directory walk."""
    resolved_root = repo_root.resolve()
    top = subprocess.run(
        ["git", "-C", str(resolved_root), "rev-parse", "--show-toplevel"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if top.returncode == 0 and Path(top.stdout.strip()).resolve() == resolved_root:
        ls = subprocess.run(
            ["git", "-C", str(resolved_root), "ls-files", "-z"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=False,
            check=False,
        )
        if ls.returncode == 0:
            files: list[tuple[str, Path]] = []
            for raw in ls.stdout.split(b"\0"):
                if not raw:
                    continue
                rel = raw.decode("utf-8", errors="surrogateescape")
                full = resolved_root / rel
                if full.is_file():
                    files.append((Path(rel).as_posix(), full))
            files.sort(key=lambda item: item[0])
            return files, "git ls-files"

    walked: list[tuple[str, Path]] = []
    for root, dirs, filenames in os.walk(resolved_root):
        root_path = Path(root)
        rel_dir = root_path.relative_to(resolved_root).as_posix()
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d in _WALK_EXCLUDED_NAMES:
                continue
            rel_sub = f"{rel_dir}/{d}" if rel_dir != "." else d
            if rel_sub == "eval/local":
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for fname in sorted(filenames):
            full = root_path / fname
            if full.is_file():
                walked.append((full.relative_to(resolved_root).as_posix(), full))
    return walked, "walk"


def step_path_leak_scan(
    repo_root: Path,
    *,
    home_dir: Path | None = None,
    username: str | None = None,
) -> StepResult:
    """Step 7: Scan tracked/repo files for home paths, usernames, and non-placeholder Users-prefixed paths."""
    resolved_home = str(Path.home() if home_dir is None else home_dir)
    resolved_user = getpass.getuser() if username is None else username

    home_pat = re.compile(re.escape(resolved_home) + r"""(?=$|[/\\:\s'"`)\],;])""")
    user_pat = (
        re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(resolved_user) + r"(?![A-Za-z0-9_-])")
        if resolved_user
        else None
    )

    files, source_mode = _list_repo_files(repo_root)
    hits: list[dict[str, Any]] = []

    for rel, path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            hits.append({"file": rel, "line": 0, "rule": f"read_error:{exc}"})
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if home_pat.search(line):
                hits.append({"file": rel, "line": lineno, "rule": "home_path"})
            if user_pat is not None and user_pat.search(line):
                hits.append({"file": rel, "line": lineno, "rule": "username"})
            if _USERS_PREFIX in line:
                has_non_placeholder = any(
                    not _USERS_PLACEHOLDER_RE.match(line, match.start())
                    for match in re.finditer(re.escape(_USERS_PREFIX), line)
                )
                if has_non_placeholder:
                    line_sha256 = hashlib.sha256(line.rstrip("\r\n").encode("utf-8")).hexdigest()
                    if (rel, line_sha256) not in HISTORICAL_USERS_PATH_LINE_SHA256:
                        hits.append({"file": rel, "line": lineno, "rule": "non_placeholder_users_path"})

    baseline_note = "既有基線歷史檔案僅依逐行 SHA-256 放行已核定之舊機範例行，不豁免新增或修改行、亦不豁免當前 $HOME 或使用者名稱"
    if hits:
        preview = ", ".join(f"{h['file']}:{h['line']}({h['rule']})" for h in hits[:5])
        return StepResult(
            name="path_leak_scan",
            status="FAIL",
            summary=f"發現 {len(hits)} 處路徑／使用者名稱外洩 (scanned_files={len(files)}, {source_mode}): {preview}; {baseline_note}",
            detail={"scanned_files": len(files), "source": source_mode, "hits": hits},
        )
    return StepResult(
        name="path_leak_scan",
        status="PASS",
        summary=f"無敏感路徑外洩 (scanned_files={len(files)}, {source_mode}; {baseline_note})",
        detail={"scanned_files": len(files), "source": source_mode, "hits": []},
    )


def step_auto_hint_default_off(repo_root: Path) -> StepResult:
    """Step 8: Verify config/sources.local.example.yaml keeps auto_hint off and log_prompt_text false."""
    example_path = repo_root / "config" / "sources.local.example.yaml"
    if not example_path.is_file():
        return StepResult(
            name="auto_hint_default_off",
            status="FAIL",
            summary=f"找不到預設範本設定檔: {example_path}",
            detail={"path": str(example_path)},
        )
    try:
        raw = _optional_mapping(load_yaml_strict(example_path), example_path.name)
        if "auto_hint" not in raw:
            return StepResult(
                name="auto_hint_default_off",
                status="FAIL",
                summary="sources.local.example.yaml 缺少 auto_hint 區段",
                detail={"path": str(example_path)},
            )
        settings = _parse_auto_hint(raw.get("auto_hint"), example_path.name)
    except (ConfigError, OSError) as exc:
        return StepResult(
            name="auto_hint_default_off",
            status="FAIL",
            summary=f"解析 sources.local.example.yaml 失敗: {exc}",
            detail={"error": str(exc)},
        )

    clean_env = {k: v for k, v in os.environ.items() if k != AUTO_HINT_ENV}
    eff_mode, note = effective_mode(settings, clean_env)
    if settings.mode != "off" or settings.log_prompt_text is not False or eff_mode != "off":
        return StepResult(
            name="auto_hint_default_off",
            status="FAIL",
            summary=(
                f"auto_hint 預設不符要求 (mode={settings.mode!r}, "
                f"log_prompt_text={settings.log_prompt_text!r}, effective_mode={eff_mode!r})"
            ),
            detail={
                "mode": settings.mode,
                "log_prompt_text": settings.log_prompt_text,
                "effective_mode": eff_mode,
                "note": note,
            },
        )
    return StepResult(
        name="auto_hint_default_off",
        status="PASS",
        summary='auto_hint.mode="off", log_prompt_text=False, effective_mode="off"',
        detail={
            "mode": settings.mode,
            "log_prompt_text": settings.log_prompt_text,
            "effective_mode": eff_mode,
        },
    )


def _cleanup_empty_scratch_dirs(repo_root: Path) -> None:
    for candidate in (
        repo_root / ".scratch" / "verify-mvp",
        repo_root / ".scratch" / "bench-latency",
        repo_root / ".scratch",
    ):
        try:
            candidate.rmdir()
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for verify_mvp."""
    parser = argparse.ArgumentParser(
        prog="verify_mvp",
        description="One-command end-to-end automated verification for Plan 4 + Plan 5 MVP.",
    )
    parser.add_argument(
        "--strict-latency",
        action="store_true",
        help="Enforce bench_latency gates (--enforce); fail overall run if any latency gate fails.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=_DEFAULT_REPO_ROOT,
        help="Repository root directory (default: repo root containing scripts/verify_mvp.py).",
    )
    parser.add_argument(
        "--pytest-target",
        default="tests",
        help="Target passed to pytest in step 1 (default: tests).",
    )
    parser.add_argument(
        "--bench-runs",
        type=int,
        default=None,
        help="Iterations passed to scripts/bench_latency.py --runs (default: 5, or 100 with --strict-latency).",
    )
    parser.add_argument(
        "--sync-iterations",
        type=int,
        default=3,
        help="Iterations passed to scripts/bench_sync.py --iterations (default: 3).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write structured JSON verification summary.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run all 8 verification steps and return 0 iff zero steps failed."""
    parser = build_parser()
    args = parser.parse_args(argv)
    bench_runs = args.bench_runs if args.bench_runs is not None else (100 if args.strict_latency else 5)
    if bench_runs < 1 or args.sync_iterations < 1:
        parser.error("--bench-runs and --sync-iterations must be >= 1")

    repo_root = args.repo_root.resolve()
    scratch_base = repo_root / ".scratch" / "verify-mvp"
    scratch_base.mkdir(parents=True, exist_ok=True)

    results: list[StepResult] = []
    try:
        with tempfile.TemporaryDirectory(prefix="run-", dir=str(scratch_base)) as tmp:
            scratch_dir = Path(tmp)
            # Keep pytest's TMPDIR outside repo_root so tests expecting tmp_path outside .git pass.
            pytest_env = _subprocess_env(repo_root, None)
            env = _subprocess_env(repo_root, scratch_dir / "tmp")

            results.append(step_pytest(repo_root, args.pytest_target, pytest_env, scratch_dir=scratch_dir))
            frozen_dir = scratch_dir / "frozen_dataset"
            results.append(step_synthetic_freeze(repo_root, scratch_dir, env, frozen_dir=frozen_dir))
            results.append(step_eval_manual_and_auto(repo_root, frozen_dir, scratch_dir, env))
            results.append(step_shadow_analyze(repo_root, scratch_dir, env))
            results.append(step_bench_latency(repo_root, bench_runs, args.strict_latency, env))
            results.append(step_bench_sync(repo_root, args.sync_iterations, scratch_dir, env))
            results.append(step_path_leak_scan(repo_root))
            results.append(step_auto_hint_default_off(repo_root))
    finally:
        _cleanup_empty_scratch_dirs(repo_root)

    has_failure = any(r.status == "FAIL" for r in results)
    exit_code = 1 if has_failure else 0

    for idx, res in enumerate(results, 1):
        print(f"[{idx}/{len(results)}] {res.name}: {res.status} - {res.summary}")
    print(f"DISCLAIMER: {SYNTHETIC_DISCLAIMER}")
    print(f"SUMMARY: {'FAIL' if has_failure else 'PASS'} (exit_code={exit_code})")

    if args.json_out is not None:
        payload = {
            "overall_status": "fail" if has_failure else "pass",
            "exit_code": exit_code,
            "strict_latency": bool(args.strict_latency),
            "repo_root": str(repo_root),
            "pytest_target": args.pytest_target,
            "bench_runs": bench_runs,
            "sync_iterations": args.sync_iterations,
            "disclaimer": SYNTHETIC_DISCLAIMER,
            "steps": [asdict(r) for r in results],
        }
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
