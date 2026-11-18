import hashlib

from hypothesis import given
from hypothesis import strategies as st

from agent_context.query.parser import parse_query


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
