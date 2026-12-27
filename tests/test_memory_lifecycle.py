"""BDD/TDD automated acceptance tests for agent_context.memory_lifecycle (M7).

Covers:
(a) AST import boundary scan: domain.py zero I/O imports; zero FORBIDDEN_WORKFLOW_MODULES.
(b) TTL expiration, RAG conflict detection, W001-W008 draft validation, and
    stale_conflict_detection_recall >= 0.90 / draft_candidate_valid_rate >= 0.90.
(c) Fail-closed empty sample handling (EmptySampleError / CLI exit 1).
(d) Strict read-only zero writeback (SHA-256 match across all fixtures and rag.sqlite,
    read-only SQLite URI mode=ro + PRAGMA query_only=ON, graceful degradation).
(e) Zero host absolute path leaks in CLI output.
(f) workflow_adapter/contract.py and config/sources.local.example.yaml auto_hint.mode == "off" intact.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from agent_context.config.loader import _optional_mapping, _parse_auto_hint, load_yaml_strict
from agent_context.memory_lifecycle import (
    EmptySampleError,
    JsonMemorySource,
    MarkdownDirMemorySource,
    MemoryEntry,
    RagRuling,
    SqliteRagRulingSource,
    compute_draft_candidate_valid_rate,
    compute_stale_conflict_detection_recall,
    detect_rag_conflicts,
    detect_stale_entries,
    evaluate_lifecycle_with_fixtures,
    extract_draft_candidates,
    run_lifecycle_check,
    validate_draft_markdown,
)
from agent_context.workflow_adapter import contract

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_PKG_DIR = REPO_ROOT / "src" / "agent_context" / "memory_lifecycle"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "memory_lifecycle"

_FORBIDDEN_DOMAIN_IO_MODULES = frozenset(
    {"os", "pathlib", "sqlite3", "subprocess", "sys", "io", "shutil", "tempfile", "socket"}
)
_LOCAL_USERS_PREFIX = "/" + "Users/"


def _snapshot_sha256(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _collect_imported_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
                imported.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module)
            imported.add(node.module.split(".", 1)[0])
    return imported


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    src_path = str(REPO_ROOT / "src")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-m", "agent_context.memory_lifecycle.cli", *args],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


# (a) AST import boundaries
def test_domain_ast_has_zero_io_imports() -> None:
    domain_py = SRC_PKG_DIR / "domain.py"
    imported = _collect_imported_modules(domain_py)
    forbidden_hits = imported & _FORBIDDEN_DOMAIN_IO_MODULES
    assert not forbidden_hits, f"domain.py imported forbidden I/O modules: {sorted(forbidden_hits)}"


def test_memory_lifecycle_never_imports_forbidden_workflow_modules() -> None:
    forbidden = set(contract.FORBIDDEN_WORKFLOW_MODULES)
    for py_file in sorted(SRC_PKG_DIR.glob("*.py")):
        imported = _collect_imported_modules(py_file)
        hits = {
            mod
            for mod in imported
            if any(mod == f or mod.startswith(f + ".") for f in forbidden)
        }
        assert not hits, f"{py_file.name} imported forbidden workflow modules: {sorted(hits)}"


# (b) Domain unit tests: TTL, RAG conflicts, W001-W008 drafts, metrics
def test_ttl_expiration_boundary_90_vs_91_days_and_updated_at_fallback() -> None:
    entries = (
        MemoryEntry(entry_id="exact-90", title="90d", body="ok", verified_on="2026-09-28"),
        MemoryEntry(entry_id="expired-91", title="91d", body="old", verified_on="2026-09-27"),
        MemoryEntry(entry_id="fallback-old", title="fb", body="old", verified_on=None, updated_at="2026-09-01"),
        MemoryEntry(entry_id="fallback-fresh", title="fbf", body="ok", verified_on=None, updated_at="2026-12-01"),
        MemoryEntry(entry_id="explicit-stale", title="st", body="x", status="stale", verified_on="2026-12-26"),
        MemoryEntry(entry_id="missing-dates", title="md", body="x"),
    )
    stale = detect_stale_entries(entries, as_of="2026-12-27", default_ttl_days=90)
    stale_by_id = {item.entry_id: item for item in stale}

    assert "exact-90" not in stale_by_id
    assert "fallback-fresh" not in stale_by_id
    assert stale_by_id["expired-91"].reason == "ttl_expired"
    assert stale_by_id["expired-91"].age_days == 91
    assert stale_by_id["fallback-old"].date_source == "updated_at"
    assert stale_by_id["fallback-old"].reason == "ttl_expired"
    assert stale_by_id["explicit-stale"].reason == "explicit_stale_status"
    assert stale_by_id["missing-dates"].reason == "missing_verification_date"


def test_rag_conflict_detection_positive_and_negative() -> None:
    rulings = (
        RagRuling(
            project="ai-agent-loop",
            doc_id="rul-002",
            title="Multi-corpus rebuild",
            document_type="ruling",
            status="approved",
            subject="corpus-rebuild-policy",
            supersedes=("rul-001",),
        ),
        RagRuling(
            project="ai-agent-loop",
            doc_id="rul-004",
            title="L0 non-delegation",
            document_type="ruling",
            status="approved",
            subject="l0-gate-delegation",
            stance="forbid",
            summary="L0 deterministic gates must never be delegated.",
        ),
    )
    entries = (
        MemoryEntry(
            entry_id="m-superseded",
            title="Old rebuild",
            body="Legacy rule",
            doc_id="rul-001",
            verified_on="2026-12-20",
        ),
        MemoryEntry(
            entry_id="m-contradict",
            title="Delegate L0",
            body="Allow delegating L0 gates.",
            subject="l0-gate-delegation",
            stance="allow",
            verified_on="2026-12-20",
        ),
        MemoryEntry(
            entry_id="m-aligned",
            title="L0 stays deterministic",
            body="Never delegate L0 deterministic gates.",
            subject="l0-gate-delegation",
            stance="forbid",
            verified_on="2026-12-20",
        ),
    )
    conflicts = detect_rag_conflicts(entries, rulings)
    by_id = {c.entry_id: c for c in conflicts}

    assert by_id["m-superseded"].conflict_type == "superseded_by_ruling"
    assert by_id["m-superseded"].recommended_action == "demote"
    assert by_id["m-contradict"].conflict_type == "subject_contradiction"
    assert by_id["m-contradict"].recommended_action == "demote"
    assert "m-aligned" not in by_id


def test_w001_w008_draft_validation_and_extraction() -> None:
    valid_md = "---\ndoc_id: draft-001\nstatus: draft\ntitle: Clean rule\n---\n\nBody text.\n"
    assert validate_draft_markdown(valid_md) == ()

    # W001: missing frontmatter
    assert "W001" in validate_draft_markdown("No frontmatter here")
    # W002: non-draft status
    assert "W002" in validate_draft_markdown("---\ndoc_id: d1\nstatus: approved\n---\n\nBody\n")
    # W003: forbidden approval key
    assert "W003" in validate_draft_markdown(
        "---\ndoc_id: d2\nstatus: draft\napproved_by: reviewer\n---\n\nBody\n"
    )
    # W004: doc_id collision with non-draft ruling
    assert "W004" in validate_draft_markdown(
        "---\ndoc_id: rul-004\nstatus: draft\n---\n\nBody\n",
        existing_non_draft_doc_ids=("rul-004",),
    )
    # W007: deny_patterns (URL, email, local Users path)
    assert "W007" in validate_draft_markdown(
        "---\ndoc_id: d3\nstatus: draft\n---\n\nSee https://example.com\n"
    )
    assert "W007" in validate_draft_markdown(
        "---\ndoc_id: d4\nstatus: draft\n---\n\nContact dev@example.com\n"
    )
    assert "W007" in validate_draft_markdown(
        f"---\ndoc_id: d5\nstatus: draft\n---\n\nPath {_LOCAL_USERS_PREFIX}example/secret\n"
    )
    # W008: duplicate YAML key
    assert "W008" in validate_draft_markdown(
        "---\ndoc_id: d6\nstatus: draft\ntitle: A\ntitle: B\n---\n\nBody\n"
    )

    # Extraction packages only active, non-stale, non-conflicting, high-frequency verified entries
    entries = (
        MemoryEntry(
            entry_id="eligible",
            title="Verified pattern",
            body="Always use mode=ro.",
            verified_on="2026-12-20",
            verification_count=3,
            verified_passed=True,
        ),
        MemoryEntry(
            entry_id="low-freq",
            title="Low freq",
            body="Seen once.",
            verified_on="2026-12-20",
            verification_count=1,
            verified_passed=True,
        ),
        MemoryEntry(
            entry_id="stale-entry",
            title="Stale high freq",
            body="Old.",
            verified_on="2026-01-01",
            verification_count=5,
            verified_passed=True,
        ),
    )
    drafts = extract_draft_candidates(
        entries,
        stale_entry_ids=frozenset({"stale-entry"}),
        conflict_entry_ids=frozenset(),
        min_verification_count=2,
    )
    assert [d.source_entry_ids[0] for d in drafts] == ["eligible"]
    assert drafts[0].passed_w001_w008 is True
    assert drafts[0].status == "draft"


# (b)+(d)+(e) End-to-end fixture evaluation, metrics >= 0.90, readonly SHA-256, zero path leaks
def test_fixture_end_to_end_metrics_and_strict_readonly_sha256() -> None:
    before_hashes = _snapshot_sha256(FIXTURE_DIR)
    assert "rag.sqlite" in before_hashes

    mem_src = JsonMemorySource(FIXTURE_DIR / "memory_entries.json")
    rag_src = SqliteRagRulingSource(FIXTURE_DIR / "rag.sqlite")
    _, rulings = rag_src.load_rulings()

    analysis = run_lifecycle_check(
        mem_src,
        rag_src,
        as_of="2026-12-27",
        default_ttl_days=90,
        min_verification_count=2,
    )
    metrics = evaluate_lifecycle_with_fixtures(
        analysis,
        labels_path=FIXTURE_DIR / "labels_recall.json",
        draft_fixture_path=FIXTURE_DIR / "draft_candidates.json",
        rulings=rulings,
    )
    assert metrics.stale_conflict_detection_recall >= 0.90
    assert metrics.draft_candidate_valid_rate >= 0.90
    assert analysis.rag_available is True

    # Run via CLI subprocess as well and verify output & SHA-256 invariance
    proc = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--rag-db",
            str(FIXTURE_DIR / "rag.sqlite"),
            "--as-of",
            "2026-12-27",
            "--labels-fixture",
            str(FIXTURE_DIR / "labels_recall.json"),
            "--draft-fixture",
            str(FIXTURE_DIR / "draft_candidates.json"),
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _LOCAL_USERS_PREFIX not in proc.stdout
    assert str(Path.home()) not in proc.stdout

    body = json.loads(proc.stdout)
    assert body["ok"] is True
    assert body["mode"] == "dry-run-readonly"
    assert body["metrics"]["stale_conflict_detection_recall"] >= 0.90
    assert body["metrics"]["draft_candidate_valid_rate"] >= 0.90

    after_hashes = _snapshot_sha256(FIXTURE_DIR)
    assert after_hashes == before_hashes, "Read-only run mutated fixture files or rag.sqlite!"


def test_markdown_dir_memory_source_readonly_and_graceful_rag_degradation(tmp_path: Path) -> None:
    md_dir = tmp_path / "local_memory_dir"
    shutil.copytree(FIXTURE_DIR / "local_memory_dir", md_dir)
    before_hashes = _snapshot_sha256(md_dir)

    missing_rag = tmp_path / "nonexistent-rag.sqlite"
    proc = _run_cli(
        [
            "--memory-dir",
            str(md_dir),
            "--rag-db",
            str(missing_rag),
            "--as-of",
            "2026-12-27",
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _LOCAL_USERS_PREFIX not in proc.stdout
    assert str(tmp_path) not in proc.stdout

    body = json.loads(proc.stdout)
    assert body["ok"] is True
    assert body["rag_available"] is False
    assert body["conflicts"] == []
    assert [c["entry_id"] for c in body["stale_candidates"]] == ["md-stale-01"]
    assert [d["source_entry_ids"][0] for d in body["draft_candidates"]] == [
        "md-conflict-03",
        "md-fresh-02",
    ]
    assert _snapshot_sha256(md_dir) == before_hashes


def test_sqlite_connection_enforces_mode_ro_and_pragma_query_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_copy = tmp_path / "rag.sqlite"
    shutil.copy2(FIXTURE_DIR / "rag.sqlite", db_copy)
    db_copy.chmod(0o444)

    observed_calls: list[tuple[str, bool]] = []
    real_connect = sqlite3.connect

    class _SpyConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner
            self.pragmas: list[str] = []

        def execute(self, sql: str, *args, **kwargs):
            if "PRAGMA" in sql.upper():
                self.pragmas.append(sql)
            return self._inner.execute(sql, *args, **kwargs)

        def close(self) -> None:
            self._inner.close()

    spies: list[_SpyConn] = []

    def _wrapped_connect(database: str, *args, **kwargs):
        observed_calls.append((database, bool(kwargs.get("uri", False))))
        conn = real_connect(database, *args, **kwargs)
        spy = _SpyConn(conn)
        spies.append(spy)
        return spy

    monkeypatch.setattr(sqlite3, "connect", _wrapped_connect)
    src = SqliteRagRulingSource(db_copy)
    available, rulings = src.load_rulings()

    assert available is True
    assert len(rulings) >= 5
    assert len(observed_calls) == 1
    uri_arg, uri_flag = observed_calls[0]
    assert uri_flag is True
    assert uri_arg.startswith("file:") and uri_arg.endswith("?mode=ro")
    assert any("query_only" in p.lower() and "on" in p.lower() for p in spies[0].pragmas)


# (c) Fail-closed empty sample & below-threshold tests
def test_empty_samples_fail_closed_domain_and_cli(tmp_path: Path) -> None:
    with pytest.raises(EmptySampleError):
        compute_stale_conflict_detection_recall([])
    with pytest.raises(EmptySampleError):
        compute_stale_conflict_detection_recall(
            [{"memory_id": "m1", "expected_stale_or_conflict": False, "detected_stale_or_conflict": False}]
        )
    with pytest.raises(EmptySampleError):
        compute_draft_candidate_valid_rate([])
    with pytest.raises(EmptySampleError):
        run_lifecycle_check(JsonMemorySource(FIXTURE_DIR / "empty_samples.json"), as_of="2026-12-27")

    # CLI empty fixture -> exit 1
    proc_empty = _run_cli(
        ["--memory-fixture", str(FIXTURE_DIR / "empty_samples.json"), "--as-of", "2026-12-27"]
    )
    assert proc_empty.returncode == 1
    assert json.loads(proc_empty.stdout)["error"]["code"] == "EMPTY_SAMPLE"
    assert _LOCAL_USERS_PREFIX not in proc_empty.stdout

    # CLI empty markdown dir -> exit 1
    empty_dir = tmp_path / "empty_mem"
    empty_dir.mkdir()
    proc_empty_dir = _run_cli(["--memory-dir", str(empty_dir), "--as-of", "2026-12-27"])
    assert proc_empty_dir.returncode == 1
    assert json.loads(proc_empty_dir.stdout)["error"]["code"] == "EMPTY_SAMPLE"

    # CLI zero positive labels -> exit 1
    proc_zero_pos = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--labels-fixture",
            str(FIXTURE_DIR / "labels_no_positives.json"),
            "--as-of",
            "2026-12-27",
        ]
    )
    assert proc_zero_pos.returncode == 1
    assert json.loads(proc_zero_pos.stdout)["error"]["code"] == "EMPTY_SAMPLE"

    # CLI below threshold (0.80 < 0.90) -> exit 1
    proc_low_draft = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--draft-fixture",
            str(FIXTURE_DIR / "draft_candidates_below_threshold.json"),
            "--as-of",
            "2026-12-27",
        ]
    )
    assert proc_low_draft.returncode == 1
    low_body = json.loads(proc_low_draft.stdout)
    assert low_body["ok"] is False
    assert low_body["metrics"]["draft_candidate_valid_rate"] == pytest.approx(0.8)


# (f) Contract & auto_hint.mode: "off" protection
def test_workflow_contract_and_auto_hint_off_remain_intact() -> None:
    assert "agent_context.store.writer" in contract.FORBIDDEN_WORKFLOW_MODULES
    assert "mcp" in contract.FORBIDDEN_WORKFLOW_MODULES

    example_cfg = REPO_ROOT / "config" / "sources.local.example.yaml"
    raw = _optional_mapping(load_yaml_strict(example_cfg), example_cfg.name)
    settings = _parse_auto_hint(raw.get("auto_hint"), example_cfg.name)
    assert settings.mode == "off"
    assert settings.log_prompt_text is False
