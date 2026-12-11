"""Configuration dataclasses: source policies, overrides and local machine config (spec 3.2)."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from agent_context.metadata.enums import Authority, Lifecycle, RetrievalPolicy, Scope

# The 7 source kinds this project knows about. Shared by config/loader.py (Task 4, which
# cannot import agent_context.adapters without creating a Task-ordering problem — the
# adapters do not exist until Tasks 7-10) and adapters/__init__.py's ADAPTERS registry
# (Task 11, which asserts ADAPTERS.keys() == KNOWN_KINDS so the two can never drift apart).
KNOWN_KINDS: frozenset[str] = frozenset({
    "approved_memory",
    "review_memory",
    "claude_auto_memory",
    "superpowers_docs",
    "remember_notes",
    "codex_rollout_summaries",
    "codex_raw_memories",
})


@dataclass(frozen=True)
class StatusMapping:
    review_state: str | None
    lifecycle: Lifecycle | None


@dataclass(frozen=True)
class SourceKindPolicy:
    source_kind: str
    authority_ceiling: Authority
    default_authority: Authority
    default_scope: Scope
    default_policy: RetrievalPolicy
    include_globs: tuple[str, ...]
    exclude_globs: tuple[str, ...]
    status_map: Mapping[str, StatusMapping]
    max_file_bytes: int
    chunked: bool
    default_lifecycle: Lifecycle | None = None


@dataclass(frozen=True)
class DocumentOverride:
    source_root_id: str
    relative_path: str
    authority: Authority | None
    lifecycle: Lifecycle | None
    scope: Scope | None
    retrieval_policy: RetrievalPolicy | None


@dataclass(frozen=True)
class Overrides:
    documents: Mapping[tuple[str, str], DocumentOverride]
    claude_slug_aliases: Mapping[str, str]


@dataclass(frozen=True)
class SourceRoot:
    source_root_id: str
    kind: str
    path: Path
    canonical: bool = False
    required: bool = True


@dataclass(frozen=True)
class ScanRoot:
    scan_root_id: str
    path: Path
    max_depth: int
    exclude_dirs: tuple[str, ...]
    follow_symlinks: bool = False


@dataclass(frozen=True)
class DiscoveredSource:
    kind: str
    scan_root_id: str


@dataclass(frozen=True)
class WakeSettings:
    lock_wait_seconds: int = 10
    stale_seconds: int = 60
    guard_wait_ms: int = 50
    spawn_timeout_seconds: int = 5
    safety_margin_seconds: int = 30


@dataclass(frozen=True)
class AutoHintSettings:
    """auto_hint 的本機設定（sources.local.yaml 的 auto_hint 區段）。預設關閉、不記錄 prompt 原文。"""

    mode: Literal["off", "shadow", "on"] = "off"
    log_prompt_text: bool = False


@dataclass(frozen=True)
class LocalConfig:
    roots: tuple[SourceRoot, ...]
    scan_roots: tuple[ScanRoot, ...]
    discovered_sources: tuple[DiscoveredSource, ...]
    wake: WakeSettings
    state_dir: Path
    db_path: Path
    auto_hint: AutoHintSettings = AutoHintSettings()


def _to_jsonable(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    return value


@dataclass(frozen=True)
class AppConfig:
    policies: Mapping[str, SourceKindPolicy]
    overrides: Overrides
    local: LocalConfig

    def policy_hash(self, source_kind: str) -> str:
        policy = self.policies[source_kind]
        canonical = json.dumps(asdict(policy), sort_keys=True, default=_to_jsonable)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def override_hash(self, source_root_id: str, relative_path: str) -> str:
        override = self.overrides.documents.get((source_root_id, relative_path))
        if override is None:
            canonical = "none"
        else:
            canonical = json.dumps(asdict(override), sort_keys=True, default=_to_jsonable)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
