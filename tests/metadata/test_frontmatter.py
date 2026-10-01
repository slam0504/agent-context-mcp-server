import datetime

from agent_context.metadata.frontmatter import (
    Frontmatter,
    field_line_span,
    normalize_text,
    split_frontmatter,
)


def test_normalize_text_strips_bom():
    assert normalize_text("﻿hello") == "hello"


def test_normalize_text_converts_crlf_and_cr_to_lf():
    assert normalize_text("a\r\nb\rc\n") == "a\nb\nc\n"


def test_no_frontmatter_when_first_line_is_not_dashes():
    text = "# Just a heading\n\nbody text\n"
    fm = split_frontmatter(text)
    assert fm.present is False
    assert fm.data == {}
    assert fm.start_line == 0
    assert fm.body == text
    assert fm.body_start_line == 1


def test_no_frontmatter_when_opening_dashes_never_close():
    text = "---\nname: x\nno closing delimiter\n"
    fm = split_frontmatter(text)
    assert fm.present is False
    assert fm.body == text


def test_simple_frontmatter_is_parsed():
    text = "---\nname: feedback_example\ndescription: short\n---\nBody line one.\n"
    fm = split_frontmatter(text)
    assert fm.present is True
    assert fm.data == {"name": "feedback_example", "description": "short"}
    assert fm.start_line == 2
    assert fm.body == "Body line one.\n"
    assert fm.body_start_line == 5
    assert fm.issues == ()


def test_crlf_file_produces_same_metadata_and_line_numbers_as_lf_file():
    lf_text = "---\nname: x\ndescription: one\n---\nBody.\n"
    crlf_text = lf_text.replace("\n", "\r\n")
    fm_lf = split_frontmatter(lf_text)
    fm_crlf = split_frontmatter(crlf_text)
    assert fm_crlf.data == fm_lf.data
    assert fm_crlf.start_line == fm_lf.start_line
    assert fm_crlf.body_start_line == fm_lf.body_start_line
    assert fm_crlf.body == fm_lf.body


def test_bom_prefixed_file_is_parsed_like_plain_file():
    plain = "---\nname: x\n---\nBody.\n"
    bom = "﻿" + plain
    assert split_frontmatter(bom) == split_frontmatter(plain)


def test_verified_on_date_is_parsed_as_date_not_string():
    text = "---\nverified_on: 2026-10-01\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data["verified_on"] == datetime.date(2026, 10, 1)


def test_multiline_folded_description_is_fully_captured():
    text = (
        "---\n"
        "description: >-\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert fm.data["description"] == "line one line two"


def test_multiline_literal_description_preserves_newlines():
    text = (
        "---\n"
        "description: |\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert fm.data["description"] == "line one\nline two\n"


def test_duplicate_top_level_key_is_reported_and_data_is_empty():
    text = "---\nname: a\nname: b\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "duplicate_key"
    assert fm.issues[0].field == "name"


def test_non_mapping_frontmatter_is_type_error():
    text = "---\n- a\n- b\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "type_error"


def test_invalid_yaml_syntax_is_yaml_parse_error():
    text = "---\nname: [unclosed\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert fm.data == {}
    assert len(fm.issues) == 1
    assert fm.issues[0].kind == "yaml_parse_error"


def test_empty_file_has_no_frontmatter():
    fm = split_frontmatter("")
    assert fm.present is False
    assert fm.body == ""
    assert fm.body_start_line == 1


def test_frontmatter_only_file_has_empty_body():
    text = "---\nname: x\n---\n"
    fm = split_frontmatter(text)
    assert fm.present is True
    assert fm.body == ""


def test_field_line_span_for_single_line_field():
    text = "---\nname: x\ndescription: one line\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") == (3, 3)


def test_field_line_span_for_multiline_field():
    text = (
        "---\n"
        "name: x\n"
        "description: |\n"
        "  line one\n"
        "  line two\n"
        "---\n"
        "Body.\n"
    )
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") == (3, 5)


def test_field_line_span_missing_key_returns_none():
    text = "---\nname: x\n---\nBody.\n"
    fm = split_frontmatter(text)
    assert field_line_span(fm, "description") is None


def test_field_line_span_without_frontmatter_returns_none():
    fm = split_frontmatter("no frontmatter here\n")
    assert field_line_span(fm, "description") is None
