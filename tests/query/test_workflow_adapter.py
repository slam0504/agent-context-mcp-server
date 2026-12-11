"""Unit and integration tests for ``agent_context.workflow_adapter.adapter`` (M4)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from agent_context.query.errors import DEADLINE_EXCEEDED, QueryError
from agent_context.runtime import pending
from agent_context.store import sync
from tests.query.conftest import SHIPPED_CONFIG, _doc
from agent_context.workflow_adapter import adapter
from agent_context.workflow_adapter.contract import (
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    EXIT_PARSE_ERROR,
    EXIT_RESOURCE_UNAVAILABLE,
    EXIT_USAGE_ERROR,
    EXIT_VERIFICATION_FAILED,
    HIT_FIELDS,
    PLANNER_EXCLUDE_REASONS,
)


def _assert_no_canonical_path_key(obj: object) -> None:
    if isinstance(obj, dict):
        assert "canonical_path" not in obj
        for value in obj.values():
            _assert_no_canonical_path_key(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_canonical_path_key(item)


def test_mask_paths_masks_absolute_unicode_spaces_file_uri_and_preserves_relative() -> None:
    # Relative paths (ASCII, CJK, punctuation, combining accents) and http(s) URLs are preserved.
    rel_only = "kept approved-memory/global-style.md, 筆記/章節.md and notes/中文/章節.md at https://example.com/a/b"
    assert adapter.mask_paths(rel_only) == rel_only
    for rel in (
        "筆記/章節.md",
        "notes/中文/章節.md",
        "筆記（草稿）/章節.md",
        "notes/draft)/chapter.md",
        "notes/draft(/chapter.md",
        "notes/cafe\u0301/chapter.md",
    ):
        assert adapter.mask_paths(rel) == rel
        _, ok_body, _ = adapter._ok_response("explorer", {"hits": [{"relative_path": rel}]})
        assert ok_body["payload"]["hits"][0]["relative_path"] == rel

    # Fail-closed masking for ASCII, Unicode, spaces, stop-words, commas, apostrophes,
    # double-slash, colon-prefixed, and file: URIs.
    for raw, expected in (
        ("/Users/example/secret/file.yaml", "<path>"),
        ("/不存在/私密報告.md", "<path>"),
        ("/Users/example/My Docs/private.md", "<path>"),
        ("/Users/example/My Private Docs/private.md", "<path>"),
        ("/Users/example/Research and Development/private.md", "<path>"),
        ("/Users/example/My Private File.md", "<path>"),
        ("Read /Users/example/My Private File.md before proceeding", "Read <path>"),
        ("Read /Users/example/My Private File before proceeding", "Read <path>"),
        ("Read /Users/example/Private, Secret.md before proceeding", "Read <path>"),
        ("Read /Users/example/O'Brien/private.md before proceeding", "Read <path>"),
        ("Read,/Users/example/Private, Secret.md before proceeding", "Read,<path>"),
        ("Read;/Users/example/secret.md", "Read;<path>"),
        ("Read file:///Users/example/My Private File before proceeding", "Read <path>"),
        ("file:///Users/example/My Docs/private.md", "<path>"),
        ("//Users/example/private.md", "<path>"),
        ("path:/Users/example/private.md", "path:<path>"),
        ("https://example.com/a/b", "https://example.com/a/b"),
        ("https://example.com/a;/b", "https://example.com/a;/b"),
        ("http://example.com/a,/b", "http://example.com/a,/b"),
        ("https://example.com/a; /Users/example/secret.md", "https://example.com/a; <path>"),
    ):
        assert adapter.mask_paths(raw) == expected

    # Explorer with config_dir containing stop-word "and" must not leak directory name.
    code_rd, body_rd, err_rd = adapter.run_explorer(
        "audit", config_dir=Path("/Users/example/Research and Development")
    )
    assert code_rd == EXIT_CONFIG_ERROR
    assert err_rd is not None and "and Development" not in err_rd
    assert "and Development" not in json.dumps(body_rd)

    # Builder invalid ref with file:/... or //Users/example/... must not leak path in payload or stderr.
    for bad in ("file:/Users/example/../private.md", "//Users/example/private.md"):
        code_b, body_b, err_b = adapter.run_builder([bad])
        assert code_b == EXIT_USAGE_ERROR
        assert err_b is not None and "/Users/example" not in err_b and "private.md" not in err_b
        assert "/Users/example" not in json.dumps(body_b)
        assert "private.md" not in json.dumps(body_b)


def test_extract_citations_requires_id_slash_path_and_dedupes() -> None:
    text = (
        "[ac:invalid] [ac:/abs.md] [other:root/a.md] "
        "[ac:root/b.md] [ac:root/b.md] [ac:root/a.md]"
    )
    assert adapter.extract_citations(text) == ["root/b.md", "root/a.md"]


def _with_ranker(indexed_project):
    ranker_dst = indexed_project.config_dir / "ranker.yaml"
    if not ranker_dst.exists():
        shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ranker_dst)
    return indexed_project


def test_explorer_hits_and_no_hits_and_allowlist(indexed_project, clock) -> None:
    _with_ranker(indexed_project)
    code, body, err = adapter.run_explorer(
        "reviewable commits",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code == EXIT_OK
    assert err is None
    assert body["role"] == "explorer"
    assert body["ok"] is True
    assert body["payload"]["result"] == "HITS"
    assert body["payload"]["warnings"] == []
    assert body["payload"]["hits"]
    _assert_no_canonical_path_key(body)
    for hit in body["payload"]["hits"]:
        assert set(hit.keys()) == set(HIT_FIELDS)

    code_empty, body_empty, err_empty = adapter.run_explorer(
        "zzzz_nonexistent_token_999",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_empty == EXIT_OK
    assert err_empty is None
    assert body_empty["payload"]["result"] == "NO_HITS"
    assert body_empty["payload"]["hits"] == []


def test_explorer_stale_index_warns_and_returns_exit_0(indexed_project, clock) -> None:
    _with_ranker(indexed_project)
    # Write a real pending dirty marker so freshness reports stale without mutating DB.
    path = indexed_project.approved_dir / "global-style.md"
    pending.write_marker(
        indexed_project.layout,
        pending.new_marker(path.resolve(), reason="test", tool=None, clock=clock),
    )

    code, body, err = adapter.run_explorer(
        "reviewable commits",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code == EXIT_OK
    assert err is None
    assert body["payload"]["index"]["stale"] is True
    assert "INDEX_STALE" in body["payload"]["warnings"]


def test_planner_splits_constraints_and_all_exclude_reasons(indexed_project, clock) -> None:
    _with_ranker(indexed_project)
    # Active approved doc -> constraint; superseded approved doc -> excluded(superseded).
    code, body, err = adapter.run_planner(
        "deployment procedure",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code == EXIT_OK
    assert err is None
    assert body["role"] == "planner"
    constraint_paths = {h["relative_path"] for h in body["payload"]["constraints"]}
    excluded_by_path = {h["relative_path"]: h["reason"] for h in body["payload"]["excluded"]}
    assert "deploy-active.md" in constraint_paths
    assert excluded_by_path.get("deploy-old.md") == "superseded"

    # Auto-memory hit -> excluded(not_approved).
    code_auto, body_auto, _ = adapter.run_planner(
        "blue green rollout",
        project=indexed_project.project_ids["alpha"],
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_auto == EXIT_OK
    assert any(h["reason"] == "not_approved" for h in body_auto["payload"]["excluded"])

    # Direct unit verification of all 4 planner exclusion reasons (including policy_excluded
    # and lifecycle_inactive, since excluded docs are filtered out by query CTE).
    assert adapter._planner_exclude_reason(
        {"authority": "approved", "lifecycle": "active", "effective_retrieval_policy": "auto-body"}
    ) is None
    assert adapter._planner_exclude_reason(
        {"authority": "approved", "lifecycle": "superseded", "effective_retrieval_policy": "manual-only"}
    ) == "superseded"
    assert adapter._planner_exclude_reason(
        {"authority": "approved", "lifecycle": "active", "effective_retrieval_policy": "excluded"}
    ) == "policy_excluded"
    assert adapter._planner_exclude_reason(
        {"authority": "auto-memory", "lifecycle": "active", "effective_retrieval_policy": "auto-hint"}
    ) == "not_approved"
    assert adapter._planner_exclude_reason(
        {"authority": "approved", "lifecycle": "unknown", "effective_retrieval_policy": "auto-body"}
    ) == "lifecycle_inactive"
    assert set(PLANNER_EXCLUDE_REASONS) == {
        "superseded",
        "not_approved",
        "lifecycle_inactive",
        "policy_excluded",
    }


def test_planner_regression_approved_memory_without_status_and_status_approved(indexed_project, clock) -> None:
    _with_ranker(indexed_project)
    # Write an approved_memory document with explicit `status: approved` and one with `status: review`, then reconcile.
    (indexed_project.approved_dir / "approved-status.md").write_text(
        _doc("approved-status", "Approved status release gate must pass before merge.\n", status="approved"),
        encoding="utf-8",
    )
    (indexed_project.approved_dir / "review-status.md").write_text(
        _doc("review-status", "Pending review release gate draft awaiting signoff.\n", status="review"),
        encoding="utf-8",
    )
    result = sync.reconcile(indexed_project.config)
    assert result.outcome == "succeeded", result

    # 1. approved_memory without status (`global-style.md`) enters `constraints`.
    code_no_status, body_no_status, err_no_status = adapter.run_planner(
        "reviewable commits",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_no_status == EXIT_OK
    assert err_no_status is None
    no_status_constraints = {h["relative_path"]: h for h in body_no_status["payload"]["constraints"]}
    assert "global-style.md" in no_status_constraints
    assert no_status_constraints["global-style.md"]["authority"] == "approved"
    assert no_status_constraints["global-style.md"]["lifecycle"] == "active"

    # 2. approved_memory with `status: approved` (`approved-status.md`) enters `constraints`;
    #    `status: review` (`review-status.md`) enters `excluded` with `lifecycle_inactive`.
    code_approved, body_approved, err_approved = adapter.run_planner(
        "release gate",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_approved == EXIT_OK
    assert err_approved is None
    approved_constraints = {h["relative_path"]: h for h in body_approved["payload"]["constraints"]}
    approved_excluded = {h["relative_path"]: h["reason"] for h in body_approved["payload"]["excluded"]}
    assert "approved-status.md" in approved_constraints
    assert approved_constraints["approved-status.md"]["authority"] == "approved"
    assert approved_constraints["approved-status.md"]["lifecycle"] == "active"
    assert "review-status.md" not in approved_constraints
    assert approved_excluded.get("review-status.md") == "lifecycle_inactive"

    # 3. excluded-note.md (policy_excluded) never enters `constraints`.
    code_excl, body_excl, err_excl = adapter.run_planner(
        "Leaked scratch text",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_excl == EXIT_OK
    assert err_excl is None
    assert "excluded-note.md" not in {h["relative_path"] for h in body_excl["payload"]["constraints"]}


def test_builder_pass_not_found_superseded_not_representative_and_invalid_ref(
    indexed_project, clock
) -> None:
    # 1. Pass + deduplication
    code, body, err = adapter.run_builder(
        ["approved-memory/deploy-active.md", "approved-memory/deploy-active.md"],
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code == EXIT_OK
    assert err is None
    assert body["ok"] is True
    assert len(body["payload"]["checked"]) == 1
    assert body["payload"]["failures"] == []

    # 2. Mixed failures: DOC_NOT_FOUND + DOC_SUPERSEDED + DOC_NOT_REPRESENTATIVE
    code_fail, body_fail, err_fail = adapter.run_builder(
        [
            "approved-memory/missing.md",
            "approved-memory/deploy-old.md",
            "a-mirror/identical.md",
        ],
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_fail == EXIT_VERIFICATION_FAILED
    assert body_fail["ok"] is False
    assert err_fail is not None
    failure_codes = [item["code"] for item in body_fail["payload"]["failures"]]
    assert failure_codes == ["DOC_NOT_FOUND", "DOC_SUPERSEDED", "DOC_NOT_REPRESENTATIVE"]

    # 3. Invalid document ref format -> USAGE_ERROR (64)
    for bad_ref in ("no-slash", "/abs/path.md", "root/../escape.md", "root/", "/"):
        code_bad, body_bad, err_bad = adapter.run_builder(
            [bad_ref],
            config_dir=indexed_project.config_dir,
            local_config=indexed_project.local_config,
            clock=clock,
        )
        assert code_bad == EXIT_USAGE_ERROR
        assert body_bad["ok"] is False
        assert err_bad is not None and err_bad.startswith("USAGE_ERROR:")

    # 4. Empty docs -> USAGE_ERROR (64)
    code_empty, _, _ = adapter.run_builder(
        [],
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_empty == EXIT_USAGE_ERROR


def test_auditor_no_citations_mixed_citations_missing_and_non_utf8(
    indexed_project, clock, tmp_path: Path
) -> None:
    # 1. No citations -> exit 0 with NO_CITATIONS
    plain = tmp_path / "plain.md"
    plain.write_text("# Report\nNo citations here.\n", encoding="utf-8")
    code, body, err = adapter.run_auditor(
        plain,
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code == EXIT_OK
    assert err is None
    assert body["role"] == "auditor"
    assert body["payload"]["citations"] == []
    assert "NO_CITATIONS" in body["payload"]["warnings"]

    # 2. Mixed valid + duplicate + superseded -> dedupe preserving order, exit 1
    mixed = tmp_path / "mixed.md"
    mixed.write_text(
        "Refs: [ac:approved-memory/deploy-active.md] and [ac:approved-memory/deploy-old.md] "
        "and duplicate [ac:approved-memory/deploy-active.md].\n",
        encoding="utf-8",
    )
    code_m, body_m, err_m = adapter.run_auditor(
        mixed,
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_m == EXIT_VERIFICATION_FAILED
    assert err_m is not None and err_m.startswith("DOC_SUPERSEDED:")
    assert body_m["payload"]["citations"] == [
        "approved-memory/deploy-active.md",
        "approved-memory/deploy-old.md",
    ]
    assert len(body_m["payload"]["checked"]) == 1
    assert [f["code"] for f in body_m["payload"]["failures"]] == ["DOC_SUPERSEDED"]

    # 3. Missing report (ASCII and Unicode) -> SOURCE_UNAVAILABLE (2) and path masked
    missing_report = tmp_path / "does-not-exist.md"
    code_miss, body_miss, err_miss = adapter.run_auditor(
        missing_report,
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_miss == EXIT_RESOURCE_UNAVAILABLE
    assert err_miss is not None and err_miss.startswith("SOURCE_UNAVAILABLE:")
    assert str(tmp_path) not in err_miss
    assert str(tmp_path) not in json.dumps(body_miss)

    code_uni, body_uni, err_uni = adapter.run_auditor(
        "/不存在/私密報告.md",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_uni == EXIT_RESOURCE_UNAVAILABLE
    assert err_uni is not None and "/不存在" not in err_uni and "私密報告.md" not in err_uni
    assert "/不存在" not in json.dumps(body_uni, ensure_ascii=False)

    # 4. Non-UTF-8 report -> CORPUS_PARSE_ERROR (3)
    bad_utf8 = tmp_path / "binary.md"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x80")
    code_u, body_u, err_u = adapter.run_auditor(
        bad_utf8,
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_u == EXIT_PARSE_ERROR
    assert err_u is not None and err_u.startswith("CORPUS_PARSE_ERROR:")
    assert body_u["ok"] is False


def test_system_errors_index_unavailable_config_error_and_conflicting_args(
    indexed_project, clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_ranker(indexed_project)
    # 1. Missing local config -> CONFIG_ERROR (4) with zero absolute path leak
    missing_cfg = tmp_path / "no-such-local.yaml"
    code_cfg, body_cfg, err_cfg = adapter.run_explorer(
        "reviewable commits",
        config_dir=indexed_project.config_dir,
        local_config=missing_cfg,
        clock=clock,
    )
    assert code_cfg == EXIT_CONFIG_ERROR
    assert err_cfg is not None and err_cfg.startswith("CONFIG_ERROR:")
    assert str(tmp_path) not in err_cfg
    assert str(tmp_path) not in json.dumps(body_cfg)

    # 2. Conflicting cwd + project -> USAGE_ERROR (64)
    code_conf, body_conf, err_conf = adapter.run_explorer(
        "reviewable commits",
        cwd=str(indexed_project.repo_dirs["alpha"]),
        project=indexed_project.project_ids["alpha"],
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_conf == EXIT_USAGE_ERROR
    assert err_conf is not None and err_conf.startswith("USAGE_ERROR:")
    assert body_conf["ok"] is False

    # 3. index_unavailable (remove DB) -> exit 2
    indexed_project.config.local.db_path.unlink()
    code_unavail, body_unavail, err_unavail = adapter.run_explorer(
        "global",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_unavail == EXIT_RESOURCE_UNAVAILABLE
    assert err_unavail is not None and err_unavail.startswith("INDEX_UNAVAILABLE:")
    assert body_unavail["ok"] is False

    # 4. deadline_exceeded -> exit 2
    def _raise_deadline(*args, **kwargs):
        raise QueryError(DEADLINE_EXCEEDED, "query exceeded deadline")

    monkeypatch.setattr(adapter, "search", _raise_deadline)
    code_dl, body_dl, err_dl = adapter.run_explorer(
        "global",
        config_dir=indexed_project.config_dir,
        local_config=indexed_project.local_config,
        clock=clock,
    )
    assert code_dl == EXIT_RESOURCE_UNAVAILABLE
    assert err_dl is not None and err_dl.startswith("DEADLINE_EXCEEDED:")
    assert body_dl["ok"] is False
