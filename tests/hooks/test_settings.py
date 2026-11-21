"""hooks/settings.py：環境變數只能關閉 auto_hint；門檻設定的載入與範圍檢查（Plan 4 D4 / D5）。"""
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import ConfigError
from agent_context.config.models import AutoHintSettings
from agent_context.hooks.settings import AUTO_HINT_ENV, SEARCH_LIMIT_MAX, effective_mode, load_hint_config
from agent_context.metadata.enums import Authority
from agent_context.query.engine import MAX_LIMIT

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def _shipped() -> dict:
    return yaml.safe_load((REPO_CONFIG / "auto-hint.yaml").read_text(encoding="utf-8"))


def _write(tmp_path, data) -> Path:
    (tmp_path / "auto-hint.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("configured", "env_value", "expected"),
    [
        ("on", "off", "off"), ("shadow", " OFF ", "off"), ("off", "on", "off"), ("off", "shadow", "off"),
        ("shadow", "on", "shadow"), ("on", "", "on"),
    ],
)
def test_env_can_only_force_off(configured, env_value, expected):
    mode, _ = effective_mode(AutoHintSettings(mode=configured), {AUTO_HINT_ENV: env_value})
    assert mode == expected


def test_env_note_is_only_returned_for_an_ignored_value():
    assert effective_mode(AutoHintSettings(mode="on"), {}) == ("on", None)
    assert effective_mode(AutoHintSettings(mode="on"), {AUTO_HINT_ENV: "off"}) == ("off", None)
    mode, note = effective_mode(AutoHintSettings(mode="on"), {AUTO_HINT_ENV: "shadow"})
    assert mode == "on" and note and "shadow" in note


def test_shipped_hint_config_loads_and_is_marked_uncalibrated():
    cfg = load_hint_config(REPO_CONFIG)
    assert cfg.hint_version.startswith("h0-uncalibrated")
    assert cfg.excluded_lifecycles == frozenset({"superseded"})
    assert (cfg.max_hints, cfg.search_limit, cfg.min_authority) == (3, 20, "auto-memory")
    assert (REPO_CONFIG / "auto-hint.yaml").read_text(encoding="utf-8").lstrip().startswith("#")


@pytest.mark.parametrize("value", [0, 21, True, "20"])
def test_search_limit_outside_1_to_20_is_a_config_error(tmp_path, value):
    data = _shipped() | {"search_limit": value}
    with pytest.raises(ConfigError):
        load_hint_config(_write(tmp_path, data))


def test_search_limit_upper_bound_matches_engine_max_limit():
    assert SEARCH_LIMIT_MAX == MAX_LIMIT
    data = _shipped() | {"search_limit": MAX_LIMIT}
    assert load_hint_config(REPO_CONFIG).search_limit == MAX_LIMIT and data["search_limit"] == MAX_LIMIT


@pytest.mark.parametrize("value", [0, 4, True])
def test_max_hints_outside_1_to_3_is_a_config_error(tmp_path, value):
    with pytest.raises(ConfigError):
        load_hint_config(_write(tmp_path, _shipped() | {"max_hints": value}))


def test_min_authority_must_be_an_authority_value(tmp_path):
    for authority in Authority:
        assert load_hint_config(_write(tmp_path, _shipped() | {"min_authority": authority.value})).min_authority == authority.value
    with pytest.raises(ConfigError):
        load_hint_config(_write(tmp_path, _shipped() | {"min_authority": "bogus"}))


def test_unknown_missing_and_mistyped_keys_are_config_errors(tmp_path):
    with pytest.raises(ConfigError):
        load_hint_config(_write(tmp_path, _shipped() | {"extra": 1}))
    data = _shipped()
    del data["min_score"]
    with pytest.raises(ConfigError):
        load_hint_config(_write(tmp_path, data))
    for key, bad in [("min_score", "2.0"), ("min_coverage", True), ("excluded_lifecycles", "superseded"),
                     ("max_total_chars", 1.5), ("hint_version", 3), ("min_prompt_chars", 0)]:
        with pytest.raises(ConfigError):
            load_hint_config(_write(tmp_path, _shipped() | {key: bad}))
