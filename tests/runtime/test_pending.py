import hashlib
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from agent_context.runtime.pending import (
    Claimed,
    ClaimedMarker,
    ClaimedRequest,
    FullSyncVerdict,
    MergedRequest,
    PathMarker,
    Request,
    UnknownProcessing,
    apply_dispositions,
    claim,
    create_request,
    decide,
    marker_key,
    merge_claimed,
    new_marker,
    new_request_id,
    new_run_id,
    pending_summary,
    recover_orphans,
    synthesize_full_sync,
    write_marker,
)
from agent_context.runtime import pending as pending_module
from agent_context.runtime import statefiles
from agent_context.runtime.statefiles import StateLayout, parse_utc

ID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}")


def _marker(layout, clock, name="a.md", *, reason="post_tool_use"):
    marker = new_marker(Path("/work") / name, reason=reason, tool="Write", clock=clock)
    write_marker(layout, marker)
    return marker


def _request(layout, clock, *, operation="reconcile", scope="all", sources=(), reasons=("session_start",)):
    return create_request(layout, operation=operation, scope=scope, sources=sources, reasons=reasons, clock=clock)


def _raw_marker(layout, key, content=b"{not json"):
    path = layout.dirty_dir / f"{key}.json"
    path.write_bytes(content)
    return path


def _raw_request(layout, clock, content=b": : not yaml ["):
    path = layout.requests_pending_dir / f"{new_request_id(clock)}.yaml"
    path.write_bytes(content)
    return path


def _claim(layout, clock, **overrides):
    arguments = dict(
        claim_requests=True, full_scope=True, sources=None, allow_rebuild=True, claim_markers=True, unknown=(),
    )
    arguments.update(overrides)
    return claim(layout, new_run_id(clock), **arguments)


def _names(directory):
    return sorted(p.name for p in directory.iterdir())


def test_marker_key_is_the_sha256_of_the_canonical_path():
    path = Path("/work/專案/a.md")
    assert marker_key(path) == hashlib.sha256(str(path).encode("utf-8")).hexdigest()


def test_write_marker_uses_the_key_as_file_name_and_overwrites_the_same_key(layout, clock):
    first = _marker(layout, clock, reason="first")
    clock.advance(5)
    second = _marker(layout, clock, reason="second")
    assert first.key == second.key
    assert _names(layout.dirty_dir) == [f"{first.key}.json"]
    claimed = _claim(layout, clock)
    assert [m.marker.reason for m in claimed.markers] == ["second"]
    assert claimed.markers[0].marker == second


def test_write_marker_rejects_a_key_that_does_not_belong_to_the_path_or_a_relative_path(layout, clock):
    marker = new_marker(Path("/work/a.md"), reason="r", tool=None, clock=clock)
    with pytest.raises(ValueError):
        write_marker(layout, marker.__class__(marker_key(Path("/work/b.md")), marker.path, "r", None, marker.created_at))
    relative = Path("rel.md")
    with pytest.raises(ValueError):
        write_marker(layout, marker.__class__(marker_key(relative), relative, "r", None, marker.created_at))
    assert _names(layout.dirty_dir) == []


def test_create_request_publishes_a_yaml_file_named_after_its_id(layout, clock):
    request = _request(layout, clock, scope="sources", sources=("b", "a", "a"), reasons=("z", "a", "a"))
    assert ID_PATTERN.fullmatch(request.request_id)
    assert _names(layout.requests_pending_dir) == [f"{request.request_id}.yaml"]
    payload = yaml.safe_load((layout.requests_pending_dir / f"{request.request_id}.yaml").read_text(encoding="utf-8"))
    assert payload == {
        "operation": "reconcile", "scope": "sources", "sources": ["a", "b"], "reasons": ["a", "z"],
        "created_at": "2026-10-08T00:00:00+00:00",
    }
    assert request.sources == ("a", "b") and request.reasons == ("a", "z")


@pytest.mark.parametrize(
    ("operation", "scope", "sources"),
    [("rebuild", "sources", ("a",)), ("reconcile", "sources", ()), ("reconcile", "all", ("a",))],
)
def test_create_request_rejects_inconsistent_scope(layout, clock, operation, scope, sources):
    with pytest.raises(ValueError):
        _request(layout, clock, operation=operation, scope=scope, sources=sources)
    assert _names(layout.requests_pending_dir) == []


@pytest.mark.parametrize(
    ("operation", "scope"), [("refresh", "all"), ("", "all"), (None, "all"), ("reconcile", "everything"), ("reconcile", None)],
)
def test_create_request_rejects_an_operation_or_scope_that_its_own_reader_would_call_corrupt(
    layout, clock, operation, scope,
):
    with pytest.raises(ValueError):
        _request(layout, clock, operation=operation, scope=scope)
    assert _names(layout.requests_pending_dir) == []


@pytest.mark.parametrize(
    ("sources", "reasons"),
    [(("",), ("r",)), (("a", ""), ("r",)), (("a",), ("",)), ((1,), ("r",)), (("a",), (None,)), (("a",), ("r", b"x"))],
)
def test_create_request_rejects_empty_or_non_string_items_that_its_own_reader_would_call_corrupt(
    layout, clock, sources, reasons,
):
    with pytest.raises(ValueError):
        _request(layout, clock, scope="sources", sources=sources, reasons=reasons)
    assert _names(layout.requests_pending_dir) == []


def test_create_request_rejects_an_empty_reason_with_scope_all(layout, clock):
    with pytest.raises(ValueError):
        _request(layout, clock, scope="all", sources=(), reasons=("",))
    assert _names(layout.requests_pending_dir) == []


def test_request_ids_stay_unique_even_when_the_clock_does_not_move(layout, clock):
    ids = {_request(layout, clock).request_id for _ in range(30)}
    assert len(ids) == 30
    assert len(_names(layout.requests_pending_dir)) == 30


def test_claim_moves_files_into_processing_under_the_run_id(layout, clock):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    claimed = _claim(layout, clock)
    assert _names(layout.dirty_dir) == [] and _names(layout.requests_pending_dir) == []
    assert [m.processing_path.name for m in claimed.markers] == [f"{claimed.run_id}--dirty--{marker.key}.json"]
    assert [r.processing_path.name for r in claimed.requests] == [f"{claimed.run_id}--request--{request.request_id}.yaml"]
    assert claimed.markers[0].marker == marker
    assert claimed.requests[0].request == request and claimed.requests[0].corrupt is False
    assert sorted(_names(layout.processing_dir)) == sorted(p.processing_path.name for p in (*claimed.markers, *claimed.requests))


def _populate_requests(layout, clock):
    return {
        "reconcile_a": _request(layout, clock, scope="sources", sources=("a",)),
        "reconcile_ab": _request(layout, clock, scope="sources", sources=("a", "b")),
        "reconcile_all": _request(layout, clock),
        "rebuild": _request(layout, clock, operation="rebuild"),
        "corrupt": None,
    }


def _claimed_ids(claimed):
    return {c.request.request_id for c in claimed.requests}


def test_partial_scope_claims_only_reconcile_requests_fully_covered_by_its_sources(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock, full_scope=False, sources=frozenset({"a"}), allow_rebuild=False, claim_markers=False)
    assert _claimed_ids(claimed) == {requests["reconcile_a"].request_id}
    left = set(_names(layout.requests_pending_dir))
    assert left == {f"{requests[k].request_id}.yaml" for k in ("reconcile_ab", "reconcile_all", "rebuild")} | {corrupt.name}


def test_full_scope_without_rebuild_leaves_rebuild_and_corrupt_requests_alone(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock, allow_rebuild=False)
    assert _claimed_ids(claimed) == {requests[k].request_id for k in ("reconcile_a", "reconcile_ab", "reconcile_all")}
    assert set(_names(layout.requests_pending_dir)) == {f"{requests['rebuild'].request_id}.yaml", corrupt.name}


def test_rebuild_claims_everything_and_turns_a_corrupt_request_into_a_rebuild(layout, clock):
    requests = _populate_requests(layout, clock)
    corrupt = _raw_request(layout, clock)
    claimed = _claim(layout, clock)
    assert len(claimed.requests) == 5
    by_id = {c.request.request_id: c for c in claimed.requests}
    corrupt_item = by_id[corrupt.stem]
    assert corrupt_item.corrupt is True
    assert (corrupt_item.request.operation, corrupt_item.request.scope, corrupt_item.request.reasons) == (
        "rebuild", "all", ("corrupt_request",),
    )
    assert all(not by_id[r.request_id].corrupt for r in requests.values() if r is not None)
    assert _names(layout.requests_pending_dir) == []


def test_claim_flags_gate_each_kind_independently(layout, clock):
    _marker(layout, clock)
    _request(layout, clock)
    only_requests = _claim(layout, clock, claim_markers=False)
    assert (len(only_requests.requests), len(only_requests.markers)) == (1, 0)
    assert len(_names(layout.dirty_dir)) == 1
    _request(layout, clock)
    only_markers = _claim(layout, clock, claim_requests=False)
    assert (len(only_markers.requests), len(only_markers.markers)) == (0, 1)
    assert len(_names(layout.requests_pending_dir)) == 1


def test_claim_ignores_files_that_do_not_follow_the_naming_protocol(layout, clock):
    (layout.dirty_dir / "notes.txt").write_text("x")
    (layout.requests_pending_dir / "stray.yaml").write_text("x")
    (layout.dirty_dir / f"{'g' * 64}.json").write_text("{}")
    claimed = _claim(layout, clock)
    assert (claimed.requests, claimed.markers) == ((), ())
    assert _names(layout.dirty_dir) == [f"{'g' * 64}.json", "notes.txt"]
    assert _names(layout.requests_pending_dir) == ["stray.yaml"]


def test_claimed_unknown_processing_files_are_only_taken_by_a_rebuild_capable_run(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.unknown == (UnknownProcessing(stray),)
    assert _claim(layout, clock, allow_rebuild=False, unknown=report.unknown).unknown == ()
    assert _claim(layout, clock, allow_rebuild=True, unknown=report.unknown).unknown == report.unknown
    assert stray.exists()


_REQUEST_FIELDS = ["operation", "scope", "sources", "reasons", "created_at"]


def _request_payload(**changes):
    payload = {
        "operation": "reconcile", "scope": "all", "sources": [], "reasons": ["r"], "created_at": "2026-10-08T00:00:00+00:00",
    }
    payload.update(changes)
    return payload


@pytest.mark.parametrize(
    "payload",
    [
        _request_payload(operation="sync"),
        _request_payload(scope="some"),
        _request_payload(operation="rebuild", scope="sources", sources=["a"]),
        _request_payload(scope="sources", sources=[]),
        _request_payload(scope="all", sources=["a"]),
        _request_payload(reasons="session_start"),
        _request_payload(sources=[1]),
        _request_payload(created_at="2026-10-08T00:00:00"),
        _request_payload(created_at=5),
    ],
)
def test_structurally_invalid_requests_are_corrupt_requests(layout, clock, payload):
    path = _raw_request(layout, clock, yaml.safe_dump(payload).encode("utf-8"))
    claimed = _claim(layout, clock)
    assert [c.corrupt for c in claimed.requests] == [True]
    assert claimed.requests[0].request.request_id == path.stem


def test_a_request_missing_a_field_or_not_a_mapping_is_a_corrupt_request(layout, clock):
    for content in (b"- a\n- b\n", b"just text", yaml.safe_dump({k: v for k, v in _request_payload().items() if k != "reasons"}).encode()):
        _raw_request(layout, clock, content)
    claimed = _claim(layout, clock)
    assert [c.corrupt for c in claimed.requests] == [True, True, True]


@pytest.mark.skipif(not hasattr(yaml, "CSafeLoader"), reason="libyaml is not available")
def test_request_parsing_uses_the_c_loader_semantics_for_a_raw_tab(layout, clock):
    """A raw tab after a colon is a scan error for the pure-Python loader but valid for libyaml;
    requests deliberately follow libyaml when it is present (see _YAML_LOADER)."""
    content = (
        "operation:\treconcile\nscope: all\nsources: []\nreasons: [session_start]\n"
        "created_at: '2026-10-08T00:00:00Z'\n"
    ).encode("utf-8")
    with pytest.raises(yaml.YAMLError):
        yaml.load(content, Loader=yaml.SafeLoader)
    path = _raw_request(layout, clock, content)

    claimed = _claim(layout, clock, full_scope=True)

    [item] = claimed.requests
    assert item.corrupt is False and item.request.request_id == path.stem
    assert (item.request.operation, item.request.scope, item.request.reasons) == ("reconcile", "all", ("session_start",))


def test_a_marker_whose_payload_names_a_different_path_is_corrupt(layout, clock):
    other = _marker(layout, clock, "other.md")
    key = marker_key(Path("/work/victim.md"))
    (layout.dirty_dir / f"{other.key}.json").replace(layout.dirty_dir / f"{key}.json")
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


@pytest.mark.parametrize(
    "content",
    [b"", b"{truncated", b"[]", b'{"path": "/w/a", "reason": "r"}', b'{"path": 1, "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00+00:00"}',
     b'{"path": "rel", "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00+00:00"}',
     b'{"path": "/w/a", "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00"}'],
)
def test_unparseable_marker_content_is_a_corrupt_marker(layout, clock, content):
    key = marker_key(Path("/w/a"))
    _raw_marker(layout, key, content)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


def synthesize_like(operation, *reasons):
    return MergedRequest(operation, "all", (), tuple(sorted(reasons)))


def _claimed_of(*, requests=(), markers=(), unknown=()):
    return Claimed("run", tuple(requests), tuple(markers), tuple(unknown))


def _req(operation="reconcile", scope="all", sources=(), reasons=("r",), name="x", corrupt=False):
    request = Request(name, operation, scope, sources, reasons, parse_utc("2026-10-08T00:00:00+00:00"))
    return ClaimedRequest(Path(f"/p/run--request--{name}.yaml"), request, corrupt)


def test_merge_prefers_rebuild_all_scope_and_unions_sources_and_reasons():
    merged = merge_claimed(
        _claimed_of(requests=[
            _req(scope="sources", sources=("b",), reasons=("z",), name="1"),
            _req(scope="sources", sources=("a", "b"), reasons=("a", "z"), name="2"),
        ]),
        full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources, merged.reasons) == ("reconcile", "sources", ("a", "b"), ("a", "z"))
    merged = merge_claimed(
        _claimed_of(requests=[_req(scope="sources", sources=("b",), name="1"), _req(scope="all", name="2")]), full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources) == ("reconcile", "all", ())
    merged = merge_claimed(
        _claimed_of(requests=[_req(scope="sources", sources=("b",), name="1"), _req(operation="rebuild", name="2")]), full_sync_eligible=True,
    )
    assert (merged.operation, merged.scope, merged.sources) == ("rebuild", "all", ())


_request_strategy = st.one_of(
    st.builds(lambda reasons, n: _req(reasons=tuple(reasons), name=f"a{n}"), st.sets(st.sampled_from("abc")), st.integers(0, 3)),
    st.builds(
        lambda sources, reasons, n: _req(scope="sources", sources=tuple(sorted(sources)), reasons=tuple(reasons), name=f"b{n}"),
        st.sets(st.sampled_from("xyz"), min_size=1), st.sets(st.sampled_from("abc")), st.integers(0, 3),
    ),
    st.builds(lambda n: _req(operation="rebuild", name=f"c{n}"), st.integers(0, 3)),
)


@given(st.lists(_request_strategy, min_size=1, max_size=6).flatmap(lambda items: st.tuples(st.just(items), st.permutations(items))))
def test_merge_result_does_not_depend_on_input_order(pair):
    items, shuffled = pair
    assert merge_claimed(_claimed_of(requests=items), full_sync_eligible=True) == merge_claimed(
        _claimed_of(requests=shuffled), full_sync_eligible=True,
    )


def test_merge_returns_none_without_full_sync_work():
    assert merge_claimed(_claimed_of(), full_sync_eligible=True) is None
    healthy = ClaimedMarker(
        Path("/p/run--dirty--k.json"), "k", PathMarker("k", Path("/w/a"), "r", None, parse_utc("2026-10-08T00:00:00+00:00")),
    )
    assert merge_claimed(_claimed_of(markers=[healthy]), full_sync_eligible=True) is None


def test_merge_converts_corrupt_files_per_c8():
    corrupt_marker = ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)
    unknown = UnknownProcessing(Path("/p/mystery"))
    merged = merge_claimed(_claimed_of(markers=[corrupt_marker]), full_sync_eligible=True)
    assert merged == synthesize_like("reconcile", "corrupt_marker")
    merged = merge_claimed(_claimed_of(unknown=[unknown]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_processing")
    merged = merge_claimed(_claimed_of(requests=[_req(operation="rebuild", reasons=("corrupt_request",), corrupt=True)]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_request")
    merged = merge_claimed(_claimed_of(markers=[corrupt_marker], unknown=[unknown]), full_sync_eligible=True)
    assert merged == synthesize_like("rebuild", "corrupt_marker", "corrupt_processing")


def test_merge_is_none_when_the_full_sync_stage_is_not_eligible_even_with_corrupt_files():
    claimed = _claimed_of(
        requests=[_req(operation="rebuild", reasons=("corrupt_request",), corrupt=True)],
        markers=[ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)],
        unknown=[UnknownProcessing(Path("/p/mystery"))],
    )
    assert merge_claimed(claimed, full_sync_eligible=False) is None
    assert merge_claimed(claimed, full_sync_eligible=False, synthesized=synthesize_full_sync("no_index")) is None


def test_synthesized_full_sync_work_per_c5_is_never_written_to_disk(layout, clock):
    assert synthesize_full_sync("no_index") == synthesize_like("reconcile", "no_index")
    assert synthesize_full_sync("schema_older") == synthesize_like("rebuild", "schema_mismatch")
    merged = merge_claimed(_claimed_of(), full_sync_eligible=True, synthesized=synthesize_full_sync("no_index"))
    assert merged == synthesize_full_sync("no_index")
    merged = merge_claimed(
        _claimed_of(requests=[_req(reasons=("session_start",))]), full_sync_eligible=True, synthesized=synthesize_full_sync("schema_older"),
    )
    assert (merged.operation, merged.reasons) == ("rebuild", ("schema_mismatch", "session_start"))
    assert _names(layout.requests_pending_dir) == []


def _verdict(operation="reconcile", *, full_scope=True, succeeded=True):
    return FullSyncVerdict(operation, full_scope, succeeded)


def _decisions(claimed, verdict, completed=frozenset()):
    return {path.name.split("--", 1)[1]: action for path, action in decide(claimed, full_sync=verdict, completed_marker_keys=completed).items()}


def _healthy_marker(key):
    return ClaimedMarker(
        Path(f"/p/run--dirty--{key}.json"), key, PathMarker(key, Path("/w/a"), "r", None, parse_utc("2026-10-08T00:00:00+00:00")),
    )


def test_decide_healthy_request_follows_the_full_sync_outcome():
    claimed = _claimed_of(requests=[_req(name="q")])
    assert _decisions(claimed, _verdict()) == {"request--q.yaml": "delete"}
    assert _decisions(claimed, _verdict(succeeded=False)) == {"request--q.yaml": "restore"}
    assert _decisions(claimed, None) == {"request--q.yaml": "restore"}
    assert _decisions(claimed, _verdict(full_scope=False)) == {"request--q.yaml": "delete"}


def test_decide_healthy_marker_follows_the_completed_set():
    claimed = _claimed_of(markers=[_healthy_marker("a"), _healthy_marker("b")])
    assert _decisions(claimed, None, frozenset({"a"})) == {"dirty--a.json": "delete", "dirty--b.json": "restore"}


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (_verdict("reconcile"), "delete"),
        (_verdict("rebuild"), "delete"),
        (_verdict("reconcile", succeeded=False), "restore"),
        (_verdict("rebuild", succeeded=False), "restore"),
        (_verdict("reconcile", full_scope=False), "restore"),
        (None, "restore"),
    ],
)
def test_decide_corrupt_marker_needs_a_successful_full_scope_run(verdict, expected):
    claimed = _claimed_of(markers=[ClaimedMarker(Path("/p/run--dirty--k.json"), "k", None)])
    assert _decisions(claimed, verdict) == {"dirty--k.json": expected}


@pytest.mark.parametrize(
    ("verdict", "request_expected", "unknown_expected"),
    [
        (_verdict("rebuild"), "delete", "delete"),
        (_verdict("reconcile"), "restore", "keep"),
        (_verdict("rebuild", succeeded=False), "restore", "keep"),
        (_verdict("rebuild", full_scope=False), "delete", "delete"),
        (None, "restore", "keep"),
    ],
)
def test_decide_corrupt_request_and_unknown_file_need_a_successful_rebuild(verdict, request_expected, unknown_expected):
    claimed = _claimed_of(
        requests=[_req(operation="rebuild", reasons=("corrupt_request",), name="q", corrupt=True)],
        unknown=[UnknownProcessing(Path("/p/run--mystery"))],
    )
    result = decide(claimed, full_sync=verdict, completed_marker_keys=frozenset())
    assert result[Path("/p/run--request--q.yaml")] == request_expected
    assert result[Path("/p/run--mystery")] == unknown_expected


@given(
    n_requests=st.integers(0, 3), n_markers=st.integers(0, 3), n_unknown=st.integers(0, 3),
    corrupt_flags=st.lists(st.booleans(), min_size=9, max_size=9),
    completed=st.sets(st.integers(0, 2)),
    verdict=st.one_of(
        st.none(),
        st.builds(FullSyncVerdict, st.sampled_from(["reconcile", "rebuild"]), st.booleans(), st.booleans()),
    ),
)
def test_decide_returns_exactly_one_valid_disposition_per_claimed_path(
    n_requests, n_markers, n_unknown, corrupt_flags, completed, verdict,
):
    requests = [_req(name=f"r{i}", corrupt=corrupt_flags[i]) for i in range(n_requests)]
    markers = [
        ClaimedMarker(Path(f"/p/run--dirty--m{i}.json"), f"m{i}", None) if corrupt_flags[3 + i] else _healthy_marker(f"m{i}")
        for i in range(n_markers)
    ]
    unknown = [UnknownProcessing(Path(f"/p/u{i}")) for i in range(n_unknown)]
    claimed = _claimed_of(requests=requests, markers=markers, unknown=unknown)
    result = decide(claimed, full_sync=verdict, completed_marker_keys=frozenset(f"m{i}" for i in completed))
    expected_paths = {r.processing_path for r in requests} | {m.processing_path for m in markers} | {u.processing_path for u in unknown}
    assert set(result) == expected_paths
    assert all(action in ("delete", "restore", "keep") for action in result.values())
    assert all(result[u.processing_path] in ("delete", "keep") for u in unknown)
    assert all(result[r.processing_path] in ("delete", "restore") for r in requests)


def test_completing_a_run_deletes_only_what_it_claimed(layout, clock):
    old_marker = _marker(layout, clock, "a.md", reason="old")
    old_request = _request(layout, clock)
    claimed = _claim(layout, clock)
    clock.advance(1)
    newer_marker = _marker(layout, clock, "a.md", reason="newer")
    newer_request = _request(layout, clock, reasons=("later",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(), completed_marker_keys=frozenset({old_marker.key})))
    assert _names(layout.processing_dir) == []
    assert _names(layout.dirty_dir) == [f"{newer_marker.key}.json"]
    assert _names(layout.requests_pending_dir) == [f"{newer_request.request_id}.yaml"]
    assert old_request.request_id != newer_request.request_id


def test_restoring_a_marker_keeps_a_newer_marker_for_the_same_key_and_drops_the_old_one(layout, clock):
    _marker(layout, clock, "a.md", reason="old")
    claimed = _claim(layout, clock)
    clock.advance(1)
    newer = _marker(layout, clock, "a.md", reason="newer")
    apply_dispositions(layout, decide(claimed, full_sync=None, completed_marker_keys=frozenset()))
    assert _names(layout.processing_dir) == []
    again = _claim(layout, clock)
    assert [m.marker for m in again.markers] == [newer]


def test_restoring_puts_markers_and_requests_back_under_their_original_names(layout, clock):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    before_marker = (layout.dirty_dir / f"{marker.key}.json").read_bytes()
    before_request = (layout.requests_pending_dir / f"{request.request_id}.yaml").read_bytes()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(succeeded=False), completed_marker_keys=frozenset()))
    assert _names(layout.processing_dir) == []
    assert (layout.dirty_dir / f"{marker.key}.json").read_bytes() == before_marker
    assert (layout.requests_pending_dir / f"{request.request_id}.yaml").read_bytes() == before_request


def test_keep_leaves_the_file_in_place_and_an_unrestorable_name_is_rejected(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    apply_dispositions(layout, {stray: "keep"})
    assert stray.read_bytes() == b"?"
    with pytest.raises(ValueError):
        apply_dispositions(layout, {stray: "restore"})
    assert stray.exists()


def test_recover_orphans_puts_every_previous_run_file_back_without_losing_any(layout, clock):
    marker = _marker(layout, clock, "a.md", reason="orphaned")
    superseded = _marker(layout, clock, "b.md", reason="orphaned-superseded")
    request = _request(layout, clock)
    previous = _claim(layout, clock)
    clock.advance(1)
    newer = _marker(layout, clock, "b.md", reason="newer")
    mystery = layout.processing_dir / "mystery.bin"
    mystery.write_bytes(b"?")
    current = new_run_id(clock)
    current_file = layout.processing_dir / f"{current}--dirty--{marker_key(Path('/w/c'))}.json"
    current_file.write_text("{}")

    report = recover_orphans(layout, current_run_id=current)

    assert sorted(report.restored_markers) == [layout.dirty_dir / f"{marker.key}.json"]
    assert report.restored_requests == (layout.requests_pending_dir / f"{request.request_id}.yaml",)
    assert [p.name for p in report.dropped_superseded_markers] == [f"{previous.run_id}--dirty--{superseded.key}.json"]
    assert report.unknown == (UnknownProcessing(mystery),)
    assert sorted(_names(layout.processing_dir)) == sorted([mystery.name, current_file.name])
    claimed = _claim(layout, clock)
    assert {m.key: m.marker for m in claimed.markers} == {marker.key: marker, newer.key: newer}
    assert [c.request.request_id for c in claimed.requests] == [request.request_id]


def test_recover_orphans_restores_by_name_even_when_the_content_is_corrupt(layout, clock):
    key = marker_key(Path("/w/a"))
    old_run = new_run_id(clock)
    (layout.processing_dir / f"{old_run}--dirty--{key}.json").write_bytes(b"{broken")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.restored_markers == (layout.dirty_dir / f"{key}.json",)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


def test_recover_orphans_on_an_empty_state_dir_is_a_no_op(layout, clock):
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert (report.restored_requests, report.restored_markers, report.dropped_superseded_markers, report.unknown) == ((), (), (), ())


def test_c8_corrupt_dirty_marker_is_deleted_only_by_a_successful_full_scope_run(layout, clock):
    key = marker_key(Path("/w/a"))
    path = _raw_marker(layout, key)
    claimed = _claim(layout, clock)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("reconcile", "all", ("corrupt_marker",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(succeeded=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(full_scope=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict(), completed_marker_keys=frozenset()))
    assert not path.exists() and _names(layout.processing_dir) == []


def test_c8_corrupt_request_is_claimed_and_deleted_only_by_a_successful_rebuild(layout, clock):
    path = _raw_request(layout, clock)
    assert _claim(layout, clock, allow_rebuild=False).requests == ()
    claimed = _claim(layout, clock)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("rebuild", "all", ("corrupt_request",))
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild", succeeded=False), completed_marker_keys=frozenset()))
    assert path.exists()
    claimed = _claim(layout, clock)
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild"), completed_marker_keys=frozenset()))
    assert not path.exists() and _names(layout.processing_dir) == []


def test_c8_unknown_processing_file_stays_until_a_rebuild_succeeds(layout, clock):
    stray = layout.processing_dir / "mystery.bin"
    stray.write_bytes(b"?")
    unknown = recover_orphans(layout, current_run_id=new_run_id(clock)).unknown
    claimed = _claim(layout, clock, unknown=unknown)
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("rebuild", "all", ("corrupt_processing",))
    for verdict in (_verdict("rebuild", succeeded=False), _verdict("reconcile"), None):
        apply_dispositions(layout, decide(claimed, full_sync=verdict, completed_marker_keys=frozenset()))
        assert stray.exists()
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild"), completed_marker_keys=frozenset()))
    assert not stray.exists()


def test_summary_of_an_empty_or_missing_state_dir_is_all_zero(tmp_path, layout):
    for target in (layout, StateLayout(tmp_path / "never-created")):
        summary = pending_summary(target)
        assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing) == (0, 0, 0, 0)
        assert summary.oldest_created_at is None
    assert not (tmp_path / "never-created").exists()


def test_summary_attributes_each_kind_of_work_to_its_track(layout, clock):
    _raw_marker(layout, marker_key(Path("/w/bad")))
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (1, 0, 1)
    _marker(layout, clock, "good.md")
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (1, 1, 1)
    _request(layout, clock)
    _raw_request(layout, clock)
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (3, 1, 2)


def test_summary_counts_processing_files_by_what_they_hold(layout, clock):
    _marker(layout, clock, "good.md")
    _request(layout, clock)
    _claim(layout, clock)
    (layout.processing_dir / "mystery.bin").write_bytes(b"?")
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing) == (2, 1, 1, 3)


def test_summary_tells_a_corrupt_request_from_a_corrupt_marker(layout, clock):
    _raw_marker(layout, marker_key(Path("/w/bad")))
    corrupt_marker = pending_summary(layout)
    for entry in layout.dirty_dir.iterdir():
        entry.unlink()
    _raw_request(layout, clock)
    corrupt_request = pending_summary(layout)
    assert (corrupt_marker.full_sync_work, corrupt_marker.corrupt) == (corrupt_request.full_sync_work, corrupt_request.corrupt) == (1, 1)
    assert (corrupt_marker.requests, corrupt_request.requests) == (0, 1)


def test_summary_counts_parsable_and_corrupt_requests_in_pending_and_in_processing(layout, clock):
    _request(layout, clock)
    _raw_request(layout, clock)
    assert pending_summary(layout).requests == 2
    _claim(layout, clock)
    claimed = pending_summary(layout)
    assert (claimed.requests, claimed.processing) == (2, 2)
    _request(layout, clock)
    assert pending_summary(layout).requests == 3


def test_summary_does_not_count_markers_or_unknown_processing_files_as_requests(layout, clock):
    _marker(layout, clock)
    _claim(layout, clock)
    _marker(layout, clock, "b.md")
    (layout.processing_dir / "mystery.bin").write_bytes(b"?")
    (layout.requests_pending_dir / "stray.yaml").write_text("x")
    summary = pending_summary(layout)
    assert summary.requests == 0
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing) == (1, 2, 1, 2)


def test_dot_prefixed_entries_are_not_protocol_files_in_any_pending_directory(layout, clock):
    for directory in (layout.dirty_dir, layout.requests_pending_dir, layout.processing_dir):
        (directory / ".DS_Store").write_bytes(b"\x00")
        (directory / ".tmp-leftover").write_bytes(b"\x00")
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing, summary.requests) == (0, 0, 0, 0, 0)
    assert summary.oldest_created_at is None


def test_recover_orphans_and_claim_leave_a_dot_prefixed_processing_entry_untouched(layout, clock):
    stray = layout.processing_dir / ".DS_Store"
    stray.write_bytes(b"\x00")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.unknown == ()
    claimed = _claim(layout, clock, unknown=report.unknown)
    assert (claimed.requests, claimed.markers, claimed.unknown) == ((), (), ())
    assert stray.read_bytes() == b"\x00" and _names(layout.processing_dir) == [".DS_Store"]
    apply_dispositions(layout, decide(claimed, full_sync=_verdict("rebuild"), completed_marker_keys=frozenset()))
    assert stray.exists()


def test_summary_reports_the_oldest_created_at(layout, clock):
    _marker(layout, clock, "old.md")
    clock.advance(60)
    _request(layout, clock)
    assert pending_summary(layout).oldest_created_at == clock.now() - timedelta(seconds=60)


def test_summary_does_not_modify_the_state_dir(layout, clock, dir_snapshot):
    _marker(layout, clock)
    _request(layout, clock)
    _raw_marker(layout, marker_key(Path("/w/bad")))
    before = dir_snapshot(layout.root)
    pending_summary(layout)
    assert dir_snapshot(layout.root) == before


def test_request_and_run_ids_follow_the_exact_wire_format(clock):
    clock.set(datetime(2026, 10, 8, 0, 0, 0, 123456, tzinfo=timezone.utc))
    for make_id in (new_request_id, new_run_id):
        value = make_id(clock)
        assert re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}", value)
        assert value.startswith("20261008T000000123456Z-")
        assert len({make_id(clock) for _ in range(50)}) == 50


def test_ids_are_stamped_in_utc_even_when_the_clock_reports_another_offset(clock):
    clock.set(datetime(2026, 10, 8, 8, 0, 0, tzinfo=timezone(timedelta(hours=8))))
    assert new_request_id(clock).startswith("20261008T000000000000Z-")
    assert new_run_id(clock).startswith("20261008T000000000000Z-")


def test_names_that_are_not_exactly_the_wire_format_are_not_protocol_files(layout, clock):
    request_id = new_request_id(clock)
    key = marker_key(Path("/w/a"))
    bad_request_names = [
        request_id[:-1] + "A" + ".yaml",
        "\u0662" + request_id[1:] + ".yaml",
        request_id + ".yaml\n",
        request_id[:-1] + ".yaml",
        request_id + "0.yaml",
        request_id + ".yml",
    ]
    bad_marker_names = [key[:-1] + "A" + ".json", key[:-1] + ".json", key + ".json\n", key + "0.json", key + ".yaml"]
    for name in bad_request_names:
        (layout.requests_pending_dir / name).write_text("operation: rebuild\n", encoding="utf-8")
    for name in bad_marker_names:
        (layout.dirty_dir / name).write_text("{}", encoding="utf-8")
    claimed = _claim(layout, clock)
    assert (claimed.requests, claimed.markers) == ((), ())
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (0, 0, 0)
    assert len(_names(layout.requests_pending_dir)) == len(bad_request_names)
    assert len(_names(layout.dirty_dir)) == len(bad_marker_names)


def test_a_processing_file_with_a_malformed_run_id_is_unknown(layout, clock):
    key = marker_key(Path("/w/a"))
    odd = layout.processing_dir / f"\u0662{new_run_id(clock)[1:]}--dirty--{key}.json"
    odd.write_text("{}", encoding="utf-8")
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.unknown == (UnknownProcessing(odd),)
    assert odd.exists()


class _NaiveClock:
    def now(self):
        return datetime(2026, 10, 8)


def test_ids_are_never_stamped_from_a_naive_clock(taipei_tz):
    for make_id in (new_request_id, new_run_id):
        with pytest.raises(ValueError):
            make_id(_NaiveClock())


def test_a_marker_with_a_naive_timestamp_is_refused_and_leaves_nothing_behind(layout, taipei_tz):
    marker = new_marker(Path("/work/a.md"), reason="r", tool=None, clock=_NaiveClock())
    with pytest.raises(ValueError):
        write_marker(layout, marker)
    assert _names(layout.dirty_dir) == []


def test_a_request_from_a_naive_clock_is_refused_and_leaves_nothing_behind(layout, taipei_tz):
    with pytest.raises(ValueError):
        create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("r",), clock=_NaiveClock())
    assert _names(layout.requests_pending_dir) == []


def test_timestamps_written_under_a_non_utc_local_zone_stay_utc(layout, clock, taipei_tz):
    marker = _marker(layout, clock)
    request = _request(layout, clock)
    assert '"created_at": "2026-10-08T00:00:00+00:00"' in (layout.dirty_dir / f"{marker.key}.json").read_text(encoding="utf-8")
    claimed = _claim(layout, clock)
    assert claimed.markers[0].marker == marker and claimed.requests[0].request == request


def _fail_on_call(monkeypatch, number):
    """Make the number-th os.rename (counting from 1) raise; the others run for real."""
    real = pending_module.os.rename
    calls = []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == number:
            raise OSError("rename failed")
        real(src, dst)

    monkeypatch.setattr(pending_module.os, "rename", flaky)


def test_apply_dispositions_syncs_every_touched_directory_when_a_later_item_fails(layout, clock, fsync_log, monkeypatch):
    _marker(layout, clock)
    _request(layout, clock)
    claimed = _claim(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 1)
    dispositions = {
        claimed.markers[0].processing_path: "delete",
        claimed.requests[0].processing_path: "restore",
    }
    with pytest.raises(OSError, match="rename failed"):
        apply_dispositions(layout, dispositions)
    assert not claimed.markers[0].processing_path.exists()
    assert claimed.requests[0].processing_path.exists()
    assert Counter(fsync_log) == Counter({layout.processing_dir: 1, layout.requests_pending_dir: 1})


def test_apply_dispositions_reports_the_original_error_even_if_syncing_fails_too(layout, clock, monkeypatch):
    _request(layout, clock)
    claimed = _claim(layout, clock)
    _fail_on_call(monkeypatch, 1)

    def broken_fsync_dir(directory):
        raise OSError("fsync failed")

    monkeypatch.setattr(statefiles, "fsync_dir", broken_fsync_dir)
    with pytest.raises(OSError, match="rename failed"):
        apply_dispositions(layout, {claimed.requests[0].processing_path: "restore"})


def test_claim_syncs_every_touched_directory_when_a_later_rename_fails_and_nothing_is_lost(
    layout, clock, fsync_log, monkeypatch,
):
    markers = [_marker(layout, clock, f"doc-{i}.md") for i in range(3)]
    fsync_log.clear()
    _fail_on_call(monkeypatch, 2)
    with pytest.raises(OSError, match="rename failed"):
        _claim(layout, clock)
    monkeypatch.undo()
    assert Counter(fsync_log) == Counter({layout.dirty_dir: 1, layout.processing_dir: 1})
    assert len(_names(layout.processing_dir)) == 1 and len(_names(layout.dirty_dir)) == 2
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert len(report.restored_markers) == 1
    assert {m.key for m in _claim(layout, clock).markers} == {m.key for m in markers}


def test_claim_of_requests_syncs_its_directories_when_a_later_rename_fails(layout, clock, fsync_log, monkeypatch):
    for _ in range(3):
        _request(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 3)
    with pytest.raises(OSError, match="rename failed"):
        _claim(layout, clock)
    assert Counter(fsync_log) == Counter({layout.requests_pending_dir: 1, layout.processing_dir: 1})


def test_recover_orphans_syncs_every_touched_directory_when_a_later_rename_fails(layout, clock, fsync_log, monkeypatch):
    requests = [_request(layout, clock) for _ in range(2)]
    _claim(layout, clock)
    fsync_log.clear()
    _fail_on_call(monkeypatch, 2)
    with pytest.raises(OSError, match="rename failed"):
        recover_orphans(layout, current_run_id=new_run_id(clock))
    monkeypatch.undo()
    assert Counter(fsync_log) == Counter({layout.processing_dir: 1, layout.requests_pending_dir: 1})
    assert len(_names(layout.processing_dir)) == 1 and len(_names(layout.requests_pending_dir)) == 1
    recover_orphans(layout, current_run_id=new_run_id(clock))
    assert sorted(_names(layout.requests_pending_dir)) == sorted(f"{r.request_id}.yaml" for r in requests)


_SURROGATE_MARKER = b'{"path": "/w/\\ud800", "reason": "r", "tool": null, "created_at": "2026-10-08T00:00:00+00:00"}'


def test_a_marker_whose_path_cannot_be_encoded_is_a_corrupt_marker(layout, clock):
    key = marker_key(Path("/w/a"))
    _raw_marker(layout, key, _SURROGATE_MARKER)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]
    merged = merge_claimed(claimed, full_sync_eligible=True)
    assert (merged.operation, merged.scope, merged.reasons) == ("reconcile", "all", ("corrupt_marker",))


def test_summary_counts_a_marker_whose_path_cannot_be_encoded_as_corrupt_full_sync_work(layout):
    _raw_marker(layout, marker_key(Path("/w/a")), _SURROGATE_MARKER)
    summary = pending_summary(layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.corrupt) == (1, 0, 1)


def test_an_orphaned_marker_whose_path_cannot_be_encoded_is_recovered_and_claimed_as_corrupt(layout, clock):
    key = marker_key(Path("/w/a"))
    (layout.processing_dir / f"{new_run_id(clock)}--dirty--{key}.json").write_bytes(_SURROGATE_MARKER)
    report = recover_orphans(layout, current_run_id=new_run_id(clock))
    assert report.restored_markers == (layout.dirty_dir / f"{key}.json",)
    claimed = _claim(layout, clock)
    assert [(m.key, m.marker) for m in claimed.markers] == [(key, None)]


# --- the request loader: libyaml when there is one, the same answers either way ---------------------

_VALID = (
    b"operation: reconcile\nscope: all\nsources: []\nreasons:\n- session_start\ncreated_at: '2026-10-08T00:00:00Z'\n"
)
_REQUEST_CONTENTS = {
    "valid": _VALID,
    "valid_sources": (
        b"operation: reconcile\nscope: sources\nsources:\n- approved-memory\nreasons:\n- manual\n"
        b"created_at: '2026-10-08T00:00:00.123456+00:00'\n"
    ),
    "unquoted_timestamp": b"operation: reconcile\nscope: all\nsources: []\nreasons: [x]\ncreated_at: 2026-10-08T00:00:00Z\n",
    "empty": b"",
    "not_a_mapping": b"- a\n- b\n",
    "scalar": b"just text\n",
    "missing_key": b"operation: reconcile\nscope: all\nsources: []\nreasons: [x]\n",
    "bad_operation": _VALID.replace(b"reconcile", b"explode"),
    "rebuild_with_sources": b"operation: rebuild\nscope: sources\nsources: [a]\nreasons: [x]\ncreated_at: '2026-10-08T00:00:00Z'\n",
    "non_string_reason": b"operation: reconcile\nscope: all\nsources: []\nreasons: [1]\ncreated_at: '2026-10-08T00:00:00Z'\n",
    "bad_timestamp": _VALID.replace(b"2026-10-08T00:00:00Z", b"yesterday"),
    "broken_syntax": b"operation: [reconcile\nscope: {\n",
    "tab_indent": b"operation: reconcile\n\tscope: all\n",
    "python_tag": b"operation: !!python/object/apply:os.system ['true']\n",
    "invalid_utf8": b"operation: reconcile\nscope: \xff\xfe\n",
    "nul_byte": b"operation: reconcile\x00\nscope: all\n",
    "utf16": _VALID.decode().encode("utf-16"),
    "alias_loop": b"a: &x [*x]\n",
    "deeply_nested": b"[" * 5000 + b"]" * 5000,
}


@pytest.mark.parametrize("name", sorted(_REQUEST_CONTENTS))
def test_the_c_and_pure_python_loaders_read_a_request_identically(name, monkeypatch):
    if not hasattr(yaml, "CSafeLoader"):
        pytest.skip("libyaml is not available, so there is no C loader to compare")
    raw = _REQUEST_CONTENTS[name]
    outcomes = []
    for loader in (yaml.SafeLoader, yaml.CSafeLoader):
        monkeypatch.setattr(pending_module, "_YAML_LOADER", loader)
        outcomes.append(pending_module._parse_request(raw, "id"))
    assert outcomes[0] == outcomes[1]
    assert (outcomes[0] is not None) == (name in ("valid", "valid_sources", "utf16"))


def test_the_request_loader_is_the_c_loader_when_libyaml_is_available():
    expected = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    assert pending_module._YAML_LOADER is expected


def test_the_request_loader_falls_back_to_the_pure_python_loader_without_libyaml(child_env):
    import subprocess
    import sys

    script = (
        "import yaml\n"
        "if hasattr(yaml, 'CSafeLoader'):\n"
        "    del yaml.CSafeLoader\n"
        "from agent_context.runtime import pending\n"
        "assert pending._YAML_LOADER is yaml.SafeLoader\n"
        "assert pending._parse_request(" + repr(_VALID) + ", 'id') is not None\n"
    )
    completed = subprocess.run([sys.executable, "-c", script], env=child_env, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
