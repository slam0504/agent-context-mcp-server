from pathlib import Path

import pytest

from agent_context.adapters.base import IngestError
from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.pipeline import (
    DuplicateSourceRootIdError,
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    SourcePlan,
    check_unique_source_root_ids,
    enumerate_source,
    ingest_document,
    plan_run,
)


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=(), overrides=None):
    policies = {"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()}
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources),
        wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies=policies, overrides=overrides or Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


def test_plan_run_builds_one_source_plan_per_static_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    run = plan_run(config)

    assert len(run.sources) == 1
    plan = run.sources[0]
    assert plan.source_root_id == "approved-memory"
    assert plan.kind == "approved_memory"
    assert plan.root_path == tmp_path / "approved"
    assert plan.root_is_canonical is True
    assert plan.required is True
    assert plan.repo is None
    assert plan.planned_error is None
    assert run.discovery_complete is True
    assert run.ownership_complete is True


def test_plan_run_raises_duplicate_source_root_id_error_for_colliding_static_roots(tmp_path):
    # plan_run() must reject a duplicate source_root_id BEFORE returning a PlannedRun:
    # every downstream consumer relies on (source_root_id, relative_path) being a unique
    # document identity (spec 5.1).
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])

    with pytest.raises(DuplicateSourceRootIdError) as excinfo:
        plan_run(config)

    assert excinfo.value.duplicate_ids == ["dup"]


def test_check_unique_source_root_ids_is_the_generic_id_check_pipeline_and_inventory_share(tmp_path):
    check_unique_source_root_ids(["a", "b", "c"])  # no error on distinct ids

    with pytest.raises(DuplicateSourceRootIdError) as excinfo:
        check_unique_source_root_ids(["a", "b", "a", "c", "b"])

    assert excinfo.value.duplicate_ids == ["a", "b"]


def test_plan_run_discovery_complete_is_false_for_a_broken_scan_root_even_if_unreferenced(tmp_path):
    # Plan 2a prerequisites item 1 / Task 2 contract: discovery_complete must be computed
    # over ALL config.local.scan_roots, not only the ones discovered_sources references --
    # otherwise a scan root nothing happens to reference would vacuously count as complete.
    referenced = ScanRoot(scan_root_id="referenced", path=tmp_path / "referenced", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    (tmp_path / "referenced").mkdir()
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="referenced")]
    config = _config(tmp_path, scan_roots=[referenced, broken], discovered_sources=discovered)

    run = plan_run(config)

    assert run.discovery_complete is False
    assert "broken" in run.scan_root_errors
    # The referenced scan root is unaffected: no SourcePlan exists for "broken" because no
    # discovered_sources entry names it, but discovery_complete still reflects the failure.
    assert all(plan.planned_error is None for plan in run.sources)


def test_plan_run_ownership_complete_is_false_independent_of_discovery_complete(tmp_path, gitutil, monkeypatch):
    # Isolates ownership_complete from discovery_complete: build_slug_index() walks INTO a
    # git repo's working tree (no early stop at .git), while observe_repos() stops
    # descending the moment it sees a .git marker. A permission error on a subdirectory
    # INSIDE the repo therefore breaks slug indexing without breaking repo discovery.
    import os

    repo = tmp_path / "repo-a"
    gitutil.init_repo(repo)
    blocked = repo / "blocked"
    blocked.mkdir()

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)

    run = plan_run(config)

    assert run.discovery_complete is True
    assert run.ownership_complete is False
    assert len(run.slug_index_errors) == 1


def test_plan_run_scan_root_paths_maps_canonical_paths(tmp_path):
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="pg")])

    run = plan_run(config)

    assert run.scan_root_paths["pg"] == tmp_path.resolve()


def _scan_config(tmp_path, scan_dir):
    scan_root = ScanRoot(scan_root_id="scan", path=scan_dir, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    return _config(tmp_path, scan_roots=[scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")])


def test_plan_run_blocked_repo_paths_is_empty_for_healthy_repos(tmp_path, gitutil):
    gitutil.init_repo(tmp_path / "scan" / "repo-a")

    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))

    assert run.blocked_repo_paths == ()


def test_plan_run_blocked_repo_paths_names_every_observed_checkout_of_an_ambiguous_repo(tmp_path, gitutil):
    main = tmp_path / "elsewhere" / "main-repo"
    gitutil.init_repo(main)
    (tmp_path / "scan").mkdir()
    gitutil.add_worktree(main, tmp_path / "scan" / "wt-b", "feature-b")
    gitutil.add_worktree(main, tmp_path / "scan" / "wt-a", "feature-a")
    gitutil.init_repo(tmp_path / "scan" / "healthy")

    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))

    canonical_scan = (tmp_path / "scan").resolve()
    assert [repo.status for repo in run.repos if repo.status != "ok"] == ["ambiguous"]
    assert run.blocked_repo_paths == (canonical_scan / "wt-a", canonical_scan / "wt-b")


def test_plan_run_blocked_repo_paths_names_the_observed_directory_of_a_git_error_repo(tmp_path, gitutil):
    broken = tmp_path / "scan" / "broken"
    gitutil.init_repo(broken)
    (broken / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    gitutil.init_repo(tmp_path / "scan" / "healthy")

    run = plan_run(_scan_config(tmp_path, tmp_path / "scan"))

    assert [repo.status for repo in run.repos if repo.status != "ok"] == ["git_error"]
    assert run.blocked_repo_paths == (broken.resolve(),)


def test_enumerate_source_returns_planned_error_without_touching_filesystem(tmp_path):
    policy = _superpowers_policy()
    plan = SourcePlan(
        source_root_id="superpowers_docs:scan-root-error:pg", kind="superpowers_docs",
        adapter=object(), ctx=None, root_path=None, root_is_canonical=False,
        required=True, repo=None, planned_error="scan root could not be observed",
    )

    result = enumerate_source(plan)

    assert result == EnumerationResult(files=(), error="scan root could not be observed", optional_missing=False)


def test_enumerate_source_optional_missing_true_for_missing_optional_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=False)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]

    result = enumerate_source(plan)

    assert result == EnumerationResult(files=(), error=None, optional_missing=True)


def test_enumerate_source_reports_error_for_missing_required_root(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "missing", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]

    result = enumerate_source(plan)

    assert result.files == ()
    assert result.error is not None
    assert result.optional_missing is False


def test_ingest_document_returns_ingested_document_for_a_valid_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]
    enum_result = enumerate_source(plan)
    assert len(enum_result.files) == 1
    f = enum_result.files[0]

    doc = ingest_document(run, plan, f, config)

    assert isinstance(doc, IngestedDocument)
    assert doc.parsed.title == "a"
    assert doc.resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY
    assert len(doc.ingest_fingerprint) == 64
    int(doc.ingest_fingerprint, 16)  # must be hex


def test_ingest_document_returns_failed_document_for_undecodable_bytes(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])
    run = plan_run(config)
    plan = run.sources[0]
    enum_result = enumerate_source(plan)
    f = enum_result.files[0]

    doc = ingest_document(run, plan, f, config)

    assert isinstance(doc, FailedDocument)
    assert isinstance(doc.error, IngestError)
    assert doc.error.error_kind == "utf8_decode"
    assert len(doc.ingest_fingerprint) == 64


def test_fingerprint_for_reflects_a_document_override_change(tmp_path, write_bytes_file):
    # Integration check for fingerprint_for()'s wiring (Task 1) through a real pipeline
    # plan_run()/enumerate_source() (Task 2): an override added for one document's
    # (source_root_id, relative_path) must change ITS fingerprint while leaving a sibling
    # document's fingerprint untouched. Needs pipeline.py to exist, unlike Task 1's own
    # tests/test_fingerprint.py, which only calls ingest_fingerprint() directly.
    from agent_context.config.models import DocumentOverride
    from agent_context.fingerprint import fingerprint_for

    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)

    def _build(overrides_map):
        return _config(tmp_path, roots=[root], overrides=Overrides(documents=overrides_map, claude_slug_aliases={}))

    config_without_override = _build({})
    run = plan_run(config_without_override)
    plan = run.sources[0]
    files = {f.relative_path: f for f in enumerate_source(plan).files}

    fp_a_before = fingerprint_for(plan, files["a.md"], run, config_without_override)
    fp_b_before = fingerprint_for(plan, files["b.md"], run, config_without_override)

    override = DocumentOverride(
        source_root_id="approved-memory", relative_path="a.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    config_with_override = _build({("approved-memory", "a.md"): override})
    run2 = plan_run(config_with_override)
    plan2 = run2.sources[0]

    fp_a_after = fingerprint_for(plan2, files["a.md"], run2, config_with_override)
    fp_b_after = fingerprint_for(plan2, files["b.md"], run2, config_with_override)

    assert fp_a_before != fp_a_after
    assert fp_b_before == fp_b_after


def test_ingest_fingerprint_changes_when_source_root_canonical_setting_changes_and_so_does_authority(tmp_path, write_bytes_file):
    # spec 3.7 item 7: fingerprint_for() must reflect the source root's `canonical`
    # setting -- it decides the document's trust ceiling (spec 2.4: authority=APPROVED is
    # clamped to UNKNOWN on a non-canonical root). The SAME bytes must NOT produce the
    # SAME fingerprint under both settings, or a cached ingest result would keep reporting
    # the WRONG authority after the setting changed.
    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _run(canonical):
        root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=canonical, required=True)
        config = _config(tmp_path, roots=[root])
        run = plan_run(config)
        plan = run.sources[0]
        f = enumerate_source(plan).files[0]
        return ingest_document(run, plan, f, config)

    doc_canonical = _run(True)
    doc_noncanonical = _run(False)

    assert isinstance(doc_canonical, IngestedDocument)
    assert isinstance(doc_noncanonical, IngestedDocument)
    assert doc_canonical.resolved.authority != doc_noncanonical.resolved.authority
    assert doc_canonical.ingest_fingerprint != doc_noncanonical.ingest_fingerprint


def test_ingest_fingerprint_changes_when_slug_index_topology_changes_and_so_does_ownership(tmp_path, write_bytes_file):
    # spec 3.7 item 5: a directory appearing under a scan root changes the slug index's
    # topology for the document's own slug (a slug that previously resolved to nothing now
    # resolves to a real directory), which must change ingest_fingerprint even though the
    # document's own bytes never changed -- ProjectResolver's fingerprint must cover that
    # slug's topology, not just the resolver version and alias set, so this is NOT constant
    # while ownership flips from "unknown" to "resolved".
    from agent_context.ownership.slug import claude_slug

    project_dir = tmp_path / "myproject"
    project_dir.mkdir()
    slug = claude_slug(project_dir.resolve())
    write_bytes_file(tmp_path / "auto-memory" / slug / "memory" / "a.md", b"---\nname: a\n---\nBody.\n")
    auto_memory_policy = SourceKindPolicy(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",), status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path / "auto-memory", canonical=False, required=True)

    def _config_with_scan_roots(scan_roots):
        local = LocalConfig(
            roots=(root,), scan_roots=tuple(scan_roots), discovered_sources=(),
            wake=WakeSettings(), state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
        )
        return AppConfig(policies={"claude_auto_memory": auto_memory_policy}, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)

    config_without_repo = _config_with_scan_roots([])
    run1 = plan_run(config_without_repo)
    plan1 = run1.sources[0]
    f1 = enumerate_source(plan1).files[0]
    doc1 = ingest_document(run1, plan1, f1, config_without_repo)

    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config_with_repo = _config_with_scan_roots([scan_root])
    run2 = plan_run(config_with_repo)
    plan2 = run2.sources[0]
    f2 = enumerate_source(plan2).files[0]
    doc2 = ingest_document(run2, plan2, f2, config_with_repo)

    assert isinstance(doc1, IngestedDocument)
    assert isinstance(doc2, IngestedDocument)
    assert doc1.ownership.status == "unknown"
    assert doc2.ownership.status == "resolved"
    assert doc1.ingest_fingerprint != doc2.ingest_fingerprint


def test_path_normalizer_result_does_not_depend_on_token_insertion_order(tmp_path):
    # spec 5.6: "結果不得取決於設定或 mapping 的插入順序". Build the same two tokens (one
    # whose prefix is a strict extension of the other, so they compete for the same text)
    # in both orders and confirm normalize() agrees.
    from agent_context.pipeline import PathNormalizer, _PathToken

    long_token = _PathToken(prefix=str(tmp_path / "root"), token="<root:short>", kind_rank=0, id_key="short")
    longer_token = _PathToken(prefix=str(tmp_path / "root" / "nested"), token="<root:long>", kind_rank=0, id_key="long")
    text = f"error at {tmp_path / 'root' / 'nested' / 'file.md'}"

    forward = PathNormalizer([long_token, longer_token]).normalize(text)
    reversed_order = PathNormalizer([longer_token, long_token]).normalize(text)

    assert forward == reversed_order
    assert forward == "error at <root:long>/file.md"


def test_path_normalizer_only_replaces_at_a_path_separator_boundary(tmp_path):
    # spec 5.6's named example: "/a/root2" must never be mangled by a "/a/root" token.
    from agent_context.pipeline import PathNormalizer, _PathToken

    token = _PathToken(prefix=str(tmp_path / "root"), token="<root:r>", kind_rank=0, id_key="r")
    normalizer = PathNormalizer([token])

    sibling_text = f"see {tmp_path / 'root2'}/file.md"
    nested_text = f"see {tmp_path / 'root'}/file.md"
    embedded_text = f"see /other{tmp_path / 'root'}/file.md"
    quoted_text = f"[Errno 2] No such file: '{tmp_path / 'root'}/file.md'"

    assert normalizer.normalize(sibling_text) == sibling_text
    assert normalizer.normalize(nested_text) == "see <root:r>/file.md"
    assert normalizer.normalize(embedded_text) == embedded_text
    assert normalizer.normalize(quoted_text) == "[Errno 2] No such file: '<root:r>/file.md'"
    assert normalizer.normalize(str(tmp_path / "root")) == "<root:r>"


def test_path_normalizer_token_containing_a_backslash_group_reference_is_inserted_literally(tmp_path):
    # ids are arbitrary strings; a backslash sequence must never be read as a regex
    # group reference in the replacement.
    from agent_context.pipeline import PathNormalizer, _PathToken

    token = _PathToken(prefix=str(tmp_path / "root"), token=r"<root:\1-weird>", kind_rank=0, id_key="r")
    normalizer = PathNormalizer([token])

    text = f"see {tmp_path / 'root'}/file.md"
    assert normalizer.normalize(text) == r"see <root:\1-weird>/file.md"


def test_run_inventory_reads_each_document_snapshot_exactly_once(tmp_path, write_bytes_file, monkeypatch):
    # inventory must read a document's snapshot exactly once, then hand it to
    # ingest_snapshot() instead of ingest_document() (which would call read_snapshot()
    # again internally), so the same file is never read twice for one document. Counts
    # calls to the bare name agent_context.inventory itself calls (a `from X import Y`
    # import, called as `Y(...)`).
    import agent_context.inventory as inventory_module

    write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root])

    real_read_snapshot = inventory_module.read_snapshot
    calls = {"count": 0}

    def _counting_read_snapshot(*args, **kwargs):
        calls["count"] += 1
        return real_read_snapshot(*args, **kwargs)

    monkeypatch.setattr(inventory_module, "read_snapshot", _counting_read_snapshot)

    report = inventory_module.run_inventory(config)

    assert report.sources[0].parsed_file_count == 1
    assert calls["count"] == 1


def _broken_repo_config(tmp_path, gitutil, *, referenced):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")] if referenced else []
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    assert plan_run(config).discovery_complete is True, "a healthy repo is a complete discovery"
    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
    return config


@pytest.mark.parametrize("referenced", [True, False])
def test_plan_run_discovery_complete_is_false_for_a_repo_git_rejects_whether_or_not_a_source_references_it(
    tmp_path, gitutil, referenced,
):
    # Spec 3.3: a repo Git rejects gets a new git-error identity, so the repo it replaces looks gone while
    # nothing about it is known. That is never a complete discovery, even when no source uses the scan root
    # (an unreferenced broken scan root is incomplete the same way).
    config = _broken_repo_config(tmp_path, gitutil, referenced=referenced)

    run = plan_run(config)

    assert [repo.status for repo in run.repos] == ["git_error"]
    assert run.scan_root_errors == {} and run.discovery_complete is False
    assert len(run.sources) == (1 if referenced else 0)
