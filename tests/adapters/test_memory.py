from pathlib import Path

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.memory import ApprovedMemoryAdapter, ClaudeAutoMemoryAdapter, ReviewMemoryAdapter
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, **overrides):
    base = dict(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _ctx(kind, root_path, **policy_overrides):
    root = SourceRoot(source_root_id=f"{kind}-root", kind=kind, path=root_path, canonical=(kind == "approved_memory"), required=True)
    return AdapterContext(root=root, repo=None, policy=_policy(kind, **policy_overrides))


def _parse_file(adapter, ctx, path: Path, root_path: Path) -> ParsedDocument:
    stat = path.stat()
    relative = path.relative_to(root_path).as_posix()
    source_file = SourceFile(
        source_root_id=ctx.root.source_root_id, relative_path=relative,
        source_path=path, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
    )
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


def test_approved_memory_enumerate_finds_markdown_files(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "feedback_a.md", b"---\nname: a\n---\nBody.\n")
    write_bytes_file(tmp_path / "feedback_b.md", b"---\nname: b\n---\nBody.\n")
    ctx = _ctx("approved_memory", tmp_path)
    files = sorted(f.relative_path for f in ApprovedMemoryAdapter().enumerate(ctx, tmp_path))
    assert files == ["feedback_a.md", "feedback_b.md"]


def test_approved_memory_parse_extracts_title_and_summary_from_frontmatter(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "feedback_a.md", b"---\nname: feedback_a\ndescription: Short summary line.\n---\nBody text.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.title == "feedback_a"
    assert doc.summary == "Short summary line."
    assert doc.ownership_hints == ()
    assert doc.memory_type is None


def test_approved_memory_parse_falls_back_to_heading_and_body_line(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "note.md", b"# My Title\n\nFirst real line.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.title == "My Title"
    assert doc.summary == "First real line."


def test_approved_memory_parse_detects_stale_marker_signal(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "old.md", "---\nname: old\ndescription: 【已失效】 old note\n---\nBody.\n".encode("utf-8"))
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert any(s.signal == "explicit_stale_marker" for s in doc.signals)


def test_approved_memory_parse_reads_verified_on_as_doc_timestamp(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", b"---\nname: a\nverified_on: 2026-09-01\n---\nBody.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-01"
    assert doc.doc_timestamp_source == "frontmatter.verified_on"


def test_approved_memory_parse_ignores_non_date_verified_on_value(tmp_path, write_bytes_file):
    # F8 (codex C4): `verified_on: [2026-10-02]` (a YAML list, not a date) used to become
    # str([datetime.date(2026, 10, 2)]) — a garbage doc_timestamp — via an unconditional
    # str(verified_on). Only a datetime.date or an ISO-date-parseable str may ever become
    # doc_timestamp; anything else is None (inventory already counts it invalid separately).
    path = write_bytes_file(tmp_path / "a.md", b"---\nname: a\nverified_on: [2026-10-02]\n---\nBody.\n")
    ctx = _ctx("approved_memory", tmp_path)
    doc = _parse_file(ApprovedMemoryAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp is None
    assert doc.doc_timestamp_source is None


def test_review_memory_parse_has_no_ownership_hints(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "pending.md", b"---\nname: pending\n---\nBody.\n")
    ctx = _ctx("review_memory", tmp_path)
    doc = _parse_file(ReviewMemoryAdapter(), ctx, path, tmp_path)
    assert doc.ownership_hints == ()


def _auto_memory_ctx(tmp_path):
    policy = _policy(
        "claude_auto_memory", include_globs=("*/memory/*.md",), exclude_globs=("*/memory/MEMORY.md",),
        authority_ceiling=Authority.AUTO_MEMORY, default_authority=Authority.AUTO_MEMORY,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.AUTO_HINT,
    )
    root = SourceRoot(source_root_id="claude-auto-memory", kind="claude_auto_memory", path=tmp_path, canonical=False, required=True)
    return AdapterContext(root=root, repo=None, policy=policy)


def test_claude_auto_memory_enumerate_excludes_memory_index_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "slug-a" / "memory" / "MEMORY.md", b"index")
    write_bytes_file(tmp_path / "slug-a" / "memory" / "feedback.md", b"---\nname: x\n---\nBody.\n")
    ctx = _auto_memory_ctx(tmp_path)
    files = sorted(f.relative_path for f in ClaudeAutoMemoryAdapter().enumerate(ctx, tmp_path))
    assert files == ["slug-a/memory/feedback.md"]


def test_claude_auto_memory_parse_emits_a_pure_claude_slug_hint(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "-Users-eason-tseng-playground-asurada" / "memory" / "feedback.md", b"---\nname: x\n---\nBody.\n")
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "claude_slug"
    assert hint.value == "-Users-eason-tseng-playground-asurada"


def test_claude_auto_memory_parse_reads_nested_metadata_type(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "slug-a" / "memory" / "feedback.md",
        b"---\nname: x\nmetadata:\n  type: feedback\n---\nBody.\n",
    )
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert doc.memory_type == "feedback"


def test_claude_auto_memory_parse_falls_back_to_top_level_type(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "slug-a" / "memory" / "feedback.md",
        b"---\nname: x\ntype: project\n---\nBody.\n",
    )
    ctx = _auto_memory_ctx(tmp_path)
    doc = _parse_file(ClaudeAutoMemoryAdapter(), ctx, path, tmp_path)
    assert doc.memory_type == "project"
