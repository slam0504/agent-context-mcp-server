"""Synthetic latency and hook benchmark suite (spec 8.6, contract C5).

All benchmark data, configs, state directories, and HOME/TMPDIR overrides are created inside an
isolated directory under `./.scratch/bench-latency/` (or a caller-supplied `workdir`) so the
user's real configuration, corpus, and system `/tmp` are never touched.
This module must never import `mcp`, `agent_context.mcp_server`, `scripts`, or
`evalkit.gates` / `evalkit.synthetic`.
"""
from __future__ import annotations

import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timezone
from pathlib import Path
from typing import Any, Literal

import yaml

from agent_context.config.loader import load_config
from agent_context.query.context import resolve_project_context
from agent_context.query.engine import SearchFilters, search
from agent_context.query.ranker import load_ranker_config
from agent_context.runtime import coordinator
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout

SuiteKey = Literal["hook_no_deadline", "hook_deadline", "search_cold", "reader_under_writer"]
SkipClass = Literal["none", "expected", "technical"]

ALL_SUITES: tuple[SuiteKey, ...] = (
    "hook_no_deadline",
    "hook_deadline",
    "search_cold",
    "reader_under_writer",
)

HOOK_NO_DEADLINE_P95_THRESHOLD_MS = 250.0
HOOK_DEADLINE_MIN_RUNS = 100
HOOK_DEADLINE_SKIP_RATE_THRESHOLD = 0.01
PRODUCTION_DEADLINE_MS = 300

SYNTHETIC_DISCLAIMER = (
    "合成資料量測，不代表真實語料；與 scripts/bench_sync.py 互補"
    "（本工具量測 hook 延遲、300ms deadline 壓測、search 冷啟動與 writer 併發期間 reader 查詢延遲，"
    "bench_sync.py 量測 rebuild／reconcile／index --paths）。"
)
READER_MEASUREMENT_BOUNDARY = (
    "直接呼叫與 mcp_server.py 共用之 query.engine.search 查詢核心，"
    "不含 JSON-RPC／stdio 傳輸序列化開銷。"
)
_GATE_CAVEAT = "合成資料量測，不代表真實語料"

_EXPECTED_SKIP_REASONS = frozenset(
    {
        "short_prompt",
        "slash_command",
        "not_clean",
        "stale",
        "notice_seen",
        "no_candidates",
        "no_hints",
        "no_hint",
        "mode_off",
        "off",
        "shadow",
        "seen",
        "dedup",
        "no_session_id",
    }
)

_BENCH_QUERY = "synthetic architecture deployment checklist"

_NO_DEADLINE_CHILD_CODE = """
import sys
import agent_context.hooks.entry as entry
from agent_context.cli import main

entry.PROMPT_DEADLINE_MS = 60000
raise SystemExit(main(sys.argv[1:]))
"""

_WRITER_LOOP_CODE = """
import sys
import time
from pathlib import Path
from agent_context.config.loader import load_config
from agent_context.runtime import coordinator

config_dir = Path(sys.argv[1])
local_config = Path(sys.argv[2])
ready_file = Path(sys.argv[3])
stop_file = Path(sys.argv[4])
target_doc = Path(sys.argv[5])
count_file = Path(sys.argv[6])
intervals_file = Path(sys.argv[7])

config = load_config(config_dir, local_config)

iterations = 0
with intervals_file.open("w", encoding="utf-8") as intervals_fh:
    while True:
        iterations += 1
        start_ns = time.monotonic_ns()
        target_doc.write_text(
            "---\\n"
            "name: writer-churn\\n"
            "title: Synthetic Writer Churn Document\\n"
            "summary: Synthetic writer churn document for concurrent reader benchmark.\\n"
            "status: approved\\n"
            "---\\n"
            f"# Writer Churn Revision {iterations}\\n\\n"
            f"synthetic architecture deployment checklist revision {iterations}.\\n",
            encoding="utf-8",
        )
        if iterations == 1:
            ready_file.write_text("ready", encoding="utf-8")
        result = coordinator.run_writer(
            config,
            coordinator.RunRequest("manual_reconcile", ignore_backoff=True),
            spawner=lambda _token: None,
        )
        end_ns = time.monotonic_ns()
        intervals_fh.write(f"{start_ns},{end_ns}\\n")
        intervals_fh.flush()
        if result.outcome not in ("succeeded", "completed_with_errors"):
            raise RuntimeError(f"background writer failed: {result}")
        if stop_file.exists():
            break

count_file.write_text(str(iterations), encoding="utf-8")
"""


def percentile(samples: Sequence[float], q: float) -> float:
    """Return the nearest-rank percentile for q in [0.0, 1.0]."""
    if not samples:
        raise ValueError("samples must not be empty")
    if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or q < 0.0 or q > 1.0:
        raise ValueError(f"q must be a finite number in [0.0, 1.0], got {q!r}")
    ordered = sorted(samples)
    index = max(0, math.ceil(q * len(ordered)) - 1)
    return float(ordered[index])


def classify_skip_reason(reason: str | None) -> SkipClass:
    """Classify a hook skip/abort reason per spec 8.6 ('none', 'expected', or 'technical')."""
    if reason is None:
        return "none"
    norm = reason.strip().lower()
    if not norm:
        return "none"
    if norm.startswith("abort:"):
        norm = norm[6:].strip()
    if norm.startswith("skip:"):
        norm = norm[5:].strip()
    if not norm:
        return "none"
    if norm in _EXPECTED_SKIP_REASONS:
        return "expected"
    return "technical"


def evaluate_latency_gates(
    *,
    hook_no_deadline_p95_ms: float | None = None,
    hook_no_deadline_valid_runs: int | None = None,
    hook_no_deadline_failed_runs: int = 0,
    hook_no_deadline_failure_reasons: Sequence[str] = (),
    hook_deadline_runs: int | None = None,
    hook_deadline_technical_skips: int | None = None,
    hook_deadline_expected_skips: int = 0,
    reader_under_writer_runs: int | None = None,
    reader_under_writer_errors: int = 0,
    reader_under_writer_overlapping_reads: int | None = None,
    reader_under_writer_writer_iterations: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluate spec 8.6 latency/deadline gates and return C1-shaped gate records."""
    gates: list[dict[str, Any]] = []

    if hook_no_deadline_failed_runs > 0 or hook_no_deadline_valid_runs == 0:
        observed_p95 = round(float(hook_no_deadline_p95_ms), 3) if hook_no_deadline_p95_ms is not None else None
        reasons_preview = ", ".join(hook_no_deadline_failure_reasons[:3]) if hook_no_deadline_failure_reasons else "unknown"
        gates.append(
            {
                "name": "hook_no_deadline_p95",
                "threshold": f"<= {HOOK_NO_DEADLINE_P95_THRESHOLD_MS:.1f} ms",
                "observed": observed_p95,
                "status": "fail",
                "detail": (
                    f"執行失敗：failed_runs={hook_no_deadline_failed_runs}, "
                    f"valid_runs={hook_no_deadline_valid_runs or 0} "
                    f"(reasons: {reasons_preview})；{_GATE_CAVEAT}"
                ),
            }
        )
    elif hook_no_deadline_p95_ms is None:
        gates.append(
            {
                "name": "hook_no_deadline_p95",
                "threshold": f"<= {HOOK_NO_DEADLINE_P95_THRESHOLD_MS:.1f} ms",
                "observed": None,
                "status": "n/a",
                "detail": f"未執行 hook_no_deadline 套件；{_GATE_CAVEAT}",
            }
        )
    else:
        observed_p95 = round(float(hook_no_deadline_p95_ms), 3)
        status = "pass" if hook_no_deadline_p95_ms <= HOOK_NO_DEADLINE_P95_THRESHOLD_MS else "fail"
        gates.append(
            {
                "name": "hook_no_deadline_p95",
                "threshold": f"<= {HOOK_NO_DEADLINE_P95_THRESHOLD_MS:.1f} ms",
                "observed": observed_p95,
                "status": status,
                "detail": f"p95={hook_no_deadline_p95_ms:.2f} ms；{_GATE_CAVEAT}",
            }
        )

    if hook_deadline_runs is None:
        gates.append(
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": f"<= {HOOK_DEADLINE_SKIP_RATE_THRESHOLD:.2f}",
                "observed": None,
                "status": "n/a",
                "detail": f"未執行 hook_deadline 套件；{_GATE_CAVEAT}",
            }
        )
    elif (
        hook_deadline_runs > 0
        and hook_deadline_technical_skips is not None
        and hook_deadline_technical_skips >= hook_deadline_runs
    ):
        rate = hook_deadline_technical_skips / hook_deadline_runs
        gates.append(
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": f"<= {HOOK_DEADLINE_SKIP_RATE_THRESHOLD:.2f}",
                "observed": round(rate, 6),
                "status": "fail",
                "detail": (
                    f"全數技術性失敗：technical_skips={hook_deadline_technical_skips}/{hook_deadline_runs} "
                    f"(無有效紀錄)；{_GATE_CAVEAT}"
                ),
            }
        )
    elif hook_deadline_runs < HOOK_DEADLINE_MIN_RUNS:
        rate = (
            round(hook_deadline_technical_skips / hook_deadline_runs, 6)
            if hook_deadline_runs > 0 and hook_deadline_technical_skips is not None
            else None
        )
        gates.append(
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": f"<= {HOOK_DEADLINE_SKIP_RATE_THRESHOLD:.2f}",
                "observed": rate,
                "status": "n/a",
                "detail": (
                    f"runs={hook_deadline_runs} < {HOOK_DEADLINE_MIN_RUNS}"
                    f"（spec 8.6 要求至少 {HOOK_DEADLINE_MIN_RUNS} 次執行才判定門檻）；{_GATE_CAVEAT}"
                ),
            }
        )
    else:
        skips = 0 if hook_deadline_technical_skips is None else hook_deadline_technical_skips
        rate = skips / hook_deadline_runs
        status = "pass" if rate <= HOOK_DEADLINE_SKIP_RATE_THRESHOLD else "fail"
        gates.append(
            {
                "name": "hook_deadline_technical_skip_rate",
                "threshold": f"<= {HOOK_DEADLINE_SKIP_RATE_THRESHOLD:.2f}",
                "observed": round(rate, 6),
                "status": status,
                "detail": (
                    f"technical_skips={skips}/{hook_deadline_runs} "
                    f"(expected_skips={hook_deadline_expected_skips})；{_GATE_CAVEAT}"
                ),
            }
        )

    if reader_under_writer_runs is None:
        gates.append(
            {
                "name": "reader_under_writer_validity",
                "threshold": "errors == 0 and overlapping_reads >= 1",
                "observed": None,
                "status": "n/a",
                "detail": f"未執行 reader_under_writer 套件；{_GATE_CAVEAT}",
            }
        )
    else:
        overlaps = 0 if reader_under_writer_overlapping_reads is None else reader_under_writer_overlapping_reads
        writer_iters = 0 if reader_under_writer_writer_iterations is None else reader_under_writer_writer_iterations
        status = "pass" if (reader_under_writer_errors == 0 and overlaps >= 1) else "fail"
        gates.append(
            {
                "name": "reader_under_writer_validity",
                "threshold": "errors == 0 and overlapping_reads >= 1",
                "observed": f"overlapping_reads={overlaps}, errors={reader_under_writer_errors}",
                "status": status,
                "detail": (
                    f"runs={reader_under_writer_runs}, overlapping_reads={overlaps}, "
                    f"errors={reader_under_writer_errors}, writer_iterations={writer_iters}；{_GATE_CAVEAT}"
                ),
            }
        )

    return gates


@dataclass(frozen=True)
class _SyntheticWorkspace:
    root: Path
    home_dir: Path
    project_dir: Path
    corpus_dir: Path
    config_dir: Path
    local_config_path: Path
    state_dir: Path
    db_path: Path
    env: dict[str, str]


def _src_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _isolated_subprocess_env(home_dir: Path, tmp_dir: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT"):
        if key in os.environ:
            env[key] = os.environ[key]
    env["HOME"] = str(home_dir)
    env["XDG_CONFIG_HOME"] = str(home_dir / ".config")
    env["TMPDIR"] = str(tmp_dir)
    env["PYTHONPATH"] = str(_src_dir())
    return env


def _write_synthetic_configs(config_dir: Path, local_config_path: Path, corpus_dir: Path, state_dir: Path, hook_mode: str) -> None:
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved",
            "default_authority": "approved",
            "default_scope": "global",
            "default_policy": "auto-body",
            "include_globs": ["*.md"],
            "exclude_globs": [],
            "max_file_bytes": 1_048_576,
            "chunked": False,
            "status_map": {
                "approved": {"review_state": "approved", "lifecycle": None},
                "active": {"review_state": None, "lifecycle": "active"},
                "superseded": {"review_state": None, "lifecycle": "superseded"},
            },
        }
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    ranker = {
        "weights": {
            "bm25": 1.0,
            "coverage": 1.0,
            "authority": 0.9,
            "current_project": 0.3,
            "weak_signal": 0.4,
            "recency": 0.2,
            "checkbox_progress": 0.0,
        },
        "bm25_like_only_neutral": 0.5,
        "recency_neutral": 0.5,
        "recency_half_life_days": 90,
        "candidate_pool": 200,
        "manual_deadline_ms": 1000,
    }
    auto_hint = {
        "hint_version": "h0-uncalibrated",
        "min_score": 2.0,
        "min_coverage": 0.6,
        "min_authority": "auto-memory",
        "excluded_lifecycles": ["superseded"],
        "max_gap_from_top": 0.5,
        "max_hints": 3,
        "max_total_chars": 1500,
        "max_excerpt_chars": 300,
        "max_summary_chars": 200,
        "min_prompt_chars": 4,
        "search_limit": 20,
    }
    local = {
        "roots": [
            {
                "source_root_id": "bench-approved",
                "kind": "approved_memory",
                "path": str(corpus_dir),
                "canonical": True,
                "required": True,
            }
        ],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(state_dir),
        "db_path": str(state_dir / "index.db"),
        "auto_hint": {"mode": hook_mode, "log_prompt_text": False},
    }
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")
    (config_dir / "ranker.yaml").write_text(yaml.safe_dump(ranker), encoding="utf-8")
    (config_dir / "auto-hint.yaml").write_text(yaml.safe_dump(auto_hint), encoding="utf-8")
    local_config_path.write_text(yaml.safe_dump(local), encoding="utf-8")


def _write_synthetic_corpus(corpus_dir: Path, count: int = 16) -> None:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(count):
        if idx < 3:
            body = (
                f"---\n"
                f"name: guide-{idx:02d}\n"
                f"title: Synthetic Architecture Deployment Checklist {idx}\n"
                f"summary: Synthetic architecture deployment checklist reference {idx}.\n"
                f"status: approved\n"
                f"---\n"
                f"# Synthetic Architecture Deployment Checklist {idx}\n\n"
                f"Follow the synthetic architecture deployment checklist before releasing build {idx}.\n"
            )
        else:
            body = (
                f"---\n"
                f"name: note-{idx:02d}\n"
                f"title: Synthetic Reference Note {idx}\n"
                f"summary: Synthetic background note {idx}.\n"
                f"status: approved\n"
                f"---\n"
                f"# Synthetic Reference Note {idx}\n\n"
                f"Background telemetry and operational notes for module {idx}.\n"
            )
        (corpus_dir / f"doc-{idx:02d}.md").write_text(body, encoding="utf-8")


def _build_synthetic_workspace(root: Path, *, hook_mode: Literal["on", "shadow"] = "on") -> _SyntheticWorkspace:
    home_dir = root / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    project_dir = root / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    corpus_dir = project_dir / "docs"
    config_dir = root / "config"
    state_dir = root / "state"
    local_config_path = root / "sources.local.yaml"

    _write_synthetic_corpus(corpus_dir)
    _write_synthetic_configs(config_dir, local_config_path, corpus_dir, state_dir, hook_mode)

    config = load_config(config_dir, local_config_path)
    result = coordinator.run_writer(
        config,
        coordinator.RunRequest("manual_rebuild", ignore_backoff=True),
        spawner=lambda _token: None,
    )
    if result.outcome != "succeeded":
        raise RuntimeError(f"failed to initialize synthetic index: {result}")

    return _SyntheticWorkspace(
        root=root,
        home_dir=home_dir,
        project_dir=project_dir,
        corpus_dir=corpus_dir,
        config_dir=config_dir,
        local_config_path=local_config_path,
        state_dir=state_dir,
        db_path=state_dir / "index.db",
        env=_isolated_subprocess_env(home_dir, tmp_dir),
    )


def _summarize_ms(samples_ms: Sequence[float], *, total_runs: int | None = None) -> dict[str, Any]:
    runs_count = len(samples_ms) if total_runs is None else total_runs
    if not samples_ms:
        return {
            "runs": runs_count,
            "p50_ms": None,
            "p95_ms": None,
            "min_ms": None,
            "max_ms": None,
            "mean_ms": None,
            "samples_ms": [],
        }
    ordered = sorted(samples_ms)
    return {
        "runs": runs_count,
        "p50_ms": round(percentile(ordered, 0.5), 3),
        "p95_ms": round(percentile(ordered, 0.95), 3),
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(ordered) / len(ordered), 3),
        "samples_ms": [round(x, 3) for x in samples_ms],
    }


def _hook_payload_bytes(project_dir: Path, session_id: str, prompt: str = _BENCH_QUERY) -> bytes:
    payload = {
        "session_id": session_id,
        "transcript_path": str(project_dir / "transcript.jsonl"),
        "cwd": str(project_dir),
        "hook_event_name": "UserPromptSubmit",
        "prompt": prompt,
    }
    return json.dumps(payload).encode("utf-8")


def _extract_abort_or_deadline_reason(log_delta: str, stderr_text: str) -> str:
    combined = f"{log_delta}\n{stderr_text}"
    if "deadline: watchdog exit" in combined:
        return "deadline:watchdog"
    if "deadline: commit refused" in combined:
        return "deadline:commit"
    if "StdinTimeout" in combined:
        return "stdin_timeout"
    match = re.findall(r"\babort:\s*([^\n]+)", log_delta)
    if match:
        return match[-1].strip()
    stopped = re.findall(r"stopped \(([^)]+)\):", combined)
    if stopped:
        return stopped[-1].strip()
    return "no_output"


def _read_new_text(path: Path, offset: int) -> tuple[str, int]:
    if not path.exists():
        return "", offset
    raw = path.read_bytes()
    if offset >= len(raw):
        return "", len(raw)
    return raw[offset:].decode("utf-8", errors="replace"), len(raw)


def _bench_hook_no_deadline(ws: _SyntheticWorkspace, runs: int) -> dict[str, Any]:
    valid_samples_ms: list[float] = []
    injected_count = 0
    unexpected_skips: list[str] = []
    log_path = ws.state_dir / "logs" / "worker.log"
    log_offset = log_path.stat().st_size if log_path.exists() else 0

    for i in range(runs):
        stdin_bytes = _hook_payload_bytes(ws.project_dir, f"bench-no-deadline-{i}")
        cmd = [
            sys.executable,
            "-c",
            _NO_DEADLINE_CHILD_CODE,
            "hook",
            "user-prompt-submit",
            "--config-dir",
            str(ws.config_dir),
            "--local-config",
            str(ws.local_config_path),
        ]
        started = time.perf_counter()
        completed = subprocess.run(
            cmd,
            input=stdin_bytes,
            env=ws.env,
            capture_output=True,
            timeout=60,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        log_delta, log_offset = _read_new_text(log_path, log_offset)
        if completed.returncode != 0:
            unexpected_skips.append(f"exit:{completed.returncode}")
            continue
        stdout_text = completed.stdout.decode("utf-8", errors="replace").strip()
        if stdout_text:
            try:
                parsed = json.loads(stdout_text)
            except ValueError:
                unexpected_skips.append("invalid_json")
                continue
            if isinstance(parsed, dict) and "hookSpecificOutput" in parsed:
                injected_count += 1
                valid_samples_ms.append(elapsed_ms)
                continue
        reason = _extract_abort_or_deadline_reason(log_delta, completed.stderr.decode("utf-8", errors="replace"))
        unexpected_skips.append(reason)

    return {
        **_summarize_ms(valid_samples_ms, total_runs=runs),
        "valid_runs": len(valid_samples_ms),
        "failed_runs": len(unexpected_skips),
        "injected_count": injected_count,
        "unexpected_skips": unexpected_skips,
    }


def _bench_hook_deadline(ws: _SyntheticWorkspace, runs: int, *, hook_mode: Literal["on", "shadow"] = "on") -> dict[str, Any]:
    valid_samples_ms: list[float] = []
    valid_runs = 0
    nonzero_exits = 0
    injected_count = 0
    expected_skips = 0
    technical_skips = 0
    skip_reasons: Counter[str] = Counter()
    log_path = ws.state_dir / "logs" / "worker.log"
    log_offset = log_path.stat().st_size if log_path.exists() else 0
    shadow_path = ws.state_dir / "shadow" / f"shadow-{date.today():%Y%m%d}.jsonl"
    shadow_offset = shadow_path.stat().st_size if shadow_path.exists() else 0

    for i in range(runs):
        stdin_bytes = _hook_payload_bytes(ws.project_dir, f"bench-deadline-{i}")
        cmd = [
            sys.executable,
            "-m",
            "agent_context.cli",
            "hook",
            "user-prompt-submit",
            "--config-dir",
            str(ws.config_dir),
            "--local-config",
            str(ws.local_config_path),
        ]
        started = time.perf_counter()
        completed = subprocess.run(
            cmd,
            input=stdin_bytes,
            env=ws.env,
            capture_output=True,
            timeout=60,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        log_delta, log_offset = _read_new_text(log_path, log_offset)
        stderr_text = completed.stderr.decode("utf-8", errors="replace")

        if completed.returncode != 0:
            reason = f"exit:{completed.returncode}"
            nonzero_exits += 1
            technical_skips += 1
            skip_reasons[reason] += 1
            continue

        valid_samples_ms.append(elapsed_ms)

        if hook_mode == "on":
            stdout_text = completed.stdout.decode("utf-8", errors="replace").strip()
            if stdout_text:
                try:
                    parsed = json.loads(stdout_text)
                except ValueError:
                    parsed = None
                    reason = "invalid_json"
                else:
                    if isinstance(parsed, dict) and "hookSpecificOutput" in parsed:
                        injected_count += 1
                        valid_runs += 1
                        continue
                    if isinstance(parsed, dict) and "systemMessage" in parsed:
                        reason = "not_clean"
                        expected_skips += 1
                        valid_runs += 1
                        skip_reasons[reason] += 1
                        continue
                    reason = _extract_abort_or_deadline_reason(log_delta, stderr_text)
            else:
                reason = _extract_abort_or_deadline_reason(log_delta, stderr_text)
        else:
            # shadow mode writes decision records to shadow-YYYYMMDD.jsonl (UTC date)
            today_utc = SYSTEM_CLOCK.now().astimezone(timezone.utc).date()
            utc_shadow = ws.state_dir / "shadow" / f"shadow-{today_utc:%Y%m%d}.jsonl"
            if utc_shadow != shadow_path:
                shadow_path = utc_shadow
                shadow_offset = 0
            shadow_delta, shadow_offset = _read_new_text(shadow_path, shadow_offset)
            decision_records = []
            for line in shadow_delta.splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("record_type") == "decision":
                    decision_records.append(rec)
            if decision_records:
                raw_reason = decision_records[-1].get("skip_reason")
                if raw_reason is None and decision_records[-1].get("would_inject"):
                    injected_count += 1
                    valid_runs += 1
                    continue
                reason = str(raw_reason) if raw_reason is not None else "no_hint"
                if not reason.strip():
                    reason = "no_valid_record"
            else:
                reason = _extract_abort_or_deadline_reason(log_delta, stderr_text)
                if reason == "no_output":
                    reason = "no_valid_record"

        classification = classify_skip_reason(reason)
        if classification == "expected":
            expected_skips += 1
            valid_runs += 1
            skip_reasons[reason] += 1
        else:
            if classification == "none":
                reason = "no_valid_record"
            technical_skips += 1
            skip_reasons[reason] += 1

    rate = round(technical_skips / runs, 6) if runs > 0 else 0.0
    return {
        **_summarize_ms(valid_samples_ms, total_runs=runs),
        "hook_mode": hook_mode,
        "deadline_ms": PRODUCTION_DEADLINE_MS,
        "valid_runs": valid_runs,
        "nonzero_exits": nonzero_exits,
        "injected_count": injected_count,
        "expected_skips": expected_skips,
        "technical_skips": technical_skips,
        "technical_skip_rate": rate,
        "skip_reason_counts": dict(sorted(skip_reasons.items())),
    }


def _bench_search_cold(ws: _SyntheticWorkspace, runs: int) -> dict[str, Any]:
    samples_ms: list[float] = []
    for _ in range(runs):
        cmd = [
            sys.executable,
            "-m",
            "agent_context.cli",
            "search",
            _BENCH_QUERY,
            "--config-dir",
            str(ws.config_dir),
            "--local-config",
            str(ws.local_config_path),
            "--cwd",
            str(ws.project_dir),
            "--json",
        ]
        started = time.perf_counter()
        completed = subprocess.run(cmd, env=ws.env, capture_output=True, timeout=60, check=False)
        samples_ms.append((time.perf_counter() - started) * 1000.0)
        if completed.returncode != 0:
            raise RuntimeError(
                f"search_cold failed with code {completed.returncode}: "
                f"{completed.stderr.decode('utf-8', errors='replace')}"
            )
        payload = json.loads(completed.stdout.decode("utf-8"))
        if not payload.get("results"):
            raise RuntimeError("search_cold returned no synthetic results")

    return _summarize_ms(samples_ms)


def _parse_writer_intervals(intervals_file: Path) -> list[tuple[int, int]]:
    if not intervals_file.exists():
        return []
    intervals: list[tuple[int, int]] = []
    for line in intervals_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        start_s, end_s = stripped.split(",", 1)
        intervals.append((int(start_s), int(end_s)))
    return intervals


def _overlaps_any(
    r_start_ns: int,
    r_end_ns: int,
    writer_intervals: Sequence[tuple[int, int]],
) -> bool:
    return any(max(r_start_ns, w_start) < min(r_end_ns, w_end) for w_start, w_end in writer_intervals)


def _bench_reader_under_writer(ws: _SyntheticWorkspace, runs: int) -> dict[str, Any]:
    config = load_config(ws.config_dir, ws.local_config_path)
    ranker = load_ranker_config(ws.config_dir)
    layout = StateLayout.for_config(config)
    project_context = resolve_project_context(cwd=str(ws.project_dir), project=None, overrides=config.overrides)
    filters = SearchFilters()

    ready_file = ws.root / "writer.ready"
    stop_file = ws.root / "writer.stop"
    count_file = ws.root / "writer.count"
    intervals_file = ws.root / "writer.intervals"
    target_doc = ws.corpus_dir / "doc-writer-churn.md"

    cmd = [
        sys.executable,
        "-c",
        _WRITER_LOOP_CODE,
        str(ws.config_dir),
        str(ws.local_config_path),
        str(ready_file),
        str(stop_file),
        str(target_doc),
        str(count_file),
        str(intervals_file),
    ]

    read_records: list[tuple[int, int, float]] = []
    errors: list[str] = []

    with subprocess.Popen(
        cmd,
        env=ws.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    ) as proc:
        stderr_data = b""
        try:
            deadline = time.monotonic() + 15.0
            while not ready_file.exists():
                if proc.poll() is not None:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("background writer did not signal readiness in time")
                time.sleep(0.005)
            if proc.poll() is not None and not ready_file.exists():
                stderr_data = proc.stderr.read() if proc.stderr is not None else b""
                raise RuntimeError(
                    f"background writer exited early ({proc.returncode}): "
                    f"{stderr_data.decode('utf-8', errors='replace')}"
                )

            for _ in range(runs):
                r_start_ns = time.monotonic_ns()
                try:
                    response = search(
                        _BENCH_QUERY,
                        project_context,
                        "default",
                        filters,
                        10,
                        "manual",
                        config=config,
                        layout=layout,
                        ranker=ranker,
                        clock=SYSTEM_CLOCK,
                    )
                    r_end_ns = time.monotonic_ns()
                    if not response.results:
                        errors.append("empty_results")
                    else:
                        elapsed_ms = (r_end_ns - r_start_ns) / 1_000_000.0
                        read_records.append((r_start_ns, r_end_ns, elapsed_ms))
                except Exception as exc:  # pragma: no cover - error path tracked
                    errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            stop_file.write_text("stop", encoding="utf-8")
            _, stderr_data = proc.communicate(timeout=30)

        if proc.returncode != 0:
            raise RuntimeError(
                f"background writer exited with {proc.returncode}: "
                f"{stderr_data.decode('utf-8', errors='replace')}"
            )

    writer_iterations = int(count_file.read_text(encoding="utf-8").strip()) if count_file.exists() else 0
    writer_intervals = _parse_writer_intervals(intervals_file)
    overlapping_samples_ms = [
        elapsed_ms
        for r_start_ns, r_end_ns, elapsed_ms in read_records
        if _overlaps_any(r_start_ns, r_end_ns, writer_intervals)
    ]
    overlapping_reads = len(overlapping_samples_ms)
    non_overlapping_reads = len(read_records) - overlapping_reads
    return {
        **_summarize_ms(overlapping_samples_ms, total_runs=runs),
        "valid_runs": len(read_records),
        "errors": len(errors),
        "error_samples": errors[:5],
        "writer_iterations": writer_iterations,
        "overlapping_reads": overlapping_reads,
        "non_overlapping_reads": non_overlapping_reads,
        "measurement_boundary": READER_MEASUREMENT_BOUNDARY,
    }


def run_benchmarks(
    *,
    suites: Sequence[SuiteKey] = ALL_SUITES,
    runs: int = 20,
    hook_mode: Literal["on", "shadow"] = "on",
    workdir: Path | None = None,
) -> dict[str, Any]:
    """Run the selected synthetic benchmark suites in an isolated workspace directory."""
    if runs < 1:
        raise ValueError(f"runs must be >= 1, got {runs}")
    selected = tuple(dict.fromkeys(suites))
    for suite in selected:
        if suite not in ALL_SUITES:
            raise ValueError(f"unknown benchmark suite: {suite!r}")

    base_dir = Path.cwd() / ".scratch" / "bench-latency" if workdir is None else Path(workdir)
    base_dir.mkdir(parents=True, exist_ok=True)

    suite_results: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="bench-latency-", dir=str(base_dir)) as tmp:
        ws = _build_synthetic_workspace(Path(tmp), hook_mode=hook_mode)
        if "hook_no_deadline" in selected:
            suite_results["hook_no_deadline"] = _bench_hook_no_deadline(ws, runs)
        if "hook_deadline" in selected:
            suite_results["hook_deadline"] = _bench_hook_deadline(ws, runs, hook_mode=hook_mode)
        if "search_cold" in selected:
            suite_results["search_cold"] = _bench_search_cold(ws, runs)
        if "reader_under_writer" in selected:
            suite_results["reader_under_writer"] = _bench_reader_under_writer(ws, runs)

    hook_no_deadline = suite_results.get("hook_no_deadline")
    hook_deadline = suite_results.get("hook_deadline")
    reader_under_writer = suite_results.get("reader_under_writer")
    gates = evaluate_latency_gates(
        hook_no_deadline_p95_ms=hook_no_deadline["p95_ms"] if hook_no_deadline else None,
        hook_no_deadline_valid_runs=hook_no_deadline["valid_runs"] if hook_no_deadline else None,
        hook_no_deadline_failed_runs=hook_no_deadline["failed_runs"] if hook_no_deadline else 0,
        hook_no_deadline_failure_reasons=hook_no_deadline["unexpected_skips"] if hook_no_deadline else (),
        hook_deadline_runs=hook_deadline["runs"] if hook_deadline else None,
        hook_deadline_technical_skips=hook_deadline["technical_skips"] if hook_deadline else None,
        hook_deadline_expected_skips=hook_deadline["expected_skips"] if hook_deadline else 0,
        reader_under_writer_runs=reader_under_writer["runs"] if reader_under_writer else None,
        reader_under_writer_errors=reader_under_writer["errors"] if reader_under_writer else 0,
        reader_under_writer_overlapping_reads=(
            reader_under_writer["overlapping_reads"] if reader_under_writer else None
        ),
        reader_under_writer_writer_iterations=(
            reader_under_writer["writer_iterations"] if reader_under_writer else None
        ),
    )

    return {
        "mode": "synthetic",
        "disclaimer": SYNTHETIC_DISCLAIMER,
        "complements": "scripts/bench_sync.py",
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "runs_requested": runs,
        "suites": suite_results,
        "gates": gates,
    }


def _fmt_ms(val: float | None) -> str:
    return "-" if val is None else f"{val:.3f}"


def render_markdown(report: dict[str, Any]) -> str:
    """Format a latency benchmark report as Markdown."""
    lines = [
        "# 延遲與 Hook Benchmark 報告（Synthetic）",
        "",
        f"> **注意**：{report['disclaimer']}",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Complements: `{report['complements']}`",
        f"- Python: `{report['python_version']}`",
        f"- Platform: `{report['platform']}`",
        f"- Runs per suite: `{report['runs_requested']}`",
        "",
        "## Suites",
        "",
        "| suite | runs | p50 (ms) | p95 (ms) | min (ms) | max (ms) | notes |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for name, stats in report["suites"].items():
        notes: list[str] = []
        if "failed_runs" in stats:
            notes.append(
                f"injected={stats['injected_count']}, valid={stats['valid_runs']}/{stats['runs']}, "
                f"failed={stats['failed_runs']}"
            )
        elif "injected_count" in stats:
            notes.append(f"injected={stats['injected_count']}")
        if "technical_skip_rate" in stats:
            notes.append(
                f"tech_skips={stats['technical_skips']}/{stats['runs']} "
                f"({stats['technical_skip_rate']:.4f}), expected_skips={stats['expected_skips']}"
            )
        if "errors" in stats:
            notes.append(
                f"errors={stats['errors']}, writer_iters={stats['writer_iterations']}, "
                f"overlapping_reads={stats['overlapping_reads']}, "
                f"non_overlapping_reads={stats.get('non_overlapping_reads', 0)}"
            )
        lines.append(
            f"| {name} | {stats['runs']} | {_fmt_ms(stats['p50_ms'])} | {_fmt_ms(stats['p95_ms'])} | "
            f"{_fmt_ms(stats['min_ms'])} | {_fmt_ms(stats['max_ms'])} | {'; '.join(notes) or '-'} |"
        )

    reader_stats = report["suites"].get("reader_under_writer")
    if isinstance(reader_stats, dict) and "measurement_boundary" in reader_stats:
        lines.extend(
            [
                "",
                f"- `reader_under_writer` 量測邊界（measurement_boundary）：{reader_stats['measurement_boundary']}",
            ]
        )

    lines += [
        "",
        "## Spec 8.6 Gates",
        "",
        "| gate | threshold | observed | status | detail |",
        "|---|---|---|---|---|",
    ]
    for gate in report["gates"]:
        observed = "-" if gate["observed"] is None else str(gate["observed"])
        lines.append(
            f"| {gate['name']} | {gate['threshold']} | {observed} | {gate['status']} | {gate['detail']} |"
        )
    return "\n".join(lines) + "\n"
