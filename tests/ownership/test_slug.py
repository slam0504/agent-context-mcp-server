from pathlib import Path

import pytest

from agent_context.ownership.slug import ancestor_slugs, canonical_path, claude_slug


def test_claude_slug_replaces_slashes_and_underscores():
    assert claude_slug(Path("/Users/eason_tseng/playground")) == "-Users-eason-tseng-playground"


def test_claude_slug_keeps_alphanumerics_and_hyphens():
    assert claude_slug(Path("/a/b-c/D9")) == "-a-b-c-D9"


def test_ancestor_slugs_orders_from_near_to_far_and_excludes_root():
    slugs = ancestor_slugs(Path("/Users/eason_tseng/playground/asurada"))
    assert slugs == (
        "-Users-eason-tseng-playground-asurada",
        "-Users-eason-tseng-playground",
        "-Users-eason-tseng",
        "-Users",
    )


def test_ancestor_slugs_only_does_forward_exact_matching_no_suffix_matching():
    slugs = ancestor_slugs(Path("/Users/eason_tseng/playground/asurada-worker"))
    assert "-Users-eason-tseng-playground-asurada" not in slugs
    assert slugs[0] == "-Users-eason-tseng-playground-asurada-worker"


def test_ancestor_slugs_resolves_a_symlinked_ancestor_component_consistently(tmp_path):
    # Reproduces the macOS /var -> /private/var shape locally instead of touching the real
    # filesystem: a path reached THROUGH a symlinked ancestor and the same logical location
    # already in resolved form must canonicalize to the identical slug chain.
    real_target = tmp_path / "private" / "var"
    real_target.mkdir(parents=True)
    logical_link = tmp_path / "var"
    logical_link.symlink_to(real_target)

    logical_cwd = logical_link / "project"
    real_cwd = real_target / "project"

    assert ancestor_slugs(logical_cwd) == ancestor_slugs(real_cwd)


from agent_context.config.models import ScanRoot
from agent_context.ownership.slug import SlugDirectoryIndex, build_slug_index


def test_build_slug_index_includes_scan_root_itself_and_descendants(tmp_path):
    (tmp_path / "proj-a").mkdir()
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert index.dirs_by_slug[claude_slug(tmp_path.resolve())] == (tmp_path.resolve(),)
    assert index.dirs_by_slug[claude_slug((tmp_path / "proj-a").resolve())] == ((tmp_path / "proj-a").resolve(),)


def test_build_slug_index_includes_ancestors_of_scan_root_excluding_filesystem_root(tmp_path):
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=nested, max_depth=0, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "a").resolve()) in index.dirs_by_slug
    assert claude_slug(tmp_path.resolve()) in index.dirs_by_slug
    assert claude_slug(Path("/")) not in index.dirs_by_slug


def test_build_slug_index_respects_max_depth(tmp_path):
    (tmp_path / "level1" / "level2").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=0, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "level1").resolve()) in index.dirs_by_slug
    assert claude_slug((tmp_path / "level1" / "level2").resolve()) not in index.dirs_by_slug


def test_build_slug_index_records_error_for_nested_unreadable_directory_instead_of_silently_dropping_it(tmp_path, monkeypatch):
    import os

    (tmp_path / "good").mkdir()
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    # "good" was still discovered — one bad subtree does not blank out the whole index —
    # but the failure under "blocked" must be visible, not silently absent from both
    # dirs_by_slug AND errors (which is what "swallowed" means here).
    assert claude_slug((tmp_path / "good").resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_nested_resolve_failure(tmp_path, monkeypatch):
    nested = tmp_path / "nested"
    nested.mkdir()
    blocked_entry = nested / "blocked"
    blocked_entry.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_entry:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_blocked_entry_lstat(tmp_path, monkeypatch):
    # entry.is_symlink()/is_dir() are NOT used to classify descendant entries, same
    # reasoning as safe_walk()/discover_repos(): on Python 3.14 both catch OSError
    # internally and return False, so a PermissionError from the underlying lstat() while
    # classifying "blocked" would, under the old boolean-query code, be silently absorbed
    # as "not a directory" and the entry would just vanish from the index with no error.
    import os

    (tmp_path / "good").mkdir()
    blocked_entry = tmp_path / "blocked"
    blocked_entry.mkdir()

    class _BlockedEntry:
        def __init__(self, inner):
            self._inner = inner

        @property
        def name(self):
            return self._inner.name

        @property
        def path(self):
            return self._inner.path

        def __fspath__(self):
            return self._inner.path

        def stat(self, *, follow_symlinks=True):
            if not follow_symlinks and Path(self._inner.path) == blocked_entry:
                raise PermissionError("simulated permission error")
            return self._inner.stat(follow_symlinks=follow_symlinks)

        def __getattr__(self, item):
            return getattr(self._inner, item)

    class _WrappedScandir:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def close(self):
            self._inner.close()

        def __iter__(self):
            return self

        def __next__(self):
            return _BlockedEntry(next(self._inner))

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        return _WrappedScandir(real_scandir(path))

    monkeypatch.setattr(os, "scandir", _flaky_scandir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert claude_slug((tmp_path / "good").resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_records_error_for_root_level_resolve_failure_with_scan_root_id(tmp_path, monkeypatch):
    # canonical_path(scan_root.path) — the ROOT itself, not a nested descendant — used to
    # be called completely unguarded: an OSError there would crash build_slug_index()
    # (and therefore run_inventory()) entirely for every source, not just fail this one
    # scan_root's contribution. It must become a visible, scan_root_id-tagged error instead.
    blocked_root = tmp_path / "blocked-root"
    blocked_root.mkdir()

    real_resolve = Path.resolve

    def _flaky_resolve(self, *args, **kwargs):
        if self == blocked_root:
            raise PermissionError("simulated permission error")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)
    clean_root = tmp_path / "clean-root"
    clean_root.mkdir()
    scan_roots = [
        ScanRoot(scan_root_id="blocked", path=blocked_root, max_depth=5, exclude_dirs=(), follow_symlinks=False),
        ScanRoot(scan_root_id="clean", path=clean_root, max_depth=5, exclude_dirs=(), follow_symlinks=False),
    ]

    index = build_slug_index(scan_roots)

    # The blocked scan_root's failure must not prevent the clean one from being indexed.
    assert claude_slug(clean_root.resolve()) in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "blocked"
    assert index.errors[0].path == blocked_root
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_propagates_oserror_from_nested_entry_realpath_lstat(tmp_path, monkeypatch):
    # Path.resolve()'s own default (strict=False) silently swallows a PermissionError from
    # the underlying os.lstat() of a path component (posixpath.realpath's
    # ignored_error = OSError) and returns a best-effort path instead of raising —
    # Path.resolve-patching tests (above) bypass this real behavior.
    #
    # pytest's tmp_path fixture is ALREADY fully symlink-resolved, so a child directly
    # under tmp_path has the SAME raw and canonical path string — a patch keyed on that
    # string would also intercept the round-6 entry.lstat() classification call (a
    # different, already-unguarded call this test isn't meant to exercise), making the test
    # pass for the wrong reason. An explicit symlinked scan_root (mirroring macOS's real
    # /tmp -> /private/tmp shape) reconstructs a genuine raw-vs-canonical discrepancy:
    # entries are enumerated through `link` (raw path), but canonical_path(entry,
    # strict=True)'s internal realpath only reaches the blocked canonical path after
    # resolving the `link` -> `real_target` symlink.
    import os

    real_target = tmp_path / "real_target"
    real_target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_target)
    child = real_target / "child"
    child.mkdir()
    child_canonical = child.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(child_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    scan_root = ScanRoot(scan_root_id="pg", path=link, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert claude_slug(child_canonical) not in index.dirs_by_slug
    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "pg"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_propagates_oserror_from_scan_root_realpath_lstat(tmp_path, monkeypatch):
    # Same reasoning as the nested-entry test above, but for the scan_root.path's OWN
    # canonicalization (build_slug_index's canonical_path(scan_root.path, strict=True)),
    # not a descendant entry.
    import os

    blocked_root = tmp_path / "blocked-root"
    blocked_root.mkdir()
    blocked_root_canonical = blocked_root.resolve()

    real_lstat = os.lstat

    def _flaky_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(blocked_root_canonical):
            raise PermissionError("simulated permission error")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _flaky_lstat)
    scan_root = ScanRoot(scan_root_id="blocked", path=blocked_root, max_depth=5, exclude_dirs=(), follow_symlinks=False)

    index = build_slug_index([scan_root])

    assert len(index.errors) == 1
    assert index.errors[0].scan_root_id == "blocked"
    assert "simulated permission error" in index.errors[0].message


def test_build_slug_index_skips_excluded_directory_names(tmp_path):
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=("node_modules",), follow_symlinks=False)
    index = build_slug_index([scan_root])
    assert claude_slug((tmp_path / "node_modules").resolve()) not in index.dirs_by_slug


def test_build_slug_index_does_not_follow_symlinked_directories(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    # The symlink's own logical path must never be indexed — we skip it outright, we
    # never walk through it. (Asserting against link.resolve() here would be wrong: that
    # resolves to real_dir, which IS legitimately indexed on its own, independent of the
    # symlink's existence — that was the reviewer-caught bug in this test.)
    assert claude_slug(link) not in index.dirs_by_slug
    # The real target is indexed on its own merits, because it's a genuine directory
    # discovered directly during the walk.
    assert claude_slug(real_dir.resolve()) in index.dirs_by_slug
    assert real_dir.resolve() in index.dirs_by_slug[claude_slug(real_dir.resolve())]


def test_build_slug_index_groups_distinct_dirs_sharing_the_same_slug(tmp_path):
    (tmp_path / "a_b").mkdir()
    (tmp_path / "a-b").mkdir()
    scan_root = ScanRoot(scan_root_id="pg", path=tmp_path, max_depth=5, exclude_dirs=(), follow_symlinks=False)
    index = build_slug_index([scan_root])
    shared_slug = claude_slug((tmp_path / "a_b").resolve())
    assert shared_slug == claude_slug((tmp_path / "a-b").resolve())
    assert set(index.dirs_by_slug[shared_slug]) == {(tmp_path / "a_b").resolve(), (tmp_path / "a-b").resolve()}


# --- Wave 8 Y1: canonical_path returns the on-disk spelling ---

@pytest.mark.parametrize("kernel_fast_path", [True, False])
def test_canonical_path_respells_a_case_variant_to_the_stored_name(tmp_path, monkeypatch, kernel_fast_path):
    # Both strategies are exercised: the macOS kernel-path fast path, and the portable
    # listing fallback (used on other platforms, for unopenable directories and for files).
    import os

    from agent_context.ownership import slug as slug_module

    if not kernel_fast_path:
        monkeypatch.setattr(slug_module, "_F_GETPATH", None)
    stored = tmp_path / "Outer" / "Inner"
    stored.mkdir(parents=True)
    note = stored / "Note.md"
    note.write_text("x", encoding="utf-8")
    variant = tmp_path / "oUTER" / "iNNER"
    if not (variant.exists() and os.path.samefile(variant, stored)):
        pytest.skip("case-sensitive filesystem: covered by the symlink-alias variant in tests/test_inventory.py")

    assert canonical_path(variant, strict=True) == stored
    assert canonical_path(variant / "nOTE.md", strict=True) == note
    assert canonical_path(variant / "missing" / "deeper") == stored / "missing" / "deeper"
    assert claude_slug(canonical_path(variant, strict=True)) == claude_slug(stored)


def test_canonical_path_keeps_an_exact_spelling_and_resolves_symlinks(tmp_path):
    real = tmp_path / "Real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    assert canonical_path(real, strict=True) == real
    assert canonical_path(link, strict=True) == real
