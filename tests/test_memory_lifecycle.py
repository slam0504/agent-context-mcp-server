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
import io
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
    analysis_to_dict,
    compute_draft_candidate_valid_rate,
    compute_stale_conflict_detection_recall,
    detect_rag_conflicts,
    detect_stale_entries,
    evaluate_lifecycle_with_fixtures,
    extract_draft_candidates,
    mask_paths,
    run_lifecycle_check,
    validate_draft_markdown,
)
from agent_context.memory_lifecycle import cli as lifecycle_cli
from agent_context.memory_lifecycle.domain import analyze_memory_lifecycle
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


def test_unapproved_supersedes_ignored_and_approved_triggers_demote(tmp_path: Path) -> None:
    eligible_entry = MemoryEntry(
        entry_id="mem-old-rule",
        title="Existing rule note",
        body="Follow old-rule deterministic validation.",
        subject="rule-subject",
        doc_id="old-rule",
        status="active",
        verified_on="2026-12-20",
        verification_count=3,
        verified_passed=True,
    )
    old_ruling = RagRuling(
        project="ai-agent-loop",
        doc_id="old-rule",
        title="Old rule",
        document_type="ruling",
        status="approved",
        subject="rule-subject",
    )

    # 1. Direct supersedes path in domain: draft / rejected must NOT conflict or drop draft candidate
    for unapproved_status, proposal_subject in (
        ("draft", "rule-subject"),
        ("DRAFT", "rule-subject"),
        ("rejected", "rule-subject"),
        ("Rejected", "rule-subject"),
        ("rejected", "rejected-proposal-subject"),
    ):
        unapproved_new = RagRuling(
            project="ai-agent-loop",
            doc_id="new-rule",
            title="New proposal",
            document_type="ruling",
            status=unapproved_status,
            subject=proposal_subject,
            supersedes=("old-rule",),
        )
        old_with_unapproved_rev = RagRuling(
            project="ai-agent-loop",
            doc_id="old-rule",
            title="Old rule",
            document_type="ruling",
            status="approved",
            subject="rule-subject",
            superseded_by=("new-rule",),
        )
        analysis = analyze_memory_lifecycle(
            (eligible_entry,),
            (old_with_unapproved_rev, unapproved_new),
            as_of="2026-12-27",
            rag_available=True,
        )
        assert analysis.conflicts == (), f"unexpected conflict for status={unapproved_status}"
        assert analysis.stale_candidates == ()
        assert [d.source_entry_ids[0] for d in analysis.draft_candidates] == ["mem-old-rule"]
        assert analysis.draft_candidates[0].passed_w001_w008 is True

    # Same input changed to status="approved" (case-insensitive) triggers demote and suppresses draft
    for approved_status in ("approved", "Approved"):
        approved_new = RagRuling(
            project="ai-agent-loop",
            doc_id="new-rule",
            title="New approved rule",
            document_type="ruling",
            status=approved_status,
            subject="rule-subject",
            supersedes=("old-rule",),
        )
        analysis_approved = analyze_memory_lifecycle(
            (eligible_entry,),
            (old_ruling, approved_new),
            as_of="2026-12-27",
            rag_available=True,
        )
        assert len(analysis_approved.conflicts) == 1
        assert analysis_approved.conflicts[0].conflict_type == "superseded_by_ruling"
        assert analysis_approved.conflicts[0].recommended_action == "demote"
        assert analysis_approved.draft_candidates == ()

    # 2. SQLite adapter path: both doc_edges (supersedes / superseded_by) and docs.supersedes_json
    def _build_sqlite_fixture(db_path: Path, new_status: str, *, include_edge: bool, edge_type: str = "supersedes") -> None:
        if db_path.exists():
            db_path.unlink()
        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE docs (
                    project TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    document_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    supersedes_json TEXT NOT NULL,
                    fm_json TEXT NOT NULL
                );
                CREATE TABLE doc_edges (
                    project_id TEXT NOT NULL,
                    source_doc_id TEXT NOT NULL,
                    target_doc_id TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    source_line INTEGER
                );
                """
            )
            conn.execute(
                "INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "ai-agent-loop",
                    "old-rule",
                    "Old rule",
                    "ruling",
                    "approved",
                    "[]",
                    json.dumps({"subject": "rule-subject"}),
                ),
            )
            conn.execute(
                "INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "ai-agent-loop",
                    "new-rule",
                    "New rule",
                    "ruling",
                    new_status,
                    json.dumps(["old-rule"]),
                    json.dumps({"subject": "rule-subject"}),
                ),
            )
            if include_edge:
                if edge_type == "supersedes":
                    conn.execute(
                        "INSERT INTO doc_edges VALUES (?, ?, ?, ?, ?)",
                        ("ai-agent-loop", "new-rule", "old-rule", "supersedes", 5),
                    )
                else:
                    conn.execute(
                        "INSERT INTO doc_edges VALUES (?, ?, ?, ?, ?)",
                        ("ai-agent-loop", "old-rule", "new-rule", "superseded_by", 5),
                    )
            conn.commit()
        finally:
            conn.close()

    mem_json = tmp_path / "entries.json"
    mem_json.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "entry_id": "mem-old-rule",
                        "title": "Existing rule note",
                        "body": "Follow old-rule deterministic validation.",
                        "subject": "rule-subject",
                        "doc_id": "old-rule",
                        "status": "active",
                        "verified_on": "2026-12-20",
                        "verification_count": 3,
                        "verified_passed": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    mem_src = JsonMemorySource(mem_json)

    for case_idx, (include_edge, edge_type) in enumerate(
        ((True, "supersedes"), (True, "superseded_by"), (False, "supersedes"))
    ):
        db_draft = tmp_path / f"rag_draft_{case_idx}.sqlite"
        _build_sqlite_fixture(db_draft, "draft", include_edge=include_edge, edge_type=edge_type)
        rag_draft = SqliteRagRulingSource(db_draft)
        ok_draft, rulings_draft = rag_draft.load_rulings()
        assert ok_draft is True
        by_doc_draft = {r.doc_id: r for r in rulings_draft}
        assert by_doc_draft["old-rule"].superseded_by == ()
        assert by_doc_draft["new-rule"].supersedes == ()

        check_draft = run_lifecycle_check(mem_src, rag_draft, as_of="2026-12-27")
        assert check_draft.conflicts == ()
        assert [d.source_entry_ids[0] for d in check_draft.draft_candidates] == ["mem-old-rule"]
        assert check_draft.draft_candidates[0].passed_w001_w008 is True

        db_approved = tmp_path / f"rag_approved_{case_idx}.sqlite"
        _build_sqlite_fixture(db_approved, "Approved", include_edge=include_edge, edge_type=edge_type)
        rag_approved = SqliteRagRulingSource(db_approved)
        ok_app, rulings_app = rag_approved.load_rulings()
        assert ok_app is True
        by_doc_app = {r.doc_id: r for r in rulings_app}
        assert by_doc_app["old-rule"].superseded_by == ("new-rule",)
        assert by_doc_app["new-rule"].supersedes == ("old-rule",)

        check_approved = run_lifecycle_check(mem_src, rag_approved, as_of="2026-12-27")
        assert len(check_approved.conflicts) >= 1
        assert all(c.conflict_type == "superseded_by_ruling" for c in check_approved.conflicts)
        assert all(c.recommended_action == "demote" for c in check_approved.conflicts)
        assert check_approved.draft_candidates == ()


def test_rejected_proposal_same_subject_ignored_while_linked_rejected_demotes() -> None:
    linked_old_entry = MemoryEntry(
        entry_id="mem-old-rule",
        title="Existing approved rule note",
        body="Follow old-rule deterministic validation.",
        subject="rule-subject",
        doc_id="old-rule",
        status="active",
        verified_on="2026-12-20",
        verification_count=3,
        verified_passed=True,
    )
    old_approved = RagRuling(
        project="ai-agent-loop",
        doc_id="old-rule",
        title="Old rule",
        document_type="ruling",
        status="approved",
        subject="rule-subject",
    )
    same_subject_rejected = RagRuling(
        project="ai-agent-loop",
        doc_id="new-rule",
        title="Rejected proposal on same subject",
        document_type="ruling",
        status="rejected",
        subject="rule-subject",
    )

    analysis_same_subject = analyze_memory_lifecycle(
        (linked_old_entry,),
        (old_approved, same_subject_rejected),
        as_of="2026-12-27",
        rag_available=True,
    )
    assert analysis_same_subject.conflicts == ()
    assert analysis_same_subject.stale_candidates == ()
    assert [d.source_entry_ids[0] for d in analysis_same_subject.draft_candidates] == [
        "mem-old-rule"
    ]
    assert analysis_same_subject.draft_candidates[0].passed_w001_w008 is True

    linked_rejected_entry = MemoryEntry(
        entry_id="mem-rejected-rule",
        title="Note citing rejected ruling",
        body="Follow rejected-rule approach.",
        subject="rule-subject",
        doc_id="rejected-rule",
        status="active",
        verified_on="2026-12-20",
        verification_count=3,
        verified_passed=True,
    )
    rejected_ruling = RagRuling(
        project="ai-agent-loop",
        doc_id="rejected-rule",
        title="Rejected ruling",
        document_type="ruling",
        status="rejected",
        subject="rule-subject",
    )

    analysis_linked_rejected = analyze_memory_lifecycle(
        (linked_rejected_entry,),
        (rejected_ruling,),
        as_of="2026-12-27",
        rag_available=True,
    )
    assert len(analysis_linked_rejected.conflicts) == 1
    assert analysis_linked_rejected.conflicts[0].entry_id == "mem-rejected-rule"
    assert analysis_linked_rejected.conflicts[0].rag_doc_id == "rejected-rule"
    assert analysis_linked_rejected.conflicts[0].conflict_type == "status_conflict"
    assert analysis_linked_rejected.conflicts[0].recommended_action == "demote"
    assert analysis_linked_rejected.draft_candidates == ()


def test_linked_approved_ruling_not_demoted_by_historical_inactive_rulings() -> None:
    rag_src = SqliteRagRulingSource(FIXTURE_DIR / "rag.sqlite")
    available, rulings = rag_src.load_rulings()
    assert available is True

    by_doc = {r.doc_id: r for r in rulings}
    assert by_doc["rul-001"].status == "superseded"
    assert by_doc["rul-002"].status == "approved"
    assert "rul-001" in by_doc["rul-002"].supersedes

    linked_new_entry = MemoryEntry(
        entry_id="mem-linked-approved-rul-002",
        title="Multi-corpus safe rebuild",
        body="Preserve all existing corpora using SQLite manifest.",
        subject="corpus-rebuild-policy",
        doc_id="rul-002",
        status="active",
        verified_on="2026-12-20",
        verification_count=3,
        verified_passed=True,
    )

    analysis = analyze_memory_lifecycle(
        (linked_new_entry,),
        rulings,
        as_of="2026-12-27",
        rag_available=True,
    )
    assert analysis.conflicts == ()
    assert analysis.stale_candidates == ()
    assert [d.source_entry_ids[0] for d in analysis.draft_candidates] == [
        "mem-linked-approved-rul-002"
    ]
    assert analysis.draft_candidates[0].passed_w001_w008 is True

    # Deprecated / archived historical rulings on the same subject must also not demote rul-002
    extra_inactive = (
        *rulings,
        RagRuling(
            project="ai-agent-loop",
            doc_id="rul-000-deprecated",
            title="Legacy deprecated rebuild",
            document_type="ruling",
            status="deprecated",
            subject="corpus-rebuild-policy",
        ),
        RagRuling(
            project="ai-agent-loop",
            doc_id="rul-000-archived",
            title="Legacy archived rebuild",
            document_type="ruling",
            status="archived",
            subject="corpus-rebuild-policy",
        ),
    )
    analysis_extra = analyze_memory_lifecycle(
        (linked_new_entry,),
        extra_inactive,
        as_of="2026-12-27",
        rag_available=True,
    )
    assert analysis_extra.conflicts == ()
    assert [d.source_entry_ids[0] for d in analysis_extra.draft_candidates] == [
        "mem-linked-approved-rul-002"
    ]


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
    # W001/W003: unterminated YAML quotes/lists, unclosed frontmatter, inline mapping
    assert "W001" in validate_draft_markdown(
        '---\ndoc_id: d7\nstatus: draft\ntitle: "unclosed\n---\n\nBody\n'
    )
    assert "W001" in validate_draft_markdown(
        "---\ndoc_id: d8\nstatus: draft\ntags: [a, b\n---\n\nBody\n"
    )
    assert "W001" in validate_draft_markdown(
        "---\ndoc_id: d9\nstatus: draft\n"
    )
    inline_map_violations = validate_draft_markdown(
        "---\ndoc_id: d10\nstatus: draft\nmeta: {approved_by: x}\n---\n\nBody\n"
    )
    assert "W001" in inline_map_violations
    assert "W003" in inline_map_violations
    assert "W001" in validate_draft_markdown(
        "---\ndoc_id: d11\nstatus: draft\nmeta: {owner: alice}\n---\n\nBody\n"
    )

    # W002/W003: embedded status != draft and approval keys in body / fenced-entry
    fenced_decision_bad = (
        "---\ndoc_id: d12\nstatus: draft\n---\n\n"
        "```decision\ndoc_id: sub-01\nstatus: approved\napproved_at: 2026-12-27\n```\n"
    )
    fenced_violations = validate_draft_markdown(fenced_decision_bad)
    assert "W002" in fenced_violations
    assert "W003" in fenced_violations

    fenced_yaml_bad = (
        "---\ndoc_id: d13\nstatus: draft\n---\n\n"
        "```yaml\nstatus: approved\napproval_ref: PR-42\n```\n"
    )
    fenced_yaml_violations = validate_draft_markdown(fenced_yaml_bad)
    assert "W002" in fenced_yaml_violations
    assert "W003" in fenced_yaml_violations

    body_bad = (
        "---\ndoc_id: d14\nstatus: draft\n---\n\n"
        "status: approved\napproved_by: auto-bot\n"
    )
    body_violations = validate_draft_markdown(body_bad)
    assert "W002" in body_violations
    assert "W003" in body_violations

    assert "W001" in validate_draft_markdown(
        "---\ndoc_id: d15\nstatus: draft\n---\n\n```decision\ndoc_id: sub-02\nstatus: draft\n"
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

    # Verify CLI-serialized draft candidates preserve newlines/YAML and pass W001-W008 re-validation
    non_draft_doc_ids = tuple(r.doc_id for r in rulings if r.status.strip().lower() != "draft")
    cli_drafts = body["draft_candidates"]
    assert len(cli_drafts) == 4
    assert [d["source_entry_ids"][0] for d in cli_drafts] == [
        "mem-conflict-polarity-10",
        "mem-fresh-aligned-12",
        "mem-fresh-aligned-13",
        "mem-fresh-draft-candidate-16",
    ]
    for cand in cli_drafts:
        md_text = cand["markdown"]
        assert "\n" in md_text
        assert md_text.startswith("---\n")
        assert "\n---\n" in md_text
        assert cand["passed_w001_w008"] is True
        assert validate_draft_markdown(md_text, existing_non_draft_doc_ids=non_draft_doc_ids) == ()

    # Also verify CLI --labels-fixture without --draft-fixture evaluates CLI-generated drafts at 1.0
    proc_gen = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--rag-db",
            str(FIXTURE_DIR / "rag.sqlite"),
            "--as-of",
            "2026-12-27",
            "--labels-fixture",
            str(FIXTURE_DIR / "labels_recall.json"),
        ]
    )
    assert proc_gen.returncode == 0, proc_gen.stdout + proc_gen.stderr
    gen_body = json.loads(proc_gen.stdout)
    assert gen_body["metrics"]["draft_candidate_valid_rate"] == pytest.approx(1.0)
    assert gen_body["metrics"]["draft_valid_count"] == 4
    assert gen_body["metrics"]["draft_total_count"] == 4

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
    for cand in body["draft_candidates"]:
        assert "\n" in cand["markdown"]
        assert cand["markdown"].startswith("---\n")
        assert validate_draft_markdown(cand["markdown"]) == ()
    assert _snapshot_sha256(md_dir) == before_hashes


def test_thresholds_fixture_and_cli_override(tmp_path: Path) -> None:
    thresholds_fixture = FIXTURE_DIR / "thresholds.json"
    assert thresholds_fixture.is_file()

    proc_ok = _run_cli(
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
            "--thresholds",
            str(thresholds_fixture),
        ]
    )
    assert proc_ok.returncode == 0, proc_ok.stdout
    ok_body = json.loads(proc_ok.stdout)
    assert ok_body["ok"] is True
    assert ok_body["thresholds"] == {
        "stale_conflict_detection_recall_min": 0.90,
        "draft_candidate_valid_rate_min": 0.90,
    }

    tight_recall = tmp_path / "tight_recall.json"
    tight_recall.write_text(
        json.dumps({"stale_conflict_detection_recall": 0.95, "draft_candidate_valid_rate": 0.90}),
        encoding="utf-8",
    )
    proc_fail_recall = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--rag-db",
            str(FIXTURE_DIR / "rag.sqlite"),
            "--as-of",
            "2026-12-27",
            "--labels-fixture",
            str(FIXTURE_DIR / "labels_recall.json"),
            "--thresholds",
            str(tight_recall),
        ]
    )
    assert proc_fail_recall.returncode == 1
    fail_recall_body = json.loads(proc_fail_recall.stdout)
    assert fail_recall_body["ok"] is False
    assert fail_recall_body["thresholds"]["stale_conflict_detection_recall_min"] == 0.95
    assert fail_recall_body["metrics"]["stale_conflict_detection_recall"] == pytest.approx(0.90)

    tight_draft = tmp_path / "tight_draft.json"
    tight_draft.write_text(
        json.dumps({"stale_conflict_detection_recall": 0.90, "draft_candidate_valid_rate": 0.95}),
        encoding="utf-8",
    )
    proc_fail_draft = _run_cli(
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
            "--thresholds",
            str(tight_draft),
        ]
    )
    assert proc_fail_draft.returncode == 1
    fail_draft_body = json.loads(proc_fail_draft.stdout)
    assert fail_draft_body["ok"] is False
    assert fail_draft_body["thresholds"]["draft_candidate_valid_rate_min"] == 0.95

    proc_missing_thresh = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--as-of",
            "2026-12-27",
            "--thresholds",
            str(tmp_path / "missing-thresholds.json"),
        ]
    )
    assert proc_missing_thresh.returncode == 2
    assert json.loads(proc_missing_thresh.stdout)["error"]["code"] == "RESOURCE_UNAVAILABLE"


def test_private_dir_and_synthetic_credentials_fail_closed(tmp_path: Path) -> None:
    synth_api_key = "api_key=synth-demo-0001-never-leak"
    synth_bearer = "Authorization: Bearer synth_bearer_tok_9999"
    synth_pem = "-----BEGIN PRIVATE KEY-----"

    # 1. .private/ exclusion in directory scan alongside public notes
    mem_dir = tmp_path / "mem_with_private"
    private_dir = mem_dir / ".private"
    private_dir.mkdir(parents=True)
    (private_dir / "credential-note.md").write_text(
        f"---\nentry_id: priv-01\ntitle: Private note\nstatus: active\nverified_on: 2026-12-20\n"
        f"verification_count: 5\nverified_passed: true\n---\n\n{synth_api_key}\n",
        encoding="utf-8",
    )
    (mem_dir / "public-note.md").write_text(
        "---\nentry_id: pub-01\ntitle: Public rule\nstatus: active\nverified_on: 2026-12-20\n"
        "verification_count: 3\nverified_passed: true\n---\n\nAlways keep mode=ro.\n",
        encoding="utf-8",
    )
    proc_mixed = _run_cli(["--memory-dir", str(mem_dir), "--as-of", "2026-12-27"])
    assert proc_mixed.returncode == 0, proc_mixed.stdout
    assert "synth-demo-0001-never-leak" not in proc_mixed.stdout
    assert "priv-01" not in proc_mixed.stdout
    mixed_body = json.loads(proc_mixed.stdout)
    assert mixed_body["total_entries"] == 1
    assert [d["source_entry_ids"][0] for d in mixed_body["draft_candidates"]] == ["pub-01"]

    # 2. Directory containing ONLY .private/ fails closed (exit 1, EMPTY_SAMPLE)
    only_private_root = tmp_path / "only_private_root"
    (only_private_root / ".private").mkdir(parents=True)
    (only_private_root / ".private" / "secret.md").write_text(
        f"---\nentry_id: priv-only\ntitle: Secret\nstatus: active\nverified_on: 2026-12-20\n"
        f"verification_count: 5\nverified_passed: true\n---\n\n{synth_api_key}\n",
        encoding="utf-8",
    )
    proc_only_priv = _run_cli(["--memory-dir", str(only_private_root), "--as-of", "2026-12-27"])
    assert proc_only_priv.returncode == 1
    assert json.loads(proc_only_priv.stdout)["error"]["code"] == "EMPTY_SAMPLE"
    assert "synth-demo-0001-never-leak" not in proc_only_priv.stdout

    # 3. Synthetic credential patterns in public memory entries never produce draft candidates
    cred_entries = (
        MemoryEntry(
            entry_id="cred-api-key",
            title="API key note",
            body=f"Use {synth_api_key} in local test.",
            verified_on="2026-12-20",
            verification_count=4,
            verified_passed=True,
        ),
        MemoryEntry(
            entry_id="cred-bearer",
            title="Bearer note",
            body=synth_bearer,
            verified_on="2026-12-20",
            verification_count=4,
            verified_passed=True,
        ),
        MemoryEntry(
            entry_id="cred-pem",
            title="PEM note",
            body=synth_pem,
            verified_on="2026-12-20",
            verification_count=4,
            verified_passed=True,
        ),
        MemoryEntry(
            entry_id=".private/nested",
            title="Private id entry",
            body="Clean body",
            verified_on="2026-12-20",
            verification_count=4,
            verified_passed=True,
        ),
    )
    assert extract_draft_candidates(cred_entries) == ()
    assert "W007" in validate_draft_markdown(
        f"---\ndoc_id: d-cred\nstatus: draft\n---\n\n{synth_api_key}\n"
    )
    assert "W007" in validate_draft_markdown(
        f"---\ndoc_id: d-pem\nstatus: draft\n---\n\n{synth_pem}\n"
    )

    # 4. CLI on public dir with ONLY synthetic api_key fails closed (exit 1, EMPTY_SAMPLE, zero leak)
    cred_dir = tmp_path / "cred_public_dir"
    cred_dir.mkdir()
    (cred_dir / "leak-attempt.md").write_text(
        f"---\nentry_id: pub-cred-01\ntitle: Key note\nstatus: active\nverified_on: 2026-12-20\n"
        f"verification_count: 5\nverified_passed: true\n---\n\n{synth_api_key}\n",
        encoding="utf-8",
    )
    proc_cred = _run_cli(["--memory-dir", str(cred_dir), "--as-of", "2026-12-27"])
    assert proc_cred.returncode == 1, proc_cred.stdout
    assert "synth-demo-0001-never-leak" not in proc_cred.stdout
    assert "pub-cred-01" not in proc_cred.stdout
    assert json.loads(proc_cred.stdout)["error"]["code"] == "EMPTY_SAMPLE"

    # 5. Mixed dir (clean entry + expired credential entry) excludes credential at entry & counts anonymously
    (cred_dir / "clean-public.md").write_text(
        "---\nentry_id: pub-clean-01\ntitle: Clean rule\nstatus: active\nverified_on: 2026-12-20\n"
        "verification_count: 3\nverified_passed: true\n---\n\nAlways keep mode=ro.\n",
        encoding="utf-8",
    )
    proc_mixed_cred = _run_cli(["--memory-dir", str(cred_dir), "--as-of", "2026-12-27"])
    assert proc_mixed_cred.returncode == 0, proc_mixed_cred.stdout
    assert "synth-demo-0001-never-leak" not in proc_mixed_cred.stdout
    assert "pub-cred-01" not in proc_mixed_cred.stdout
    mixed_cred_body = json.loads(proc_mixed_cred.stdout)
    assert mixed_cred_body["total_entries"] == 1
    assert mixed_cred_body["excluded_sensitive_count"] == 1
    assert [d["source_entry_ids"][0] for d in mixed_cred_body["draft_candidates"]] == ["pub-clean-01"]


def test_relative_rag_db_path_draft_does_not_corrupt_draft_markdown() -> None:
    assert mask_paths("status: draft", known_paths=["draft", Path("draft")]) == "status: draft"

    proc = _run_cli(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--as-of",
            "2026-12-27",
            "--rag-db",
            "draft",
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _LOCAL_USERS_PREFIX not in proc.stdout
    assert str(Path.home()) not in proc.stdout

    body = json.loads(proc.stdout)
    assert body["ok"] is True
    assert len(body["draft_candidates"]) > 0
    for cand in body["draft_candidates"]:
        md = cand["markdown"]
        assert "status: draft" in md
        assert "status: <path>" not in md
        assert cand["passed_w001_w008"] is True
        assert cand["violations"] == []
        assert validate_draft_markdown(md) == ()


def test_credential_in_expired_entry_id_excluded_before_analysis(tmp_path: Path) -> None:
    synth_id = "api_key=SYNTHETIC_AUDIT_ONLY_1234"
    expired_cred = MemoryEntry(
        entry_id=synth_id,
        title="Expired cred entry",
        body="Old note",
        verified_on="2025-01-01",
    )
    clean_fresh = MemoryEntry(
        entry_id="clean-fresh-01",
        title="Clean note",
        body="Safe text",
        verified_on="2026-12-20",
        verification_count=3,
        verified_passed=True,
    )

    # Direct domain functions exclude sensitive entries
    assert detect_stale_entries((expired_cred,), as_of="2026-12-27") == ()
    with pytest.raises(EmptySampleError):
        analyze_memory_lifecycle((expired_cred,), as_of="2026-12-27")

    analysis = analyze_memory_lifecycle((expired_cred, clean_fresh), as_of="2026-12-27")
    assert analysis.total_entries == 1
    assert analysis.excluded_sensitive_count == 1
    assert analysis.stale_candidates == ()
    assert analysis.conflicts == ()

    # CLI end-to-end check with JSON fixture
    fixture_path = tmp_path / "cred_id_entries.json"
    fixture_path.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "entry_id": synth_id,
                        "title": "Expired cred entry",
                        "body": "Old note",
                        "verified_on": "2025-01-01",
                    },
                    {
                        "entry_id": "clean-fresh-01",
                        "title": "Clean note",
                        "body": "Safe text",
                        "verified_on": "2026-12-20",
                        "verification_count": 3,
                        "verified_passed": True,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    proc = _run_cli(["--memory-fixture", str(fixture_path), "--as-of", "2026-12-27"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SYNTHETIC_AUDIT_ONLY_1234" not in proc.stdout
    body = json.loads(proc.stdout)
    assert body["total_entries"] == 1
    assert body["excluded_sensitive_count"] == 1
    assert body["stale_candidates"] == []
    assert body["conflicts"] == []
    assert [d["source_entry_ids"][0] for d in body["draft_candidates"]] == ["clean-fresh-01"]


def test_private_json_source_and_symlink_to_private_refused_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_marker = "SYNTHETIC_PRIVATE_BODY_NEVER_READ_9876"

    # 1. .private/entries.json and .PRIVATE/entries.json refused without opening
    priv_json_paths: list[Path] = []
    for idx, dirname in enumerate((".private", ".PRIVATE")):
        priv_dir = tmp_path / f"case_{idx}" / dirname
        priv_dir.mkdir(parents=True)
        priv_json = priv_dir / "entries.json"
        priv_json_paths.append(priv_json)
        priv_json.write_text(
            json.dumps(
                {
                    "entries": [
                        {
                            "entry_id": "plain-id",
                            "title": "Plain title",
                            "body": secret_marker,
                            "verified_on": "2026-12-20",
                            "verification_count": 4,
                            "verified_passed": True,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        proc = _run_cli(["--memory-fixture", str(priv_json), "--as-of", "2026-12-27"])
        assert proc.returncode == 1, proc.stdout
        assert secret_marker not in proc.stdout
        assert "plain-id" not in proc.stdout
        assert json.loads(proc.stdout)["error"]["code"] == "EMPTY_SAMPLE"

    # 2. Real symlink alias.md -> .private/note.md refused without opening
    sym_root = tmp_path / "sym_mem_dir"
    sym_priv = sym_root / ".private"
    sym_priv.mkdir(parents=True)
    priv_note = sym_priv / "note.md"
    priv_note.write_text(
        f"---\nentry_id: hidden-note\ntitle: Hidden\nstatus: active\nverified_on: 2026-12-20\n"
        f"verification_count: 5\nverified_passed: true\n---\n\n{secret_marker}\n",
        encoding="utf-8",
    )
    alias_md = sym_root / "alias.md"
    os.symlink(priv_note, alias_md)

    # Verify read_text is NEVER invoked on alias_md or priv_note
    opened_paths: list[Path] = []
    real_read_text = Path.read_text

    def _spy_read_text(self: Path, *args, **kwargs) -> str:
        opened_paths.append(self)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _spy_read_text)
    assert MarkdownDirMemorySource(sym_root).load_entries() == ()
    for priv_json in priv_json_paths:
        assert JsonMemorySource(priv_json).load_entries() == ()
    assert opened_paths == [], f"Private file or symlink was opened: {opened_paths}"
    monkeypatch.undo()

    # CLI on symlink-only dir -> exit 1, EMPTY_SAMPLE, zero leak
    proc_sym_only = _run_cli(["--memory-dir", str(sym_root), "--as-of", "2026-12-27"])
    assert proc_sym_only.returncode == 1, proc_sym_only.stdout
    assert secret_marker not in proc_sym_only.stdout
    assert "hidden-note" not in proc_sym_only.stdout
    assert json.loads(proc_sym_only.stdout)["error"]["code"] == "EMPTY_SAMPLE"

    # CLI on mixed dir (public note + symlink alias.md -> .private/note.md) -> exit 0, zero leak
    (sym_root / "public.md").write_text(
        "---\nentry_id: pub-safe-01\ntitle: Public safe\nstatus: active\nverified_on: 2026-12-20\n"
        "verification_count: 3\nverified_passed: true\n---\n\nSafe content.\n",
        encoding="utf-8",
    )
    proc_sym_mixed = _run_cli(["--memory-dir", str(sym_root), "--as-of", "2026-12-27"])
    assert proc_sym_mixed.returncode == 0, proc_sym_mixed.stdout
    assert secret_marker not in proc_sym_mixed.stdout
    assert "hidden-note" not in proc_sym_mixed.stdout
    mixed_body = json.loads(proc_sym_mixed.stdout)
    assert mixed_body["total_entries"] == 1
    assert [d["source_entry_ids"][0] for d in mixed_body["draft_candidates"]] == ["pub-safe-01"]

    # 3. --rag-db pointing to .private/rag.sqlite (or symlink to it) is refused without opening SQLite
    priv_db_dir = tmp_path / "db_priv" / ".private"
    priv_db_dir.mkdir(parents=True)
    priv_db = priv_db_dir / "rag.sqlite"
    shutil.copy2(FIXTURE_DIR / "rag.sqlite", priv_db)
    sym_db = tmp_path / "db_priv" / "public_rag.sqlite"
    os.symlink(priv_db, sym_db)
    assert SqliteRagRulingSource(priv_db).load_rulings() == (False, ())
    assert SqliteRagRulingSource(sym_db).load_rulings() == (False, ())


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


# (g) M8: Single read-only RAG DB load per CLI run() & backward-compatible use_case API
def test_cli_run_loads_rag_db_once_and_preserves_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _CountingRagSource:
        def __init__(self, rag_db_path: Path | None) -> None:
            self._inner = SqliteRagRulingSource(rag_db_path)
            self.load_calls = 0

        def load_rulings(self) -> tuple[bool, tuple[RagRuling, ...]]:
            self.load_calls += 1
            return self._inner.load_rulings()

    created_sources: list[_CountingRagSource] = []

    def _make_counting_source(rag_db_path: Path | None) -> _CountingRagSource:
        src = _CountingRagSource(rag_db_path)
        created_sources.append(src)
        return src

    monkeypatch.setattr(lifecycle_cli, "SqliteRagRulingSource", _make_counting_source)

    # 1. rag_available=True: single load, identical conflicts/draft_candidates/non_draft_doc_ids
    mem_src = JsonMemorySource(FIXTURE_DIR / "memory_entries.json")
    direct_rag = SqliteRagRulingSource(FIXTURE_DIR / "rag.sqlite")
    direct_available, direct_rulings = direct_rag.load_rulings()
    assert direct_available is True
    direct_non_draft_ids = tuple(
        r.doc_id for r in direct_rulings if r.status.strip().lower() != "draft"
    )
    assert len(direct_non_draft_ids) > 0
    expected_analysis = run_lifecycle_check(
        mem_src,
        direct_rag,
        as_of="2026-12-27",
        default_ttl_days=90,
        min_verification_count=2,
    )
    expected_payload = analysis_to_dict(
        expected_analysis,
        existing_non_draft_doc_ids=direct_non_draft_ids,
    )

    out_true = io.StringIO()
    rc_true = lifecycle_cli.run(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--rag-db",
            str(FIXTURE_DIR / "rag.sqlite"),
            "--as-of",
            "2026-12-27",
        ],
        stdout=out_true,
    )
    assert rc_true == 0
    assert len(created_sources) == 1
    assert created_sources[0].load_calls == 1

    body_true = json.loads(out_true.getvalue())
    assert body_true["rag_available"] is True
    assert type(body_true["rag_available"]) is bool
    assert len(body_true["conflicts"]) > 0
    assert len(body_true["draft_candidates"]) == 4
    assert body_true == expected_payload

    # 2. non_draft_doc_ids from the single load still catches W004 collision in --draft-fixture
    colliding_doc_id = direct_non_draft_ids[0]
    draft_fixture = tmp_path / "colliding_draft.json"
    draft_fixture.write_text(
        json.dumps(
            {
                "samples": [
                    {
                        "candidate_id": "cand-w004",
                        "markdown": f"---\ndoc_id: {colliding_doc_id}\nstatus: draft\n---\n\nBody.\n",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    created_sources.clear()
    out_w004 = io.StringIO()
    rc_w004 = lifecycle_cli.run(
        [
            "--memory-fixture",
            str(FIXTURE_DIR / "memory_entries.json"),
            "--rag-db",
            str(FIXTURE_DIR / "rag.sqlite"),
            "--as-of",
            "2026-12-27",
            "--draft-fixture",
            str(draft_fixture),
        ],
        stdout=out_w004,
    )
    assert rc_w004 == 1
    assert len(created_sources) == 1
    assert created_sources[0].load_calls == 1
    body_w004 = json.loads(out_w004.getvalue())
    assert body_w004["rag_available"] is True
    assert body_w004["metrics"]["draft_valid_count"] == 0
    assert body_w004["metrics"]["draft_total_count"] == 1

    # 3. rag_available=False: single load, identical degraded output
    missing_rag = tmp_path / "missing-rag.sqlite"
    expected_degraded = analysis_to_dict(
        run_lifecycle_check(
            MarkdownDirMemorySource(FIXTURE_DIR / "local_memory_dir"),
            SqliteRagRulingSource(missing_rag),
            as_of="2026-12-27",
        )
    )
    created_sources.clear()
    out_false = io.StringIO()
    rc_false = lifecycle_cli.run(
        [
            "--memory-dir",
            str(FIXTURE_DIR / "local_memory_dir"),
            "--rag-db",
            str(missing_rag),
            "--as-of",
            "2026-12-27",
        ],
        stdout=out_false,
    )
    assert rc_false == 0
    assert len(created_sources) == 1
    assert created_sources[0].load_calls == 1
    body_false = json.loads(out_false.getvalue())
    assert body_false["rag_available"] is False
    assert type(body_false["rag_available"]) is bool
    assert body_false["conflicts"] == []
    assert [d["source_entry_ids"][0] for d in body_false["draft_candidates"]] == [
        "md-conflict-03",
        "md-fresh-02",
    ]
    assert body_false == expected_degraded


def test_run_lifecycle_check_backward_compatible_and_preloaded_rulings() -> None:
    class _CountingRagWrapper:
        def __init__(self, inner: SqliteRagRulingSource) -> None:
            self._inner = inner
            self.load_calls = 0

        def load_rulings(self) -> tuple[bool, tuple[RagRuling, ...]]:
            self.load_calls += 1
            return self._inner.load_rulings()

    mem_src = JsonMemorySource(FIXTURE_DIR / "memory_entries.json")
    real_rag = SqliteRagRulingSource(FIXTURE_DIR / "rag.sqlite")
    counting_rag = _CountingRagWrapper(real_rag)

    # Original signature still works directly and loads once
    baseline = run_lifecycle_check(
        mem_src,
        counting_rag,
        as_of="2026-12-27",
        default_ttl_days=90,
        min_verification_count=2,
    )
    assert counting_rag.load_calls == 1
    assert baseline.rag_available is True

    # Calling with rag_source=None still degrades cleanly
    no_rag = run_lifecycle_check(mem_src, as_of="2026-12-27")
    assert no_rag.rag_available is False
    assert no_rag.conflicts == ()

    # Passing preloaded_rulings avoids calling rag_source.load_rulings() again
    preloaded = real_rag.load_rulings()
    reused = run_lifecycle_check(
        mem_src,
        counting_rag,
        as_of="2026-12-27",
        default_ttl_days=90,
        min_verification_count=2,
        preloaded_rulings=preloaded,
    )
    assert counting_rag.load_calls == 1
    assert reused == baseline
