"""Measurement tool for rebuild / reconcile / index --paths (Plan 2a Task 11). It only
produces numbers -- no threshold, no cache (prerequisites item 5).

Two modes, both writing their database and state into a private temp directory:

* synthetic (default): generates its own fixture corpus inside the temp directory. It never
  reads or copies anything the user's own configuration points at.
* real-source: needs --local-config and --authorized-by-user. `roots` and `scan_roots` stay
  on the real corpus, only `db_path` and `state_dir` move to the temp directory, and only
  the read-only cases run (first rebuild, no-change reconcile, index --paths without a
  content change).
"""
from __future__ import annotations

import argparse
import cProfile
import dataclasses
import datetime
import io
import math
import platform
import pstats
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_context.config.loader import ConfigError, load_config
from agent_context.config.models import AppConfig, LocalConfig, Overrides, SourceKindPolicy, SourceRoot, WakeSettings
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.store import schema, sync

_SUCCESS_OUTCOMES = ("succeeded", "completed_with_errors")
_REPO_ROOT = Path(__file__).resolve().parent.parent
_PROFILE_LINES = 12
SYNTHETIC_DEFAULT_ITERATIONS = 100
REAL_SOURCE_DEFAULT_ITERATIONS = 5


@dataclasses.dataclass(frozen=True)
class CaseResult:
    name: str
    samples: tuple[float, ...]
    profile: str


def percentile(sorted_samples: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    index = max(0, math.ceil(q * len(sorted_samples)) - 1)
    return sorted_samples[index]


def _check(result: sync.RunResult, case: str) -> None:
    if result.outcome not in _SUCCESS_OUTCOMES:
        raise RuntimeError(f"bench case {case!r} did not succeed: {result}")


def _profile_once(fn: Callable[[], object]) -> str:
    profiler = cProfile.Profile()
    profiler.enable()
    fn()
    profiler.disable()
    buffer = io.StringIO()
    pstats.Stats(profiler, stream=buffer).strip_dirs().sort_stats("cumulative").print_stats(_PROFILE_LINES)
    return buffer.getvalue()


def _measure(name: str, iterations: int, run: Callable[[int], object], setup: Callable[[int], None] | None = None) -> CaseResult:
    samples: list[float] = []
    for i in range(iterations):
        if setup is not None:
            setup(i)
        started = time.perf_counter()
        run(i)
        samples.append(time.perf_counter() - started)
    # One extra, separately profiled run so cProfile overhead never skews the samples.
    if setup is not None:
        setup(iterations)
    profile = _profile_once(lambda: run(iterations))
    return CaseResult(name=name, samples=tuple(samples), profile=profile)


def _approved_policy() -> SourceKindPolicy:
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _document_text(index: int, revision: int) -> str:
    paragraphs = "\n\n".join(f"Paragraph {n} of synthetic document {index}, revision {revision}. " * 4 for n in range(6))
    return f"---\nname: doc-{index}\ndescription: synthetic benchmark document {index}\n---\n# Document {index}\n\n{paragraphs}\n"


def build_synthetic_config(workdir: Path, files: int) -> AppConfig:
    corpus = workdir / "corpus"
    corpus.mkdir(parents=True)
    for index in range(files):
        (corpus / f"doc-{index:05d}.md").write_text(_document_text(index, 0), encoding="utf-8")
    root = SourceRoot(source_root_id="bench-approved", kind="approved_memory", path=corpus, canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=workdir / "state", db_path=workdir / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": _approved_policy()}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def run_synthetic(workdir: Path, files: int, iterations: int) -> tuple[list[CaseResult], str]:
    config = build_synthetic_config(workdir, files)
    corpus = workdir / "corpus"
    revision = {"n": 0}

    def edit(index: int) -> Path:
        revision["n"] += 1
        path = corpus / f"doc-{index % files:05d}.md"
        path.write_text(_document_text(index % files, revision["n"]), encoding="utf-8")
        return path

    def fresh_state(_: int) -> None:
        shutil.rmtree(config.local.state_dir, ignore_errors=True)

    def edit_few(i: int) -> None:
        for offset in range(3):
            edit(i * 3 + offset)

    results = [
        _measure("first rebuild", iterations, lambda i: _check(sync.rebuild(config), "first rebuild"), setup=fresh_state),
    ]
    _check(sync.rebuild(config), "prime")
    results.append(_measure("reconcile, no change", iterations, lambda i: _check(sync.reconcile(config), "reconcile no change")))
    results.append(
        _measure("reconcile, 3 files changed", iterations, lambda i: _check(sync.reconcile(config), "reconcile few"), setup=edit_few)
    )
    changed_paths: dict[int, Path] = {}

    def edit_one(i: int) -> None:
        changed_paths[i] = edit(i)

    results.append(
        _measure(
            "index --paths, content changed", iterations,
            lambda i: _check(sync.index_paths(config, [changed_paths[i]], cwd=workdir), "index changed"), setup=edit_one,
        )
    )
    results.append(
        _measure(
            "index --paths, content unchanged", iterations,
            lambda i: _check(sync.index_paths(config, [corpus / f"doc-{i % files:05d}.md"], cwd=workdir), "index unchanged"),
        )
    )
    return results, f"{files} generated markdown files in one approved_memory root"


def run_real_source(config: AppConfig, workdir: Path, iterations: int) -> tuple[list[CaseResult], str]:
    isolated = dataclasses.replace(
        config, local=dataclasses.replace(config.local, state_dir=workdir / "state", db_path=workdir / "state" / "index.db")
    )

    def fresh_state(_: int) -> None:
        shutil.rmtree(isolated.local.state_dir, ignore_errors=True)

    results = [
        _measure("first rebuild", iterations, lambda i: _check(sync.rebuild(isolated), "first rebuild"), setup=fresh_state),
    ]
    _check(sync.rebuild(isolated), "prime")
    results.append(_measure("reconcile, no change", iterations, lambda i: _check(sync.reconcile(isolated), "reconcile no change")))

    conn = schema.open_reader(isolated.local.db_path)
    try:
        document_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        paths = [Path(row[0]) for row in conn.execute("SELECT canonical_path FROM documents ORDER BY source_root_id, relative_path LIMIT ?", (iterations + 1,))]
    finally:
        conn.close()
    if paths:
        results.append(
            _measure(
                "index --paths, content unchanged", iterations,
                lambda i: _check(sync.index_paths(isolated, [paths[i % len(paths)]], cwd=workdir), "index unchanged"),
            )
        )
    return results, f"{len(isolated.local.roots)} roots, {len(isolated.local.scan_roots)} scan roots, {document_count} documents"


def _git_version() -> str:
    try:
        return subprocess.run(["git", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


def render_report(mode: str, scale: str, iterations: int, results: Sequence[CaseResult]) -> str:
    lines = [
        f"# bench_sync ({mode})", "",
        f"- Python: {sys.version.split()[0]}", f"- git: {_git_version()}", f"- OS: {platform.platform()}",
        f"- Scale: {scale}", f"- Iterations per case: {iterations}", "",
        "| case | n | p50 (s) | p95 (s) | min (s) | max (s) | total (s) |", "|---|---|---|---|---|---|---|",
    ]
    for result in results:
        ordered = sorted(result.samples)
        lines.append(
            f"| {result.name} | {len(ordered)} | {percentile(ordered, 0.5):.4f} | {percentile(ordered, 0.95):.4f} | "
            f"{ordered[0]:.4f} | {ordered[-1]:.4f} | {sum(ordered):.4f} |"
        )
    for result in results:
        lines += ["", f"## cProfile: {result.name}", "", "```", result.profile.rstrip(), "```"]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench_sync")
    parser.add_argument("--mode", choices=("synthetic", "real-source"), default="synthetic")
    parser.add_argument(
        "--iterations", type=int, default=None,
        help=f"samples per case; default {SYNTHETIC_DEFAULT_ITERATIONS} (synthetic) or {REAL_SOURCE_DEFAULT_ITERATIONS} (real-source: a first rebuild of a real corpus can take tens of seconds)",
    )
    parser.add_argument("--files", type=int, default=200, help="synthetic mode: number of generated documents")
    parser.add_argument("--output-dir", type=Path, default=_REPO_ROOT / "eval" / "local")
    parser.add_argument("--config-dir", type=Path, default=_REPO_ROOT / "config", help="real-source mode only")
    parser.add_argument("--local-config", type=Path, default=None, help="real-source mode only; required there")
    parser.add_argument("--authorized-by-user", action="store_true", help="real-source mode only: the user authorized reading the real corpus this time")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.iterations is None:
        args.iterations = SYNTHETIC_DEFAULT_ITERATIONS if args.mode == "synthetic" else REAL_SOURCE_DEFAULT_ITERATIONS
    if args.iterations < 1 or args.files < 1:
        parser.error("--iterations and --files must be at least 1")
    if args.mode == "synthetic" and args.local_config is not None:
        parser.error("synthetic mode never reads a user configuration; drop --local-config or use --mode real-source")
    if args.mode == "real-source":
        if args.local_config is None:
            parser.error("real-source mode requires an explicit --local-config")
        if not args.authorized_by_user:
            parser.error("real-source mode reads the real corpus and needs --authorized-by-user (authorization for this run)")

    with tempfile.TemporaryDirectory(prefix="bench-sync-") as tmp:
        workdir = Path(tmp)
        if args.mode == "synthetic":
            results, scale = run_synthetic(workdir, args.files, args.iterations)
        else:
            try:
                config = load_config(args.config_dir, args.local_config)
            except ConfigError as exc:
                print(f"bench_sync: {exc}", file=sys.stderr)
                return 2
            results, scale = run_real_source(config, workdir, args.iterations)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.output_dir / f"bench-{datetime.date.today().isoformat()}-{args.mode}.md"
    report_path.write_text(render_report(args.mode, scale, args.iterations, results), encoding="utf-8")
    print(report_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
