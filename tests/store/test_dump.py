import copy
import sqlite3
import time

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
from agent_context.ownership.resolver import directory_project_id
from agent_context.ownership.slug import claude_slug
from agent_context.pipeline import FailedDocument, IngestedDocument, enumerate_source, ingest_document, path_normalizer, plan_run
from agent_context.store import dump, schema, writer


def _build_db(tmp_path, file_order="forward"):
    (tmp_path / "approved").mkdir(exist_ok=True)
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nAlpha body.\n")
    (tmp_path / "approved" / "b.md").write_bytes(b"---\nname: b\n---\nBeta body.\n")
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
    config = AppConfig(policies={"approved_memory": policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)
    run = plan_run(config)
    plan = run.sources[0]
    files = list(enumerate_source(plan).files)
    if file_order == "reversed":
        files = list(reversed(files))

    conn = sqlite3.connect(str(tmp_path / "index.db"), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    normalizer = path_normalizer(run, config)
    with writer.transaction(conn):
        for f in files:
            doc = ingest_document(run, plan, f, config)
            if isinstance(doc, FailedDocument):
                writer.apply_failed_document(conn, doc, normalizer=normalizer)
            else:
                writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, "ok", "now")
        writer.bump_generation(conn)
    return conn


def test_canonical_dump_is_identical_across_different_insertion_orders_and_machines(tmp_path_factory):
    # "Different machines" here means: different tmp directories (different absolute
    # paths) and a real wall-clock gap between builds (different timestamps) -- the two
    # exact classes of machine-specific/time-specific data spec 5.6 requires excluding.
    # This fixture has no scan_roots/repos/ownership hints at all, so none of its data is
    # actually machine-path-derived -- full dump equality (including ingest_fingerprint)
    # holds without any translation, per spec 5.6's note that a same-machine equivalence
    # comparison (full dump) is unaffected by machine-relative values that never appear.
    dir1 = tmp_path_factory.mktemp("machine1")
    dir2 = tmp_path_factory.mktemp("machine2")
    conn1 = _build_db(dir1, file_order="forward")
    time.sleep(0.01)
    conn2 = _build_db(dir2, file_order="reversed")

    assert dump.canonical_dump(conn1) == dump.canonical_dump(conn2)
    conn1.close()
    conn2.close()


def test_canonical_dump_excludes_time_and_machine_specific_fields(tmp_path):
    conn = _build_db(tmp_path)
    result = dump.canonical_dump(conn)

    for table_rows in result.values():
        for row in table_rows:
            assert "indexed_at" not in row
            assert "first_seen" not in row
            assert "last_seen" not in row
            assert "size" not in row
            assert "mtime_ns" not in row
            assert "canonical_path" not in row
            assert "chunk_pk" not in row
    assert "index_generation" not in result["meta"][0]
    assert "last_clean_generation" not in result["meta"][0]
    conn.close()


def test_canonical_dump_documents_are_sorted_by_source_root_id_and_relative_path(tmp_path):
    conn = _build_db(tmp_path)
    result = dump.canonical_dump(conn)
    paths = [row["relative_path"] for row in result["documents"]]
    assert paths == sorted(paths)
    conn.close()


def _build_cross_machine_db(root_dir, gitutil):
    """One corpus exercising all three spec 5.6 write-time-normalization cases:
    (a) a source-root read error reached through a symlinked static root (configured
        spelling), produced by a genuine read_snapshot() OSError after the enumerated
        file is deleted;
    (b) a claude_auto_memory document whose ownership_evidence is resolved via a slug
        forward match onto a plain directory under a scan root (canonical spelling, via
        build_slug_index()'s strict canonicalization);
    (c) a git repo discovered under the same scan root (a `repos` row).
    """
    real_approved = root_dir / "real_approved"
    real_approved.mkdir(parents=True)
    (real_approved / "a.md").write_bytes(b"---\nname: a\n---\nBody.\n")
    approved_link = root_dir / "approved_link"
    approved_link.symlink_to(real_approved)
    approved_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=approved_link, canonical=True, required=True)
    approved_policy = SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )

    project_dir = root_dir / "myproject"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    (root_dir / "auto-memory" / slug / "memory").mkdir(parents=True)
    (root_dir / "auto-memory" / slug / "memory" / "a.md").write_bytes(b"---\nname: a\n---\nBody.\n")
    auto_memory_root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=root_dir / "auto-memory", canonical=False, required=True)
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )

    repo_dir = root_dir / "myrepo"
    gitutil.init_repo(repo_dir)

    scan_root = ScanRoot(scan_root_id="pg", path=root_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    local = LocalConfig(
        roots=(approved_root, auto_memory_root), scan_roots=(scan_root,), discovered_sources=(),
        wake=WakeSettings(), state_dir=root_dir / "state", db_path=root_dir / "state" / "index.db",
    )
    config = AppConfig(
        policies={"approved_memory": approved_policy, "claude_auto_memory": auto_memory_policy},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )

    run = plan_run(config)
    normalizer = path_normalizer(run, config)

    conn = sqlite3.connect(str(root_dir / "index.db"), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)

    approved_plan = next(p for p in run.sources if p.source_root_id == "approved-memory")
    auto_memory_plan = next(p for p in run.sources if p.source_root_id == "claude-auto-memory")

    with writer.transaction(conn):
        # (a): enumerate while the file exists, delete it, THEN ingest -> a genuine
        # read_snapshot() OSError whose message embeds the symlinked root's path.
        approved_files = enumerate_source(approved_plan).files
        for f in approved_files:
            (real_approved / f.relative_path).unlink()
        for f in approved_files:
            doc = ingest_document(run, approved_plan, f, config)
            assert isinstance(doc, FailedDocument)
            writer.apply_failed_document(conn, doc, normalizer=normalizer)

        # (b): claude_auto_memory doc, ownership resolved via slug forward match.
        for f in enumerate_source(auto_memory_plan).files:
            doc = ingest_document(run, auto_memory_plan, f, config)
            assert isinstance(doc, IngestedDocument)
            assert doc.ownership is not None and doc.ownership.status == "resolved"
            writer.apply_document(conn, doc, source_kind=auto_memory_plan.kind, normalizer=normalizer)

        # (c): the git repo discovered under the scan root.
        writer.update_repos(conn, run.repos, complete=True, seen_at="2026-01-01T00:00:00+00:00")
        writer.bump_generation(conn)

    return conn, run, config, slug, project_dir


def _translate_machine_identities(dump_dict, run, slug, project_dir):
    """Test-local "golden test" translation (spec 5.6's last paragraph): replaces every
    hash-based identity this fixture can produce with a logical, machine-independent form,
    so two machines' dumps become comparable. NOT part of the production API -- a real
    golden test would do exactly this ad hoc, per the identities its own fixture produces."""
    substitutions: list[tuple[str, str]] = []

    for repo_row in dump_dict["repos"]:
        token = f"<repo:{repo_row['scan_root_id']}:{repo_row['main_checkout_relative']}>"
        substitutions.append((repo_row["repo_identity"], token))

    scan_root_path = run.scan_root_paths["pg"]
    relative = project_dir.resolve().relative_to(scan_root_path).as_posix()
    dir_identity = directory_project_id(project_dir.resolve())
    substitutions.append((dir_identity, f"<dir:pg:{relative}>"))
    substitutions.append((slug, f"<slug_dir:pg:{relative}>"))

    def _apply(value):
        if isinstance(value, str):
            for old, new in substitutions:
                if old:
                    value = value.replace(old, new)
            return value
        if isinstance(value, list):
            return [_apply(v) for v in value]
        if isinstance(value, dict):
            return {k: _apply(v) for k, v in value.items()}
        return value

    return _apply(copy.deepcopy(dump_dict))


def test_canonical_dump_is_equivalent_across_machines_after_translating_hash_based_identities(tmp_path_factory, gitutil):
    # Regression (defect 5) + item D: two different tmp roots ("machines"), each with an
    # equivalent corpus covering a read error through a symlinked root, project-scoped
    # ownership_evidence via a slug forward match, and a discovered repo row. After
    # translating repo_identity/project_id hashes and the Claude slug to logical,
    # scan-root-relative identities (what a real golden test would do, spec 5.6's last
    # paragraph) and excluding ingest_fingerprint (only comparable on one machine), the
    # two dumps must be completely equal, and neither dump may contain either machine's
    # absolute tmp root anywhere.
    dir1 = tmp_path_factory.mktemp("machine1")
    dir2 = tmp_path_factory.mktemp("machine2")

    conn1, run1, config1, slug1, project_dir1 = _build_cross_machine_db(dir1, gitutil)
    conn2, run2, config2, slug2, project_dir2 = _build_cross_machine_db(dir2, gitutil)

    dump1 = dump.canonical_dump(conn1)
    dump2 = dump.canonical_dump(conn2)

    translated1 = _translate_machine_identities(dump1, run1, slug1, project_dir1)
    translated2 = _translate_machine_identities(dump2, run2, slug2, project_dir2)

    def _strip_fingerprint(d):
        for row in d["documents"]:
            row.pop("ingest_fingerprint", None)
        for row in d["ingest_errors"]:
            row.pop("ingest_fingerprint", None)
        return d

    assert _strip_fingerprint(translated1) == _strip_fingerprint(translated2)

    # The writer-time PathNormalizer must have stripped BOTH machines' absolute roots
    # (configured and canonical spelling) from everything actually written -- neither raw
    # dump may still contain either machine's tmp root, under any spelling.
    serialized = repr(dump1) + repr(dump2)
    for root_dir in (dir1, dir2):
        assert str(root_dir) not in serialized
        assert str(root_dir.resolve()) not in serialized

    conn1.close()
    conn2.close()
