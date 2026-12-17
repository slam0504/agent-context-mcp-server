"""BDD acceptance tests for os.scandir directory scan equivalence and FD safety (ACP35_S01_1)."""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.slug import build_slug_index, canonical_path, claude_slug
from agent_context.pipeline import plan_run


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _make_config(tmp_path: Path, scan_root: ScanRoot) -> AppConfig:
    policies = {
        "superpowers_docs": SourceKindPolicy(
            source_kind="superpowers_docs",
            authority_ceiling=Authority.ARTIFACT,
            default_authority=Authority.ARTIFACT,
            default_scope=Scope.PROJECT,
            default_policy=RetrievalPolicy.MANUAL_ONLY,
            include_globs=("docs/superpowers/plans/*.md",),
            exclude_globs=(),
            status_map={},
            max_file_bytes=1_000_000,
            chunked=False,
        )
    }
    local = LocalConfig(
        roots=(),
        scan_roots=(scan_root,),
        discovered_sources=(),
        wake=WakeSettings(),
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies=policies,
        overrides=Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


class _DirEntryProxy:
    """Proxy around os.DirEntry allowing deterministic stat(follow_symlinks=False) fault injection."""

    def __init__(self, entry: os.DirEntry[str], vanish_name: str, stat_denied_name: str) -> None:
        self._entry = entry
        self._vanish_name = vanish_name
        self._stat_denied_name = stat_denied_name

    @property
    def name(self) -> str:
        return self._entry.name

    @property
    def path(self) -> str:
        return self._entry.path

    def __fspath__(self) -> str:
        return self._entry.path

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        if not follow_symlinks and self._entry.name == self._vanish_name:
            raise FileNotFoundError(errno.ENOENT, "simulated race vanish", self._entry.path)
        if not follow_symlinks and self._entry.name == self._stat_denied_name:
            raise PermissionError(errno.EACCES, "simulated stat permission error", self._entry.path)
        return self._entry.stat(follow_symlinks=follow_symlinks)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._entry, item)


class _ScandirProxy:
    """Proxy around os.scandir iterator tracking active open descriptors and max concurrency."""

    def __init__(
        self,
        inner: Any,
        vanish_name: str,
        stat_denied_name: str,
        on_open: Any,
        on_close: Any,
        tracked: bool,
    ) -> None:
        self._inner = inner
        self._vanish_name = vanish_name
        self._stat_denied_name = stat_denied_name
        self._on_close = on_close
        self._tracked = tracked
        self._closed = False
        if self._tracked:
            on_open()

    def __enter__(self) -> _ScandirProxy:
        self._inner.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return self._inner.__exit__(exc_type, exc, tb)
        finally:
            self._mark_closed()

    def close(self) -> None:
        try:
            self._inner.close()
        finally:
            self._mark_closed()

    def _mark_closed(self) -> None:
        if not self._closed:
            self._closed = True
            if self._tracked:
                self._on_close()

    def __iter__(self) -> _ScandirProxy:
        return self

    def __next__(self) -> _DirEntryProxy:
        return _DirEntryProxy(next(self._inner), self._vanish_name, self._stat_denied_name)


def test_ACP35_S01_1_scandir_closes_iterator_before_recursion_skips_path_iterdir_and_preserves_error_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record_data_source(
        "ACP35_S01_1",
        "tests.ownership.test_slug_scandir::test_ACP35_S01_1_scandir_closes_iterator_before_recursion_skips_path_iterdir_and_preserves_error_semantics",
        "fake",
        "synthetic multi-level directory tree in tmp_path with 50 regular files, excluded dirs, symlink, disappearing entry, unreadable dir, and stat PermissionError",
    )

    scan_root_dir = tmp_path / "scan_root"
    deep_l4 = scan_root_dir / "l1" / "l2" / "l3" / "l4"
    deep_l4.mkdir(parents=True)
    sibling_ok = scan_root_dir / "sibling_ok"
    sibling_ok.mkdir()

    for idx in range(50):
        parent = scan_root_dir if idx < 20 else (scan_root_dir / "l1" if idx < 35 else scan_root_dir / "l1" / "l2")
        (parent / f"regular_{idx:02d}.txt").write_text(f"payload {idx}\n", encoding="utf-8")

    excluded_dir = scan_root_dir / "node_modules"
    excluded_child = excluded_dir / "pkg" / "nested"
    excluded_child.mkdir(parents=True)

    outside_target = tmp_path / "outside_target"
    (outside_target / "inner").mkdir(parents=True)
    symlink_dir = scan_root_dir / "link_dir"
    symlink_dir.symlink_to(outside_target)

    vanish_entry = scan_root_dir / "vanish_entry"
    vanish_entry.mkdir()
    blocked_dir = scan_root_dir / "blocked_dir"
    blocked_dir.mkdir()
    stat_denied_dir = scan_root_dir / "stat_denied"
    stat_denied_dir.mkdir()

    scan_root = ScanRoot(
        scan_root_id="sr1",
        path=scan_root_dir,
        max_depth=6,
        exclude_dirs=("node_modules",),
        follow_symlinks=False,
    )
    config = _make_config(tmp_path, scan_root)

    counters = {
        "track_calls": True,
        "in_path_iterdir": 0,
        "path_iterdir_calls": 0,
        "direct_scandir_calls": 0,
        "active_open_scandirs": 0,
        "max_concurrent_open_scandirs": 0,
    }

    real_iterdir = Path.iterdir
    real_scandir = os.scandir

    def _on_open() -> None:
        counters["active_open_scandirs"] += 1
        if counters["active_open_scandirs"] > counters["max_concurrent_open_scandirs"]:
            counters["max_concurrent_open_scandirs"] = counters["active_open_scandirs"]

    def _on_close() -> None:
        counters["active_open_scandirs"] -= 1

    def _wrapped_iterdir(self: Path) -> Any:
        if counters["track_calls"]:
            counters["path_iterdir_calls"] += 1
        counters["in_path_iterdir"] += 1
        try:
            return real_iterdir(self)
        finally:
            counters["in_path_iterdir"] -= 1

    def _wrapped_scandir(path: str | bytes | os.PathLike[str] | os.PathLike[bytes] = ".") -> Any:
        if Path(os.fsdecode(os.fspath(path))) == blocked_dir:
            raise PermissionError(errno.EACCES, "simulated scandir permission error", os.fsdecode(os.fspath(path)))
        inner = real_scandir(path)
        tracked = counters["track_calls"] and counters["in_path_iterdir"] == 0
        if tracked:
            counters["direct_scandir_calls"] += 1
        return _ScandirProxy(
            inner=inner,
            vanish_name="vanish_entry",
            stat_denied_name="stat_denied",
            on_open=_on_open,
            on_close=_on_close,
            tracked=tracked,
        )

    monkeypatch.setattr(Path, "iterdir", _wrapped_iterdir)
    monkeypatch.setattr(os, "scandir", _wrapped_scandir)

    index = build_slug_index([scan_root])
    counters["track_calls"] = False
    planned = plan_run(config)

    expected_valid_dirs = [
        tmp_path,
        scan_root_dir,
        scan_root_dir / "l1",
        scan_root_dir / "l1" / "l2",
        scan_root_dir / "l1" / "l2" / "l3",
        deep_l4,
        sibling_ok,
    ]
    error_paths = {err.path for err in index.errors}

    # AC-ASSERT: ACP35_S01_1 _descendant_dirs uses os.scandir without Path.iterdir, closes iterator before recursion, and preserves error semantics
    assert counters["path_iterdir_calls"] == 0
    assert counters["direct_scandir_calls"] >= 4
    assert counters["max_concurrent_open_scandirs"] == 1
    assert counters["active_open_scandirs"] == 0

    for valid_dir in expected_valid_dirs:
        canonical = canonical_path(valid_dir, strict=True)
        assert index.dirs_by_slug[claude_slug(canonical)] == (canonical,)

    assert claude_slug(canonical_path(excluded_dir, strict=True)) not in index.dirs_by_slug
    assert claude_slug(canonical_path(excluded_child, strict=True)) not in index.dirs_by_slug
    assert claude_slug(canonical_path(outside_target, strict=True)) not in index.dirs_by_slug
    assert claude_slug(canonical_path(outside_target / "inner", strict=True)) not in index.dirs_by_slug
    assert claude_slug(canonical_path(scan_root_dir, strict=True) / "link_dir") not in index.dirs_by_slug
    assert claude_slug(canonical_path(vanish_entry, strict=True)) not in index.dirs_by_slug

    assert vanish_entry not in error_paths
    assert blocked_dir in error_paths
    assert stat_denied_dir in error_paths
    assert all(err.scan_root_id == "sr1" for err in index.errors)
    assert planned.ownership_complete is False
    assert {err.path for err in planned.slug_index_errors} == error_paths
