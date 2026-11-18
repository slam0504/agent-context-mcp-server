from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_context.config.loader import ConfigError
from agent_context.query.ranker import Candidate, load_ranker_config, ranker_version, score_documents

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"
NOW = datetime(2026, 11, 17, tzinfo=UTC)
NOW_ISO = NOW.isoformat()


def write_ranker_yaml(tmp_path, *, recency=0.2, authority=0.9, weights=None, extra="", drop=(), half_life="90"):
    if weights is None:
        weights = (
            f"{{bm25: 1.0, coverage: 1.0, authority: {authority}, current_project: 0.3, "
            f"weak_signal: 0.4, recency: {recency}, checkbox_progress: 0.0}}"
        )
    lines = {
        "weights": weights,
        "bm25_like_only_neutral": "0.5",
        "recency_neutral": "0.5",
        "recency_half_life_days": half_life,
        "candidate_pool": "200",
        "manual_deadline_ms": "1000",
    }
    body = "".join(f"{k}: {v}\n" for k, v in lines.items() if k not in drop) + extra
    (tmp_path / "ranker.yaml").write_text(body, encoding="utf-8")


def cand(path, *, pk=1, root="r1", bm25=-1.0, text="t", authority="approved", lifecycle="active",
         project=None, ts=NOW_ISO, signals=()):
    return Candidate(pk, root, path, bm25, text, authority, lifecycle, project, ts, signals)


def base():
    return dict(coverage_grams=(), project_ids=frozenset(), now=NOW, cfg=load_ranker_config(REPO_CONFIG))


def test_lower_bm25_raw_ranks_higher():
    s = score_documents([cand("a", bm25=-9.0), cand("b", bm25=-1.0)], **base())
    assert [x.candidate.relative_path for x in s] == ["a", "b"]
    assert s[0].breakdown["bm25"].normalized == 1.0 and s[1].breakdown["bm25"].normalized == 0.0


def test_like_only_candidate_gets_neutral_bm25():
    s = score_documents([cand("a", bm25=None)], **base())
    assert s[0].breakdown["bm25"].raw is None and s[0].breakdown["bm25"].normalized == 0.5


def test_missing_timestamp_gets_neutral_recency():
    assert score_documents([cand("a", ts=None)], **base())[0].breakdown["recency"].normalized == 0.5


def test_unparseable_timestamp_gets_neutral_and_future_gets_one():
    assert score_documents([cand("a", ts="garbage")], **base())[0].breakdown["recency"].normalized == 0.5
    assert score_documents([cand("a", ts="2099-01-01T00:00:00+00:00")], **base())[0].breakdown["recency"].normalized == 1.0


def test_recency_halves_at_half_life():
    s = score_documents([cand("a", ts="2026-08-19T00:00:00+00:00")], **base())  # 90 days before NOW
    assert s[0].breakdown["recency"].normalized == pytest.approx(0.5)


def test_recency_cannot_overturn_one_authority_level():
    old_approved = cand("a", authority="approved", ts="2000-01-01T00:00:00+00:00")
    new_auto = cand("b", authority="auto-memory", ts=NOW_ISO)
    assert [x.candidate.relative_path for x in score_documents([old_approved, new_auto], **base())] == ["a", "b"]


def test_config_rejects_recency_weight_that_overpowers_authority(tmp_path):
    write_ranker_yaml(tmp_path, recency=0.3, authority=0.9)
    with pytest.raises(ConfigError):
        load_ranker_config(tmp_path)


def test_config_accepts_valid_file(tmp_path):
    write_ranker_yaml(tmp_path)
    assert load_ranker_config(tmp_path).weights["authority"] == 0.9


def test_config_rejects_unknown_top_level_key(tmp_path):
    write_ranker_yaml(tmp_path, extra="bogus: 1\n")
    with pytest.raises(ConfigError, match="unknown key"):
        load_ranker_config(tmp_path)


def test_config_rejects_unknown_weight_key(tmp_path):
    write_ranker_yaml(tmp_path, weights="{bm25: 1, coverage: 1, authority: 0.9, current_project: 0.3, weak_signal: 0.4, recency: 0.2, checkbox_progress: 0, extra: 1}")
    with pytest.raises(ConfigError, match="unknown key"):
        load_ranker_config(tmp_path)


def test_config_rejects_missing_top_level_key(tmp_path):
    write_ranker_yaml(tmp_path, drop=("candidate_pool",))
    with pytest.raises(ConfigError, match="candidate_pool"):
        load_ranker_config(tmp_path)


def test_config_rejects_missing_weight(tmp_path):
    write_ranker_yaml(tmp_path, weights="{bm25: 1, coverage: 1, authority: 0.9, current_project: 0.3, weak_signal: 0.4, recency: 0.2}")
    with pytest.raises(ConfigError, match="checkbox_progress"):
        load_ranker_config(tmp_path)


def test_config_rejects_negative_weight(tmp_path):
    write_ranker_yaml(tmp_path, weights="{bm25: 1, coverage: 1, authority: 0.9, current_project: 0.3, weak_signal: -0.4, recency: 0.2, checkbox_progress: 0}")
    with pytest.raises(ConfigError, match="weak_signal"):
        load_ranker_config(tmp_path)


def test_config_rejects_non_numeric_weight_and_setting(tmp_path):
    write_ranker_yaml(tmp_path, weights="{bm25: high, coverage: 1, authority: 0.9, current_project: 0.3, weak_signal: 0.4, recency: 0.2, checkbox_progress: 0}")
    with pytest.raises(ConfigError, match="bm25"):
        load_ranker_config(tmp_path)
    write_ranker_yaml(tmp_path, half_life="soon")
    with pytest.raises(ConfigError, match="recency_half_life_days"):
        load_ranker_config(tmp_path)


def test_config_rejects_nonzero_checkbox_progress_weight(tmp_path):
    write_ranker_yaml(tmp_path, weights="{bm25: 1, coverage: 1, authority: 0.9, current_project: 0.3, weak_signal: 0.4, recency: 0.2, checkbox_progress: 0.1}")
    with pytest.raises(ConfigError, match="checkbox_progress"):
        load_ranker_config(tmp_path)


@pytest.mark.parametrize("key", ["bm25_like_only_neutral", "recency_neutral"])
@pytest.mark.parametrize("value", ["1.5", "-0.1"])
def test_config_bounds_neutral_values_to_unit_interval(tmp_path, key, value):
    write_ranker_yaml(tmp_path, extra="")
    p = tmp_path / "ranker.yaml"
    p.write_text(p.read_text().replace(f"{key}: 0.5", f"{key}: {value}"), encoding="utf-8")
    with pytest.raises(ConfigError, match=key):
        load_ranker_config(tmp_path)


def test_equal_bm25_raw_normalizes_to_one():
    s = score_documents([cand("a", bm25=-3.0), cand("b", bm25=-3.0), cand("c", bm25=-3.0)], **base())
    assert [x.breakdown["bm25"].normalized for x in s] == [1.0, 1.0, 1.0]


def test_superseded_ranks_below_active_with_identical_text():
    s = score_documents([cand("old", lifecycle="superseded"), cand("new", lifecycle="active")], **base())
    assert s[0].candidate.relative_path == "new"


def test_weak_signal_breakdown_weight_is_negative_so_product_is_contribution():
    s = score_documents([cand("a", lifecycle="superseded"), cand("b", lifecycle="completed")], **base())
    f = {x.candidate.relative_path: x.breakdown["weak_signal"] for x in s}
    assert f["a"].normalized == 1.0 and f["a"].weight == -0.4
    assert f["b"].normalized == 0.5 and f["b"].weight == -0.4
    for x in s:
        assert x.score == pytest.approx(sum(ft.normalized * ft.weight for ft in x.breakdown.values()))


def test_ties_break_by_authority_then_root_then_path():
    s = score_documents([cand("b", root="r2"), cand("a", root="r2"), cand("z", root="r1")], **base())
    assert [(x.candidate.source_root_id, x.candidate.relative_path) for x in s] == [("r1", "z"), ("r2", "a"), ("r2", "b")]


def test_document_score_is_its_best_chunk():
    s = score_documents([cand("a", pk=1, bm25=-1.0), cand("a", pk=2, bm25=-9.0)], **base())
    assert len(s) == 1 and s[0].candidate.chunk_pk == 2


def test_coverage_and_current_project_features():
    kw = base() | {"coverage_grams": ("foo", "bar"), "project_ids": frozenset({"p1"})}
    s = score_documents([cand("a", text="FOO only", project="p1")], **kw)
    assert s[0].breakdown["coverage"].normalized == 0.5
    assert s[0].breakdown["current_project"].normalized == 1.0


def test_checkbox_progress_is_recorded_but_never_scored():
    with_sig = score_documents([cand("a", signals=(("checkbox_progress", "3/4"),))], **base())[0]
    without = score_documents([cand("a")], **base())[0]
    assert with_sig.breakdown["checkbox_progress"].raw == "3/4"
    assert with_sig.breakdown["checkbox_progress"].weight == 0.0
    assert with_sig.score == without.score


def test_ranker_version_changes_with_any_setting():
    cfg = load_ranker_config(REPO_CONFIG)
    assert ranker_version(cfg) != ranker_version(replace(cfg, candidate_pool=201))
    assert ranker_version(cfg) == ranker_version(load_ranker_config(REPO_CONFIG))
    assert ranker_version(cfg).startswith("r1-")
