import pytest

from agent_context.ownership.git import GitInfo
from agent_context.ownership.identity import (
    InvalidRepoIdentity,
    git_error_identity,
    identity_for_git_info,
    parse_repo_identity,
    project_id_for_identity,
)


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
