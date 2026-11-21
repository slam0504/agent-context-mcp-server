"""auto_hint 的模式判定與門檻設定（Plan 4 D4 / D5）。

hook 路徑必須保持輕量：這裡不得 import store.sync、store.writer、pipeline、adapters、
runtime.coordinator、inventory，也不 import query.engine（它會帶進較重的依賴）。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from agent_context.config.loader import (
    ConfigError,
    _reject_unknown_keys,
    _require_int,
    _require_mapping,
    _require_string_list,
    load_yaml_strict,
)
from agent_context.config.models import AutoHintSettings
from agent_context.metadata.enums import Authority, Lifecycle

AUTO_HINT_ENV = "AGENT_CONTEXT_AUTO_HINT"
HINT_CONFIG_FILENAME = "auto-hint.yaml"
MAX_HINTS_MAX = 3
# 對齊 query.engine.MAX_LIMIT；不在這裡 import 它，由 tests/hooks/test_settings.py 釘住兩者相等。
SEARCH_LIMIT_MAX = 20

Mode = Literal["off", "shadow", "on"]


def effective_mode(settings: AutoHintSettings, env: Mapping[str, str]) -> tuple[Mode, str | None]:
    """環境變數只能把模式強制關閉（D5）；其他值一律忽略，並回傳要寫入 log 的說明。"""
    raw = env.get(AUTO_HINT_ENV)
    if raw is None or raw == "":
        return settings.mode, None
    if raw.strip().lower() == "off":
        return "off", None
    return settings.mode, f"{AUTO_HINT_ENV}={raw!r} ignored: only 'off' is accepted"


@dataclass(frozen=True)
class HintConfig:
    hint_version: str
    min_score: float
    min_coverage: float
    min_authority: str
    excluded_lifecycles: frozenset[str]
    max_gap_from_top: float
    max_hints: int
    max_total_chars: int
    max_excerpt_chars: int
    max_summary_chars: int
    min_prompt_chars: int
    search_limit: int


_KEYS = frozenset(HintConfig.__dataclass_fields__)


def _number(value: Any, context: str, *, minimum: float, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        raise ConfigError(f"{context}: must be a finite number, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f">= {minimum}" if maximum is None else f"between {minimum} and {maximum}"
        raise ConfigError(f"{context}: must be {bound}, got {value}")
    return float(value)


def _enum_value(value: Any, enum_cls: type, context: str) -> str:
    if not isinstance(value, str) or value not in {member.value for member in enum_cls}:  # type: ignore[attr-defined]
        raise ConfigError(f"{context}: must be a {enum_cls.__name__} value, got {value!r}")
    return value


def load_hint_config(repo_config_dir: Path) -> HintConfig:
    path = repo_config_dir / HINT_CONFIG_FILENAME
    ctx = str(path)
    data = _require_mapping(load_yaml_strict(path), ctx)
    _reject_unknown_keys(data, _KEYS, ctx)
    missing = sorted(_KEYS - set(data))
    if missing:
        raise ConfigError(f"{ctx}: missing required key(s) {missing}")

    def at(key: str) -> str:
        return f"{ctx}.{key}"

    hint_version = data["hint_version"]
    if not isinstance(hint_version, str) or not hint_version:
        raise ConfigError(f"{at('hint_version')}: must be a non-empty string, got {hint_version!r}")
    excluded = _require_string_list(data["excluded_lifecycles"], at("excluded_lifecycles"))
    for item in excluded:
        _enum_value(item, Lifecycle, at("excluded_lifecycles"))
    return HintConfig(
        hint_version=hint_version,
        min_score=_number(data["min_score"], at("min_score"), minimum=0.0),
        min_coverage=_number(data["min_coverage"], at("min_coverage"), minimum=0.0, maximum=1.0),
        min_authority=_enum_value(data["min_authority"], Authority, at("min_authority")),
        excluded_lifecycles=frozenset(excluded),
        max_gap_from_top=_number(data["max_gap_from_top"], at("max_gap_from_top"), minimum=0.0),
        max_hints=_require_int(data["max_hints"], at("max_hints"), minimum=1, maximum=MAX_HINTS_MAX),
        max_total_chars=_require_int(data["max_total_chars"], at("max_total_chars"), minimum=1),
        max_excerpt_chars=_require_int(data["max_excerpt_chars"], at("max_excerpt_chars"), minimum=1),
        max_summary_chars=_require_int(data["max_summary_chars"], at("max_summary_chars"), minimum=1),
        min_prompt_chars=_require_int(data["min_prompt_chars"], at("min_prompt_chars"), minimum=1),
        search_limit=_require_int(data["search_limit"], at("search_limit"), minimum=1, maximum=SEARCH_LIMIT_MAX),
    )
