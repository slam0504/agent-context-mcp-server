from pathlib import Path

import pytest
import yaml

from agent_context.adapters.base import safe_walk
from agent_context.config.loader import ConfigError, load_config
from agent_context.metadata.enums import Lifecycle

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
_POLICIES = yaml.safe_load((CONFIG_DIR / "source-policies.yaml").read_text(encoding="utf-8"))

# F1: for each of the 7 shipped source kinds, a small fixture tree with both a file the
# kind's include/exclude globs are meant to select and a nested-too-deep sibling that a
# segment-crossing fnmatch bug would have wrongly selected too. `expected` lists exactly
# the relative paths that must be enumerated.
_FIXTURE_CASES: dict[str, tuple[tuple[str, bytes], ...]] = {
    "approved_memory": (("feedback.md", b"a"), ("sub/nested.md", b"b")),
    "review_memory": (("review.md", b"a"), ("sub/nested.md", b"b")),
    "claude_auto_memory": (
        ("slug/memory/note.md", b"a"), ("slug/memory/MEMORY.md", b"b"),
        ("outer/slug/memory/note.md", b"c"), ("slug/memory/sub/note.md", b"d"),
    ),
    "superpowers_docs": (
        ("docs/superpowers/plans/a.md", b"a"), ("docs/superpowers/specs/b.md", b"b"),
        ("docs/superpowers/plans/archive/c.md", b"c"), ("docs/other/d.md", b"d"),
    ),
    "remember_notes": (
        (".remember/now.md", b"a"), (".remember/archive-2024.md", b"b"),
        (".remember/archive/2024/log.md", b"c"), (".remember/ignored.md", b"d"),
    ),
    "codex_rollout_summaries": (("summary.md", b"a"), ("sub/nested.md", b"b")),
    "codex_raw_memories": (("raw_memories.md", b"a"), ("sub/nested.md", b"b")),
}

_EXPECTED: dict[str, tuple[str, ...]] = {
    "approved_memory": ("feedback.md",),
    "review_memory": ("review.md",),
    "claude_auto_memory": ("slug/memory/note.md",),
    "superpowers_docs": ("docs/superpowers/plans/a.md", "docs/superpowers/specs/b.md"),
    "remember_notes": (".remember/archive-2024.md", ".remember/now.md"),
    "codex_rollout_summaries": ("summary.md",),
    "codex_raw_memories": ("raw_memories.md",),
}


@pytest.mark.parametrize("kind", sorted(_FIXTURE_CASES))
def test_shipped_policy_globs_select_exactly_the_intended_files(tmp_path, write_bytes_file, kind):
    for relative_path, data in _FIXTURE_CASES[kind]:
        write_bytes_file(tmp_path / relative_path, data)
    policy = _POLICIES[kind]
    found = sorted(
        p.relative_to(tmp_path).as_posix()
        for p in safe_walk(tmp_path, include_globs=policy["include_globs"], exclude_globs=policy.get("exclude_globs") or [])
    )
    assert found == sorted(_EXPECTED[kind])


def test_shipped_source_policies_defines_all_seven_kinds():
    data = yaml.safe_load((CONFIG_DIR / "source-policies.yaml").read_text(encoding="utf-8"))
    assert set(data.keys()) == {
        "approved_memory", "review_memory", "claude_auto_memory", "superpowers_docs",
        "remember_notes", "codex_rollout_summaries", "codex_raw_memories",
    }


def test_shipped_metadata_overrides_aliases_only_old_moved_slugs():
    data = yaml.safe_load((CONFIG_DIR / "metadata-overrides.yaml").read_text(encoding="utf-8"))
    aliases = data["project_aliases"]["claude_project_slug"]
    # Old slugs of moved projects point at the current repo's repo-local id.
    assert aliases["-Users-eason-tseng-playground-asurada"].startswith("repo-local:")
    assert aliases["-Users-eason-tseng-playground-game-management-platform"].startswith("repo-local:")
    # A slug that still forward-matches an existing repo must not be aliased (it would conflict).
    assert "-Users-eason-tseng-playground-project-asurada" not in aliases


def test_shipped_config_loads_with_a_minimal_local_config(tmp_path):
    local_config = {
        "roots": [
            {
                "source_root_id": "approved-memory",
                "kind": "approved_memory",
                "path": str(tmp_path / "approved"),
                "canonical": True,
                "required": True,
            },
        ],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(tmp_path / "state"),
        "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local_config, sort_keys=False), encoding="utf-8")

    config = load_config(CONFIG_DIR, local_path)

    assert len(config.policies) == 7
    assert config.local.roots[0].kind == "approved_memory"


def test_shipped_sources_local_example_is_valid_yaml_with_expected_top_level_keys():
    data = yaml.safe_load((CONFIG_DIR / "sources.local.example.yaml").read_text(encoding="utf-8"))
    assert {"roots", "scan_roots", "discovered_sources", "wake", "state_dir", "db_path"} <= data.keys()


def _write_minimal_local_config(tmp_path: Path) -> Path:
    local_config = {
        "roots": [
            {
                "source_root_id": "approved-memory",
                "kind": "approved_memory",
                "path": str(tmp_path / "approved"),
                "canonical": True,
                "required": True,
            },
        ],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(tmp_path / "state"),
        "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local_config, sort_keys=False), encoding="utf-8")
    return local_path


def test_shipped_source_policies_only_approved_memory_has_default_lifecycle_active(tmp_path):
    local_path = _write_minimal_local_config(tmp_path)
    config = load_config(CONFIG_DIR, local_path)
    assert config.policies["approved_memory"].default_lifecycle == Lifecycle.ACTIVE
    for kind, policy in config.policies.items():
        if kind != "approved_memory":
            assert policy.default_lifecycle is None, kind


def test_loader_rejects_invalid_default_lifecycle_enum(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    policies = yaml.safe_load((CONFIG_DIR / "source-policies.yaml").read_text(encoding="utf-8"))
    policies["approved_memory"]["default_lifecycle"] = "bogus-lifecycle"
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies, sort_keys=False), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(
        yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}),
        encoding="utf-8",
    )
    local_path = _write_minimal_local_config(tmp_path)
    with pytest.raises(ConfigError, match="invalid Lifecycle value"):
        load_config(config_dir, local_path)
