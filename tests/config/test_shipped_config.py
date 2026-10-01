from pathlib import Path

import yaml

from agent_context.config.loader import load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


def test_shipped_source_policies_defines_all_seven_kinds():
    data = yaml.safe_load((CONFIG_DIR / "source-policies.yaml").read_text(encoding="utf-8"))
    assert set(data.keys()) == {
        "approved_memory", "review_memory", "claude_auto_memory", "superpowers_docs",
        "remember_notes", "codex_rollout_summaries", "codex_raw_memories",
    }


def test_shipped_metadata_overrides_has_asurada_alias_example():
    data = yaml.safe_load((CONFIG_DIR / "metadata-overrides.yaml").read_text(encoding="utf-8"))
    aliases = data["project_aliases"]["claude_project_slug"]
    assert aliases["-Users-eason-tseng-playground-asurada"] == "asurada"
    assert aliases["-Users-eason-tseng-playground-project-asurada"] == "asurada"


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
