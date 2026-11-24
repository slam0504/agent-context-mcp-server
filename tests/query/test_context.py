
import pytest

from agent_context.config.models import Overrides
from agent_context.ownership.git import git_info
from agent_context.ownership.resolver import (
    ProjectResolver,
    SessionContext,
    directory_project_id,
    repo_project_id,
)
from agent_context.ownership.slug import claude_slug
from agent_context.query.context import ProjectContext, resolve_project_context
from agent_context.query.errors import (
    CONFLICTING_PROJECT_ARGUMENTS,
    INDEX_UNAVAILABLE,
    INVALID_ARGUMENTS,
    NOT_FOUND,
    NOT_REPRESENTATIVE,
    QueryError,
)

EMPTY = Overrides(documents={}, claude_slug_aliases={})


def test_cwd_inside_repo_resolves_repo_and_ancestors(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    ctx = resolve_project_context(cwd=str(sub), project=None, overrides=EMPTY)
    assert ctx.source == "cwd" and ctx.trusted
    assert repo_project_id(git_info(repo)) in ctx.project_ids
    # ancestors above the repo contribute their own (dir:) ids too
    assert directory_project_id(tmp_path) in ctx.project_ids
    assert len(ctx.project_ids) > 1


def test_relative_cwd_is_untrusted_and_empty():
    assert resolve_project_context(cwd="rel/x", project=None, overrides=EMPTY) == ProjectContext(
        "cwd", frozenset(), False
    )


def test_missing_cwd_is_untrusted_and_empty(tmp_path):
    ctx = resolve_project_context(cwd=str(tmp_path / "nope"), project=None, overrides=EMPTY)
    assert ctx.source == "cwd" and ctx.trusted is False and ctx.project_ids == frozenset()


def test_untrusted_session_context_never_yields_partial_set(tmp_path, monkeypatch):
    def fake(self, cwd):
        return SessionContext(project_ids=frozenset({"dir:partial"}), trusted=False, error="boom")

    monkeypatch.setattr(ProjectResolver, "session_context", fake)
    ctx = resolve_project_context(cwd=str(tmp_path), project=None, overrides=EMPTY)
    assert ctx == ProjectContext("cwd", frozenset(), False)


def test_cwd_and_project_together_are_rejected(tmp_path):
    with pytest.raises(QueryError) as e:
        resolve_project_context(cwd=str(tmp_path), project="dir:0123456789abcdef", overrides=EMPTY)
    assert e.value.code == "conflicting_project_arguments"
    assert e.value.message == "cwd and project are mutually exclusive; pass only one"
    assert str(tmp_path) not in e.value.message


def test_project_alone_is_exactly_that_project():
    ctx = resolve_project_context(cwd=None, project="repo-local:0123456789abcdef", overrides=EMPTY)
    assert ctx == ProjectContext("project", frozenset({"repo-local:0123456789abcdef"}), True)


def test_empty_project_is_invalid_arguments():
    with pytest.raises(QueryError) as e:
        resolve_project_context(cwd=None, project="", overrides=EMPTY)
    assert e.value.code == INVALID_ARGUMENTS


def test_neither_is_none_never_process_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert resolve_project_context(cwd=None, project=None, overrides=EMPTY) is ProjectContext.NONE
    assert ProjectContext.NONE == ProjectContext("none", frozenset(), False)


def test_none_is_not_a_dataclass_field():
    import dataclasses

    assert [f.name for f in dataclasses.fields(ProjectContext)] == ["source", "project_ids", "trusted"]


def test_slug_alias_is_added(tmp_path):
    cwd = tmp_path.resolve()
    overrides = Overrides(documents={}, claude_slug_aliases={claude_slug(cwd): "repo-local:aliasaliasalias00"})
    ctx = resolve_project_context(cwd=str(cwd), project=None, overrides=overrides)
    assert ctx.trusted and "repo-local:aliasaliasalias00" in ctx.project_ids
    assert directory_project_id(cwd) in ctx.project_ids


def test_error_codes_are_exact():
    assert (CONFLICTING_PROJECT_ARGUMENTS, INVALID_ARGUMENTS, NOT_FOUND, NOT_REPRESENTATIVE, INDEX_UNAVAILABLE) == (
        "conflicting_project_arguments", "invalid_arguments", "not_found",
        "not_representative", "index_unavailable",
    )
    err = QueryError(NOT_FOUND, "nothing here")
    assert (err.code, err.message) == ("not_found", "nothing here") and str(err) == "nothing here"


@pytest.mark.parametrize("suffix", ["a\x00b", "\x00"])
def test_cwd_with_embedded_null_is_untrusted_and_empty(tmp_path, suffix):
    # Under an existing directory, so the NUL (not a missing parent) is what fails resolution.
    assert resolve_project_context(cwd=f"{tmp_path}/{suffix}", project=None, overrides=EMPTY) == ProjectContext(
        "cwd", frozenset(), False
    )


def test_empty_cwd_is_untrusted_and_empty():
    assert resolve_project_context(cwd="", project=None, overrides=EMPTY) == ProjectContext("cwd", frozenset(), False)


# --- Plan 4 Task 10 (D20): the server's process cwd as an opt-in fallback -------------------------
# The caller (mcp_server) decides whether process_cwd may be passed at all; these tests pin what
# resolve_project_context does once it is.


def test_process_cwd_is_used_only_when_neither_argument_is_given(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    explicit = resolve_project_context(cwd=str(repo), project=None, overrides=EMPTY)
    ctx = resolve_project_context(cwd=None, project=None, overrides=EMPTY, process_cwd=str(repo))
    assert ctx == ProjectContext("process_cwd", explicit.project_ids, True)
    assert repo_project_id(git_info(repo)) in ctx.project_ids


def test_process_cwd_none_keeps_the_global_only_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert resolve_project_context(cwd=None, project=None, overrides=EMPTY, process_cwd=None) is ProjectContext.NONE


@pytest.mark.parametrize("bad", ["rel/x", "", "{tmp}/nope", "{tmp}/a\x00b"])
def test_unresolvable_process_cwd_is_untrusted_and_empty(tmp_path, bad):
    process_cwd = bad.replace("{tmp}", str(tmp_path))
    assert resolve_project_context(
        cwd=None, project=None, overrides=EMPTY, process_cwd=process_cwd
    ) == ProjectContext("process_cwd", frozenset(), False)


def test_untrusted_process_cwd_never_yields_partial_set(tmp_path, monkeypatch):
    def fake(self, cwd):
        return SessionContext(project_ids=frozenset({"dir:partial"}), trusted=False, error="boom")

    monkeypatch.setattr(ProjectResolver, "session_context", fake)
    ctx = resolve_project_context(cwd=None, project=None, overrides=EMPTY, process_cwd=str(tmp_path))
    assert ctx == ProjectContext("process_cwd", frozenset(), False)


def test_explicit_cwd_wins_over_process_cwd(tmp_path, gitutil):
    repo, other = tmp_path / "repo", tmp_path / "other"
    gitutil.init_repo(repo)
    gitutil.init_repo(other)
    ctx = resolve_project_context(cwd=str(other), project=None, overrides=EMPTY, process_cwd=str(repo))
    assert ctx == resolve_project_context(cwd=str(other), project=None, overrides=EMPTY)
    assert ctx.source == "cwd" and repo_project_id(git_info(repo)) not in ctx.project_ids


def test_untrusted_explicit_cwd_does_not_fall_back_to_process_cwd(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    for cwd in ("rel/x", "", str(tmp_path / "nope")):
        assert resolve_project_context(
            cwd=cwd, project=None, overrides=EMPTY, process_cwd=str(repo)
        ) == ProjectContext("cwd", frozenset(), False)


def test_explicit_project_wins_over_process_cwd(tmp_path, gitutil):
    repo = tmp_path / "repo"
    gitutil.init_repo(repo)
    ctx = resolve_project_context(
        cwd=None, project="repo-local:0123456789abcdef", overrides=EMPTY, process_cwd=str(repo)
    )
    assert ctx == ProjectContext("project", frozenset({"repo-local:0123456789abcdef"}), True)


def test_argument_errors_are_unchanged_by_process_cwd(tmp_path):
    with pytest.raises(QueryError) as conflict:
        resolve_project_context(
            cwd=str(tmp_path), project="dir:0123456789abcdef", overrides=EMPTY, process_cwd=str(tmp_path)
        )
    assert conflict.value.code == CONFLICTING_PROJECT_ARGUMENTS
    with pytest.raises(QueryError) as empty:
        resolve_project_context(cwd=None, project="", overrides=EMPTY, process_cwd=str(tmp_path))
    assert empty.value.code == INVALID_ARGUMENTS
