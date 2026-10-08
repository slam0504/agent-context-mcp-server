import dataclasses
import sqlite3

import pytest

from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import (
    FailedDocument,
    IngestedDocument,
    enumerate_source,
    ingest_document,
    path_normalizer,
    persisted_ownership,
    plan_run,
)
from agent_context.store import schema, writer


def _approved_config(tmp_path, overrides=None):
    policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    local = LocalConfig(
        roots=(root,), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies={"approved_memory": policy}, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}), local=local)


def _fresh_db(tmp_path):
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    return conn


def _ingest_all(conn, run, plan, config, normalizer):
    for f in enumerate_source(plan).files:
        doc = ingest_document(run, plan, f, config)
        if isinstance(doc, FailedDocument):
            writer.apply_failed_document(conn, doc, normalizer=normalizer)
        else:
            writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)


def test_apply_document_writes_documents_chunks_and_matches_fts(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nHello world body.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)

    row = conn.execute("SELECT source_kind, title, authority, effective_retrieval_policy FROM documents WHERE relative_path = 'a.md'").fetchone()
    assert row == ("approved_memory", "a", "approved", "auto-body")
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'Hello'").fetchall()
    schema.fts_integrity_check(conn)
    conn.close()


def test_apply_failed_document_writes_ingest_error_and_preserves_first_seen(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    first_seen = conn.execute("SELECT first_seen FROM ingest_errors WHERE relative_path = 'bad.md'").fetchone()[0]

    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    second_seen_row = conn.execute("SELECT first_seen, last_seen FROM ingest_errors WHERE relative_path = 'bad.md'").fetchone()

    assert second_seen_row[0] == first_seen
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE relative_path = 'bad.md'").fetchone()[0] == 0
    conn.close()


def _stored_failure(tmp_path, write_bytes_file, message=None):
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    failed = ingest_document(run, plan, enumerate_source(plan).files[0], config)
    assert isinstance(failed, FailedDocument)
    if message is not None:
        failed = dataclasses.replace(failed, error=dataclasses.replace(failed.error, message=message))
    with writer.transaction(conn):
        writer.apply_failed_document(conn, failed, normalizer=normalizer)
    return conn, failed, normalizer


def test_failed_document_unchanged_compares_against_what_apply_failed_document_stored(tmp_path, write_bytes_file):
    raw_message = f"cannot read {tmp_path / 'approved' / 'bad.md'}"
    conn, failed, normalizer = _stored_failure(tmp_path, write_bytes_file, message=raw_message)

    stored = writer.stored_errors(conn, "approved-memory")

    assert set(stored) == {"bad.md"}
    assert stored["bad.md"].message != raw_message  # the stored form is normalized, so a raw comparison would never match
    assert writer.failed_document_unchanged(stored["bad.md"], failed, normalizer) is True
    conn.close()


@pytest.mark.parametrize("field", ["error_kind", "message", "ingest_fingerprint", "canonical_path"])
def test_failed_document_unchanged_is_false_when_any_stored_field_differs(tmp_path, write_bytes_file, field):
    conn, failed, normalizer = _stored_failure(tmp_path, write_bytes_file)
    stored = writer.stored_errors(conn, "approved-memory")["bad.md"]
    conn.close()
    if field == "error_kind":
        changed = dataclasses.replace(failed, error=dataclasses.replace(failed.error, error_kind="read_error"))
    elif field == "message":
        changed = dataclasses.replace(failed, error=dataclasses.replace(failed.error, message="another message"))
    elif field == "ingest_fingerprint":
        changed = dataclasses.replace(failed, ingest_fingerprint="0" * 64)
    else:
        changed = dataclasses.replace(failed, file=dataclasses.replace(failed.file, canonical_path=tmp_path / "elsewhere" / "bad.md"))

    assert writer.failed_document_unchanged(stored, changed, normalizer) is False


def test_failed_document_unchanged_is_false_without_a_stored_error(tmp_path, write_bytes_file):
    conn, failed, normalizer = _stored_failure(tmp_path, write_bytes_file)
    conn.close()

    assert writer.failed_document_unchanged(None, failed, normalizer) is False


def test_apply_document_removes_a_prior_ingest_error_for_the_same_document_id(tmp_path, write_bytes_file):
    # A document that previously failed and now parses successfully must not keep a
    # stale ingest_errors row sitting alongside its new documents row.
    path = tmp_path / "approved" / "a.md"
    write_bytes_file(path, b"\xff\xfe not utf-8")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    assert conn.execute("SELECT COUNT(*) FROM ingest_errors").fetchone()[0] == 1

    path.write_bytes(b"---\nname: fixed\n---\nBody.\n")
    run2 = plan_run(config)
    plan2 = run2.sources[0]
    normalizer2 = path_normalizer(run2, config)
    with writer.transaction(conn):
        _ingest_all(conn, run2, plan2, config, normalizer2)

    assert conn.execute("SELECT COUNT(*) FROM ingest_errors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
    conn.close()


def test_transaction_rolls_back_everything_on_a_mid_transaction_failure(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)

    class _Boom(Exception):
        pass

    with pytest.raises(_Boom):
        with writer.transaction(conn):
            _ingest_all(conn, run, plan, config, normalizer)
            writer.bump_generation(conn)
            raise _Boom("simulated failure mid-transaction")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert schema.read_meta(conn)["index_generation"] == 0
    schema.fts_integrity_check(conn)  # chunks_fts must not have drifted from the rolled-back chunks table
    conn.close()


def test_delete_document_removes_chunks_and_fts_can_no_longer_match_the_text(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nUnique marker phrase.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'marker'").fetchall()

    with writer.transaction(conn):
        writer.delete_document(conn, "approved-memory", "a.md")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'marker'").fetchall() == []
    schema.fts_integrity_check(conn)
    conn.close()


def test_delete_source_removes_documents_and_the_source_roots_row(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, "ok", "2026-01-01T00:00:00+00:00")
    assert writer.stored_source_root_ids(conn) == frozenset({"approved-memory"})

    with writer.transaction(conn):
        writer.delete_source(conn, "approved-memory")

    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert writer.stored_source_root_ids(conn) == frozenset()
    conn.close()


def test_update_repos_complete_true_replaces_manifest_and_preserves_first_seen(tmp_path):
    conn = _fresh_db(tmp_path)
    repo_a = RepoRecord(repo_identity="repo-local:aaaa000000000000", common_dir=tmp_path / "a" / ".git", main_checkout=tmp_path / "a", status="ok", scan_root_id="pg", main_checkout_relative="a")
    repo_b = RepoRecord(repo_identity="repo-local:bbbb000000000000", common_dir=tmp_path / "b" / ".git", main_checkout=tmp_path / "b", status="ok", scan_root_id="pg", main_checkout_relative="b")

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a], complete=True, seen_at="2026-01-01T00:00:00+00:00")
    first_seen = conn.execute("SELECT first_seen FROM repos WHERE repo_identity = ?", (repo_a.repo_identity,)).fetchone()[0]

    # Second complete run observes repo_a again (first_seen must survive) and repo_b for
    # the first time; repo_a is NOT in this run's list -- complete=True removes vanished repos.
    with writer.transaction(conn):
        writer.update_repos(conn, [repo_b], complete=True, seen_at="2026-01-02T00:00:00+00:00")

    rows = conn.execute("SELECT repo_identity FROM repos").fetchall()
    assert rows == [(repo_b.repo_identity,)]

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a, repo_b], complete=True, seen_at="2026-01-03T00:00:00+00:00")
    assert conn.execute("SELECT first_seen FROM repos WHERE repo_identity = ?", (repo_a.repo_identity,)).fetchone()[0] != first_seen
    conn.close()


def test_update_repos_complete_false_only_upserts_observed_repos(tmp_path):
    conn = _fresh_db(tmp_path)
    repo_a = RepoRecord(repo_identity="repo-local:aaaa000000000000", common_dir=tmp_path / "a" / ".git", main_checkout=tmp_path / "a", status="ok", scan_root_id="pg", main_checkout_relative="a")
    repo_b = RepoRecord(repo_identity="repo-local:bbbb000000000000", common_dir=tmp_path / "b" / ".git", main_checkout=tmp_path / "b", status="ok", scan_root_id="pg", main_checkout_relative="b")

    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a, repo_b], complete=True, seen_at="2026-01-01T00:00:00+00:00")

    # Partial run only observes repo_a; complete=False must leave repo_b's row untouched.
    with writer.transaction(conn):
        writer.update_repos(conn, [repo_a], complete=False, seen_at="2026-01-02T00:00:00+00:00")

    identities = {row[0] for row in conn.execute("SELECT repo_identity FROM repos").fetchall()}
    assert identities == {repo_a.repo_identity, repo_b.repo_identity}
    conn.close()


def test_stored_documents_reports_project_id_ownership_status_and_ownership_evidence(tmp_path, write_bytes_file):
    # StoredDocInfo must carry the PERSISTED (already-normalized) ownership triple, so a
    # reconcile gate can compare a freshly re-ingested document's persisted_ownership()
    # against what is actually stored, without a second round of DB reads/joins.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config = _approved_config(tmp_path)
    run = plan_run(config)
    plan = run.sources[0]
    conn = _fresh_db(tmp_path)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        _ingest_all(conn, run, plan, config, normalizer)

    stored = writer.stored_documents(conn, "approved-memory")["a.md"]
    # approved_memory never produces ownership hints, so doc.ownership is None --
    # persisted_ownership() reports that as the concrete "unknown" status, never NULL.
    assert stored.project_id is None
    assert stored.ownership_status == "unknown"
    assert stored.ownership_evidence is None
    conn.close()


def test_apply_document_persists_ownership_through_the_shared_normalizer_and_strips_the_absolute_path(tmp_path, write_bytes_file):
    # persisted_ownership() is the SINGLE place that normalizes ownership_evidence before
    # writing it -- if apply_document() did this independently from a reconcile gate, the
    # two could disagree on spelling and the gate would think every document changed on
    # every run. Uses claude_auto_memory's slug forward
    # match (the ownership_evidence literally embeds the matched directory's absolute
    # path) as a document whose evidence has a real path to normalize.
    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    from agent_context.ownership.slug import claude_slug

    slug = claude_slug(project_dir.resolve())
    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(root,), scan_roots=(scan_root,), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    config = AppConfig(policies={"claude_auto_memory": auto_memory_policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)

    run = plan_run(config)
    plan = run.sources[0]
    f = enumerate_source(plan).files[0]
    doc = ingest_document(run, plan, f, config)
    assert isinstance(doc, IngestedDocument)
    assert doc.ownership is not None and doc.ownership.status == "resolved"
    assert str(project_dir.resolve()) in doc.ownership.claims[0].evidence  # raw evidence has the absolute path pre-normalization

    normalizer = path_normalizer(run, config)
    conn = _fresh_db(tmp_path)
    with writer.transaction(conn):
        writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)

    stored = writer.stored_documents(conn, plan.source_root_id)[f.relative_path]
    expected = persisted_ownership(doc, normalizer)
    assert stored.project_id == expected.project_id
    assert stored.ownership_status == expected.ownership_status
    assert stored.ownership_evidence == expected.ownership_evidence
    assert str(project_dir.resolve()) not in (stored.ownership_evidence or "")

    # Re-ingesting the SAME unchanged document must persist to the exact same values --
    # this is the precondition Part B's "second reconcile writes nothing" gate depends on.
    run2 = plan_run(config)
    plan2 = run2.sources[0]
    f2 = enumerate_source(plan2).files[0]
    doc2 = ingest_document(run2, plan2, f2, config)
    normalizer2 = path_normalizer(run2, config)
    assert persisted_ownership(doc2, normalizer2) == expected
    conn.close()
