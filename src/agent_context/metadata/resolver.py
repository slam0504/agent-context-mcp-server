"""PolicyResolver: the sole entry point producing authority/lifecycle/scope/retrieval policy (spec 2.3-2.6)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_context.config.models import DocumentOverride, SourceKindPolicy, StatusMapping
from agent_context.metadata.enums import (
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    Scope,
    classify_enum_value,
    least_trusted,
    most_restrictive,
)
from agent_context.metadata.frontmatter import Frontmatter, QualityIssue
from agent_context.metadata.signals import DerivedSignal
from agent_context.ownership.resolver import OwnershipResult


@dataclass(frozen=True)
class MetadataCandidates:
    frontmatter: Frontmatter


@dataclass(frozen=True)
class ResolveInput:
    source_kind: str
    root_is_canonical: bool
    candidates: MetadataCandidates
    override: DocumentOverride | None
    ownership: OwnershipResult | None
    signals: tuple[DerivedSignal, ...]


@dataclass(frozen=True)
class PolicyAdjustment:
    rule_id: str
    reason: str
    evidence: Mapping[str, Any]
    before: RetrievalPolicy
    after: RetrievalPolicy


@dataclass(frozen=True)
class ResolvedMetadata:
    authority: Authority
    lifecycle: Lifecycle
    scope: Scope
    configured_retrieval_policy: RetrievalPolicy
    effective_retrieval_policy: RetrievalPolicy
    metadata_basis: Mapping[str, MetadataLayer]
    policy_adjustments: tuple[PolicyAdjustment, ...]
    review_state: str | None
    quality_issues: tuple[QualityIssue, ...]


_SOURCE_AUTHORITY_CAP: dict[Authority, RetrievalPolicy] = {
    Authority.APPROVED: RetrievalPolicy.AUTO_BODY,
    Authority.AUTO_MEMORY: RetrievalPolicy.AUTO_HINT,
    Authority.ARTIFACT: RetrievalPolicy.MANUAL_ONLY,
    Authority.UNKNOWN: RetrievalPolicy.MANUAL_ONLY,
}

# Only a whitelisted, version-pinned derived signal may lower the effective policy. This
# must be extended deliberately (new entry + its own fixture/property test) whenever a new
# policy-effect signal is added — never implicitly, just because a signal claims effect="policy".
_ALLOWED_POLICY_SIGNALS: frozenset[str] = frozenset({"explicit_stale_marker.v1"})


def _resolve_dimension(
    frontmatter_raw: Any,
    override_value: Any,
    adapter_value: Any,
    enum_cls: type,
    field_name: str,
    quality_issues: list[QualityIssue],
) -> tuple[Any, MetadataLayer]:
    for layer, raw in ((MetadataLayer.FRONTMATTER, frontmatter_raw), (MetadataLayer.OVERRIDE, override_value)):
        if raw is None:
            continue
        value, kind = classify_enum_value(raw, enum_cls)
        if kind is None:
            return value, layer
        quality_issues.append(
            QualityIssue(field=field_name, kind=kind, detail=f"{field_name}={raw!r} is not a valid {enum_cls.__name__}")
        )
        continue
    return adapter_value, MetadataLayer.ADAPTER_RULE


def _valid_status_key(fm_data: Mapping[str, Any], quality_issues: list[QualityIssue]) -> str | None:
    """Spec 2.5: `status` is a lookup KEY into the kind's status_map, not an enum — there is
    no classify_enum_value() to delegate to. It must still be a str (F8 / codex C4): a
    non-str value like `status: 1` must never silently stringify into a lookup key (an int
    1 wrongly matching a status_map string key "1" that its author never meant to trigger).
    Computed ONCE in PolicyResolver.resolve() and passed to both _frontmatter_lifecycle and
    _review_state so an invalid type records exactly one "status"/"type_error" quality
    issue, not two independent ones.
    """
    status_raw = fm_data.get("status")
    if status_raw is None:
        return None
    if not isinstance(status_raw, str):
        quality_issues.append(QualityIssue(field="status", kind="type_error", detail=f"status={status_raw!r} is not a string"))
        return None
    return status_raw.strip().lower()


def _frontmatter_lifecycle(
    fm_data: Mapping[str, Any], status_key: str | None, status_map: Mapping[str, StatusMapping], quality_issues: list[QualityIssue]
) -> Lifecycle | None:
    raw = fm_data.get("lifecycle")
    if raw is not None:
        value, kind = classify_enum_value(raw, Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED})
        if kind is None:
            return value
        quality_issues.append(QualityIssue(field="lifecycle", kind=kind, detail=f"lifecycle={raw!r} is not valid"))

    if status_key is not None:
        mapping = status_map.get(status_key)
        if mapping is not None and mapping.lifecycle is not None:
            return mapping.lifecycle
    return None


def _review_state(status_key: str | None, status_map: Mapping[str, StatusMapping]) -> str | None:
    if status_key is None:
        return None
    mapping = status_map.get(status_key)
    if mapping is not None and mapping.review_state is not None:
        return mapping.review_state
    return None


def _apply_cap(
    running: RetrievalPolicy,
    cap: RetrievalPolicy | None,
    rule_id: str,
    reason: str,
    evidence: Mapping[str, Any],
    adjustments: list[PolicyAdjustment],
) -> RetrievalPolicy:
    if cap is None:
        return running
    new_running = most_restrictive(running, cap)
    if new_running != running:
        adjustments.append(PolicyAdjustment(rule_id=rule_id, reason=reason, evidence=evidence, before=running, after=new_running))
    return new_running


class PolicyResolver:
    def __init__(self, policies: Mapping[str, SourceKindPolicy]) -> None:
        self._policies = policies

    def resolve(self, inp: ResolveInput) -> ResolvedMetadata:
        policy = self._policies[inp.source_kind]
        fm = inp.candidates.frontmatter
        fm_data = fm.data
        quality_issues: list[QualityIssue] = list(fm.issues)
        metadata_basis: dict[str, MetadataLayer] = {}

        override_authority = inp.override.authority if inp.override else None
        authority, authority_basis = _resolve_dimension(
            fm_data.get("authority"), override_authority, policy.default_authority,
            Authority, "authority", quality_issues,
        )
        metadata_basis["authority"] = authority_basis
        clamped_authority = least_trusted(authority, policy.authority_ceiling)
        if clamped_authority != authority:
            quality_issues.append(
                QualityIssue(field="authority", kind="ceiling_clamped", detail=f"{authority} exceeds ceiling {policy.authority_ceiling} for kind {inp.source_kind}")
            )
            authority = clamped_authority
        if authority == Authority.APPROVED and not inp.root_is_canonical:
            quality_issues.append(
                QualityIssue(field="authority", kind="ceiling_clamped", detail="approved authority requires a canonical root")
            )
            authority = Authority.UNKNOWN

        status_key = _valid_status_key(fm_data, quality_issues)
        review_state = _review_state(status_key, policy.status_map)
        fm_lifecycle = _frontmatter_lifecycle(fm_data, status_key, policy.status_map, quality_issues)
        override_lifecycle = inp.override.lifecycle if inp.override else None
        if fm_lifecycle is not None:
            lifecycle, lifecycle_basis = fm_lifecycle, MetadataLayer.FRONTMATTER
        elif override_lifecycle is not None:
            lifecycle, lifecycle_basis = override_lifecycle, MetadataLayer.OVERRIDE
        elif policy.default_lifecycle is not None and (
            fm_data.get("status") is None or review_state == "approved"
        ):
            lifecycle, lifecycle_basis = policy.default_lifecycle, MetadataLayer.ADAPTER_RULE
        else:
            lifecycle, lifecycle_basis = Lifecycle.UNKNOWN, MetadataLayer.ADAPTER_RULE
        metadata_basis["lifecycle"] = lifecycle_basis

        override_scope = inp.override.scope if inp.override else None
        scope, scope_basis = _resolve_dimension(
            fm_data.get("scope"), override_scope, policy.default_scope,
            Scope, "scope", quality_issues,
        )
        metadata_basis["scope"] = scope_basis
        if policy.default_scope == Scope.PROJECT and scope == Scope.GLOBAL:
            quality_issues.append(
                QualityIssue(field="scope", kind="ceiling_clamped", detail=f"kind {inp.source_kind} cannot be promoted from project to global")
            )
            scope = Scope.PROJECT

        override_policy = inp.override.retrieval_policy if inp.override else None
        configured_policy, policy_basis = _resolve_dimension(
            fm_data.get("retrieval_policy"), override_policy, policy.default_policy,
            RetrievalPolicy, "retrieval_policy", quality_issues,
        )
        metadata_basis["retrieval_policy"] = policy_basis

        running = configured_policy
        adjustments: list[PolicyAdjustment] = []

        source_authority_cap = _SOURCE_AUTHORITY_CAP[authority]
        running = _apply_cap(
            running, source_authority_cap, "source_authority_cap",
            f"authority is {authority.value}", {"authority": authority.value}, adjustments,
        )

        lifecycle_cap = RetrievalPolicy.MANUAL_ONLY if lifecycle == Lifecycle.SUPERSEDED else None
        running = _apply_cap(
            running, lifecycle_cap, "lifecycle_cap.superseded",
            "lifecycle is superseded", {"lifecycle": lifecycle.value}, adjustments,
        )

        # Fail-closed: a project-scoped document with no ownership information at all
        # (inp.ownership is None, e.g. the orchestrator never attempted resolution) is
        # treated the same as an explicit "unknown" status, not as "no cap applies".
        ownership_status: str | None = None
        if scope == Scope.PROJECT:
            if inp.ownership is None:
                ownership_status = "unknown"
            elif inp.ownership.status in ("unknown", "conflict"):
                ownership_status = inp.ownership.status
        if ownership_status is not None:
            running = _apply_cap(
                running, RetrievalPolicy.MANUAL_ONLY, f"ownership_cap.{ownership_status}",
                f"ownership status is {ownership_status}", {"ownership_status": ownership_status}, adjustments,
            )

        for signal in inp.signals:
            if signal.effect != "policy":
                continue
            signal_key = f"{signal.signal}.{signal.rule_version}"
            if signal_key not in _ALLOWED_POLICY_SIGNALS:
                # Only a whitelisted, version-pinned rule may ever lower the effective
                # policy; an unrecognized effect="policy" signal is a data-quality problem
                # to surface, not something that silently gets to downgrade retrieval.
                quality_issues.append(
                    QualityIssue(field=None, kind="unknown_policy_signal", detail=f"unrecognized policy-effect signal: {signal_key}")
                )
                continue
            evidence = (
                {"start_line": signal.evidence.start_line, "end_line": signal.evidence.end_line, "matched_text": signal.evidence.matched_text}
                if signal.evidence is not None
                else {}
            )
            reason = "explicit stale marker" if signal.signal == "explicit_stale_marker" else signal.signal
            running = _apply_cap(running, RetrievalPolicy.MANUAL_ONLY, signal_key, reason, evidence, adjustments)

        return ResolvedMetadata(
            authority=authority, lifecycle=lifecycle, scope=scope,
            configured_retrieval_policy=configured_policy, effective_retrieval_policy=running,
            metadata_basis=metadata_basis, policy_adjustments=tuple(adjustments),
            review_state=review_state, quality_issues=tuple(quality_issues),
        )
