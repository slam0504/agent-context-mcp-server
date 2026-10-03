# tests/adapters/test_artifacts.py
from pathlib import Path

import pytest

from agent_context.adapters.artifacts import RememberNotesAdapter, SuperpowersDocsAdapter
from agent_context.adapters.base import AdapterContext, ParsedDocument, SourceFile, read_snapshot
from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope


def _policy(kind, include_globs, exclude_globs=()):
    return SourceKindPolicy(
        source_kind=kind, authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=include_globs, exclude_globs=exclude_globs, status_map={},
        max_file_bytes=1_000_000, chunked=False,
    )


def _repo_record(main_checkout: Path, status="ok", repo_identity="remote:github.com/acme/repo"):
    return RepoRecord(
        repo_identity=repo_identity, common_dir=main_checkout / ".git", main_checkout=main_checkout, status=status,
        scan_root_id="pg", candidate_identities=(repo_identity,),
    )


def _ctx(policy, repo):
    return AdapterContext(root=None, repo=repo, policy=policy)


def _parse_file(adapter, ctx, path: Path, root_path: Path, source_root_id: str) -> ParsedDocument:
    stat = path.stat()
    relative = path.relative_to(root_path).as_posix()
    source_file = SourceFile(source_root_id=source_root_id, relative_path=relative, source_path=path, canonical_path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    snap = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
    return adapter.parse(snap, ctx)


def test_superpowers_docs_enumerate_finds_plans_and_specs(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    write_bytes_file(tmp_path / "docs" / "superpowers" / "specs" / "2026-10-01-b.md", b"# B\n")
    write_bytes_file(tmp_path / "docs" / "other" / "c.md", b"# C\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    assert files == ["docs/superpowers/plans/2026-10-01-a.md", "docs/superpowers/specs/2026-10-01-b.md"]


def test_discovered_adapters_tag_source_files_with_the_repo_source_root_id_family(tmp_path, write_bytes_file):
    # Wave 4 W1: SourceFile.source_root_id (and therefore every IngestError raised for it)
    # must come from the SAME builder run_inventory() uses for the row id, so the two can
    # never drift into different namespaces.
    from agent_context.adapters.discovery import repo_source_root_id

    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"# A\n")
    write_bytes_file(tmp_path / ".remember" / "now.md", b"# now\n")
    repo = _repo_record(tmp_path)
    for adapter, kind, glob in (
        (SuperpowersDocsAdapter(), "superpowers_docs", "docs/superpowers/plans/*.md"),
        (RememberNotesAdapter(), "remember_notes", ".remember/now.md"),
    ):
        files = list(adapter.enumerate(_ctx(_policy(kind, include_globs=(glob,)), repo), tmp_path))
        assert [f.source_root_id for f in files] == [repo_source_root_id(kind, repo.repo_identity)]
        assert files[0].source_root_id == f"{kind}:repo:remote:github.com/acme/repo"


def test_superpowers_docs_enumerate_yields_nothing_for_ambiguous_repo(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path, status="ambiguous"))
    assert list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path)) == []


def test_superpowers_docs_parse_reads_timestamp_from_filename_and_checkbox_signal(tmp_path, write_bytes_file):
    path = write_bytes_file(
        tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-example-plan.md",
        b"# Example Plan\n\n- [x] Task 0\n- [ ] Task 1\n",
    )
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    repo = _repo_record(tmp_path)
    ctx = _ctx(policy, repo)
    doc = _parse_file(SuperpowersDocsAdapter(), ctx, path, tmp_path, f"superpowers_docs:{repo.repo_identity}")
    assert doc.doc_timestamp == "2026-10-01"
    assert doc.doc_timestamp_source == "filename"
    assert doc.title == "Example Plan"
    assert any(s.signal == "checkbox_progress" and s.value == "1/2" for s in doc.signals)


def test_superpowers_docs_parse_emits_a_pure_repo_identity_hint(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "2026-10-01-a.md", b"# A\n")
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    repo = _repo_record(tmp_path, repo_identity="remote:github.com/acme/repo")
    ctx = _ctx(policy, repo)
    doc = _parse_file(SuperpowersDocsAdapter(), ctx, path, tmp_path, f"superpowers_docs:{repo.repo_identity}")
    assert len(doc.ownership_hints) == 1
    hint = doc.ownership_hints[0]
    assert hint.kind == "repo_identity"
    assert hint.value == "remote:github.com/acme/repo"


def test_remember_notes_today_glob_also_matches_done_suffixed_file(tmp_path, write_bytes_file):
    write_bytes_file(tmp_path / ".remember" / "today-2026-10-01.md", b"# Today\n")
    write_bytes_file(tmp_path / ".remember" / "today-2026-09-30.done.md", b"# Done\n")
    write_bytes_file(tmp_path / ".remember" / "ignored.md", b"# Ignored\n")
    policy = _policy("remember_notes", include_globs=(".remember/today-*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in RememberNotesAdapter().enumerate(ctx, tmp_path))
    assert files == [".remember/today-2026-09-30.done.md", ".remember/today-2026-10-01.md"]


def test_remember_notes_parse_falls_back_to_heading_date_when_filename_has_none(tmp_path, write_bytes_file):
    path = write_bytes_file(tmp_path / ".remember" / "now.md", b"# Now\n\n## 2026-10-01\n\nNote body.\n")
    policy = _policy("remember_notes", include_globs=(".remember/now.md",))
    repo = _repo_record(tmp_path)
    ctx = _ctx(policy, repo)
    doc = _parse_file(RememberNotesAdapter(), ctx, path, tmp_path, f"remember_notes:{repo.repo_identity}")
    assert doc.doc_timestamp == "2026-10-01"
    assert doc.doc_timestamp_source == "heading"


# --- bounded enumeration (F2): only the include globs' literal directory prefixes are
# walked, never the whole checkout ---

def test_superpowers_docs_enumerate_never_descends_into_dot_git(tmp_path, write_bytes_file, monkeypatch):
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("x", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == git_dir:
            raise PermissionError(".git must never be listed")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    assert files == ["docs/superpowers/plans/a.md"]


def test_superpowers_docs_enumerate_ignores_unreadable_unrelated_sibling_directory(tmp_path, write_bytes_file, monkeypatch):
    # A root- or container-owned directory unrelated to docs/superpowers/ (e.g. a Postgres
    # data directory living alongside the checkout's other contents) must not fail this
    # source just because the walk happens to be unbounded today.
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    blocked = tmp_path / "pgdata"
    blocked.mkdir()
    (blocked / "inner").write_text("x", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    assert files == ["docs/superpowers/plans/a.md"]


def test_superpowers_docs_enumerate_missing_prefix_directory_yields_zero_files(tmp_path):
    # The checkout exists but has no docs/ at all — a missing PREFIX directory inside an
    # existing checkout must read as zero files for that prefix, not an enumeration error.
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    assert list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path)) == []


def test_superpowers_docs_enumerate_propagates_oserror_for_missing_checkout_root(tmp_path):
    missing_root = tmp_path / "does-not-exist"
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(missing_root))
    with pytest.raises(OSError):
        list(SuperpowersDocsAdapter().enumerate(ctx, missing_root))


def test_remember_notes_enumerate_only_walks_dot_remember_prefix(tmp_path, write_bytes_file, monkeypatch):
    write_bytes_file(tmp_path / ".remember" / "now.md", b"now")
    blocked = tmp_path / "node_modules"
    blocked.mkdir()
    (blocked / "inner").write_text("x", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)
    policy = _policy("remember_notes", include_globs=(".remember/now.md", ".remember/archive*.md"))
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in RememberNotesAdapter().enumerate(ctx, tmp_path))
    assert files == [".remember/now.md"]


# --- Wave 2 item 2: bounded-walk symlink/.git/prefix hardening ---

def test_superpowers_docs_enumerate_refuses_a_symlinked_final_prefix_component(tmp_path, write_bytes_file):
    # The FINAL prefix component itself ("plans") is a symlink pointing straight at .git.
    # Wave 3 (R3): opening it now goes through a directory file descriptor chain with
    # O_NOFOLLOW at every component, so this is no longer "zero files" (wave 2's quieter
    # behavior) but a loud enumeration failure -- the same ELOOP/ENOTDIR a symlink
    # component produces whether it was there from the start (this test) or swapped in by
    # a race (the adversarial tests below); there is no longer a separate "check" step for
    # a static symlink to be quietly caught by before the walk even begins.
    git_dir = tmp_path / ".git"
    write_bytes_file(git_dir / "secret.md", b"SECRET")
    (tmp_path / "docs" / "superpowers").mkdir(parents=True)
    (tmp_path / "docs" / "superpowers" / "plans").symlink_to(git_dir)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    with pytest.raises(OSError):
        list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path))


def test_superpowers_docs_enumerate_refuses_an_intermediate_symlinked_prefix_component(tmp_path, write_bytes_file):
    # An INTERMEDIATE component ("superpowers") is a symlink pointing at .git, so the full
    # joined path "docs/superpowers/plans" still resolves (via the OS transparently
    # following the intermediate symlink) to the real directory ".git/plans" — a single
    # lstat() on the FULL joined path would see a perfectly normal, non-symlink directory
    # at the end and never reveal that an ancestor was symlinked. Wave 3 (R3): every
    # component is opened as its own directory file descriptor with O_NOFOLLOW, so this is
    # now a loud enumeration failure, same as the final-component case above.
    git_dir = tmp_path / ".git"
    write_bytes_file(git_dir / "plans" / "secret.md", b"SECRET")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "superpowers").symlink_to(git_dir)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    with pytest.raises(OSError):
        list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path))


def test_superpowers_docs_enumerate_refuses_ancestor_component_swapped_to_git_symlink_during_the_walk(
    tmp_path, write_bytes_file, monkeypatch,
):
    # R3 adversarial test (a): the ancestor component ("superpowers") is a REAL directory
    # at the moment the prefix resolution begins, then gets swapped for a symlink to .git
    # in the window between the prefix check and the walk -- exactly the TOCTOU wave 2's
    # safe_prefix_start_path() + safe_walk(start_path=...) design left open (a directory
    # swapped for a symlink was traversed by the later path-based iterdir(), and the
    # containment check could not catch it because .git is INSIDE the checkout). The new
    # fd-based design has no separate check step to race against: opening "superpowers" IS
    # the only filesystem access, atomically, with O_NOFOLLOW, so this must fail exactly
    # like the already-symlinked case above -- no .git file is ever listed.
    import os as os_module

    git_dir = tmp_path / ".git"
    write_bytes_file(git_dir / "secret.md", b"SECRET")
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "superpowers" / "plans").mkdir(parents=True)

    real_open = os_module.open

    def _swap_superpowers_then_open(path, *args, **kwargs):
        if os_module.fspath(path) == "superpowers":
            target = docs_dir / "superpowers"
            target.rmdir()
            target.symlink_to(git_dir)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os_module, "open", _swap_superpowers_then_open)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    with pytest.raises(OSError):
        list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path))


def test_superpowers_docs_enumerate_refuses_final_prefix_component_swapped_to_git_symlink_during_the_walk(
    tmp_path, write_bytes_file, monkeypatch,
):
    # R3 adversarial test (b): same race as above, but the FINAL prefix component
    # ("plans") is the one swapped for a symlink to .git, in the window between the prefix
    # check and the walk.
    import os as os_module

    git_dir = tmp_path / ".git"
    write_bytes_file(git_dir / "secret.md", b"SECRET")
    superpowers_dir = tmp_path / "docs" / "superpowers"
    superpowers_dir.mkdir(parents=True)
    (superpowers_dir / "plans").mkdir()

    real_open = os_module.open

    def _swap_plans_then_open(path, *args, **kwargs):
        if os_module.fspath(path) == "plans":
            target = superpowers_dir / "plans"
            target.rmdir()
            target.symlink_to(git_dir)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os_module, "open", _swap_plans_then_open)
    policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
    ctx = _ctx(policy, _repo_record(tmp_path))
    with pytest.raises(OSError):
        list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path))


def test_superpowers_docs_enumerate_unreadable_directory_inside_a_prefix_still_raises(tmp_path, write_bytes_file):
    # Distinct from the already-covered "unrelated sibling" and ".git" cases: this
    # unreadable directory is INSIDE the walked prefix itself, so it must still fail the
    # whole source (spec 3.8), not be silently skipped. R3 (wave 3): the walk is now
    # fd-based (os.fwalk/os.scandir, not Path.iterdir()), so a REAL permission-denied
    # directory (chmod 0) is used here instead of monkeypatching Path.iterdir, which the
    # new implementation no longer calls.
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    blocked = tmp_path / "docs" / "superpowers" / "plans" / "blocked"
    blocked.mkdir()
    (blocked / "inner.md").write_text("x", encoding="utf-8")
    blocked.chmod(0)
    try:
        policy = _policy("superpowers_docs", include_globs=("docs/superpowers/plans/*.md",))
        ctx = _ctx(policy, _repo_record(tmp_path))
        with pytest.raises(OSError):
            list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    finally:
        blocked.chmod(0o755)


def test_superpowers_docs_enumerate_overlapping_prefixes_do_not_duplicate_files(tmp_path, write_bytes_file):
    # Two include globs whose literal prefixes overlap (one is an ancestor of the other)
    # must not cause safe_walk() to visit — and yield — the same file twice.
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "archive" / "old.md", b"old")
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    policy = _policy(
        "superpowers_docs",
        include_globs=("docs/superpowers/plans/**/*.md", "docs/superpowers/plans/archive/*.md"),
    )
    ctx = _ctx(policy, _repo_record(tmp_path))
    files = sorted(f.relative_path for f in SuperpowersDocsAdapter().enumerate(ctx, tmp_path))
    assert files == ["docs/superpowers/plans/a.md", "docs/superpowers/plans/archive/old.md"]


# --- Wave 4 W3: a walk never leaves its literal prefix, never falls back to the whole checkout ---

def test_superpowers_docs_enumerate_with_a_dotdot_glob_never_lists_a_sibling_outside_the_checkout(tmp_path, write_bytes_file):
    # The W3 counterexample end to end (policy built directly, bypassing config
    # validation): the fd walker used to open ".." and list ws/outside/secret.md.
    checkout = tmp_path / "ws" / "repo"
    write_bytes_file(checkout / "docs" / "superpowers" / "plans" / "a.md", b"a")
    write_bytes_file(tmp_path / "ws" / "outside" / "secret.md", b"SECRET")
    ctx = _ctx(_policy("superpowers_docs", include_globs=("../outside/*.md",)), _repo_record(checkout))
    listed = []
    with pytest.raises(OSError):
        for source_file in SuperpowersDocsAdapter().enumerate(ctx, checkout):
            listed.append(source_file)
    assert listed == []


def test_superpowers_docs_enumerate_refuses_a_prefix_less_glob_instead_of_walking_the_whole_checkout(tmp_path, write_bytes_file):
    # A prefix-less glob has literal prefix "" -- the checkout root. The walk used to start
    # there, so "*/HEAD" listed .git/HEAD. Config load already rejects such a glob for a
    # discovered kind; the adapter must not rely on that alone.
    write_bytes_file(tmp_path / ".git" / "HEAD", b"ref: refs/heads/main\n")
    ctx = _ctx(_policy("superpowers_docs", include_globs=("*/HEAD",)), _repo_record(tmp_path))
    listed = []
    with pytest.raises(OSError):
        for source_file in SuperpowersDocsAdapter().enumerate(ctx, tmp_path):
            listed.append(source_file)
    assert listed == []


def test_superpowers_docs_enumerate_with_no_include_globs_lists_nothing(tmp_path, write_bytes_file):
    # An empty whitelist selects nothing (spec 3.3: only whitelisted relative paths). It
    # used to fall back to the "" prefix with no include filter at all: every file in the
    # checkout, .git/ included.
    write_bytes_file(tmp_path / ".git" / "HEAD", b"ref: refs/heads/main\n")
    write_bytes_file(tmp_path / "docs" / "superpowers" / "plans" / "a.md", b"a")
    ctx = _ctx(_policy("superpowers_docs", include_globs=()), _repo_record(tmp_path))
    assert list(SuperpowersDocsAdapter().enumerate(ctx, tmp_path)) == []
