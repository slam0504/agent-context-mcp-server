"""Visible-scope ingest integrity summary and zero-leakage tests for query engine."""
from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.ownership.git import git_info
from agent_context.ownership.identity import identity_for_git_info, project_id_for_identity
from agent_context.query import engine
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters
from agent_context.query.errors import NOT_FOUND, QueryError
from agent_context.query.ranker import load_ranker_config
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import sync

SHIPPED_CONFIG = Path(__file__).resolve().parent.parent.parent / "config"
RANKER = load_ranker_config(SHIPPED_CONFIG)
NO_FILTERS = SearchFilters()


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


def _expect_not_found(call) -> tuple[str, str]:
    with pytest.raises(QueryError) as exc:
        call()
    return exc.value.code, exc.value.message


def test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak(
    tmp_path: Path, clock, gitutil, write_bytes_file
):
    _record_data_source(
        "ACTR_S02_3",
        "tests.query.test_integrity::test_ACTR_S02_3_ingest_integrity_counts_only_caller_visible_scope_without_path_leak",
        "fake",
        "two git repos (alpha, beta) plus global approved_memory with max_file_bytes=128, UTF-8 errors, and excluded override",
    )
    from agent_context.query.integrity import IngestIntegrity

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    policies = yaml.safe_load((SHIPPED_CONFIG / "source-policies.yaml").read_text(encoding="utf-8"))
    policies["approved_memory"]["max_file_bytes"] = 128
    policies["superpowers_docs"]["max_file_bytes"] = 128
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")

    overrides = {
        "documents": {
            "approved-memory": {
                "excluded-oversize.md": {"retrieval_policy": "excluded"},
                "excluded-doc.md": {"retrieval_policy": "excluded"},
            }
        },
        "project_aliases": {"claude_project_slug": {}},
    }
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    approved = tmp_path / "approved"
    approved.mkdir()
    (approved / "global-ok.md").write_text(
        "---\nname: global-ok\n---\nGlobal guidance for commit hygiene.\n", encoding="utf-8"
    )
    (approved / "global-oversize.md").write_text(("Global oversize line.\n" * 12), encoding="utf-8")
    write_bytes_file(approved / "global-bad-utf8.md", b"---\nname: bad\n---\n\xff\xfe\xfd\n")
    (approved / "excluded-oversize.md").write_text(("Excluded oversize line.\n" * 12), encoding="utf-8")
    (approved / "excluded-doc.md").write_text("---\nname: excluded-doc\n---\nHidden small doc.\n", encoding="utf-8")

    scan = tmp_path / "scan"
    repo_alpha = scan / "alpha"
    repo_beta = scan / "beta"
    gitutil.init_repo(repo_alpha)
    gitutil.init_repo(repo_beta)

    alpha_plans = repo_alpha / "docs" / "superpowers" / "plans"
    alpha_plans.mkdir(parents=True)
    (alpha_plans / "alpha-ok.md").write_text("# Alpha Plan\nSmall plan.\n", encoding="utf-8")
    (alpha_plans / "alpha-oversize.md").write_text(("Alpha oversize plan.\n" * 12), encoding="utf-8")
    write_bytes_file(alpha_plans / "alpha-bad-utf8.md", b"# Alpha bad\n\xff\xfe\n")

    beta_plans = repo_beta / "docs" / "superpowers" / "plans"
    beta_plans.mkdir(parents=True)
    (beta_plans / "beta-ok.md").write_text("# Beta Plan\nSmall beta plan.\n", encoding="utf-8")
    (beta_plans / "beta-oversize.md").write_text(("Beta oversize plan.\n" * 12), encoding="utf-8")
    (beta_plans / "beta-extra-oversize.md").write_text(("Beta extra oversize.\n" * 12), encoding="utf-8")

    state = tmp_path / "state"
    local = {
        "roots": [
            {
                "source_root_id": "approved-memory",
                "kind": "approved_memory",
                "path": str(approved),
                "canonical": True,
                "required": True,
            }
        ],
        "scan_roots": [
            {
                "scan_root_id": "scan",
                "path": str(scan),
                "max_depth": 3,
                "exclude_dirs": [],
                "follow_symlinks": False,
            }
        ],
        "discovered_sources": [{"kind": "superpowers_docs", "scan_root_id": "scan"}],
        "wake": {},
        "state_dir": str(state),
        "db_path": str(state / "index.db"),
    }
    local_config = tmp_path / "sources.local.yaml"
    local_config.write_text(yaml.safe_dump(local), encoding="utf-8")

    config = load_config(config_dir, local_config)
    layout = StateLayout(state)
    layout.ensure_dirs()
    built = sync.rebuild(config)
    assert built.outcome == "completed_with_errors" and built.clean is True
    assert built.ingest_errors == 7

    alpha_info = git_info(repo_alpha)
    beta_info = git_info(repo_beta)
    assert alpha_info is not None and beta_info is not None
    alpha_identity = identity_for_git_info(alpha_info)
    beta_identity = identity_for_git_info(beta_info)
    alpha_ctx = ProjectContext("project", frozenset({project_id_for_identity(alpha_identity)}), True)

    # 1. NONE context + default scope -> global non-excluded errors only
    resp_none = engine.search(
        "guidance", ProjectContext.NONE, "default", NO_FILTERS, 10, "manual",
        config=config, layout=layout, ranker=RANKER, clock=clock,
    )
    # AC-ASSERT: ACTR_S02_3 ingest_integrity counts only caller-visible non-excluded errors without leaking paths
    assert isinstance(resp_none.ingest_integrity, IngestIntegrity)
    assert resp_none.ingest_integrity == IngestIntegrity(
        incomplete=True, count=2, by_kind={"too_large": 1, "utf8_decode": 1}
    )

    # 2. alpha context + default scope -> global + alpha errors (never beta, never excluded)
    resp_alpha = engine.search(
        "guidance", alpha_ctx, "default", NO_FILTERS, 10, "manual",
        config=config, layout=layout, ranker=RANKER, clock=clock,
    )
    assert resp_alpha.ingest_integrity == IngestIntegrity(
        incomplete=True, count=4, by_kind={"too_large": 2, "utf8_decode": 2}
    )

    # 3. scope="all" -> global + alpha + beta errors (still excludes excluded-oversize.md)
    resp_all = engine.search(
        "guidance", alpha_ctx, "all", NO_FILTERS, 10, "manual",
        config=config, layout=layout, ranker=RANKER, clock=clock,
    )
    assert resp_all.ingest_integrity == IngestIntegrity(
        incomplete=True, count=6, by_kind={"too_large": 4, "utf8_decode": 2}
    )

    # 4. Strict dict keys and zero filename / relative path / tmp_path leakage
    forbidden_fragments = [
        "global-oversize.md",
        "global-bad-utf8.md",
        "excluded-oversize.md",
        "alpha-oversize.md",
        "alpha-bad-utf8.md",
        "beta-oversize.md",
        "beta-extra-oversize.md",
        "docs/superpowers/plans",
        str(tmp_path),
        str(tmp_path.resolve()),
    ]
    for resp in (resp_none, resp_alpha, resp_all):
        as_dict = dataclasses.asdict(resp.ingest_integrity)
        assert set(as_dict.keys()) == {"incomplete", "count", "by_kind"}
        serialized = json.dumps(as_dict, ensure_ascii=False)
        for fragment in forbidden_fragments:
            assert fragment not in serialized

    # 5. engine.get returns identical (NOT_FOUND, "document not found") across unindexed, cross-project, excluded, and missing
    alpha_root_id = f"superpowers_docs:repo:{alpha_identity}"
    beta_root_id = f"superpowers_docs:repo:{beta_identity}"
    errors = [
        _expect_not_found(
            lambda: engine.get(
                alpha_root_id, "docs/superpowers/plans/alpha-oversize.md", None, 20_000,
                alpha_ctx, "default", "manual", config=config, layout=layout, clock=clock,
            )
        ),
        _expect_not_found(
            lambda: engine.get(
                beta_root_id, "docs/superpowers/plans/beta-ok.md", None, 20_000,
                alpha_ctx, "default", "manual", config=config, layout=layout, clock=clock,
            )
        ),
        _expect_not_found(
            lambda: engine.get(
                "approved-memory", "excluded-doc.md", None, 20_000,
                alpha_ctx, "default", "manual", config=config, layout=layout, clock=clock,
            )
        ),
        _expect_not_found(
            lambda: engine.get(
                "approved-memory", "excluded-oversize.md", None, 20_000,
                alpha_ctx, "default", "manual", config=config, layout=layout, clock=clock,
            )
        ),
        _expect_not_found(
            lambda: engine.get(
                "approved-memory", "does-not-exist.md", None, 20_000,
                alpha_ctx, "default", "manual", config=config, layout=layout, clock=clock,
            )
        ),
    ]
    assert set(errors) == {(NOT_FOUND, "document not found")}


def _unit_config(
    tmp_path: Path,
    *,
    roots=(),
    scan_roots=(),
    document_overrides=None,
    claude_slug_aliases=None,
):
    from agent_context.config.loader import _parse_policies, load_yaml_strict
    from agent_context.config.models import AppConfig, LocalConfig, Overrides, WakeSettings

    policies = _parse_policies(load_yaml_strict(SHIPPED_CONFIG / "source-policies.yaml"))
    return AppConfig(
        policies=policies,
        overrides=Overrides(
            documents=document_overrides or {},
            claude_slug_aliases=claude_slug_aliases or {},
        ),
        local=LocalConfig(
            roots=tuple(roots),
            scan_roots=tuple(scan_roots),
            discovered_sources=(),
            wake=WakeSettings(),
            state_dir=tmp_path / "state",
            db_path=tmp_path / "state" / "index.db",
        ),
    )


def _seed_integrity_db(tmp_path: Path):
    import sqlite3
    from agent_context.store import schema

    conn = sqlite3.connect(":memory:")
    schema.create_schema(conn)
    return conn


def test_summarize_ingest_integrity_claude_slug_alias_documents_and_repos_fallback(tmp_path: Path, gitutil):
    from agent_context.config.models import ScanRoot, SourceRoot
    from agent_context.ownership.slug import claude_slug
    from agent_context.query import IngestIntegrity, QueryStatus
    from agent_context.query.integrity import EMPTY_INGEST_INTEGRITY, summarize_ingest_integrity

    assert QueryStatus is not None  # exported via agent_context.query
    scan_dir = tmp_path / "scan"
    scan_dir_2 = tmp_path / "scan-dup"
    scan_dir.mkdir()
    scan_dir_2.mkdir()
    repo_main = scan_dir / "repo-main"
    gitutil.init_repo(repo_main)
    repo_dup_a = scan_dir / "dup-a"

    alias_slug = claude_slug((tmp_path / "alias-proj").resolve())
    doc_ok_slug = claude_slug((tmp_path / "doc-ok-proj").resolve())
    doc_conflict_slug = claude_slug((tmp_path / "doc-conflict-proj").resolve())
    repo_fallback_slug = claude_slug(repo_main.resolve())

    repo_main_info = git_info(repo_main)
    assert repo_main_info is not None
    pid_alpha = project_id_for_identity(identity_for_git_info(repo_main_info))
    pid_beta = "repo-local:0000000000000002"
    pid_gamma = "repo-local:0000000000000003"
    pid_delta = "repo-local:0000000000000004"

    config = _unit_config(
        tmp_path,
        roots=[
            SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude"),
            SourceRoot("codex-sum", "codex_rollout_summaries", tmp_path / "codex"),
        ],
        scan_roots=[
            ScanRoot("scan-1", scan_dir, 3, ()),
            ScanRoot("scan-2", scan_dir_2, 3, ()),
        ],
        claude_slug_aliases={alias_slug: pid_alpha},
    )
    conn = _seed_integrity_db(tmp_path)
    try:
        assert (
            summarize_ingest_integrity(
                conn, config=config, project_context=ProjectContext.NONE, scope="default", mode="auto"
            )
            == EMPTY_INGEST_INTEGRITY
        )

        conn.executemany(
            "INSERT INTO source_roots (source_root_id, kind) VALUES (?, ?)",
            [
                ("claude-auto", "claude_auto_memory"),
                ("codex-sum", "codex_rollout_summaries"),
            ],
        )
        conn.executemany(
            "INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, 't', 't')",
            [
                (pid_alpha, str(repo_main / ".git"), "scan-1", "repo-main", "ok"),
                (pid_beta, str(scan_dir / "beta/.git"), "scan-1", "beta", "ok"),
            ],
        )
        conn.executemany(
            "INSERT INTO documents (source_root_id, relative_path, source_kind, size, mtime_ns, content_hash, "
            "ingest_fingerprint, content_group_id, project_id, ownership_status, authority, lifecycle, scope, "
            "configured_retrieval_policy, effective_retrieval_policy, metadata_basis, indexed_at) "
            "VALUES (?, ?, 'claude_auto_memory', 10, 1, 'h', 'f', 'g', ?, ?, 'auto-memory', 'active', 'project', "
            "'auto-hint', 'auto-hint', '{}', 't')",
            [
                ("claude-auto", f"{doc_ok_slug}/memory/ok.md", pid_alpha, "resolved"),
                ("claude-auto", f"{doc_conflict_slug}/memory/c1.md", pid_alpha, "resolved"),
                ("claude-auto", f"{doc_conflict_slug}/memory/c2.md", None, "conflict"),
            ],
        )
        # No documents row for repo_fallback_slug -> falls back to repos table (pure string claude_slug, 0 disk I/O)
        conn.executemany(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES (?, ?, ?, 'err', 'fp', 't', 't')",
            [
                ("claude-auto", f"{alias_slug}/memory/a.md", "too_large"),
                ("claude-auto", f"{doc_ok_slug}/memory/b.md", "utf8_decode"),
                ("claude-auto", f"{doc_conflict_slug}/memory/c.md", "read_error"),
                ("claude-auto", f"{repo_fallback_slug}/memory/d.md", "parse_exception"),
                ("claude-auto", "no-slash.md", "read_error"),
                ("codex-sum", "rollout.md", "too_large"),
                ("unknown:repo:" + pid_alpha, "x.md", "too_large"),
            ],
        )

        # Ensure ambiguous repo fallback (2 repos matching same slug) fails closed.
        # Add an error whose slug matches dup-a vs another slug? Let's test via claude_slug(scan_dir / "dup-a")
        # and also ensure alpha sees alias + doc_ok + repo_fallback (3 errors) in auto mode.
        ctx_alpha = ProjectContext("project", frozenset({pid_alpha}), True)
        resp_alpha_auto = summarize_ingest_integrity(
            conn, config=config, project_context=ctx_alpha, scope="default", mode="auto"
        )
        assert resp_alpha_auto == IngestIntegrity(
            incomplete=True,
            count=3,
            by_kind={"parse_exception": 1, "too_large": 1, "utf8_decode": 1},
        )

        # Beta has no matching claude errors; codex-sum is fail-closed in default scope.
        ctx_beta = ProjectContext("project", frozenset({pid_beta}), True)
        assert (
            summarize_ingest_integrity(
                conn, config=config, project_context=ctx_beta, scope="default", mode="manual"
            )
            == EMPTY_INGEST_INTEGRITY
        )

        # scope="all" + mode="auto" includes all 5 claude_auto_memory (auto-hint) errors, excludes manual-only codex-sum
        assert summarize_ingest_integrity(
            conn, config=config, project_context=ProjectContext.NONE, scope="all", mode="auto"
        ) == IngestIntegrity(
            incomplete=True,
            count=5,
            by_kind={"parse_exception": 1, "read_error": 2, "too_large": 1, "utf8_decode": 1},
        )

        # scope="all" + mode="manual" includes codex-sum too (still skips unknown kind)
        assert summarize_ingest_integrity(
            conn, config=config, project_context=ProjectContext.NONE, scope="all", mode="manual"
        ) == IngestIntegrity(
            incomplete=True,
            count=6,
            by_kind={"parse_exception": 1, "read_error": 2, "too_large": 2, "utf8_decode": 1},
        )

        # source_kinds filter restricts to codex_rollout_summaries only
        assert summarize_ingest_integrity(
            conn,
            config=config,
            project_context=ProjectContext.NONE,
            scope="all",
            mode="manual",
            source_kinds=frozenset({"codex_rollout_summaries"}),
        ) == IngestIntegrity(incomplete=True, count=1, by_kind={"too_large": 1})

        # Ambiguity in repos fallback: two distinct repo_identities producing the same slug fail closed
        dup_slug = claude_slug(repo_dup_a)
        assert dup_slug == claude_slug(scan_dir_2 / "a")
        conn.executemany(
            "INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, 'ok', 't', 't')",
            [
                (pid_gamma, "/other1/.git", "scan-1", "dup-a"),
                (pid_delta, "/other2/.git", "scan-2", "a"),
            ],
        )
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES ('claude-auto', ?, 'read_error', 'err', 'fp', 't', 't')",
            (f"{dup_slug}/memory/dup.md",),
        )
        # Gamma cannot see the ambiguous dup_slug error (fail-closed invisible)
        ctx_gamma = ProjectContext("project", frozenset({pid_gamma}), True)
        assert (
            summarize_ingest_integrity(
                conn, config=config, project_context=ctx_gamma, scope="default", mode="auto"
            )
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()


def test_summarize_ingest_integrity_mode_and_override_filtering(tmp_path: Path):
    from agent_context.config.models import DocumentOverride, SourceRoot
    from agent_context.metadata.enums import RetrievalPolicy, Scope
    from agent_context.query.integrity import IngestIntegrity, summarize_ingest_integrity

    pid_alpha = "repo-local:aaaaaaaaaaaaaaaa"
    config = _unit_config(
        tmp_path,
        roots=[
            SourceRoot("approved", "approved_memory", tmp_path / "approved"),
            SourceRoot("review", "review_memory", tmp_path / "review"),
        ],
        document_overrides={
            ("approved", "demoted-manual.md"): DocumentOverride(
                source_root_id="approved",
                relative_path="demoted-manual.md",
                authority=None,
                lifecycle=None,
                scope=None,
                retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
            ),
            ("approved", "excluded.md"): DocumentOverride(
                source_root_id="approved",
                relative_path="excluded.md",
                authority=None,
                lifecycle=None,
                scope=None,
                retrieval_policy=RetrievalPolicy.EXCLUDED,
            ),
            ("review", "promoted-project.md"): DocumentOverride(
                source_root_id="review",
                relative_path="promoted-project.md",
                authority=None,
                lifecycle=None,
                scope=Scope.PROJECT,
                retrieval_policy=RetrievalPolicy.AUTO_BODY,
            ),
        },
    )
    conn = _seed_integrity_db(tmp_path)
    try:
        # Leave source_roots empty to verify fallback to config.local.roots + ':repo:' prefix
        conn.executemany(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES (?, ?, ?, 'err', 'fp', 't', 't')",
            [
                ("approved", "global.md", "too_large"),
                ("approved", "demoted-manual.md", "utf8_decode"),
                ("approved", "excluded.md", "read_error"),
                ("review", "manual.md", "parse_exception"),
                ("review", "promoted-project.md", "too_large"),
                (f"superpowers_docs:repo:{pid_alpha}", "docs/superpowers/plans/p.md", "read_error"),
            ],
        )

        # mode="auto", scope="default": only approved/global.md (promoted-project.md is static project-scoped -> fail-closed)
        assert summarize_ingest_integrity(
            conn, config=config, project_context=ProjectContext("project", frozenset({pid_alpha}), True),
            scope="default", mode="auto",
        ) == IngestIntegrity(incomplete=True, count=1, by_kind={"too_large": 1})

        # mode="manual", scope="default": global.md + demoted-manual.md + review/manual.md + superpowers_docs(alpha)
        assert summarize_ingest_integrity(
            conn, config=config, project_context=ProjectContext("project", frozenset({pid_alpha}), True),
            scope="default", mode="manual",
        ) == IngestIntegrity(
            incomplete=True,
            count=4,
            by_kind={"parse_exception": 1, "read_error": 1, "too_large": 1, "utf8_decode": 1},
        )

        # mode="auto", scope="all": global.md + promoted-project.md (excluded.md never counted)
        assert summarize_ingest_integrity(
            conn, config=config, project_context=ProjectContext.NONE, scope="all", mode="auto",
        ) == IngestIntegrity(incomplete=True, count=2, by_kind={"too_large": 2})
    finally:
        conn.close()


def test_claude_slug_alias_never_overrides_conflicting_evidence_with_or_without_indexed_docs(
    tmp_path: Path,
):
    from agent_context.config.models import ScanRoot, SourceRoot
    from agent_context.ownership.resolver import directory_project_id
    from agent_context.ownership.slug import claude_slug
    from agent_context.query.integrity import (
        EMPTY_INGEST_INTEGRITY,
        IngestIntegrity,
        summarize_ingest_integrity,
    )

    pid_alpha = "repo-local:1111111111111111"
    pid_beta = "repo-local:2222222222222222"
    ctx_alpha = ProjectContext("project", frozenset({pid_alpha}), True)
    ctx_beta = ProjectContext("project", frozenset({pid_beta}), True)

    def _insert_doc(conn, slug: str, name: str, pid: str | None, status: str) -> None:
        conn.execute(
            "INSERT INTO documents (source_root_id, relative_path, source_kind, size, mtime_ns, content_hash, "
            "ingest_fingerprint, content_group_id, project_id, ownership_status, authority, lifecycle, scope, "
            "configured_retrieval_policy, effective_retrieval_policy, metadata_basis, indexed_at) "
            "VALUES ('claude-auto', ?, 'claude_auto_memory', 10, 1, 'h', 'f', 'g', ?, ?, 'auto-memory', "
            "'active', 'project', 'auto-hint', 'auto-hint', '{}', 't')",
            (f"{slug}/memory/{name}", pid, status),
        )

    def _insert_error(conn, slug: str, name: str = "err.md", kind: str = "too_large") -> None:
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES ('claude-auto', ?, ?, 'err', 'fp', 't', 't')",
            (f"{slug}/memory/{name}", kind),
        )

    def _setup_db(tmp_dir: Path):
        conn = _seed_integrity_db(tmp_dir)
        conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('claude-auto', 'claude_auto_memory')")
        return conn

    # 1. Codex review repro: documents already has ownership_status='conflict' for slug, alias points to pid_alpha
    s1_slug = claude_slug((tmp_path / "s1").resolve())
    cfg1 = _unit_config(
        tmp_path / "c1",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        claude_slug_aliases={s1_slug: pid_alpha},
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_doc(conn, s1_slug, "c1.md", None, "conflict")
        _insert_error(conn, s1_slug, "err.md", "too_large")
        assert (
            summarize_ingest_integrity(conn, config=cfg1, project_context=ctx_alpha, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # 2. Indexed document resolved to pid_beta disagrees with alias pointing to pid_alpha
    s2_slug = claude_slug((tmp_path / "s2").resolve())
    cfg2 = _unit_config(
        tmp_path / "c2",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        claude_slug_aliases={s2_slug: pid_alpha},
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_doc(conn, s2_slug, "ok.md", pid_beta, "resolved")
        _insert_error(conn, s2_slug, "err.md", "too_large")
        assert (
            summarize_ingest_integrity(conn, config=cfg2, project_context=ctx_alpha, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
        assert (
            summarize_ingest_integrity(conn, config=cfg2, project_context=ctx_beta, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # 3. No indexed docs + real non-Git dir on disk disagrees with alias (cf. test_resolver.py:87)
    scan3 = tmp_path / "scan3"
    asurada = scan3 / "asurada"
    asurada.mkdir(parents=True)
    asurada_resolved = asurada.resolve()
    s3_slug = claude_slug(asurada_resolved)
    asurada_pid = directory_project_id(asurada_resolved)
    assert asurada_pid != pid_alpha
    cfg3 = _unit_config(
        tmp_path / "c3",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        scan_roots=[ScanRoot("scan-3", scan3, 3, ())],
        claude_slug_aliases={s3_slug: pid_alpha},
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_error(conn, s3_slug, "err.md", "too_large")
        assert (
            summarize_ingest_integrity(conn, config=cfg3, project_context=ctx_alpha, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
        ctx_asurada = ProjectContext("project", frozenset({asurada_pid}), True)
        assert (
            summarize_ingest_integrity(conn, config=cfg3, project_context=ctx_asurada, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # 4. No indexed docs + two disk dirs (a_b, a-b) collide on slug, even when alias matches one of them (cf. test_resolver.py:102)
    scan4 = tmp_path / "scan4"
    dir_a = scan4 / "a_b"
    dir_b = scan4 / "a-b"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    shared_slug = claude_slug(dir_a.resolve())
    assert shared_slug == claude_slug(dir_b.resolve())
    pid_dir_a = directory_project_id(dir_a.resolve())
    pid_dir_b = directory_project_id(dir_b.resolve())
    cfg4 = _unit_config(
        tmp_path / "c4",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        scan_roots=[ScanRoot("scan-4", scan4, 3, ())],
        claude_slug_aliases={shared_slug: pid_dir_a},
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_error(conn, shared_slug, "err.md", "too_large")
        assert (
            summarize_ingest_integrity(
                conn,
                config=cfg4,
                project_context=ProjectContext("project", frozenset({pid_dir_a}), True),
                scope="default",
                mode="auto",
            )
            == EMPTY_INGEST_INTEGRITY
        )
        assert (
            summarize_ingest_integrity(
                conn,
                config=cfg4,
                project_context=ProjectContext("project", frozenset({pid_dir_b}), True),
                scope="default",
                mode="auto",
            )
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # 5. No indexed docs + DB repos row points to pid_beta while alias points to pid_alpha (plus git_error fail-closed)
    scan5 = tmp_path / "scan5"
    scan5.mkdir()
    s5_slug = claude_slug((scan5 / "repo-beta").resolve())
    s5_err_slug = claude_slug((scan5 / "repo-err").resolve())
    cfg5 = _unit_config(
        tmp_path / "c5",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        scan_roots=[ScanRoot("scan-5", scan5, 3, ())],
        claude_slug_aliases={s5_slug: pid_alpha, s5_err_slug: pid_alpha},
    )
    conn = _setup_db(tmp_path)
    try:
        conn.executemany(
            "INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen) "
            "VALUES (?, ?, 'scan-5', ?, ?, 't', 't')",
            [
                (pid_beta, str(scan5 / "repo-beta/.git"), "repo-beta", "ok"),
                ("repo-local:err", str(scan5 / "repo-err"), "repo-err", "git_error"),
            ],
        )
        _insert_error(conn, s5_slug, "err1.md", "too_large")
        _insert_error(conn, s5_err_slug, "err2.md", "read_error")
        assert (
            summarize_ingest_integrity(conn, config=cfg5, project_context=ctx_alpha, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
        assert (
            summarize_ingest_integrity(conn, config=cfg5, project_context=ctx_beta, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # 6. No indexed docs + missing scan_root causes slug_index.errors -> fail-closed even with alias
    missing_scan = tmp_path / "missing-scan-root"
    s6_slug = claude_slug((tmp_path / "s6-proj").resolve())
    cfg6 = _unit_config(
        tmp_path / "c6",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        scan_roots=[ScanRoot("scan-missing", missing_scan, 3, ())],
        claude_slug_aliases={s6_slug: pid_alpha},
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_error(conn, s6_slug, "err.md", "too_large")
        assert (
            summarize_ingest_integrity(conn, config=cfg6, project_context=ctx_alpha, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()

    # Positive controls (no indexed docs, real scan_root without conflicts):
    # (a) alias-only -> visible to alias target only
    # (b) alias + unique matching directory agree -> visible to that project only
    scan_pos = tmp_path / "scan-pos"
    agreed_dir = scan_pos / "agreed-proj"
    agreed_dir.mkdir(parents=True)
    agreed_resolved = agreed_dir.resolve()
    agreed_slug = claude_slug(agreed_resolved)
    agreed_pid = directory_project_id(agreed_resolved)
    alias_only_slug = claude_slug((tmp_path / "moved-away").resolve())
    cfg_pos = _unit_config(
        tmp_path / "cpos",
        roots=[SourceRoot("claude-auto", "claude_auto_memory", tmp_path / "claude")],
        scan_roots=[ScanRoot("scan-pos", scan_pos, 3, ())],
        claude_slug_aliases={
            alias_only_slug: pid_alpha,
            agreed_slug: agreed_pid,
        },
    )
    conn = _setup_db(tmp_path)
    try:
        _insert_error(conn, alias_only_slug, "only.md", "too_large")
        _insert_error(conn, agreed_slug, "agreed.md", "utf8_decode")

        assert summarize_ingest_integrity(
            conn, config=cfg_pos, project_context=ctx_alpha, scope="default", mode="auto"
        ) == IngestIntegrity(incomplete=True, count=1, by_kind={"too_large": 1})

        ctx_agreed = ProjectContext("project", frozenset({agreed_pid}), True)
        assert summarize_ingest_integrity(
            conn, config=cfg_pos, project_context=ctx_agreed, scope="default", mode="auto"
        ) == IngestIntegrity(incomplete=True, count=1, by_kind={"utf8_decode": 1})

        assert (
            summarize_ingest_integrity(conn, config=cfg_pos, project_context=ctx_beta, scope="default", mode="auto")
            == EMPTY_INGEST_INTEGRITY
        )
    finally:
        conn.close()
