"""auto_hint 區段的解析（Plan 4 D4 / D6）：mode 只認 "off" / "shadow" / "on"，其他欄位的解析不變。"""
import dataclasses
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import ConfigError, load_config
from agent_context.config.models import AutoHintSettings

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def _load(tmp_path, auto_hint_text=None):
    config_dir = tmp_path / "config"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "source-policies.yaml").write_text("{}\n", encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(
        yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8"
    )
    text = (
        "roots: []\nscan_roots: []\ndiscovered_sources: []\nwake: {}\n"
        f"state_dir: {tmp_path / 'state'}\ndb_path: {tmp_path / 'state' / 'index.db'}\n"
    )
    if auto_hint_text is not None:
        text += "auto_hint:\n" + "".join(f"  {line}\n" for line in auto_hint_text.splitlines())
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(text, encoding="utf-8")
    return load_config(config_dir, local_path).local


def test_missing_auto_hint_section_defaults_to_off(tmp_path):
    assert _load(tmp_path).auto_hint == AutoHintSettings(mode="off", log_prompt_text=False)


@pytest.mark.parametrize(
    ("yaml_text", "expected"),
    [('mode: "off"', "off"), ("mode: off", "off"), ("mode: no", "off"), ('mode: "shadow"', "shadow"), ('mode: "on"', "on")],
)
def test_mode_values(tmp_path, yaml_text, expected):
    assert _load(tmp_path, yaml_text).auto_hint.mode == expected


@pytest.mark.parametrize("yaml_text", ["mode: on", "mode: yes", "mode: true", 'mode: "ON "', "mode: 1", "nope: 1"])
def test_invalid_or_unquoted_on_is_a_config_error(tmp_path, yaml_text):
    with pytest.raises(ConfigError) as exc_info:
        _load(tmp_path, yaml_text)
    if yaml_text in ("mode: on", "mode: yes", "mode: true"):
        assert 'mode: "on"' in str(exc_info.value)


def test_log_prompt_text_must_be_a_bool(tmp_path):
    assert _load(tmp_path, "log_prompt_text: true").auto_hint.log_prompt_text is True
    for bad in ('log_prompt_text: "true"', "log_prompt_text: 1", "log_prompt_text: on"):
        # "on" 在 YAML 是布林 true，仍是合法 bool；其餘（字串、整數）必須報錯
        if bad == "log_prompt_text: on":
            assert _load(tmp_path, bad).auto_hint.log_prompt_text is True
            continue
        with pytest.raises(ConfigError):
            _load(tmp_path, bad)


def test_other_local_fields_parse_exactly_as_before(tmp_path):
    without = _load(tmp_path)
    with_section = _load(tmp_path, 'mode: "shadow"\nlog_prompt_text: true')
    assert with_section.auto_hint == AutoHintSettings(mode="shadow", log_prompt_text=True)
    assert dataclasses.replace(with_section, auto_hint=AutoHintSettings()) == without
    # D6 的布林轉換只限 auto_hint.mode：wake 欄位仍拒絕布林
    with pytest.raises(ConfigError):
        text = tmp_path / "sources.local.yaml"
        _load(tmp_path)
        text.write_text(text.read_text(encoding="utf-8").replace("wake: {}", "wake:\n  guard_wait_ms: true"), encoding="utf-8")
        load_config(tmp_path / "config", text)


def test_shipped_example_local_config_keeps_mode_off():
    data = yaml.safe_load((REPO_CONFIG / "sources.local.example.yaml").read_text(encoding="utf-8"))
    assert data["auto_hint"]["mode"] == "off"
    assert data["auto_hint"]["log_prompt_text"] is False
