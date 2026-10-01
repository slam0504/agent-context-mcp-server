import hashlib
from pathlib import Path

from agent_context.config.models import (
    AppConfig,
    DocumentOverride,
    LocalConfig,
    Overrides,
    SourceKindPolicy,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory",
        authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT,
        include_globs=("*.md",),
        exclude_globs=(),
        status_map={},
        max_file_bytes=1048576,
        chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _app_config(policy, documents=None):
    local = LocalConfig(
        roots=(), scan_roots=(), discovered_sources=(), wake=WakeSettings(),
        state_dir=Path("/tmp/agent-context-state"), db_path=Path("/tmp/agent-context-state/index.db"),
    )
    overrides = Overrides(documents=documents or {}, claude_slug_aliases={}, repo_identity_aliases={})
    return AppConfig(policies={"claude_auto_memory": policy}, overrides=overrides, local=local)


def test_policy_hash_is_stable_across_calls():
    config = _app_config(_policy())
    assert config.policy_hash("claude_auto_memory") == config.policy_hash("claude_auto_memory")


def test_policy_hash_changes_when_policy_field_changes():
    config_a = _app_config(_policy())
    config_b = _app_config(_policy(max_file_bytes=2048))
    assert config_a.policy_hash("claude_auto_memory") != config_b.policy_hash("claude_auto_memory")


def test_override_hash_for_absent_override_is_hash_of_literal_none():
    config = _app_config(_policy())
    expected = hashlib.sha256(b"none").hexdigest()
    assert config.override_hash("claude_auto_memory", "slug/memory/a.md") == expected


def test_override_hash_differs_when_an_override_exists():
    override = DocumentOverride(
        source_root_id="claude_auto_memory", relative_path="slug/memory/a.md",
        authority=None, lifecycle=None, scope=None, retrieval_policy=RetrievalPolicy.MANUAL_ONLY,
    )
    config = _app_config(_policy(), documents={("claude_auto_memory", "slug/memory/a.md"): override})
    absent_hash = hashlib.sha256(b"none").hexdigest()
    assert config.override_hash("claude_auto_memory", "slug/memory/a.md") != absent_hash
