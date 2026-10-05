import shutil
from pathlib import Path

import pytest

from agent_context.adapters.base import (
    AdapterContext,
    IngestError,
    ParsedDocument,
    SourceFile,
    SourceSnapshot,
    decode_utf8,
    enumerate_source_files,
    parse_or_error,
    read_snapshot,
    safe_walk,
    title_and_summary,
)
from agent_context.config.models import SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.metadata.frontmatter import Frontmatter, split_frontmatter
from agent_context.metadata.resolver import MetadataCandidates


def _policy(**overrides):
    base = dict(
        source_kind="claude_auto_memory", authority_ceiling=Authority.AUTO_MEMORY,
        default_authority=Authority.AUTO_MEMORY, default_scope=Scope.PROJECT,
        default_policy=RetrievalPolicy.AUTO_HINT, include_globs=(), exclude_globs=(),
        status_map={}, max_file_bytes=1000, chunked=False,
    )
    base.update(overrides)
    return SourceKindPolicy(**base)


def _ctx(policy=None):
    return AdapterContext(root=None, repo=None, policy=policy or _policy())


def _source_file(path: Path, source_root_id: str = "root") -> SourceFile:
    stat = path.stat()
    return SourceFile(
        source_root_id=source_root_id, relative_path=path.name,
        source_path=path, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
    )


# --- safe_walk ---

def test_safe_walk_returns_files_matching_include_glob(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "a.md", b"a")
    write_bytes_file(tmp_path / "b.txt", b"b")
    found = sorted(safe_walk(tmp_path, include_globs=["*.md"], exclude_globs=[]))
    assert found == [tmp_path / "a.md"]


def test_safe_walk_applies_exclude_glob(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "memory" / "MEMORY.md", b"index")
    write_bytes_file(tmp_path / "memory" / "note.md", b"note")
    found = sorted(safe_walk(tmp_path, include_globs=["memory/*.md"], exclude_globs=["memory/MEMORY.md"]))
    assert found == [tmp_path / "memory" / "note.md"]


def test_safe_walk_respects_max_depth(tmp_path, write_bytes_file):
    # F1: previously this test passed BOTH "**/*.md" and "*.md" as include globs. Under the
    # old fnmatch-crosses-"/" bug, a bare "*.md" already fnmatch-matched the deep nested
    # file too (fnmatch's "*" has no notion of path segments), so max_depth alone — not the
    # glob engine — was doing all the work of excluding "deep.md" here, hiding the bug this
    # whole wave fixes. A single "**/*.md" is now sufficient and exercises the real matcher.
    write_bytes_file(tmp_path / "a" / "b" / "c" / "deep.md", b"deep")
    write_bytes_file(tmp_path / "shallow.md", b"shallow")
    found = sorted(safe_walk(tmp_path, include_globs=["**/*.md"], exclude_globs=[], max_depth=1))
    names = [p.name for p in found]
    assert "shallow.md" in names
    assert "deep.md" not in names


# --- segment-aware glob matching (F1) ---

def test_safe_walk_single_level_include_glob_does_not_cross_into_subdirectory(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "archive" / "b.md", b"b")
    found = sorted(
        p.relative_to(tmp_path).as_posix()
        for p in safe_walk(tmp_path, include_globs=["docs/superpowers/plans/*.md"], exclude_globs=[])
    )
    assert found == ["docs/superpowers/plans/a.md"]


def test_safe_walk_star_segment_does_not_cross_multiple_levels(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "slug" / "memory" / "a.md", b"a")
    write_bytes_file(tmp_path / "outer" / "slug" / "memory" / "a.md", b"b")
    write_bytes_file(tmp_path / "slug" / "memory" / "sub" / "x.md", b"c")
    found = sorted(
        p.relative_to(tmp_path).as_posix()
        for p in safe_walk(tmp_path, include_globs=["*/memory/*.md"], exclude_globs=[])
    )
    assert found == ["slug/memory/a.md"]


def test_safe_walk_exclude_glob_prefix_star_does_not_cross_into_subdirectory(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / ".remember" / "archive-2024.md", b"a")
    write_bytes_file(tmp_path / ".remember" / "archive" / "2024" / "log.md", b"b")
    found = sorted(
        p.relative_to(tmp_path).as_posix()
        for p in safe_walk(tmp_path, include_globs=["**/*.md"], exclude_globs=[".remember/archive*.md"])
    )
    # archive-2024.md IS excluded (single segment, matches "archive*.md"); the nested log
    # under archive/2024/ is NOT matched by the exclude glob (extra segments) so it stays —
    # demonstrating the exclude glob itself does not reach across "/" either.
    assert found == [".remember/archive/2024/log.md"]


def test_safe_walk_double_star_matches_root_level_and_nested_files(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "root.md", b"a")
    write_bytes_file(tmp_path / "a" / "b" / "nested.md", b"b")
    found = sorted(
        p.relative_to(tmp_path).as_posix()
        for p in safe_walk(tmp_path, include_globs=["**/*.md"], exclude_globs=[])
    )
    assert found == ["a/b/nested.md", "root.md"]


def test_safe_walk_propagates_oserror_for_missing_root(tmp_path):
    # A missing or unreadable root must propagate so the caller can record an
    # enumeration_error instead of silently reporting zero files.
    missing_root = tmp_path / "does-not-exist"
    with pytest.raises(OSError):
        list(safe_walk(missing_root, include_globs=["*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_for_a_nested_unreadable_directory(tmp_path, write_bytes_file, monkeypatch):
    # Spec 3.8 treats "來源列舉錯誤" as a whole-source failure regardless of WHERE in the
    # tree the failure happens — a single unreadable nested directory must fail the entire
    # safe_walk() call (and therefore the whole source's enumeration), not be silently
    # skipped while everything else is reported as a clean, complete result.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner.md").write_text("x", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_a_nested_entry_resolve(tmp_path, write_bytes_file, monkeypatch):
    # Only the "resolved path landed outside root" ValueError (from relative_to) is a
    # legitimate reason to skip a single entry. An OSError from entry.resolve() itself
    # (permission denied, entry vanished mid-walk, etc.) is an enumeration failure like any
    # other and must propagate — same spec 3.8 reasoning as the iterdir() OSError case.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    nested_dir = tmp_path / "nested"
    nested_dir.mkdir()
    blocked_entry = nested_dir / "blocked"
    blocked_entry.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_a_blocked_entry_lstat(tmp_path, write_bytes_file, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify entries (see safe_walk's own
    # comment) specifically because on Python 3.14 both catch OSError internally and
    # return False — a PermissionError raised from the underlying lstat() while classifying
    # "blocked" would, under the old boolean-query code, be silently absorbed by
    # entry.is_symlink() returning False (treating the permission-denied entry as "not a
    # symlink") before ever reaching entry.resolve(), so that fix alone wasn't sufficient.
    # Monkeypatching Path.lstat (what entry.is_symlink() delegates to) directly exercises
    # that swallow path.
    write_bytes_file(tmp_path / "good" / "ok.md", b"ok")
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()
    (blocked_entry / "inner.md").write_text("x", encoding="utf-8")

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        list(safe_walk(tmp_path, include_globs=["*.md", "**/*.md"], exclude_globs=[]))


def test_safe_walk_propagates_oserror_from_entry_realpath_lstat(tmp_path, write_bytes_file, monkeypatch):
    # Path.resolve()'s own default (strict=False) sets posixpath.realpath's
    # ignored_error = OSError internally, so it silently swallows a PermissionError from
    # the underlying os.lstat() of a path component and returns a best-effort path instead
    # of raising. Patching Path.resolve directly (the test above) bypasses this real
    # swallowing entirely and does not prove actual behavior.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved (verified: str(tmp_path)
    # == str(tmp_path.resolve())), so a target placed directly under tmp_path has the SAME
    # raw and canonical path string — a patch keyed on that string would also intercept the
    # round-6 entry.lstat() classification call (a different, already-unguarded call this
    # test isn't meant to exercise), making the test pass for the wrong reason. An explicit
    # symlinked ANCESTOR directory (mirroring macOS's real /tmp -> /private/tmp shape)
    # reconstructs a genuine raw-vs-canonical discrepancy: entries are enumerated through
    # `link` (raw path), but entry.resolve()'s internal realpath only reaches the blocked
    # canonical path AFTER resolving the `link` -> `real_target` symlink.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_target)
    target = write_bytes_file(real_target / "target.md", b"x")
    target_canonical = target.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(target_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    with pytest.raises(OSError):
        list(safe_walk(link, include_globs=["*.md"], exclude_globs=[]))


def test_safe_walk_skips_symlinked_files(tmp_path, write_bytes_file):
    target = tmp_path / "outside.md"
    write_bytes_file(target, b"outside content")
    (tmp_path / "root").mkdir()
    link = tmp_path / "root" / "linked.md"
    link.symlink_to(target)
    found = list(safe_walk(tmp_path / "root", include_globs=["*.md"], exclude_globs=[]))
    assert found == []


def test_safe_walk_skips_symlinked_directories(tmp_path, write_bytes_file):
    outside_dir = tmp_path / "outside"
    write_bytes_file(outside_dir / "secret.md", b"secret")
    root = tmp_path / "root"
    root.mkdir()
    (root / "escape").symlink_to(outside_dir)
    found = list(safe_walk(root, include_globs=["**/*.md"], exclude_globs=[]))
    assert found == []


def test_safe_walk_skips_files_escaping_root_via_symlinked_ancestor(tmp_path, write_bytes_file):
    outside_dir = tmp_path / "outside"
    write_bytes_file(outside_dir / "secret.md", b"secret")
    root = tmp_path / "root"
    root.mkdir()
    linked = root / "linked_dir"
    linked.symlink_to(outside_dir)
    found = [p for p in safe_walk(root, include_globs=["**/*.md"], exclude_globs=[]) if "secret" in p.name]
    assert found == []


# --- read_snapshot ---

def test_read_snapshot_hashes_and_reads_normal_file(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"hello world")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(snap, SourceSnapshot)
    assert snap.data == b"hello world"
    assert len(snap.content_hash) == 64


def test_read_snapshot_too_large_when_not_chunked(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "big.md", b"x" * 2000)
    result = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "too_large"


def test_read_snapshot_allows_oversized_file_when_chunked(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "big.md", b"x" * 2000)
    result = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=True)
    assert isinstance(result, SourceSnapshot)
    assert len(result.data) == 2000


def test_read_snapshot_detects_file_grown_after_stat(tmp_path, write_bytes_file):
    # TOCTOU: SourceFile.size reflects a stat() taken at enumerate() time; read_snapshot()
    # must check the actual bytes at read time, not trust that stale size.
    path = write_bytes_file(tmp_path / "grows.md", b"small")
    source_file = _source_file(path)
    path.write_bytes(b"x" * 2000)
    result = read_snapshot(source_file, tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "too_large"


def test_read_snapshot_rejects_path_replaced_by_symlink_before_read(tmp_path, write_bytes_file):
    root = tmp_path / "root"
    outside = write_bytes_file(tmp_path / "outside.md", b"secret content")
    path = write_bytes_file(root / "doc.md", b"original content")
    source_file = _source_file(path)
    # TOCTOU: the real file is replaced by a symlink after SourceFile was built from the
    # original stat; read_snapshot() must refuse to read through it, not silently follow it.
    path.unlink()
    path.symlink_to(outside)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_rejects_symlink_swap_in_the_window_between_lstat_and_open(tmp_path, write_bytes_file, monkeypatch):
    # F7: the earlier test above swaps the symlink in BEFORE calling read_snapshot() at
    # all, which the pre-open lstat() check alone already catches. This test instead
    # performs the swap exactly inside the window between that pre-open lstat() and the
    # os.open() call itself — the residual TOCTOU a path-based check-then-open can never
    # close, which is why read_snapshot() must open via a single fd (O_NOFOLLOW) and
    # re-verify identity via fstat() against the earlier lstat(), not just check-then-open
    # by path. If this swap were followed, the returned bytes would be "secret content".
    import os

    root = tmp_path / "root"
    outside = write_bytes_file(tmp_path / "outside.md", b"secret content")
    path = write_bytes_file(root / "doc.md", b"original content")
    source_file = _source_file(path)

    real_open = os.open

    def _swap_then_open(p, *args, **kwargs):
        # R3 (wave 3): the final file is now opened fd-relative — os.open(name, flags,
        # dir_fd=parent_fd) with just the bare filename, not a full path string — so the
        # swap must trigger on that bare name plus the presence of dir_fd (distinguishing
        # this call from the directory-chain opens, which use different component names).
        if kwargs.get("dir_fd") is not None and os.fspath(p) == path.name:
            path.unlink()
            path.symlink_to(outside)
        return real_open(p, *args, **kwargs)

    monkeypatch.setattr(os, "open", _swap_then_open)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_rejects_fifo_without_blocking(tmp_path, write_bytes_file):
    # F7: a FIFO at the path must become an IngestError, not a blocking read(). A FIFO
    # opened O_RDONLY without O_NONBLOCK would block forever waiting for a writer — this
    # test's own completion (under pytest's default timeout-free run) is itself the proof
    # that read_snapshot() never blocks here.
    import os

    root = tmp_path / "root"
    root.mkdir()
    fifo_path = root / "pipe.md"
    os.mkfifo(fifo_path)
    source_file = _source_file(fifo_path)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_rejects_swap_to_a_different_regular_inode_in_the_window_between_lstat_and_open(
    tmp_path, write_bytes_file, monkeypatch,
):
    # F7 wave 2 high-risk branch: unlike the FIFO test above (rejected at the very first
    # S_ISREG check, before os.open() is ever called) and the symlink-swap test above it
    # (rejected by O_NOFOLLOW's ELOOP at os.open() itself), this swap is a plain regular
    # file replacing another plain regular file at the SAME path — os.open() succeeds
    # cleanly (no ELOOP, still S_ISREG). Only the fstat() (st_dev, st_ino) identity check
    # against the earlier lstat() catches it. If this branch were missing or wrong, the
    # REPLACEMENT file's content would be returned as if it were the original.
    import os

    root = tmp_path / "root"
    original = write_bytes_file(root / "doc.md", b"original content")
    replacement = write_bytes_file(tmp_path / "replacement.md", b"REPLACEMENT SECRET CONTENT")
    source_file = _source_file(original)

    real_open = os.open

    def _swap_then_open(p, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and os.fspath(p) == original.name:
            os.replace(replacement, original)  # same path, genuinely different inode
        return real_open(p, *args, **kwargs)

    monkeypatch.setattr(os, "open", _swap_then_open)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_rejects_fifo_swapped_in_after_the_lstat_check(tmp_path, write_bytes_file, monkeypatch):
    # F7 wave 2 high-risk branch: distinct from test_read_snapshot_rejects_fifo_without_blocking
    # above, where the FIFO already exists at lstat() time and is rejected before os.open()
    # is ever reached. Here the FIFO replaces a REGULAR file in the window between the
    # pre-lstat (which sees S_ISREG and passes) and os.open() — os.open() itself must
    # exercise O_NONBLOCK and not block, and the post-open fstat() must reject the FIFO via
    # the same S_ISREG re-check (the FIFO fails it, regardless of (dev, ino)).
    import os

    root = tmp_path / "root"
    original = write_bytes_file(root / "doc.md", b"original content")
    fifo_path = tmp_path / "pipe.md"
    os.mkfifo(fifo_path)
    source_file = _source_file(original)

    real_open = os.open

    def _swap_then_open(p, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and os.fspath(p) == original.name:
            os.replace(fifo_path, original)
        return real_open(p, *args, **kwargs)

    monkeypatch.setattr(os, "open", _swap_then_open)
    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_rejects_intermediate_component_swapped_to_git_symlink_after_enumeration(tmp_path, write_bytes_file):
    # R3 adversarial test (c): a file was enumerated normally (its SourceFile captured,
    # exactly like a real inventory run would); an INTERMEDIATE directory on its relative
    # path is then swapped for a symlink into .git before read_snapshot() is called. .git
    # even contains a file at the SAME relative sub-path ("plans/a.md") so that the wave 2
    # "defense in depth" pre_lstat/containment checks (which still operate on the full PATH
    # string) both SUCCEED when followed through the new symlink — containment passes
    # because .git is itself inside the checkout, exactly the gap R3 describes ("containment
    # passes because the target is still inside the checkout"). Only the fd-relative,
    # component-by-component open (which never follows the symlink at all, regardless of
    # what it points at) catches this — no bytes from .git are ever read.
    git_dir = tmp_path / ".git"
    write_bytes_file(git_dir / "plans" / "a.md", b"SECRET FROM GIT")
    real_file = write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"original content")
    source_file = SourceFile(
        source_root_id="root", relative_path="docs/superpowers/plans/a.md",
        source_path=real_file, canonical_path=real_file, size=real_file.stat().st_size, mtime_ns=real_file.stat().st_mtime_ns,
    )

    superpowers_dir = tmp_path / "docs" / "superpowers"
    shutil.rmtree(superpowers_dir)
    superpowers_dir.symlink_to(git_dir)

    result = read_snapshot(source_file, tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


def test_read_snapshot_returns_ingest_error_when_symlink_check_lstat_denied(tmp_path, write_bytes_file, monkeypatch):
    # f.canonical_path.is_symlink() is deliberately NOT used: on Python 3.14 it catches
    # OSError internally and returns False, so a PermissionError while stat'ing the path
    # would silently be treated as "not a symlink" and the (unverifiable) path would then
    # be read anyway. Patches Path.lstat() ITSELF — the public pathlib method
    # read_snapshot() actually calls — rather than the os.lstat() syscall wrapper: pathlib's
    # internal call chain from Path.lstat() down to a syscall differs between Python 3.13
    # and 3.14 (confirmed: patching os.lstat here passed on 3.14 but silently failed to
    # intercept the pre-lstat call on 3.13, so the test was actually exercising a DIFFERENT
    # code path — the resolve()-based one below — and asserting the wrong error_kind for
    # the right reason by accident). Path.lstat() is the stable, version-independent seam.
    path = write_bytes_file(tmp_path / "doc.md", b"content")
    source_file = _source_file(path)

    real_lstat = Path.lstat

    def _flaky_lstat(self, *args, **kwargs):
        if self == path:
            raise PermissionError("simulated permission error")
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _flaky_lstat)
    result = read_snapshot(source_file, tmp_path, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "read_error"


def test_read_snapshot_returns_ingest_error_when_realpath_lstat_denied(tmp_path, write_bytes_file, monkeypatch):
    # Distinct from the symlink-check test above: this must block the underlying os.lstat
    # ONLY for the CANONICAL (symlink-resolved) form of the path, so that the symlink-check
    # lstat() (f.canonical_path.lstat(), on the RAW path) succeeds cleanly and only
    # f.canonical_path.resolve(strict=True)'s internal lstat is exercised.
    #
    # pytest's tmp_path is already fully symlink-resolved, so a file placed directly under
    # it has the SAME raw and canonical path string — patching os.lstat keyed on that single
    # string would ALSO be hit by the earlier symlink-check call, never reaching
    # resolve(strict=True) at all. (Reviewer-confirmed: reverting both resolve() calls to
    # non-strict in that version left this test passing anyway, because the symlink-check
    # catch already returned an IngestError for an unrelated reason — the test wasn't
    # discriminating between the two code paths.) An explicit symlinked ancestor (mirroring
    # macOS's real /tmp -> /private/tmp shape) reconstructs a genuine raw(link)-vs-
    # canonical(real_dir) discrepancy, matching the technique already used for safe_walk/
    # build_slug_index/discover_repos/git_info in the P4 tests above.
    import os

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    path = write_bytes_file(real_dir / "doc.md", b"content")
    canonical = path.resolve()
    source_file = _source_file(link / "doc.md")

    real_lstat = os.lstat

    def _flaky_lstat(p, *args, **kwargs):
        if os.fspath(p) == str(canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(p, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    result = read_snapshot(source_file, link, max_bytes=1000, chunked=False)
    assert isinstance(result, IngestError)
    assert result.error_kind == "path_changed"


# --- decode_utf8 ---

def test_decode_utf8_succeeds_for_valid_utf8(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", "中文 content".encode("utf-8"))
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    assert decode_utf8(snap) == "中文 content"


def test_decode_utf8_returns_ingest_error_for_invalid_bytes(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "bad.md", b"\xff\xfe not valid utf-8")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = decode_utf8(snap)
    assert isinstance(result, IngestError)
    assert result.error_kind == "utf8_decode"


# --- parse_or_error ---

class _FakeAdapter:
    kind = "fake"
    version = "v1"

    def __init__(self, behavior):
        self._behavior = behavior

    def enumerate(self, ctx, root_path):
        return iter(())

    def parse(self, snap, ctx):
        if self._behavior == "raise":
            raise ValueError("boom")
        fm = split_frontmatter(snap.data.decode("utf-8"))
        return ParsedDocument(
            file=snap.file, content_hash=snap.content_hash, title=None, summary=None,
            chunks=(), candidates=MetadataCandidates(frontmatter=fm), ownership_hints=(),
            signals=(), doc_timestamp=None, doc_timestamp_source=None, memory_type=None,
        )


def test_parse_or_error_returns_parsed_document_on_success(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"---\nname: x\n---\nBody.\n")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("ok"), snap, _ctx())
    assert isinstance(result, ParsedDocument)


def test_parse_or_error_returns_utf8_decode_error_without_calling_parse(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "bad.md", b"\xff\xfe broken")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("raise"), snap, _ctx())
    assert isinstance(result, IngestError)
    assert result.error_kind == "utf8_decode"


def test_parse_or_error_catches_parse_exceptions(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "doc.md", b"valid utf-8 content\n")
    snap = read_snapshot(_source_file(path), tmp_path, max_bytes=1000, chunked=False)
    result = parse_or_error(_FakeAdapter("raise"), snap, _ctx())
    assert isinstance(result, IngestError)
    assert result.error_kind == "parse_exception"
    assert "boom" in result.message


# --- enumerate_source_files (F9 source_path/canonical_path split, M4 consolidation) ---

def test_enumerate_source_files_splits_source_path_and_canonical_path_for_symlinked_root(tmp_path, write_bytes_file):
    real_dir = tmp_path / "real"
    write_bytes_file(real_dir / "doc.md", b"content")
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    files = list(enumerate_source_files(link, "root", include_globs=["*.md"], exclude_globs=[]))
    assert len(files) == 1
    f = files[0]
    # source_path is the path enumeration actually walked (through the symlinked root);
    # canonical_path is the strict-resolved form. They must differ here, and read_snapshot
    # must be the one that opens source_path (not canonical_path).
    assert f.source_path == link / "doc.md"
    assert f.canonical_path == (real_dir / "doc.md").resolve(strict=True)
    assert f.source_path != f.canonical_path


def test_enumerate_source_files_uses_lstat_not_following_symlinks_for_size(tmp_path, write_bytes_file):
    # M4: the shared helper stats with lstat(), not stat() — safe_walk() already filters
    # symlinked files out, so this is mostly a consistency guarantee, exercised here via a
    # plain file to confirm size/mtime are populated from the real entry.
    path = write_bytes_file(tmp_path / "doc.md", b"hello")
    files = list(enumerate_source_files(tmp_path, "root", include_globs=["*.md"], exclude_globs=[]))
    assert len(files) == 1
    assert files[0].size == path.lstat().st_size


# --- title_and_summary (F10 consolidation) ---

def _fm(data=None, body="", body_start_line=1):
    return Frontmatter(present=True, data=data or {}, raw_lines=(), start_line=0, body=body, body_start_line=body_start_line, issues=())


def test_title_and_summary_uses_name_and_description_when_present():
    fm = _fm(data={"name": "Explicit Title", "description": "Explicit summary.\nSecond line."}, body="# Heading\n\nBody text.\n")
    title, summary = title_and_summary(fm)
    assert title == "Explicit Title"
    assert summary == "Explicit summary."


def test_title_and_summary_falls_back_to_first_atx_heading():
    fm = _fm(body="# Fallback Heading\n\nBody text.\n")
    title, _ = title_and_summary(fm)
    assert title == "Fallback Heading"


def test_title_and_summary_skips_heading_lines_for_summary_fallback():
    fm = _fm(body="# Heading\n\nFirst real body line.\n")
    _, summary = title_and_summary(fm)
    assert summary == "First real body line."


def test_title_and_summary_handles_no_frontmatter_codex_style_input():
    # Codex adapters build Frontmatter(data={}) with no name/description at all — title and
    # summary must come entirely from the body (first heading, first non-heading line).
    fm = Frontmatter(present=False, data={}, raw_lines=(), start_line=0, body="## Codex Heading\n\nCodex body line.\n", body_start_line=1, issues=())
    title, summary = title_and_summary(fm)
    assert title == "Codex Heading"
    assert summary == "Codex body line."


# --- Wave 4 W3: fd helpers refuse non-canonical path components ---

def _checkout_with_outside_sibling(tmp_path, write_bytes_file):
    workspace = tmp_path / "ws"
    checkout = workspace / "repo"
    write_bytes_file(checkout / "docs" / "a.md", b"inside")
    write_bytes_file(workspace / "outside" / "secret.md", b"SECRET")
    return checkout


@pytest.mark.parametrize("bad_segments", [["..", "outside"], ["docs", "..", ".."], ["."], [""], ["docs/.."], ["do\x00cs"]])
def test_open_dir_fd_chain_refuses_non_canonical_components_before_any_open(tmp_path, write_bytes_file, monkeypatch, bad_segments):
    # The helper itself must reject "", ".", "..", "/" and NUL in a component BEFORE handing
    # it to os.open(dir_fd=...) -- it must never traverse it, whatever its caller passed.
    import errno
    import os as os_module

    from agent_context.adapters import base as base_module

    checkout = _checkout_with_outside_sibling(tmp_path, write_bytes_file)
    opened_relative = []
    real_open = os_module.open

    def _recording_open(path, *args, **kwargs):
        if kwargs.get("dir_fd") is not None:
            opened_relative.append(os_module.fspath(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os_module, "open", _recording_open)
    with pytest.raises(OSError) as excinfo:
        base_module._open_dir_fd_chain(checkout, bad_segments)
    assert excinfo.value.errno == errno.EINVAL
    assert not any(segment in ("", ".", "..") or "/" in segment or "\x00" in segment for segment in opened_relative)


def test_enumerate_prefix_files_via_fd_never_lists_outside_the_checkout_for_a_dotdot_prefix(tmp_path, write_bytes_file):
    # The W3 counterexample at the helper level: "../outside/*.md" (bypassing config
    # validation) used to open "..", leave the checkout and list ws/outside/secret.md.
    from agent_context.adapters.base import enumerate_prefix_files_via_fd

    checkout = _checkout_with_outside_sibling(tmp_path, write_bytes_file)
    listed = []
    with pytest.raises(OSError):
        for source_file in enumerate_prefix_files_via_fd(checkout, "../outside", "sid", ("../outside/*.md",), ()):
            listed.append(source_file)
    assert listed == []


def test_read_snapshot_refuses_a_relative_path_with_a_dotdot_component(tmp_path, write_bytes_file):
    # "docs/../a.md" stays inside the root (so the path-based containment check passes)
    # but is not a canonical relative_path; the fd walk must refuse it rather than open
    # ".." and read whatever it reaches.
    root = tmp_path / "root"
    write_bytes_file(root / "docs" / "x.md", b"x")
    target = write_bytes_file(root / "a.md", b"A")
    st = target.stat()
    source_file = SourceFile(
        source_root_id="sid", relative_path="docs/../a.md", source_path=root / "docs" / ".." / "a.md",
        canonical_path=target, size=st.st_size, mtime_ns=st.st_mtime_ns,
    )

    result = read_snapshot(source_file, root, max_bytes=1000, chunked=False)

    assert isinstance(result, IngestError)
    assert result.error_kind == "read_error"


def test_every_registered_adapter_declares_emits_path_hints_and_only_codex_rollout_summaries_is_true():
    # spec 3.7's concluding paragraph: a `path` hint (e.g. Codex rollout's header `cwd`) is
    # resolved directly against the given path and never goes through the slug index, so
    # it is deliberately excluded from ingest_fingerprint. The gate that keeps such
    # documents correct anyway (Part B) is driven by this class attribute, so every
    # registered adapter must declare it explicitly rather than silently defaulting.
    from agent_context.adapters import ADAPTERS

    values = {kind: adapter.emits_path_hints for kind, adapter in ADAPTERS.items()}
    assert values == {
        "approved_memory": False,
        "review_memory": False,
        "claude_auto_memory": False,
        "superpowers_docs": False,
        "remember_notes": False,
        "codex_rollout_summaries": True,
        "codex_raw_memories": False,
    }


def test_emits_path_hints_true_adapter_produces_a_path_hint_and_false_adapter_does_not(tmp_path, write_bytes_file):
    from agent_context.adapters import ADAPTERS
    from agent_context.adapters.base import AdapterContext, SourceFile, read_snapshot
    from agent_context.config.models import SourceRoot

    rollout_root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    rollout_path = write_bytes_file(tmp_path / "rollouts" / "2026-01-01-session.md", b"cwd: /some/project\n\nSummary body.\n")
    rollout_adapter = ADAPTERS["codex_rollout_summaries"]
    assert rollout_adapter.emits_path_hints is True
    rollout_ctx = AdapterContext(root=rollout_root, repo=None, policy=_policy(source_kind="codex_rollout_summaries"))
    rollout_file = SourceFile(
        source_root_id="codex-rollouts", relative_path="2026-01-01-session.md", source_path=rollout_path,
        canonical_path=rollout_path, size=rollout_path.stat().st_size, mtime_ns=rollout_path.stat().st_mtime_ns,
    )
    rollout_snap = read_snapshot(rollout_file, rollout_root.path, max_bytes=10_000, chunked=False)
    rollout_parsed = rollout_adapter.parse(rollout_snap, rollout_ctx)
    assert any(h.kind == "path" for h in rollout_parsed.ownership_hints)

    memory_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    memory_path = write_bytes_file(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    memory_adapter = ADAPTERS["approved_memory"]
    assert memory_adapter.emits_path_hints is False
    memory_ctx = AdapterContext(root=memory_root, repo=None, policy=_policy(source_kind="approved_memory"))
    memory_file = SourceFile(
        source_root_id="approved-memory", relative_path="a.md", source_path=memory_path,
        canonical_path=memory_path, size=memory_path.stat().st_size, mtime_ns=memory_path.stat().st_mtime_ns,
    )
    memory_snap = read_snapshot(memory_file, memory_root.path, max_bytes=10_000, chunked=False)
    memory_parsed = memory_adapter.parse(memory_snap, memory_ctx)
    assert all(h.kind != "path" for h in memory_parsed.ownership_hints)
