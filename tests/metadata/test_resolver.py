from hypothesis import given, strategies as st

from agent_context.config.models import DocumentOverride, SourceKindPolicy, StatusMapping
from agent_context.metadata.enums import (
    AUTHORITY_TRUST,
    RESTRICTIVENESS,
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    Scope,
)
from agent_context.metadata.frontmatter import Frontmatter, QualityIssue
from agent_context.metadata.resolver import (
    MetadataCandidates,
    PolicyResolver,
    ResolveInput,
)
from agent_context.metadata.signals import DerivedSignal, Evidence
from agent_context.ownership.resolver import OwnershipResult


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory",
        authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=(), exclude_globs=(),
        status_map={},
        max_file_bytes=1_000_000,
        chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _empty_frontmatter(data=None, issues=()):
    return Frontmatter(present=bool(data), data=data or {}, raw_lines=(), start_line=2 if data else 0, body="", body_start_line=3 if data else 1, issues=issues)


def _input(policy_kind="claude_auto_memory", fm_data=None, override=None, ownership=None, signals=(), root_is_canonical=False, issues=()):
    return ResolveInput(
        source_kind=policy_kind,
        root_is_canonical=root_is_canonical,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter(fm_data, issues)),
        override=override,
        ownership=ownership if ownership is not None else OwnershipResult(status="resolved", project_id="p", claims=()),
        signals=signals,
    )


def test_adapter_rule_layer_used_when_no_frontmatter_or_override():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input())
    assert resolved.authority == Authority.AUTO_MEMORY
    assert resolved.scope == Scope.PROJECT
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.lifecycle == Lifecycle.UNKNOWN
    assert resolved.metadata_basis["authority"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["scope"] == MetadataLayer.ADAPTER_RULE
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.ADAPTER_RULE


def test_override_layer_wins_over_adapter_rule():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.OVERRIDE


def test_frontmatter_layer_wins_over_override_and_adapter_rule():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    resolved = resolver.resolve(_input(fm_data={"retrieval_policy": "auto-hint"}, override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.metadata_basis["retrieval_policy"] == MetadataLayer.FRONTMATTER


def test_invalid_frontmatter_enum_value_falls_through_with_quality_issue():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"scope": "worldwide"}))
    assert resolved.scope == Scope.PROJECT  # fell through to adapter_rule default
    assert resolved.metadata_basis["scope"] == MetadataLayer.ADAPTER_RULE
    assert any(i.kind == "enum_invalid" and i.field == "scope" for i in resolved.quality_issues)


def test_authority_is_clamped_to_kind_ceiling():
    policy = _policy(authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=Authority.ARTIFACT, lifecycle=None, scope=None, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(fm_data={"authority": "approved"}, override=override))
    assert resolved.authority == Authority.ARTIFACT
    assert any(i.kind == "ceiling_clamped" and i.field == "authority" for i in resolved.quality_issues)


def test_approved_authority_on_non_canonical_root_downgrades_to_unknown():
    policy = _policy(authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(_input(policy_kind="approved_memory", root_is_canonical=False))
    assert resolved.authority == Authority.UNKNOWN
    assert any(i.kind == "ceiling_clamped" and i.field == "authority" for i in resolved.quality_issues)


def test_approved_authority_on_canonical_root_is_kept():
    policy = _policy(authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(_input(policy_kind="approved_memory", root_is_canonical=True))
    assert resolved.authority == Authority.APPROVED


def test_override_cannot_promote_project_scope_to_global():
    policy = _policy(default_scope=Scope.PROJECT)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=None, scope=Scope.GLOBAL, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.scope == Scope.PROJECT
    assert any(i.kind == "ceiling_clamped" and i.field == "scope" for i in resolved.quality_issues)


def test_explicit_lifecycle_field_deprecated_is_treated_as_superseded():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"lifecycle": "deprecated"}))
    assert resolved.lifecycle == Lifecycle.SUPERSEDED
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.FRONTMATTER


def test_status_maps_to_lifecycle_via_status_map():
    from agent_context.config.models import StatusMapping

    status_map = {"superseded": StatusMapping(review_state=None, lifecycle=Lifecycle.SUPERSEDED)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "superseded"}))
    assert resolved.lifecycle == Lifecycle.SUPERSEDED


def test_claude_auto_memory_status_approved_remains_lifecycle_unknown():
    status_map = {"approved": StatusMapping(review_state="approved", lifecycle=None)}
    policy = _policy(status_map=status_map, default_lifecycle=None)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "approved"}))
    assert resolved.review_state == "approved"
    assert resolved.lifecycle == Lifecycle.UNKNOWN


def _approved_policy(**overrides):
    status_map = {
        "approved": StatusMapping(review_state="approved", lifecycle=None),
        "review": StatusMapping(review_state="review", lifecycle=None),
        "rejected": StatusMapping(review_state="rejected", lifecycle=None),
        "active": StatusMapping(review_state=None, lifecycle=Lifecycle.ACTIVE),
        "superseded": StatusMapping(review_state=None, lifecycle=Lifecycle.SUPERSEDED),
        "deprecated": StatusMapping(review_state=None, lifecycle=Lifecycle.SUPERSEDED),
    }
    base = dict(
        source_kind="approved_memory",
        authority_ceiling=Authority.APPROVED,
        default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL,
        default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",),
        exclude_globs=(),
        status_map=status_map,
        max_file_bytes=1_048_576,
        chunked=False,
        default_lifecycle=Lifecycle.ACTIVE,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def test_approved_memory_without_status_resolves_lifecycle_active():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(_input(policy_kind="approved_memory", root_is_canonical=True))
    assert resolved.lifecycle == Lifecycle.ACTIVE
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.ADAPTER_RULE
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY


def test_approved_memory_status_approved_resolves_lifecycle_active():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    resolved = resolver.resolve(
        _input(policy_kind="approved_memory", fm_data={"status": "approved"}, root_is_canonical=True)
    )
    assert resolved.review_state == "approved"
    assert resolved.lifecycle == Lifecycle.ACTIVE
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.ADAPTER_RULE
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY


def test_approved_memory_status_superseded_and_deprecated_are_superseded_and_manual_only():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    for status in ("superseded", "deprecated"):
        resolved = resolver.resolve(
            _input(policy_kind="approved_memory", fm_data={"status": status}, root_is_canonical=True)
        )
        assert resolved.lifecycle == Lifecycle.SUPERSEDED
        assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY


def test_approved_memory_review_rejected_or_unknown_status_stays_unknown():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    for status in ("review", "rejected", "made-up-status", 123):
        resolved = resolver.resolve(
            _input(policy_kind="approved_memory", fm_data={"status": status}, root_is_canonical=True)
        )
        assert resolved.lifecycle == Lifecycle.UNKNOWN


def test_explicit_frontmatter_lifecycle_superseded_overrides_default_lifecycle():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    for fm_data in ({"lifecycle": "superseded"}, {"status": "approved", "lifecycle": "superseded"}):
        resolved = resolver.resolve(
            _input(policy_kind="approved_memory", fm_data=fm_data, root_is_canonical=True)
        )
        assert resolved.lifecycle == Lifecycle.SUPERSEDED
        assert resolved.metadata_basis["lifecycle"] == MetadataLayer.FRONTMATTER
        assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY


def test_override_lifecycle_takes_precedence_over_default_lifecycle():
    policy = _approved_policy()
    resolver = PolicyResolver({"approved_memory": policy})
    override = DocumentOverride(
        source_root_id="r",
        relative_path="d.md",
        authority=None,
        lifecycle=Lifecycle.COMPLETED,
        scope=None,
        retrieval_policy=None,
    )
    resolved = resolver.resolve(
        _input(policy_kind="approved_memory", override=override, root_is_canonical=True)
    )
    assert resolved.lifecycle == Lifecycle.COMPLETED
    assert resolved.metadata_basis["lifecycle"] == MetadataLayer.OVERRIDE


def test_status_produces_review_state_but_not_lifecycle_by_itself():
    from agent_context.config.models import StatusMapping

    status_map = {"approved": StatusMapping(review_state="approved", lifecycle=None)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "approved"}))
    assert resolved.review_state == "approved"
    assert resolved.lifecycle == Lifecycle.UNKNOWN


def test_non_string_status_has_no_review_state_or_lifecycle_effect_and_records_type_error():
    # F8 (codex C4): status must be a str, same as every other field inventory._classify_field
    # already requires. `status: 1` with a status_map key "1" must NOT silently stringify
    # into a matching lookup key — that would let a YAML int accidentally pick up a
    # review_state/lifecycle its author never wrote.
    from agent_context.config.models import StatusMapping

    status_map = {"1": StatusMapping(review_state="approved", lifecycle=Lifecycle.SUPERSEDED)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": 1}))
    assert resolved.review_state is None
    assert resolved.lifecycle == Lifecycle.UNKNOWN
    assert any(issue.field == "status" and issue.kind == "type_error" for issue in resolved.quality_issues)


def test_unknown_status_value_with_non_empty_status_map_has_no_effect():
    # Wave 2 item 4 / M7: a validly-typed (str) status that simply is not a key of a
    # NON-EMPTY status_map must have no review_state/lifecycle effect at all — not match
    # some other entry, not raise, not get silently treated as valid.
    from agent_context.config.models import StatusMapping

    status_map = {"approved": StatusMapping(review_state="approved", lifecycle=Lifecycle.ACTIVE)}
    policy = _policy(status_map=status_map)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "made-up-status"}))
    assert resolved.review_state is None
    assert resolved.lifecycle == Lifecycle.UNKNOWN


def test_status_driven_superseded_lifecycle_caps_effective_policy_same_as_explicit_lifecycle():
    # Wave 2 item 4 / M7: status -> lifecycle via a NON-EMPTY status_map must cap the
    # effective policy exactly like an explicit frontmatter `lifecycle: superseded` field
    # already does (see test_superseded_lifecycle_caps_effective_policy_to_manual_only
    # below) — the status_map path must never loosen what lifecycle_cap enforces.
    from agent_context.config.models import StatusMapping

    status_map = {"archived": StatusMapping(review_state=None, lifecycle=Lifecycle.SUPERSEDED)}
    policy = _policy(status_map=status_map, default_policy=RetrievalPolicy.AUTO_HINT)
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "archived"}))
    assert resolved.lifecycle == Lifecycle.SUPERSEDED
    assert RESTRICTIVENESS[resolved.effective_retrieval_policy] >= RESTRICTIVENESS[RetrievalPolicy.MANUAL_ONLY]


def test_status_driven_active_lifecycle_does_not_loosen_authority_ceiling_cap():
    # Wave 2 item 4 / M7: a status_map entry mapping to Lifecycle.ACTIVE carries no cap of
    # its own, but the authority ceiling's cap must still apply in full — the status/
    # lifecycle dimension must never be able to loosen what authority already restricted.
    from agent_context.config.models import StatusMapping

    status_map = {"live": StatusMapping(review_state=None, lifecycle=Lifecycle.ACTIVE)}
    policy = _policy(
        status_map=status_map, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    resolver = PolicyResolver({"claude_auto_memory": policy})
    resolved = resolver.resolve(_input(fm_data={"status": "live"}))
    assert resolved.lifecycle == Lifecycle.ACTIVE
    assert AUTHORITY_TRUST[resolved.authority] <= AUTHORITY_TRUST[Authority.ARTIFACT]
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY


def test_superseded_lifecycle_caps_effective_policy_to_manual_only():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=Lifecycle.SUPERSEDED, scope=None, retrieval_policy=None,
    )
    resolved = resolver.resolve(_input(override=override))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "lifecycle_cap.superseded" in rule_ids


def test_ownership_conflict_on_project_scope_caps_effective_policy():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    ownership = OwnershipResult(status="conflict", project_id=None, claims=())
    resolved = resolver.resolve(_input(ownership=ownership))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.conflict" in rule_ids


def test_ownership_unknown_on_project_scope_caps_effective_policy():
    # Unknown ownership now covers both "adapter never claimed ownership" and the
    # orphan-slug case from Task 5 (claude_auto_memory slug with no matching directory
    # and no alias): ProjectResolver.resolve_hints() returns OwnershipResult(status="unknown", ...).
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    ownership = OwnershipResult(status="unknown", project_id=None, claims=())
    resolved = resolver.resolve(_input(ownership=ownership))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.unknown" in rule_ids


def test_project_scope_with_ownership_none_is_fail_closed_to_manual_only():
    # Distinct from the "unknown" status case above: this is ownership=None itself (the
    # orchestrator never attempted resolution at all), which must be treated exactly like
    # an explicit "unknown" status — fail closed, not "no cap applies". Built directly
    # (not via _input()), since that helper treats ownership=None as "use the default
    # resolved ownership" and cannot express "really pass None through".
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    inp = ResolveInput(
        source_kind="claude_auto_memory", root_is_canonical=False,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter()),
        override=None, ownership=None, signals=(),
    )
    resolved = resolver.resolve(inp)
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    rule_ids = [a.rule_id for a in resolved.policy_adjustments]
    assert "ownership_cap.unknown" in rule_ids


def test_unknown_policy_signal_does_not_downgrade_and_records_quality_issue():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    signal = DerivedSignal(signal="suspicious_marker", value="true", rule_version="v1", effect="policy", evidence=None)
    resolved = resolver.resolve(_input(signals=(signal,)))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    # Not whitelisted -> must NOT be capped down, unlike explicit_stale_marker.v1.
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert not any(a.rule_id == "suspicious_marker.v1" for a in resolved.policy_adjustments)
    assert any(
        issue.kind == "unknown_policy_signal" and "suspicious_marker.v1" in issue.detail
        for issue in resolved.quality_issues
    )


def test_global_scope_ignores_ownership_cap_even_when_ownership_is_none():
    # Built directly (not via _input()): that helper's ownership=None sentinel actually
    # means "use the default resolved ownership", which would silently defeat this test's
    # own premise of checking a genuinely None ownership.
    policy = _policy(default_scope=Scope.GLOBAL, authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED, default_policy=RetrievalPolicy.AUTO_BODY, source_kind="approved_memory")
    resolver = PolicyResolver({"approved_memory": policy})
    inp = ResolveInput(
        source_kind="approved_memory", root_is_canonical=True,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter()),
        override=None, ownership=None, signals=(),
    )
    resolved = resolver.resolve(inp)
    assert resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY
    assert not any(a.rule_id.startswith("ownership_cap") for a in resolved.policy_adjustments)


def test_matches_spec_example_stale_marker_caps_auto_hint_to_manual_only():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    signal = DerivedSignal(
        signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy",
        evidence=Evidence(start_line=3, end_line=3, matched_text="【已失效】"),
    )
    resolved = resolver.resolve(_input(signals=(signal,)))
    assert resolved.configured_retrieval_policy == RetrievalPolicy.AUTO_HINT
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    adjustment = resolved.policy_adjustments[-1]
    assert adjustment.rule_id == "explicit_stale_marker.v1"
    assert adjustment.reason == "explicit stale marker"
    assert adjustment.evidence == {"start_line": 3, "end_line": 3, "matched_text": "【已失效】"}


def test_multiple_simultaneous_caps_converge_to_most_restrictive_result():
    policy = _policy()
    resolver = PolicyResolver({"claude_auto_memory": policy})
    override = DocumentOverride(
        source_root_id="r", relative_path="d.md",
        authority=None, lifecycle=Lifecycle.SUPERSEDED, scope=None, retrieval_policy=None,
    )
    ownership = OwnershipResult(status="conflict", project_id=None, claims=())
    signal = DerivedSignal(signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy", evidence=None)
    resolved = resolver.resolve(_input(override=override, ownership=ownership, signals=(signal,)))
    assert resolved.effective_retrieval_policy == RetrievalPolicy.MANUAL_ONLY
    assert len(resolved.policy_adjustments) >= 1


_AUTHORITIES = list(Authority)
_SCOPES = list(Scope)
_POLICIES = list(RetrievalPolicy)
_OWNERSHIP_STATUSES = ["resolved", "unknown", "conflict"]
# M7 (spec 8.1 「不論 frontmatter 與 override 如何設定，低可信來源永遠無法超過其 trust
# ceiling」): deliberately not valid members of ANY of the four enums below, so drawing one
# of these for a frontmatter field exercises classify_enum_value()'s type_error/enum_invalid
# paths (a list/dict -> type_error, the string -> enum_invalid) instead of only ever
# drawing values the resolver already knows how to parse cleanly.
_INVALID_FRONTMATTER_VALUES = (123, ["nested"], {"k": "v"}, "not-a-real-enum-value")


def _frontmatter_field_strategy(enum_cls):
    # Realistic frontmatter carries the ENUM'S STRING VALUE (e.g. "approved"), not a Python
    # enum instance — that is what split_frontmatter()'s YAML parser would actually produce.
    valid = st.sampled_from([member.value for member in enum_cls])
    return st.one_of(st.none(), valid, st.sampled_from(_INVALID_FRONTMATTER_VALUES))


@st.composite
def _resolve_cases(draw):
    authority_ceiling = draw(st.sampled_from(_AUTHORITIES))
    default_authority = draw(st.sampled_from(_AUTHORITIES))
    default_scope = draw(st.sampled_from(_SCOPES))
    default_policy = draw(st.sampled_from(_POLICIES))
    policy = SourceKindPolicy(
        source_kind="synthetic", authority_ceiling=authority_ceiling, default_authority=default_authority,
        default_scope=default_scope, default_policy=default_policy,
        include_globs=(), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    root_is_canonical = draw(st.booleans())
    override_authority = draw(st.one_of(st.none(), st.sampled_from(_AUTHORITIES)))
    override_lifecycle = draw(st.one_of(st.none(), st.sampled_from(list(Lifecycle))))
    override_scope = draw(st.one_of(st.none(), st.sampled_from(_SCOPES)))
    override_policy = draw(st.one_of(st.none(), st.sampled_from(_POLICIES)))
    override = None
    if any(v is not None for v in (override_authority, override_lifecycle, override_scope, override_policy)):
        override = DocumentOverride(
            source_root_id="r", relative_path="d.md",
            authority=override_authority, lifecycle=override_lifecycle,
            scope=override_scope, retrieval_policy=override_policy,
        )
    ownership_status = draw(st.sampled_from(_OWNERSHIP_STATUSES))
    ownership = OwnershipResult(status=ownership_status, project_id=("p" if ownership_status == "resolved" else None), claims=())

    # M7: vary frontmatter too — previously _resolve_cases() always used an empty
    # Frontmatter, so "regardless of how frontmatter AND override are set" was only ever
    # exercised for the override half. fm_status is drawn separately (free text/int,
    # including invalid types) since it is a status_map LOOKUP KEY, not an enum.
    fm_data: dict = {}
    for field_name, enum_cls in (
        ("authority", Authority), ("scope", Scope), ("retrieval_policy", RetrievalPolicy), ("lifecycle", Lifecycle),
    ):
        value = draw(_frontmatter_field_strategy(enum_cls))
        if value is not None:
            fm_data[field_name] = value
    fm_status = draw(st.one_of(st.none(), st.text(max_size=8), st.integers(), st.sampled_from(_INVALID_FRONTMATTER_VALUES)))
    if fm_status is not None:
        fm_data["status"] = fm_status

    inp = ResolveInput(
        source_kind="synthetic", root_is_canonical=root_is_canonical,
        candidates=MetadataCandidates(frontmatter=_empty_frontmatter(fm_data or None)),
        override=override, ownership=ownership, signals=(),
    )
    return policy, inp


@given(_resolve_cases())
def test_property_effective_authority_never_exceeds_kind_ceiling(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    assert AUTHORITY_TRUST[resolved.authority] <= AUTHORITY_TRUST[policy.authority_ceiling]


@given(_resolve_cases())
def test_property_auto_body_only_for_approved_authority(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_BODY:
        assert resolved.authority == Authority.APPROVED


@given(_resolve_cases())
def test_property_auto_hint_only_for_approved_or_auto_memory(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.effective_retrieval_policy == RetrievalPolicy.AUTO_HINT:
        assert resolved.authority in (Authority.APPROVED, Authority.AUTO_MEMORY)


@given(_resolve_cases())
def test_property_superseded_lifecycle_caps_to_manual_only_or_stricter(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    resolved = resolver.resolve(inp)
    if resolved.lifecycle == Lifecycle.SUPERSEDED:
        assert RESTRICTIVENESS[resolved.effective_retrieval_policy] >= RESTRICTIVENESS[RetrievalPolicy.MANUAL_ONLY]


@given(_resolve_cases())
def test_property_adding_stale_marker_signal_never_loosens_effective_policy(case):
    policy, inp = case
    resolver = PolicyResolver({"synthetic": policy})
    without_signal = inp
    with_signal = ResolveInput(
        source_kind=inp.source_kind, root_is_canonical=inp.root_is_canonical,
        candidates=inp.candidates, override=inp.override, ownership=inp.ownership,
        signals=(DerivedSignal(signal="explicit_stale_marker", value="true", rule_version="v1", effect="policy", evidence=None),),
    )
    base = resolver.resolve(without_signal)
    with_marker = resolver.resolve(with_signal)
    assert RESTRICTIVENESS[with_marker.effective_retrieval_policy] >= RESTRICTIVENESS[base.effective_retrieval_policy]
