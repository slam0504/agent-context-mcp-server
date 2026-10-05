"""Task 1 (spec 3.7): ingest_fingerprint() changes if ANY of its seven components changes.

These tests only call the pure ingest_fingerprint() function directly -- no pipeline.py
dependency -- so they can genuinely fail with ModuleNotFoundError before fingerprint.py
exists, and genuinely pass once it does. fingerprint_for()'s wiring through a real
pipeline.plan_run()/enumerate_source() (items 5 and 7 in particular, which depend on
real SourcePlan/PlannedRun state) is exercised separately by Task 2's
test_fingerprint_for_reflects_a_document_override_change and the two regression tests
for items 5/7 (tests/test_pipeline.py), which need pipeline.py and therefore cannot run
until that task.
"""
from agent_context.fingerprint import ingest_fingerprint


def _base_kwargs():
    return dict(
        adapter_version="v1", chunker_version="v1", chunk_max_chars=1500,
        policy_hash="policy-hash-a", override_hash="override-hash-a",
        ownership_fingerprint="ownership-fp-a", parser_version="v1",
        root_is_canonical=True,
    )


def test_ingest_fingerprint_is_deterministic_for_identical_input():
    kwargs = _base_kwargs()
    assert ingest_fingerprint(**kwargs) == ingest_fingerprint(**kwargs)


def test_ingest_fingerprint_changes_when_adapter_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "adapter_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_chunker_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "chunker_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_chunk_max_chars_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "chunk_max_chars": 800})
    assert base != changed


def test_ingest_fingerprint_changes_when_policy_hash_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "policy_hash": "policy-hash-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_override_hash_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "override_hash": "override-hash-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_ownership_fingerprint_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "ownership_fingerprint": "ownership-fp-b"})
    assert base != changed


def test_ingest_fingerprint_changes_when_parser_version_changes():
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "parser_version": "v2"})
    assert base != changed


def test_ingest_fingerprint_changes_when_root_is_canonical_changes():
    # spec 3.7 item 7: the source root's `canonical` setting decides the document's trust
    # ceiling (spec 2.4) -- flipping it must invalidate the fingerprint even though none of
    # the other six components changed.
    base = ingest_fingerprint(**_base_kwargs())
    changed = ingest_fingerprint(**{**_base_kwargs(), "root_is_canonical": False})
    assert base != changed
