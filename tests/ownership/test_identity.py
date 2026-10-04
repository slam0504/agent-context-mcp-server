import hashlib
from pathlib import Path

import pytest

from agent_context.ownership.git import GitInfo
from agent_context.ownership.identity import (
    InvalidRepoIdentity,
    RepoIdentityCollisionError,
    git_error_identity,
    identity_for_git_info,
    parse_repo_identity,
    project_id_for_identity,
)


def _info(common_dir="/r/x/.git", toplevel="/r/x", is_main=True):
    return GitInfo(toplevel=Path(toplevel), common_dir=Path(common_dir), is_main_checkout=is_main)


def test_identity_is_the_repo_local_hash_of_the_common_dir_and_is_its_own_project_id():
    identity = identity_for_git_info(_info())
    assert identity == "repo-local:" + hashlib.sha256(b"/r/x/.git").hexdigest()[:16]
    assert parse_repo_identity(identity).tag == "repo-local"
    assert project_id_for_identity(identity) == identity


def test_main_checkout_and_worktree_of_one_common_dir_share_one_identity():
    main = _info(toplevel="/r/x", is_main=True)
    worktree = _info(toplevel="/r/x-wt", is_main=False)
    assert identity_for_git_info(main) == identity_for_git_info(worktree)


def test_git_error_identity_parses_but_never_maps_to_a_project_id():
    identity = git_error_identity(Path("/r/corrupt"))
    assert parse_repo_identity(identity).tag == "git-error"
    with pytest.raises(InvalidRepoIdentity):
        project_id_for_identity(identity)


@pytest.mark.parametrize(
    "identity",
    ["remote:github.com/acme/repo", "github.com/acme/repo", "repo-local:ABCDEF0123456789", "repo-local:abc", "bogus:0123456789abcdef", ""],
)
def test_anything_but_a_repo_local_or_git_error_identity_is_rejected(identity):
    with pytest.raises(InvalidRepoIdentity):
        parse_repo_identity(identity)


def test_collision_error_names_every_location():
    error = RepoIdentityCollisionError("repo-local:0123456789abcdef", [Path("/b/.git"), Path("/a/.git")])
    assert error.locations == (Path("/a/.git"), Path("/b/.git"))
    assert "/a/.git" in str(error) and "/b/.git" in str(error)
