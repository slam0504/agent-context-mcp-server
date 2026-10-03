import pytest
from hypothesis import given, strategies as st

from agent_context.config.models import Overrides
from agent_context.ownership.git import GitInfo
from agent_context.ownership.identity import (
    InvalidRepoIdentity,
    git_error_identity,
    identity_for_git_info,
    parse_repo_identity,
    project_id_for_identity,
)
from agent_context.ownership.resolver import ProjectResolver


def _info(remote, common_dir="/r/x/.git"):
    from pathlib import Path

    return GitInfo(toplevel=Path("/r/x"), common_dir=Path(common_dir), is_main_checkout=True, remote=remote)


@pytest.mark.parametrize(
    "remote, expected",
    [
        ("https://github.com/acme/repo.git", "remote:github.com/acme/repo"),
        ("https://repo-local:0123456789abcdef/.git", "remote:repo-local:0123456789abcdef"),
        ("https://git-error:0123456789abcdef//", "remote:git-error:0123456789abcdef"),
        ("https://remote:x/.git", "remote:remote:x"),
    ],
)
def test_remote_identity_is_always_remote_tagged_whatever_the_url_contains(remote, expected):
    identity = identity_for_git_info(_info(remote))
    assert identity == expected
    assert parse_repo_identity(identity).tag == "remote"


@pytest.mark.parametrize("remote", [None, "", "/"])
def test_missing_or_empty_normalized_remote_gives_the_repo_local_identity(remote):
    import hashlib

    identity = identity_for_git_info(_info(remote))
    assert identity == "repo-local:" + hashlib.sha256(b"/r/x/.git").hexdigest()[:16]
    assert project_id_for_identity(identity, {}) == identity


def test_git_error_identity_parses_but_never_maps_to_a_project_id():
    from pathlib import Path

    identity = git_error_identity(Path("/r/corrupt"))
    assert parse_repo_identity(identity).tag == "git-error"
    with pytest.raises(InvalidRepoIdentity):
        project_id_for_identity(identity, {})


def test_remote_alias_is_keyed_by_the_full_tagged_identity():
    aliases = {"remote:github.com/acme/repo": "acme", "github.com/acme/repo": "untagged-key-never-matches"}
    assert project_id_for_identity("remote:github.com/acme/repo", aliases) == "acme"
    assert project_id_for_identity("remote:github.com/acme/other", aliases) == "repo:github.com/acme/other"


# --- Wave 6 X1: a remote identity must be canonical -- exactly what the constructor emits ---

NON_CANONICAL_REMOTE_IDENTITIES = [
    "remote:https://github.com/acme/repo",
    "remote:github.com/acme/repo.git",
    "remote:GitHub.com/acme/repo",
    "remote: github.com/acme/repo",
    "remote:github.com/acme/repo ",
    "remote:github.com/acme/repo/",
    "remote:HTTPS://GitHub.com/acme/repo.git",
]


@pytest.mark.parametrize("identity", NON_CANONICAL_REMOTE_IDENTITIES)
def test_parse_rejects_a_remote_identity_the_constructor_could_never_produce(identity):
    with pytest.raises(InvalidRepoIdentity):
        parse_repo_identity(identity)


@pytest.mark.parametrize("identity", NON_CANONICAL_REMOTE_IDENTITIES)
def test_for_repo_identity_fails_closed_on_a_non_canonical_remote_identity(identity):
    result = ProjectResolver(Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={})).for_repo_identity(identity)
    assert result.status == "unknown"
    assert [c.rule for c in result.claims] == ["resolution_error"]


@pytest.mark.parametrize(
    "remote, payload",
    [
        ("https://github.com/acme/repo.git", "github.com/acme/repo"),
        ("git@github.com:acme/repo.git", "github.com/acme/repo"),
        ("ssh://git@Example.COM:443/team/repo.git", "example.com:443/team/repo"),
        ("example.com", "example.com"),
        ("https://example.com//", "example.com"),
        ("https://repo-local:0123456789abcdef/.git", "repo-local:0123456789abcdef"),
        ("https://git-error:0123456789abcdef//", "git-error:0123456789abcdef"),
        ("/srv/git/repo.git", "/srv/git/repo"),
        ("https://github.com/acme/repo.git/", "github.com/acme/repo"),
    ],
)
def test_constructor_output_round_trips_through_parse_and_keeps_its_project_id(remote, payload):
    identity = identity_for_git_info(_info(remote))
    assert identity == f"remote:{payload}"
    assert parse_repo_identity(identity).payload == payload
    assert project_id_for_identity(identity, {}) == f"repo:{payload}"
    resolver = ProjectResolver(Overrides(documents={}, claude_slug_aliases={}, repo_identity_aliases={identity: "aliased"}))
    assert resolver.for_repo_identity(identity).project_id == "aliased"


@given(st.text())
def test_every_constructor_output_is_accepted_by_the_parser(remote):
    identity = identity_for_git_info(_info(remote))
    parsed = parse_repo_identity(identity)
    assert parsed.tag in ("remote", "repo-local")


@given(st.text())
def test_canonical_remote_payload_is_idempotent(text):
    from agent_context.ownership.identity import canonical_remote_payload

    once = canonical_remote_payload(text)
    assert canonical_remote_payload(once) == once
