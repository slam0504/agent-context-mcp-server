"""spec 3.7 item 5: the slug that scopes a document's ownership fingerprint has exactly one
source -- Adapter.claude_slug_for(relative_path) -- which parse() must reuse for its
claude_slug hint. Adapters are structural Protocol implementors (they do not inherit the
Protocol), so every concrete adapter has to define the method itself.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from agent_context.adapters import ADAPTERS
from agent_context.adapters.base import AdapterContext, SourceFile, read_snapshot
from agent_context.adapters.discovery import RepoRecord
from agent_context.adapters.memory import ClaudeAutoMemoryAdapter
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope

# kind -> (relative_path, file bytes) for one real, parseable document of that kind.
_FIXTURES: dict[str, tuple[str, bytes]] = {
    "approved_memory": ("feedback_a.md", b"---\nname: a\n---\nBody.\n"),
    "review_memory": ("2026-10-01-candidate.md", b"---\nname: a\n---\nBody.\n"),
    "claude_auto_memory": ("-Users-eason-tseng-playground-asurada/memory/feedback.md", b"---\nname: x\n---\nBody.\n"),
    "superpowers_docs": ("docs/superpowers/specs/2026-10-01-a.md", b"# A\n\nBody.\n"),
    "remember_notes": (".remember/now.md", b"# now\n"),
    "codex_rollout_summaries": ("2026-01-01-session.md", b"cwd: /some/project\n\nSummary body.\n"),
    "codex_raw_memories": ("raw_memories.md", b"Some unstructured content.\n"),
}
_NON_CLAUDE_KINDS = sorted(set(_FIXTURES) - {"claude_auto_memory"})


def _parse_fixture(kind: str, tmp_path: Path):
    relative_path, data = _FIXTURES[kind]
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    policy = SourceKindPolicy(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("**/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    if kind in ("superpowers_docs", "remember_notes"):
        repo = RepoRecord(
            repo_identity="repo-local:0123456789abcdef", common_dir=tmp_path / ".git", main_checkout=tmp_path,
            status="ok", scan_root_id="pg",
        )
        ctx = AdapterContext(root=None, repo=repo, policy=policy)
        source_root_id = f"{kind}:repo:{repo.repo_identity}"
    else:
        root = SourceRoot(source_root_id=f"{kind}-root", kind=kind, path=tmp_path, canonical=False, required=True)
        ctx = AdapterContext(root=root, repo=None, policy=policy)
        source_root_id = root.source_root_id
    st = path.stat()
    f = SourceFile(
        source_root_id=source_root_id, relative_path=relative_path, source_path=path, canonical_path=path,
        size=st.st_size, mtime_ns=st.st_mtime_ns,
    )
    snap = read_snapshot(f, tmp_path, max_bytes=policy.max_file_bytes, chunked=policy.chunked)
    return relative_path, ADAPTERS[kind].parse(snap, ctx)


def test_fixtures_cover_every_registered_adapter():
    assert set(_FIXTURES) == set(ADAPTERS)


@pytest.mark.parametrize("kind", sorted(ADAPTERS))
def test_every_registered_adapter_defines_claude_slug_for_on_its_own_class(kind):
    # No reliance on a Protocol default and no getattr(..., None) fallback: a kind that
    # silently lacks the method would be treated as "no slug" and lose slug-scoped
    # invalidation without any signal.
    assert "claude_slug_for" in type(ADAPTERS[kind]).__dict__, f"{kind} adapter does not define claude_slug_for"


def test_claude_auto_memory_pre_read_slug_equals_the_parse_hint(tmp_path):
    relative_path, parsed = _parse_fixture("claude_auto_memory", tmp_path)
    adapter = ADAPTERS["claude_auto_memory"]

    hints = [h for h in parsed.ownership_hints if h.kind == "claude_slug"]
    assert len(hints) == 1
    assert adapter.claude_slug_for(relative_path) == hints[0].value == "-Users-eason-tseng-playground-asurada"


def test_claude_auto_memory_slug_is_the_first_path_segment():
    adapter = ClaudeAutoMemoryAdapter()
    assert adapter.claude_slug_for("slug-a/memory/x.md") == "slug-a"
    assert adapter.claude_slug_for("slug-a/memory/nested/x.md") == "slug-a"


@pytest.mark.parametrize("kind", _NON_CLAUDE_KINDS)
def test_other_adapters_have_no_slug_and_parse_emits_no_claude_slug_hint(kind, tmp_path):
    relative_path, parsed = _parse_fixture(kind, tmp_path)

    assert ADAPTERS[kind].claude_slug_for(relative_path) is None
    # Even for a path shaped like a Claude auto-memory path: only that kind has slugs.
    assert ADAPTERS[kind].claude_slug_for("some-slug/memory/x.md") is None
    assert [h for h in parsed.ownership_hints if h.kind == "claude_slug"] == []


def test_claude_auto_memory_parse_uses_the_same_method_as_the_pre_read_slug(tmp_path, monkeypatch):
    # parse() must not carry its own split rule: replacing the method changes the hint.
    monkeypatch.setattr(ClaudeAutoMemoryAdapter, "claude_slug_for", lambda self, relative_path: "from-the-method")
    _, parsed = _parse_fixture("claude_auto_memory", tmp_path)
    assert [h.value for h in parsed.ownership_hints if h.kind == "claude_slug"] == ["from-the-method"]


def test_claude_auto_memory_parse_emits_no_hint_when_the_method_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeAutoMemoryAdapter, "claude_slug_for", lambda self, relative_path: None)
    _, parsed = _parse_fixture("claude_auto_memory", tmp_path)
    assert [h for h in parsed.ownership_hints if h.kind == "claude_slug"] == []
