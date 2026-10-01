import pytest
from hypothesis import given, strategies as st

from agent_context.metadata.enums import (
    Authority,
    Lifecycle,
    MetadataLayer,
    RetrievalPolicy,
    classify_enum_value,
    least_trusted,
    most_restrictive,
)

POLICIES = [
    RetrievalPolicy.AUTO_BODY,
    RetrievalPolicy.AUTO_HINT,
    RetrievalPolicy.MANUAL_ONLY,
    RetrievalPolicy.EXCLUDED,
]


def test_authority_values():
    assert Authority.APPROVED == "approved"
    assert Authority.AUTO_MEMORY == "auto-memory"
    assert Authority.ARTIFACT == "artifact"
    assert Authority.UNKNOWN == "unknown"


def test_lifecycle_and_scope_values():
    assert Lifecycle.ACTIVE == "active"
    assert Lifecycle.COMPLETED == "completed"
    assert Lifecycle.SUPERSEDED == "superseded"
    assert Lifecycle.UNKNOWN == "unknown"


def test_retrieval_policy_values():
    assert RetrievalPolicy.AUTO_BODY == "auto-body"
    assert RetrievalPolicy.AUTO_HINT == "auto-hint"
    assert RetrievalPolicy.MANUAL_ONLY == "manual-only"
    assert RetrievalPolicy.EXCLUDED == "excluded"


def test_metadata_layer_values():
    assert MetadataLayer.FRONTMATTER == "frontmatter"
    assert MetadataLayer.OVERRIDE == "override"
    assert MetadataLayer.ADAPTER_RULE == "adapter_rule"


def test_least_trusted_picks_lower_trust_authority():
    assert least_trusted(Authority.APPROVED, Authority.AUTO_MEMORY) == Authority.AUTO_MEMORY
    assert least_trusted(Authority.ARTIFACT, Authority.UNKNOWN) == Authority.UNKNOWN
    assert least_trusted(Authority.APPROVED, Authority.APPROVED) == Authority.APPROVED


def test_most_restrictive_picks_highest_restrictiveness():
    assert most_restrictive(RetrievalPolicy.AUTO_BODY, RetrievalPolicy.MANUAL_ONLY) == RetrievalPolicy.MANUAL_ONLY
    assert most_restrictive(RetrievalPolicy.EXCLUDED, RetrievalPolicy.AUTO_HINT) == RetrievalPolicy.EXCLUDED


def test_most_restrictive_ignores_none():
    assert most_restrictive(None, RetrievalPolicy.AUTO_HINT, None) == RetrievalPolicy.AUTO_HINT


def test_most_restrictive_all_none_raises():
    with pytest.raises(ValueError):
        most_restrictive(None, None)


@given(st.permutations(POLICIES))
def test_most_restrictive_is_order_independent(perm):
    assert most_restrictive(*perm) == RetrievalPolicy.EXCLUDED


@given(
    st.lists(st.sampled_from(POLICIES), min_size=1, max_size=5),
    st.sampled_from(POLICIES),
)
def test_most_restrictive_adding_a_policy_never_decreases_restrictiveness(base, extra):
    from agent_context.metadata.enums import RESTRICTIVENESS

    before = most_restrictive(*base)
    after = most_restrictive(*base, extra)
    assert RESTRICTIVENESS[after] >= RESTRICTIVENESS[before]


def test_classify_enum_value_accepts_an_already_valid_enum_instance():
    assert classify_enum_value(Authority.APPROVED, Authority) == (Authority.APPROVED, None)


def test_classify_enum_value_accepts_a_matching_string_case_and_whitespace_insensitively():
    assert classify_enum_value("  Approved \n", Authority) == (Authority.APPROVED, None)


def test_classify_enum_value_rejects_a_non_string_non_enum_raw_value_as_type_error():
    assert classify_enum_value(["active"], Lifecycle) == (None, "type_error")
    assert classify_enum_value(5, Lifecycle) == (None, "type_error")
    assert classify_enum_value({"a": 1}, Lifecycle) == (None, "type_error")


def test_classify_enum_value_rejects_an_unmatched_string_as_enum_invalid():
    assert classify_enum_value("not-a-real-value", Lifecycle) == (None, "enum_invalid")


def test_classify_enum_value_applies_alias_before_enum_lookup():
    # "deprecated" is not itself a Lifecycle member — it's a synonym for SUPERSEDED.
    assert classify_enum_value("deprecated", Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED}) == (Lifecycle.SUPERSEDED, None)
