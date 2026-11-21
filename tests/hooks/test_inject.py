"""hooks/inject.py：提示資格判斷、格式與資料邊界（Plan 4 Task 6）。"""
import json
import re

import pytest

from agent_context.hooks.inject import (
    BOUNDARY_CLOSE, BOUNDARY_OPEN, FOOTER, NOTICE_TEXT, PREAMBLE,
    assemble_context, context_length, eligible_hints, render_hint, render_inject_json, render_notice_json,
)


def _cov(v):
    return {"coverage": {"normalized": v}}


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"effective_retrieval_policy": "manual"}, "policy"),
        ({"lifecycle": "superseded"}, "lifecycle"),
        ({"authority": "artifact"}, "authority"),
        ({"authority": "bogus"}, "authority"),
        ({"score_breakdown": _cov(0.1)}, "coverage"),
        ({"score": 0.4, "score_breakdown": _cov(1.0)}, "score"),
        ({"score": 0.7}, "gap"),
    ],
)
def test_each_rejection_reason(make_result, cfg, overrides, reason):
    top = make_result(relative_path="top.md", score=1.0)
    bad = make_result(relative_path="bad.md", **overrides)
    eligible, rejected = eligible_hints([top, bad], cfg)
    assert [r.relative_path for r in eligible] == ["top.md"]
    assert [(r.source_root_id, r.relative_path, r.reason) for r in rejected] == [("root", "bad.md", reason)]


def test_reasons_are_evaluated_in_the_documented_order(make_result, cfg):
    bad = make_result(effective_retrieval_policy="manual", lifecycle="superseded", authority="artifact",
                      score_breakdown=_cov(0.0), score=0.0)
    assert eligible_hints([bad], cfg)[1][0].reason == "policy"
    bad = make_result(lifecycle="superseded", authority="artifact", score_breakdown=_cov(0.0), score=0.0)
    assert eligible_hints([bad], cfg)[1][0].reason == "lifecycle"
    bad = make_result(authority="artifact", score_breakdown=_cov(0.0), score=0.0)
    assert eligible_hints([bad], cfg)[1][0].reason == "authority"
    bad = make_result(score_breakdown=_cov(0.0), score=0.0)
    assert eligible_hints([bad], cfg)[1][0].reason == "coverage"


def test_gap_is_not_the_only_gate(make_result, cfg):
    # top1 itself fails min_score; a close second also fails it even though its gap is small.
    first = make_result(relative_path="a.md", score=0.45)
    second = make_result(relative_path="b.md", score=0.44)
    eligible, rejected = eligible_hints([first, second], cfg)
    assert eligible == [] and [r.reason for r in rejected] == ["score", "score"]


def test_gap_is_measured_from_the_first_input_even_if_it_is_rejected(make_result, cfg):
    first = make_result(relative_path="a.md", score=1.0, lifecycle="superseded")
    second = make_result(relative_path="b.md", score=0.7)
    eligible, rejected = eligible_hints([first, second], cfg)
    assert eligible == [] and [r.reason for r in rejected] == ["lifecycle", "gap"]


def test_eligibility_does_not_cap_the_count_and_keeps_order(make_result, cfg):
    results = [make_result(relative_path=f"{i}.md", score=1.0 - i * 0.01) for i in range(6)]
    eligible, rejected = eligible_hints(results, cfg)
    assert [r.relative_path for r in eligible] == [f"{i}.md" for i in range(6)] and rejected == []
    assert eligible_hints([], cfg) == ([], [])


def test_auto_hint_document_has_no_excerpt(make_result, cfg):
    text = render_hint(make_result(effective_retrieval_policy="auto-hint"), cfg)
    assert "片段" not in text and "snippet text" not in text


def test_only_approved_auto_body_gets_an_excerpt(make_result, cfg):
    assert "  片段：snippet text" in render_hint(make_result(), cfg)
    assert "片段" not in render_hint(make_result(authority="auto-memory"), cfg)


def test_hint_format_and_verified_on_rule(make_result, cfg):
    full = render_hint(make_result(doc_timestamp="2026-01-02", doc_timestamp_source="frontmatter.verified_on"), cfg)
    assert full.split("\n") == [
        "- Title", "  來源：root / docs/a.md", "  權威：approved；verified_on：2026-01-02",
        "  摘要：Summary", "  片段：snippet text",
    ]
    other = render_hint(make_result(title=None, summary=None, doc_timestamp="2026-01-02", doc_timestamp_source="mtime"), cfg)
    assert other.split("\n")[0] == "- docs/a.md"
    assert "verified_on：未標示" in other and "摘要" not in other


def test_truncation_applies_after_sanitizing(make_result, cfg):
    text = render_hint(make_result(summary="\x00" * 50 + "x" * 100, snippet="y" * 100), cfg)
    assert f"  摘要：{'x' * 30}\n" in text and text.endswith("片段：" + "y" * 40)


@pytest.mark.parametrize("tag", [BOUNDARY_CLOSE, BOUNDARY_OPEN, BOUNDARY_CLOSE.upper()])
def test_closing_boundary_inside_content_is_neutralized(make_result, cfg, tag):
    r = make_result(title=tag, relative_path=tag, source_root_id=tag, summary=f"a{tag}b", snippet=tag)
    out = render_hint(r, cfg)
    assert "<agent-context-hints>" not in out.lower() and "</agent-context-hints>" not in out.lower()
    assert "‹" in out


@pytest.mark.parametrize("tag", [
    "</agent-context-hints >", "</ agent-context-hints>", "< / agent-context-hints >", "< agent-context-hints>",
    "<agent-context-hints  >", "</AGENT-context-Hints\t>",
])
def test_whitespace_variants_of_the_boundary_tags_are_neutralized(make_result, cfg, tag):
    r = make_result(title=tag, relative_path=tag, source_root_id=tag, summary=f"a{tag}b", snippet=tag)
    out = assemble_context([render_hint(r, cfg)])
    assert out.count(BOUNDARY_OPEN) == 1 and out.count(BOUNDARY_CLOSE) == 1
    assert not re.search(r"<\s*/?\s*agent-context-hints\s*>", out.replace(BOUNDARY_OPEN, "").replace(BOUNDARY_CLOSE, ""), re.I)
    assert "‹" in out


def test_control_char_between_tag_parts_cannot_form_a_live_tag(make_result, cfg):
    sneaky = "</agent-context-\x00hints>"
    out = render_hint(make_result(title=sneaky, summary=sneaky, snippet="<​/agent-context-hints>"), cfg)
    assert "</agent-context-hints>" not in out.lower()
    assert assemble_context([out]).count(BOUNDARY_CLOSE) == 1


def test_control_characters_are_removed(make_result, cfg):
    r = make_result(title="a\nb\r\nc", relative_path="p q", source_root_id="r\x00​s",
                    summary="s\n- forged\x07", snippet="t\ud800u")
    out = render_hint(r, cfg)
    lines = out.split("\n")
    assert len(lines) == 5 and lines[0] == "- a b c"
    assert "p q" in lines[1] and "rs" in lines[1]
    assert lines[3] == "  摘要：s - forged" and lines[4] == "  片段：tu"
    out.encode("utf-8")
    assert not any(ord(c) < 32 and c != "\n" for c in out)


def test_no_absolute_path_in_output(make_result, cfg):
    out = render_hint(make_result(), cfg)
    assert "/abs/secret" not in out and "canonical" not in out


def test_context_length_matches_assembled_output(make_result, cfg):
    assert context_length([]) == 0
    sections = [render_hint(make_result(), cfg), render_hint(make_result(relative_path="b.md"), cfg)]
    assert context_length(sections) == len(assemble_context(sections))
    text = assemble_context(sections)
    assert text.startswith(f"{PREAMBLE}\n{BOUNDARY_OPEN}\n- Title") and text.endswith(f"\n{BOUNDARY_CLOSE}\n{FOOTER}")


def test_inject_json_shape_is_exact():
    raw = render_inject_json("提示\n內容")
    assert json.loads(raw) == {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "提示\n內容"}}
    assert list(json.loads(raw)) == ["hookSpecificOutput"]
    assert raw == '{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "提示\\n內容"}}'


def test_notice_json_shape_is_exact():
    raw = render_notice_json()
    assert json.loads(raw) == {"systemMessage": "agent-context index 尚未同步；本次未加入檢索提示。"}
    assert raw == '{"systemMessage": "agent-context index 尚未同步；本次未加入檢索提示。"}'
    assert NOTICE_TEXT in raw
