from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from pathlib import Path

import pytest
import yaml

from agent_context.evalkit import freeze as freeze_module
from agent_context.evalkit.freeze import freeze_dataset
from agent_context.query.snapshot import read_snapshot
from agent_context.store import schema
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, clock, indexed_project  # noqa: F401  (fixtures reused)


def _draft(tmp_path: Path, cases: list[dict], name: str = "draft.yaml") -> Path:
    path = tmp_path / "drafts" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump({"cases": cases}), encoding="utf-8")
    return path


def _case(**over) -> dict:
    base = {"id": "c1", "partition": "calibration", "prompt": "deploy", "baseline_terms": ["deployment"]}
    base.update(over)
    return base


def _freeze(proj: IndexedProject, tmp_path: Path, clock, cases: list[dict] | None = None, out: str = "ds"):
    # The fixture's config dir has no ranker.yaml or auto-hint.yaml; the shipped ones are what a real run uses.
    for filename in ("ranker.yaml", "auto-hint.yaml"):
        if not (proj.config_dir / filename).exists():
            (proj.config_dir / filename).write_bytes((SHIPPED_CONFIG / filename).read_bytes())
    draft = _draft(tmp_path, cases if cases is not None else [_case()])
    return freeze_dataset(proj.config, proj.config_dir, proj.local_config, draft, tmp_path / out, clock=clock)


def _row(proj: IndexedProject, root: str, rel: str):
    with read_snapshot(proj.db_path) as (conn, _):
        return conn.execute(
            "SELECT canonical_path, content_group_id, content_hash FROM documents WHERE source_root_id=? AND relative_path=?",
            (root, rel),
        ).fetchone()


def test_freeze_writes_three_separate_layers_and_cases(indexed_project, tmp_path, clock):
    manifest = _freeze(indexed_project, tmp_path, clock)
    out = tmp_path / "ds"
    assert sorted(p.name for p in out.iterdir()) == ["cases.yaml", "config", "index.sqlite3", "manifest.yaml", "raw"]
    assert sorted(p.name for p in (out / "config").iterdir()) == [
        "auto-hint.yaml", "metadata-overrides.yaml", "ranker.yaml", "source-policies.yaml", "sources.local.yaml",
    ]
    stored = yaml.safe_load((out / "manifest.yaml").read_text())
    assert stored["scored_at"] == stored["created_at"] == clock.now().isoformat()
    assert stored["case_count"] == 1 and stored["ranker_version"].startswith("r1-")
    assert stored["canonical_root_ids"] == ["approved-memory", "z-auto-canon"]
    assert stored["cases_draft_sha256"] == manifest.cases_draft_sha256
    for rel, digest in stored["files"].items():
        assert hashlib.sha256((out / rel).read_bytes()).hexdigest() == digest
    assert "index.sqlite3" in stored["files"] and not any(k.startswith("raw/") for k in stored["files"])


def test_snapshot_matches_index_generation(indexed_project, tmp_path, clock):
    manifest = _freeze(indexed_project, tmp_path, clock)
    with read_snapshot(tmp_path / "ds" / "index.sqlite3") as (conn, meta):
        count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    assert int(meta["index_generation"]) == manifest.index_generation
    with read_snapshot(indexed_project.db_path) as (conn, live_meta):
        live_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    assert manifest.documents == count == live_count > 0
    assert manifest.schema_version == schema.SCHEMA_VERSION
    assert manifest.last_clean_generation == (None if live_meta["last_clean_generation"] is None else int(live_meta["last_clean_generation"]))
    # A snapshot of different content hashes differently.
    other = _freeze_after_change(indexed_project, tmp_path, clock)
    assert other.source_snapshot_hash != manifest.source_snapshot_hash


def _freeze_after_change(proj, tmp_path, clock):
    proj.add_global_doc("extra.md", "Extra text.\n")
    return _freeze(proj, tmp_path, clock, out="ds2")


def test_raw_bytes_keep_frontmatter_and_match_content_hash(indexed_project, tmp_path, clock):
    manifest = _freeze(indexed_project, tmp_path, clock)
    canonical, _, content_hash = _row(indexed_project, "approved-memory", "deploy-active.md")
    root_dir = hashlib.sha256(b"approved-memory").hexdigest()[:16]
    raw = (tmp_path / "ds" / "raw" / root_dir / "deploy-active.md").read_bytes()
    assert raw == Path(canonical).read_bytes()
    assert raw.startswith(b"---\nname: deploy-active\nstatus: active\n---\n")
    assert hashlib.sha256(raw).hexdigest() == content_hash
    assert manifest.raw_mismatches == []


def test_changed_source_is_listed_not_copied(indexed_project, tmp_path, clock):
    (indexed_project.approved_dir / "deploy-active.md").write_text("edited after indexing\n", encoding="utf-8")
    manifest = _freeze(indexed_project, tmp_path, clock)
    assert manifest.raw_mismatches == [
        {"source_root_id": "approved-memory", "relative_path": "deploy-active.md", "reason": "content_changed"}
    ]
    root_dir = hashlib.sha256(b"approved-memory").hexdigest()[:16]
    assert not (tmp_path / "ds" / "raw" / root_dir / "deploy-active.md").exists()
    assert (tmp_path / "ds" / "raw" / root_dir / "global-style.md").exists()


def test_permissions_are_0700_and_0600(indexed_project, tmp_path, clock):
    _freeze(indexed_project, tmp_path, clock)
    out = tmp_path / "ds"
    nodes = [out, *out.rglob("*")]
    assert len(nodes) > 10
    for node in nodes:
        mode = stat.S_IMODE(os.stat(node).st_mode)
        assert mode == (0o700 if node.is_dir() else 0o600), node


def test_refuses_existing_out_dir(indexed_project, tmp_path, clock):
    (tmp_path / "ds").mkdir()
    with pytest.raises(ValueError, match="already exists"):
        _freeze(indexed_project, tmp_path, clock)
    assert list((tmp_path / "ds").iterdir()) == []


def test_refuses_draft_whose_hash_changed(indexed_project, tmp_path, clock):
    draft = _draft(tmp_path, [_case()])
    (draft.parent / "FROZEN.sha256").write_text(hashlib.sha256(draft.read_bytes()).hexdigest() + "  draft.yaml\n")
    (indexed_project.config_dir / "ranker.yaml").write_bytes((SHIPPED_CONFIG / "ranker.yaml").read_bytes())
    (indexed_project.config_dir / "auto-hint.yaml").write_bytes((SHIPPED_CONFIG / "auto-hint.yaml").read_bytes())
    ok = freeze_dataset(indexed_project.config, indexed_project.config_dir, indexed_project.local_config, draft, tmp_path / "ok", clock=clock)
    assert ok.case_count == 1
    draft.write_text(draft.read_text() + "\n# edited\n")
    with pytest.raises(ValueError, match="FROZEN.sha256"):
        freeze_dataset(indexed_project.config, indexed_project.config_dir, indexed_project.local_config, draft, tmp_path / "bad", clock=clock)
    assert not (tmp_path / "bad").exists()


def test_draft_paths_become_content_groups_and_unknown_paths_are_rejected(indexed_project, tmp_path, clock):
    active, active_group, _ = _row(indexed_project, "approved-memory", "deploy-active.md")
    old, old_group, _ = _row(indexed_project, "approved-memory", "deploy-old.md")
    style, style_group, _ = _row(indexed_project, "approved-memory", "global-style.md")
    case = _case(
        expected_paths=[active], must_not_return_paths=[style],
        rank_constraints=[{"before": active, "after": old}],
    )
    _freeze(indexed_project, tmp_path, clock, [case])
    (frozen,) = yaml.safe_load((tmp_path / "ds" / "cases.yaml").read_text())["cases"]
    assert frozen["expected_content_groups"] == [active_group]
    assert frozen["must_not_return"] == [style_group]
    assert frozen["rank_constraints"] == [{"before": active_group, "after": old_group}]
    assert "expected_paths" not in frozen and "must_not_return_paths" not in frozen

    bad = [_case(id="b1", expected_paths=["/nowhere/a.md"]), _case(id="b2", must_not_return_paths=["/nowhere/b.md"])]
    with pytest.raises(ValueError) as err:
        _freeze(indexed_project, tmp_path, clock, bad, out="ds-bad")
    assert "b1: /nowhere/a.md" in str(err.value) and "b2: /nowhere/b.md" in str(err.value)
    assert not (tmp_path / "ds-bad").exists()


def test_unknown_content_group_ids_and_relative_constraint_sides_are_rejected(indexed_project, tmp_path, clock):
    _, group, _ = _row(indexed_project, "approved-memory", "deploy-active.md")
    bad = [
        _case(id="e1", expected_content_groups=["no-such-group"]),
        _case(id="m1", must_not_return=["typo-group"]),
        _case(id="r1", rank_constraints=[{"before": "relative/path.md", "after": group}]),
        _case(id="r2", rank_constraints=[{"before": group, "after": "also-unknown"}]),
    ]
    with pytest.raises(ValueError, match="draft paths not found") as err:
        _freeze(indexed_project, tmp_path, clock, bad, out="ds-bad")
    message = str(err.value)
    for expected in ("e1: no-such-group", "m1: typo-group", "r1: relative/path.md", "r2: also-unknown"):
        assert expected in message
    assert not (tmp_path / "ds-bad").exists()


def test_valid_content_group_ids_still_freeze(indexed_project, tmp_path, clock):
    _, active_group, _ = _row(indexed_project, "approved-memory", "deploy-active.md")
    _, old_group, _ = _row(indexed_project, "approved-memory", "deploy-old.md")
    case = _case(
        expected_content_groups=[active_group], must_not_return=[old_group],
        rank_constraints=[{"before": active_group, "after": old_group}],
    )
    _freeze(indexed_project, tmp_path, clock, [case])
    (frozen,) = yaml.safe_load((tmp_path / "ds" / "cases.yaml").read_text())["cases"]
    assert frozen["expected_content_groups"] == [active_group]
    assert frozen["must_not_return"] == [old_group]
    assert frozen["rank_constraints"] == [{"before": active_group, "after": old_group}]


def test_project_context_is_resolved_once_at_freeze(indexed_project, tmp_path, clock, monkeypatch):
    calls: list[str | None] = []
    real = freeze_module.resolve_project_context

    def spy(**kwargs):
        calls.append(kwargs["cwd"])
        return real(**kwargs)

    monkeypatch.setattr(freeze_module, "resolve_project_context", spy)
    alpha = indexed_project.repo_dirs["alpha"]
    preset = {"source": "project", "project_ids": ["p-x"], "trusted": True}
    cases = [_case(id="a", cwd=str(alpha)), _case(id="b", cwd=str(alpha), project_context=preset), _case(id="c")]
    _freeze(indexed_project, tmp_path, clock, cases)
    assert calls == [str(alpha), None]  # the preset case is not resolved again
    by_id = {c["id"]: c for c in yaml.safe_load((tmp_path / "ds" / "cases.yaml").read_text())["cases"]}
    context_a = by_id["a"]["project_context"]
    assert context_a["source"] == "cwd" and context_a["trusted"] is True
    assert indexed_project.project_ids["alpha"] in context_a["project_ids"]
    assert context_a["project_ids"] == sorted(context_a["project_ids"])
    assert by_id["b"]["project_context"] == preset
    assert by_id["c"]["project_context"] == {"source": "none", "project_ids": [], "trusted": False}


def test_nothing_is_group_or_world_accessible_during_the_build(indexed_project, tmp_path, clock, monkeypatch):
    seen: list[tuple[str, int]] = []
    real = freeze_module._copy_raw

    def observe(conn, out_dir):
        result = real(conn, out_dir)  # raw files and the index copy exist now, before any final chmod
        for node in (out_dir.parent, out_dir, *out_dir.rglob("*")):
            seen.append((str(node), stat.S_IMODE(os.stat(node).st_mode)))
        return result

    monkeypatch.setattr(freeze_module, "_copy_raw", observe)
    old = os.umask(0o022)
    try:
        (tmp_path / "ds-parent").mkdir(mode=0o755)  # a pre-existing parent is left alone
        _freeze(indexed_project, tmp_path, clock, out="fresh/eval-local/ds")
    finally:
        os.umask(old)
    assert len(seen) > 5 and any(p.endswith("index.sqlite3") for p, _ in seen)
    assert all(mode & 0o077 == 0 for _, mode in seen), [x for x in seen if x[1] & 0o077]
    # parents freeze had to create end private too
    assert stat.S_IMODE(os.stat(tmp_path / "fresh").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "fresh" / "eval-local").st_mode) == 0o700


def test_cases_written_by_freeze_load_again(indexed_project, tmp_path, clock):
    from agent_context.evalkit.cases import load_cases

    active, active_group, _ = _row(indexed_project, "approved-memory", "deploy-active.md")
    old, old_group, _ = _row(indexed_project, "approved-memory", "deploy-old.md")
    style, style_group, _ = _row(indexed_project, "approved-memory", "global-style.md")
    case = _case(
        expected_paths=[active], must_not_return_paths=[style], cwd=str(indexed_project.repo_dirs["alpha"]),
        rank_constraints=[{"before": active, "after": old}],
    )
    _freeze(indexed_project, tmp_path, clock, [case])
    (loaded,) = load_cases(tmp_path / "ds" / "cases.yaml")
    assert loaded.expected_content_groups == [active_group]
    assert loaded.must_not_return == [style_group]
    assert loaded.rank_constraints == [{"before": active_group, "after": old_group}]
    assert loaded.project_context["source"] == "cwd" and loaded.project_context["trusted"] is True
    assert loaded.expected_paths == [] and loaded.must_not_return_paths == [] and loaded.must_not_inject_paths == []


def test_must_not_inject_paths_and_ids_freeze_and_validate(indexed_project, tmp_path, clock):
    from agent_context.evalkit.cases import load_cases

    active, active_group, _ = _row(indexed_project, "approved-memory", "deploy-active.md")
    old, old_group, _ = _row(indexed_project, "approved-memory", "deploy-old.md")
    style, style_group, _ = _row(indexed_project, "approved-memory", "global-style.md")
    cases = [
        _case(id="p", mode="auto", must_not_inject_paths=[old]),
        _case(id="m", mode="auto", must_not_inject=[style, active_group]),
    ]
    _freeze(indexed_project, tmp_path, clock, cases)
    loaded = {c.id: c for c in load_cases(tmp_path / "ds" / "cases.yaml")}
    assert loaded["p"].must_not_inject == [old_group] and loaded["p"].must_not_inject_paths == []
    assert loaded["m"].must_not_inject == [style_group, active_group]

    bad = [
        _case(id="bp", mode="auto", must_not_inject_paths=["/nowhere/x.md"]),
        _case(id="bi", mode="auto", must_not_inject=["no-such-group", "/nowhere/y.md"]),
    ]
    with pytest.raises(ValueError, match="draft paths not found") as err:
        _freeze(indexed_project, tmp_path, clock, bad, out="ds-bad")
    msg = str(err.value)
    assert "bp: /nowhere/x.md" in msg and "bi: no-such-group" in msg and "bi: /nowhere/y.md" in msg
    assert not (tmp_path / "ds-bad").exists()
