from pathlib import Path

from agent_context.ownership.slug import ancestor_slugs, claude_slug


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
