"""Fixtures for the query package tests. Everything lives under tmp_path; the index is built
by the real writer (`sync.reconcile`) from real YAML configuration, as the CLI would.

FakeClock and dir_snapshot are small copies of the ones in tests/runtime/conftest.py: fixtures
in that directory are not visible here and the project has no shared test package to import
them from."""
from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.config.models import AppConfig
from agent_context.ownership.git import git_info
from agent_context.ownership.resolver import repo_project_id
from agent_context.ownership.slug import claude_slug
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import sync

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
SHIPPED_CONFIG = Path(__file__).resolve().parent.parent.parent / "config"

IDENTICAL_BODY = "Identical rollout checklist used by two different roots.\n"
CANON_PAIR_BODY = "Canonical flag is the only thing separating these two auto-memory copies.\n"
SHARED_HINT_BODY = "Shared retry guidance copied into every project memory.\n"


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def dir_snapshot() -> Callable[[Path], dict[str, tuple[str, int] | None]]:
    """Maps every path under a directory to (sha256, mtime_ns); directories map to None."""

    def snapshot(root: Path) -> dict[str, tuple[str, int] | None]:
        result: dict[str, tuple[str, int] | None] = {}
        if not root.exists():
            return result
        for path in sorted(root.rglob("*")):
            key = str(path.relative_to(root))
            if path.is_dir():
                result[key] = None
            else:
                result[key] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        return result

    return snapshot


def _doc(name: str, body: str, status: str | None = None) -> str:
    status_line = f"status: {status}\n" if status else ""
    return f"---\nname: {name}\n{status_line}---\n{body}"


@dataclass
class IndexedProject:
    """A reconciled index (probed from the real writer; tests/query/test_fixture_contract.py
    asserts every row below). Tasks 5-7 depend on this table.

    root / relative_path | authority | effective policy | project | content-group partner
    approved-memory/global-style.md | approved | auto-body | global | -
    approved-memory/excluded-note.md | approved | excluded | global | - (override)
    approved-memory/identical.md | approved | auto-body | global | a-mirror/identical.md
    a-mirror/identical.md | unknown | manual-only | global | approved-memory/identical.md
      (non-canonical approved_memory root clamps authority to unknown -> manual-only; its root id
       sorts BEFORE 'approved-memory', so only an is_canonical ordering clause prefers the canonical copy)
    approved-memory/deploy-active.md | approved | auto-body | global | -
    approved-memory/deploy-old.md | approved | manual-only (superseded lifecycle) | global | -
      (the pair shares the tokens "deployment procedure", but the bodies differ in length: on this fixture
       the ranker's bm25 min-max over a 2-candidate pool can outweigh the 0.4 weak_signal penalty, so it does
       NOT isolate that penalty; test_search.py covers the penalty with a dedicated equal-length index)
    approved-memory/sync-cjk.md | approved | auto-body | global | - (contains 資料同步)
    review-memory/manual-only.md | unknown | manual-only | global | -
    claude-auto-memory/<slug-alpha>/memory/alpha-hint.md | auto-memory | auto-hint | alpha | -
    claude-auto-memory/<slug-beta>/memory/beta-hint.md | auto-memory | auto-hint | beta | -
    claude-auto-memory/<slug-alpha>/memory/shared-hint.md | auto-memory | auto-hint | alpha | the beta copy
    claude-auto-memory/<slug-beta>/memory/shared-hint.md | auto-memory | auto-hint | beta | the alpha copy
      (both copies auto-visible and non-canonical: auto-mode duplicate_count == 2)
    a-auto-plain/<slug-alpha>/memory/canon-pair.md | auto-memory | auto-hint | alpha | z-auto-canon copy
    z-auto-canon/<slug-alpha>/memory/canon-pair.md | auto-memory | auto-hint | alpha | a-auto-plain copy
      (claude_auto_memory roots; z-auto-canon is `canonical: true`, a-auto-plain is not. Equal authority, policy,
       project, neither is a main-checkout root, and the NON-canonical root id sorts first: only an is_canonical
       ordering clause selects z-auto-canon as representative. The approved pair above only tests authority clamping.)
    """

    config: AppConfig
    layout: StateLayout
    db_path: Path
    project_ids: dict[str, str]  # repo name -> project_id
    repo_dirs: dict[str, Path]  # repo name -> checkout directory
    approved_dir: Path
    mirror_dir: Path
    config_dir: Path
    local_config: Path

    def add_global_doc(self, name: str, body: str) -> Path:
        """Write a new approved global document and run a real writer reconcile."""
        path = self.approved_dir / name
        path.write_text(_doc(Path(name).stem, body), encoding="utf-8")
        result = sync.reconcile(self.config)
        assert result.outcome == "succeeded", result
        return path


@pytest.fixture
def indexed_project(tmp_path: Path, gitutil) -> IndexedProject:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "source-policies.yaml", config_dir / "source-policies.yaml")

    approved = tmp_path / "approved"
    mirror = tmp_path / "mirror"
    review = tmp_path / "review"
    auto = tmp_path / "auto-memory"
    scan = tmp_path / "scan"
    auto_plain = tmp_path / "auto-plain"  # claude_auto_memory root, root id sorts first, NOT canonical
    auto_canon = tmp_path / "auto-canon"  # claude_auto_memory root, root id sorts last, canonical: true
    for d in (approved, mirror, review, auto, scan, auto_plain, auto_canon):
        d.mkdir()

    repo_dirs = {name: scan / name for name in ("alpha", "beta")}
    for repo in repo_dirs.values():
        gitutil.init_repo(repo)
    # claude_slug is taken from the resolved path, the form the adapter forward-matches.
    for name, repo in repo_dirs.items():
        memory = auto / claude_slug(repo.resolve()) / "memory"
        memory.mkdir(parents=True)
        (memory / f"{name}-hint.md").write_text(
            _doc(f"{name}-hint", f"The {name} service uses a blue green rollout.\n"), encoding="utf-8"
        )
        (memory / "shared-hint.md").write_text(_doc("shared-hint", SHARED_HINT_BODY), encoding="utf-8")
    for root in (auto_plain, auto_canon):
        memory = root / claude_slug(repo_dirs["alpha"].resolve()) / "memory"
        memory.mkdir(parents=True)
        (memory / "canon-pair.md").write_text(_doc("canon-pair", CANON_PAIR_BODY), encoding="utf-8")

    (approved / "global-style.md").write_text(
        _doc("global-style", "Always prefer small reviewable commits across every repository.\n"), encoding="utf-8"
    )
    (approved / "excluded-note.md").write_text(_doc("excluded-note", "Leaked scratch text.\n"), encoding="utf-8")
    (approved / "identical.md").write_text(_doc("identical", IDENTICAL_BODY), encoding="utf-8")
    (mirror / "identical.md").write_text(_doc("identical", IDENTICAL_BODY), encoding="utf-8")
    (approved / "deploy-active.md").write_text(
        _doc("deploy-active", "Deployment procedure for releases: use the pipeline job.\n", status="active"), encoding="utf-8"
    )
    (approved / "deploy-old.md").write_text(
        _doc("deploy-old", "Deployment procedure for releases: copy files by hand.\n", status="superseded"), encoding="utf-8"
    )
    (approved / "sync-cjk.md").write_text(
        _doc("sync-cjk", "排程每晚執行資料同步，失敗時重試三次。\n"), encoding="utf-8"
    )
    (review / "manual-only.md").write_text(_doc("manual-only", "Pending review proposal text.\n"), encoding="utf-8")

    overrides = {
        "documents": {"approved-memory": {"excluded-note.md": {"retrieval_policy": "excluded"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")
    state = tmp_path / "state"
    local = {
        "roots": [
            {"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved), "canonical": True, "required": True},
            {"source_root_id": "a-mirror", "kind": "approved_memory", "path": str(mirror), "canonical": False, "required": True},
            {"source_root_id": "review-memory", "kind": "review_memory", "path": str(review), "canonical": False, "required": True},
            {"source_root_id": "a-auto-plain", "kind": "claude_auto_memory", "path": str(auto_plain), "canonical": False, "required": True},
            {"source_root_id": "z-auto-canon", "kind": "claude_auto_memory", "path": str(auto_canon), "canonical": True, "required": True},
            {"source_root_id": "claude-auto-memory", "kind": "claude_auto_memory", "path": str(auto), "canonical": False, "required": True},
        ],
        "scan_roots": [{"scan_root_id": "scan", "path": str(scan), "max_depth": 3, "exclude_dirs": [], "follow_symlinks": False}],
        "discovered_sources": [], "wake": {},
        "state_dir": str(state), "db_path": str(state / "index.db"),
    }
    local_config = tmp_path / "sources.local.yaml"
    local_config.write_text(yaml.safe_dump(local), encoding="utf-8")

    config = load_config(config_dir, local_config)
    layout = StateLayout(state)
    layout.ensure_dirs()
    result = sync.rebuild(config)  # reconcile defers with no_index until a first build exists
    assert result.outcome == "succeeded", result

    project_ids = {}
    for name, repo in repo_dirs.items():
        info = git_info(repo)
        assert info is not None
        project_ids[name] = repo_project_id(info)
    return IndexedProject(
        config=config, layout=layout, db_path=config.local.db_path, project_ids=project_ids,
        repo_dirs=repo_dirs, approved_dir=approved, mirror_dir=mirror, config_dir=config_dir, local_config=local_config,
    )
