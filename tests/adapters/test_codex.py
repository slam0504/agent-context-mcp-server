from pathlib import Path

import pytest

from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.codex import CodexRawMemoriesAdapter, CodexRolloutSummariesAdapter
from agent_context.config.models import SourceKindPolicy, SourceRoot
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, max_file_bytes=1_000_000, chunked=False):
    return SourceKindPolicy(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT if kind == "codex_rollout_summaries" else Authority.UNKNOWN,
        default_authority=Authority.ARTIFACT if kind == "codex_rollout_summaries" else Authority.UNKNOWN,
        default_scope=Scope.PROJECT if kind == "codex_rollout_summaries" else Scope.GLOBAL,
        default_policy=RetrievalPolicy.MANUAL_ONLY, include_globs=("*.md",), exclude_globs=(),
        status_map={}, max_file_bytes=max_file_bytes, chunked=chunked,
    )


def _ctx(kind, root_path, **policy_kwargs):
    root = SourceRoot(source_root_id=f"{kind}-root", kind=kind, path=root_path, canonical=False, required=True)
    return AdapterContext(root=root, repo=None, policy=_policy(kind, **policy_kwargs))


def _parse_file(adapter, ctx, path: Path, root_path: Path, relative_path: str | None = None) -> ParsedDocument:
    stat = path.stat()
    relative = relative_path if relative_path is not None else path.relative_to(root_path).as_posix()
    source_file = SourceFile(source_root_id=ctx.root.source_root_id, relative_path=relative, source_path=path, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


_ROLLOUT_HEADER = (
    "thread_id: abc123\n"
    "updated_at: 2026-09-15T10:30:00Z\n"
    "cwd: /Users/eason_tseng/playground/asurada\n"
    "git_branch: main\n"
    "\n"
)


def test_codex_rollout_summaries_enumerate_finds_markdown_files(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n").encode("utf-8"))
    write_bytes_file(tmp_path / "b.md", (_ROLLOUT_HEADER + "# Summary B\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    files = sorted(f.relative_path for f in CodexRolloutSummariesAdapter().enumerate(ctx, tmp_path))
    assert files == ["a.md", "b.md"]


def test_codex_rollout_summaries_parse_reads_updated_at_as_doc_timestamp(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n\nFirst line.\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-15T10:30:00Z"
    assert doc.doc_timestamp_source == "header.updated_at"
    assert doc.title == "Summary A"
    assert doc.summary == "First line."


def test_codex_rollout_summaries_parse_falls_back_to_filename_timestamp(tmp_path, write_bytes_file):
    header_without_updated_at = "thread_id: abc123\ncwd: /Users/eason_tseng/playground/asurada\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "2026-09-20-session.md", (header_without_updated_at + "# Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp == "2026-09-20"
    assert doc.doc_timestamp_source == "filename"


def test_codex_rollout_summaries_parse_ignores_mtime_when_no_timestamp_available(tmp_path, write_bytes_file):
    header_without_dates = "thread_id: abc123\ncwd: /Users/eason_tseng/playground/asurada\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "session-no-date.md", (header_without_dates + "# Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.doc_timestamp is None
    assert doc.doc_timestamp_source is None


def test_codex_rollout_summaries_parse_emits_a_pure_path_hint_from_header_cwd(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "# Summary A\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "path"
    assert hint.value == "/Users/eason_tseng/playground/asurada"


def test_codex_rollout_summaries_parse_emits_no_hint_when_cwd_is_missing(tmp_path, write_bytes_file):
    header_without_cwd = "thread_id: abc123\nupdated_at: 2026-09-15T10:30:00Z\ngit_branch: main\n\n"
    path = write_bytes_file(tmp_path / "a.md", (header_without_cwd + "# Summary A\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert doc.ownership_hints == ()


def test_codex_rollout_summaries_parse_detects_stale_marker_heading(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "a.md", (_ROLLOUT_HEADER + "## 【已失效】 Old Summary\n").encode("utf-8"))
    ctx = _ctx("codex_rollout_summaries", tmp_path)
    doc = _parse_file(CodexRolloutSummariesAdapter(), ctx, path, tmp_path)
    assert any(s.signal == "explicit_stale_marker" for s in doc.signals)


def test_codex_raw_memories_enumerate_yields_single_file_when_root_is_a_file(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "raw_memories.md", b"Some unstructured content.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    files = list(CodexRawMemoriesAdapter().enumerate(ctx, path))
    assert len(files) == 1
    assert files[0].relative_path == "raw_memories.md"
    assert files[0].canonical_path == path


def test_codex_raw_memories_enumerate_propagates_oserror_when_root_is_missing(tmp_path):
    # F5: a missing root file used to report success (zero files, no error) unconditionally
    # — spec 3.8 lists "root 不存在" as an enumeration error whose existing documents must
    # not be treated as deleted. FileNotFoundError now propagates like any other adapter's
    # missing-root case; inventory.py's required=False gate (if any) is applied one layer
    # up, in _inventory_for_static_root, not inside this adapter.
    missing = tmp_path / "does-not-exist.md"
    ctx = _ctx("codex_raw_memories", missing, chunked=True, max_file_bytes=4_000_000)
    with pytest.raises(OSError):
        list(CodexRawMemoriesAdapter().enumerate(ctx, missing))


def test_codex_raw_memories_enumerate_propagates_oserror_from_root_stat(tmp_path, write_bytes_file, monkeypatch):
    # root_path.is_file() is NOT used (see enumerate()'s own comment): on Python 3.14,
    # Path.is_file() delegates to os.path.isfile(), which calls the module-level os.stat()
    # and itself catches OSError, returning False — so a PermissionError while stat'ing
    # root_path would silently yield zero files with no error instead of surfacing as an
    # enumeration_error, indistinguishable from "raw_memories.md just doesn't exist yet".
    # Patching os.stat (not Path.stat) is what actually exercises that swallow path, since
    # is_file()/isfile() never go through the Path.stat() method at all.
    import os

    path = write_bytes_file(tmp_path / "raw_memories.md", b"Some unstructured content.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)

    real_stat = os.stat

    def _flaky_stat(p, *args, **kwargs):
        if os.fspath(p) == str(path):
            raise PermissionError("simulated permission error")
        return real_stat(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _flaky_stat)
    with pytest.raises(OSError):
        list(CodexRawMemoriesAdapter().enumerate(ctx, path))


def test_codex_raw_memories_parse_has_no_ownership_hints(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "raw_memories.md", b"Just a single unstructured paragraph.\n")
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    doc = _parse_file(CodexRawMemoriesAdapter(), ctx, path, path, relative_path="raw_memories.md")
    assert doc.ownership_hints == ()


def test_codex_raw_memories_parse_chunks_large_unstructured_content(tmp_path, write_bytes_file):
    paragraphs = "\n\n".join(f"Paragraph {i} with some filler text to pad it out a bit." for i in range(100))
    path = write_bytes_file(tmp_path / "raw_memories.md", paragraphs.encode("utf-8"))
    ctx = _ctx("codex_raw_memories", path, chunked=True, max_file_bytes=4_000_000)
    doc = _parse_file(CodexRawMemoriesAdapter(), ctx, path, path, relative_path="raw_memories.md")
    assert len(doc.chunks) > 1
    for chunk in doc.chunks:
        assert len(chunk.text) <= 1500
