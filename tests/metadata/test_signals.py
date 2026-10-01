from agent_context.metadata.frontmatter import split_frontmatter
from agent_context.metadata.signals import (
    STALE_MARKER,
    atx_headings,
    checkbox_progress_v1,
    explicit_stale_marker_v1,
    lifecycle_words_v1,
)


def test_atx_headings_normalizes_hashes_and_whitespace():
    body = "#   Title One\n\n## Title Two\n\n###### Title Six ######\n"
    headings = atx_headings(body, body_start_line=1)
    assert headings == [
        (1, "Title One"),
        (3, "Title Two"),
        (5, "Title Six"),
    ]


def test_atx_headings_skips_code_fences():
    body = "# Real Heading\n\n```\n# Not A Heading\n```\n\n## Also Real\n"
    headings = atx_headings(body, body_start_line=10)
    assert headings == [(10, "Real Heading"), (16, "Also Real")]


def test_explicit_stale_marker_matches_frontmatter_description():
    text = f"---\ndescription: {STALE_MARKER} old note\n---\nBody.\n"
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    assert signal.signal == "explicit_stale_marker"
    assert signal.rule_version == "v1"
    assert signal.effect == "policy"
    assert signal.evidence is not None
    assert signal.evidence.matched_text == STALE_MARKER
    assert signal.evidence.start_line == 2


def test_explicit_stale_marker_matches_multiline_description():
    text = (
        "---\n"
        "description: |\n"
        f"  first line\n"
        f"  {STALE_MARKER} second line\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    # Evidence reuses field_line_span()'s span: the key line ("description: |") through the
    # value's last line. PyYAML's compose() does not give the value node's start_mark a
    # different line than the key node's for a block literal scalar (the "|" is the node's
    # syntactic start), so there is no clean way to exclude the key line without fragile
    # raw-text line searching; the full field span is simpler, still correct context, and
    # matches field_line_span's own tested semantics.
    assert signal.evidence.start_line == 2
    assert signal.evidence.end_line == 4


def test_explicit_stale_marker_matches_heading():
    text = f"---\nname: x\n---\nIntro.\n\n## {STALE_MARKER} Old Section\n"
    fm = split_frontmatter(text)
    signal = explicit_stale_marker_v1(fm)
    assert signal is not None
    assert signal.evidence.start_line == 6


def test_explicit_stale_marker_ignores_body_paragraph():
    text = f"---\nname: x\n---\nThis paragraph mentions {STALE_MARKER} but is not a heading.\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_explicit_stale_marker_ignores_marker_inside_code_fence_heading():
    text = f"---\nname: x\n---\n```\n# {STALE_MARKER}\n```\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_explicit_stale_marker_absent_returns_none():
    text = "---\nname: x\ndescription: still valid\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert explicit_stale_marker_v1(fm) is None


def test_checkbox_progress_counts_checked_and_total():
    body = "- [x] done one\n- [ ] todo one\n- [X] done two\n"
    signal = checkbox_progress_v1(body)
    assert signal is not None
    assert signal.value == "2/3"
    assert signal.effect == "rank"
    assert signal.rule_version == "v1"


def test_checkbox_progress_returns_none_without_checkboxes():
    assert checkbox_progress_v1("just a plain paragraph\n") is None


def test_lifecycle_words_detects_chinese_completion_word():
    signal = lifecycle_words_v1("這個功能已完成，可以關閉。\n")
    assert signal is not None
    assert signal.value == "已完成"
    assert signal.effect == "quality"


def test_lifecycle_words_detects_deprecated():
    signal = lifecycle_words_v1("This approach is deprecated now.\n")
    assert signal is not None
    assert signal.value == "deprecated"


def test_lifecycle_words_returns_none_when_absent():
    assert lifecycle_words_v1("still an active plan\n") is None


def test_crlf_file_produces_same_heading_and_stale_marker_result_as_lf_file():
    lf_text = f"---\nname: x\n---\n## {STALE_MARKER} Old Section\n\nBody.\n"
    crlf_text = lf_text.replace("\n", "\r\n")
    fm_lf = split_frontmatter(lf_text)
    fm_crlf = split_frontmatter(crlf_text)

    headings_lf = atx_headings(fm_lf.body, fm_lf.body_start_line)
    headings_crlf = atx_headings(fm_crlf.body, fm_crlf.body_start_line)
    assert headings_crlf == headings_lf

    signal_lf = explicit_stale_marker_v1(fm_lf)
    signal_crlf = explicit_stale_marker_v1(fm_crlf)
    assert signal_crlf == signal_lf
