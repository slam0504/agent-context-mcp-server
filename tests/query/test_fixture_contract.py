"""Pins the indexed_project fixture's documented contents so drift is caught here, not in
Task 5-7 failures."""
import sqlite3

EXPECTED = {
    ("approved-memory", "global-style.md"): ("approved", "auto-body", None),
    ("approved-memory", "excluded-note.md"): ("approved", "excluded", None),
    ("approved-memory", "identical.md"): ("approved", "auto-body", None),
    ("a-mirror", "identical.md"): ("unknown", "manual-only", None),
    ("approved-memory", "deploy-active.md"): ("approved", "auto-body", None),
    ("approved-memory", "deploy-old.md"): ("approved", "manual-only", None),
    ("approved-memory", "sync-cjk.md"): ("approved", "auto-body", None),
    ("review-memory", "manual-only.md"): ("unknown", "manual-only", None),
}


def test_fixture_documents_match_the_documented_table(indexed_project):
    conn = sqlite3.connect(indexed_project.db_path)
    rows = {
        (r[0], r[1]): r[2:]
        for r in conn.execute(
            "SELECT source_root_id, relative_path, authority, effective_retrieval_policy, project_id, content_group_id FROM documents"
        )
    }
    conn.close()
    for key, (authority, policy, _) in EXPECTED.items():
        assert rows[key][0] == authority and rows[key][1] == policy, key
    auto = {k: v for k, v in rows.items() if k[0] == "claude-auto-memory"}
    assert len(auto) == 4
    for key, v in auto.items():
        assert v[:2] == ("auto-memory", "auto-hint"), key
    by_name = {}
    for (_, rel), v in auto.items():
        by_name.setdefault(rel.rsplit("/", 1)[1], []).append(v)
    ids = set(indexed_project.project_ids.values())
    assert {v[2] for vs in by_name.values() for v in vs} == ids
    assert len({v[3] for v in by_name["shared-hint.md"]}) == 1 and len(by_name["shared-hint.md"]) == 2
    assert rows[("approved-memory", "identical.md")][3] == rows[("a-mirror", "identical.md")][3]
    assert rows[("approved-memory", "deploy-active.md")][3] != rows[("approved-memory", "deploy-old.md")][3]
    # the pair only canonical status can separate: equal authority/policy/project/group, canonical root sorts last
    pair = {k[0]: v for k, v in rows.items() if k[1].endswith("/canon-pair.md")}
    assert set(pair) == {"a-auto-plain", "z-auto-canon"}
    assert pair["a-auto-plain"][:3] == pair["z-auto-canon"][:3] == ("auto-memory", "auto-hint", indexed_project.project_ids["alpha"])
    assert pair["a-auto-plain"][3] == pair["z-auto-canon"][3]
    canonical = {r.source_root_id for r in indexed_project.config.local.roots if r.canonical}
    assert canonical == {"approved-memory", "z-auto-canon"}
    assert "a-auto-plain" < "z-auto-canon"
