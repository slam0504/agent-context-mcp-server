import hashlib
import json
import os
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from agent_context.query.parser import (
    MAX_COVERAGE_GRAMS,
    MAX_FRAGMENTS,
    MAX_QUERY_CHARS,
    PARSER_VERSION,
    parse_query,
)
from agent_context.query.ranker import NORMALIZATION, load_ranker_config, ranker_version

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "case": case_id,
        "test": test_id,
        "mode": mode,
        "detail": detail,
    }
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_cjk_three_chars_is_one_fts_phrase():
    q = parse_query("資料同步", "manual")
    assert q.fts_match == '"資料同步"' and q.like_patterns == ()


def test_cjk_two_chars_uses_like_only_in_manual():
    assert parse_query("資料", "manual").like_patterns == ("%資料%",)
    assert parse_query("資料", "auto").like_patterns == ()
    assert parse_query("資料", "auto").fts_match is None


def test_short_ascii_is_skipped_in_both_modes():
    for mode in ("auto", "manual"):
        q = parse_query("Go CI", mode)
        assert q.fts_match is None and q.like_patterns == ()
        assert all(f.route == "skipped" for f in q.fragments)


def test_fragments_are_ored_but_each_keeps_phrase_order():
    assert parse_query("sync 資料同步", "manual").fts_match == '"sync" OR "資料同步"'


def test_fts_operators_and_quotes_are_not_syntax():
    q = parse_query('a" OR "b NEAR(x) ab*c ^head', "manual")
    assert "NEAR(" not in (q.fts_match or "") and "*" not in (q.fts_match or "")
    assert q.fts_match == '"NEAR" OR "head"'  # "OR" is a 2-char word → skipped


def test_like_pattern_escapes_wildcards():
    assert parse_query("_%", "manual").like_patterns == ()   # "_" is a 1-char word → skipped
    assert parse_query("資%料", "manual").like_patterns == ("%資%", "%料%")  # split, each 1 char


def test_long_prompt_sampling_is_stable_and_spread():
    words = [hashlib.sha1(str(i).encode()).hexdigest()[:8] for i in range(40)]
    a, b = parse_query(" ".join(words), "manual"), parse_query(" ".join(words), "manual")
    assert a.coverage_grams == b.coverage_grams
    assert len(a.fragments) == 16 and len(a.coverage_grams) == 64
    # round 0 takes the first trigram of every kept fragment, in fragment order
    firsts = tuple(dict.fromkeys(w[:3] for w in words[:16]))  # duplicates are skipped
    assert a.coverage_grams[:len(firsts)] == firsts
    assert words[15][:3] in a.coverage_grams  # the last kept fragment is represented


def test_whitespace_controls_separate_but_other_controls_are_removed():
    for text in ("a\nb", "a\tb"):
        assert [f.text for f in parse_query(text, "manual").fragments] == ["a", "b"]
    q = parse_query("a\u200bb", "manual")  # zero-width space is Cf, not whitespace
    assert [f.text for f in q.fragments] == ["ab"]


def test_lone_surrogates_are_dropped_without_raising():
    for mode in ("auto", "manual"):
        q = parse_query("\ud800abc\udfffdef", mode)
        q.normalized.encode("utf-8")
        assert q.normalized == "abcdef"


def test_truncation_flag_and_bound():
    long = parse_query("x" * 1500, "manual")
    assert long.truncated is True and len(long.normalized) <= 1000
    short = parse_query("x" * 10, "manual")
    assert short.truncated is False and short.normalized == "x" * 10


@given(st.text())
def test_any_unicode_never_raises_and_is_bounded(text):
    for mode in ("auto", "manual"):
        q = parse_query(text, mode)
        assert len(q.normalized) <= 1000 and len(q.fragments) <= 16
        assert len(q.coverage_grams) <= 64
        q.normalized.encode("utf-8")  # no lone surrogate survives


def test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version():
    record_data_source(
        "ACTR_S01_1",
        "tests.query.test_parser::test_ACTR_S01_1_skips_short_ascii_before_fragment_cap_and_bumps_parser_version",
        "fake",
        "direct parse_query and ranker_version pure function evaluation",
    )
    short_tokens = "aa ab ac ad ae af ag ah ai aj ak al am an ao ap"
    query_text = f"{short_tokens} memory"
    for mode in ("manual", "auto"):
        q = parse_query(query_text, mode)
        # AC-ASSERT: ACTR_S01_1 16 leading skipped short ASCII tokens do not evict searchable token memory and PARSER_VERSION is p2
        assert "memory" in (q.fts_match or "")
        assert getattr(q, "fragments_truncated", None) is False

    assert PARSER_VERSION == "p2"
    cfg = load_ranker_config(REPO_CONFIG)
    expected_payload = {
        "weights": dict(cfg.weights),
        "bm25_like_only_neutral": cfg.bm25_like_only_neutral,
        "recency_neutral": cfg.recency_neutral,
        "recency_half_life_days": cfg.recency_half_life_days,
        "candidate_pool": cfg.candidate_pool,
        "manual_deadline_ms": cfg.manual_deadline_ms,
        "parser": "p2",
        "normalization": NORMALIZATION,
    }
    expected_canonical = json.dumps(expected_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    expected_version = "r1-" + hashlib.sha256(expected_canonical.encode("utf-8")).hexdigest()[:12]
    actual_version = ranker_version(cfg)
    assert actual_version != "r1-4c571dba4046"
    assert actual_version == expected_version


def test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags():
    record_data_source(
        "ACTR_S01_2",
        "tests.query.test_parser::test_ACTR_S01_2_searchable_cap_char_cap_and_all_skipped_flags",
        "fake",
        "synthetic boundary inputs for MAX_FRAGMENTS, MAX_QUERY_CHARS, and all-skipped queries",
    )
    words = [f"term{i:02d}" for i in range(20)]
    q_many = parse_query(" ".join(words), "manual")
    # AC-ASSERT: ACTR_S01_2 fragments_truncated, truncated, searchable_count, and parser cap constants match boundary spec
    assert q_many.truncated is False
    assert getattr(q_many, "fragments_truncated", None) is True
    assert getattr(q_many, "searchable_count", None) == 16
    assert [f.text for f in q_many.fragments if f.route != "skipped"] == words[:16]

    q_long = parse_query("x" * 1500, "manual")
    assert q_long.truncated is True
    assert len(q_long.normalized) <= 1000

    for mode in ("manual", "auto"):
        q_short = parse_query("Go CI", mode)
        assert q_short.fts_match is None
        assert q_short.like_patterns == ()
        assert getattr(q_short, "fragments_truncated", None) is False
        assert getattr(q_short, "searchable_count", None) == 0

    assert MAX_QUERY_CHARS == 1000
    assert MAX_FRAGMENTS == 16
    assert MAX_COVERAGE_GRAMS == 64


@given(
    st.text(),
    st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=2), min_size=0, max_size=25),
    st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=3, max_size=8), min_size=0, max_size=25),
)
def test_searchable_fragments_never_evicted_by_skipped_tokens(text, short_tokens, long_tokens):
    expected = list(dict.fromkeys(long_tokens))
    combined = " ".join([*short_tokens, *long_tokens])
    for mode in ("auto", "manual"):
        q_any = parse_query(text, mode)
        assert 0 <= q_any.searchable_count <= MAX_FRAGMENTS
        assert len(q_any.fragments) <= MAX_FRAGMENTS
        assert len([f for f in q_any.fragments if f.route != "skipped"]) == q_any.searchable_count

        q_prefixed = parse_query(combined, mode)
        assert 0 <= q_prefixed.searchable_count <= MAX_FRAGMENTS
        assert len(q_prefixed.fragments) <= MAX_FRAGMENTS
        assert [f.text for f in q_prefixed.fragments if f.route != "skipped"] == expected[:MAX_FRAGMENTS]
        assert q_prefixed.fragments_truncated is (len(expected) > MAX_FRAGMENTS)
