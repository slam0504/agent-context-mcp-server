import pytest
import yaml

from agent_context.config.loader import ConfigError, load_config, load_yaml_strict


def _write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _minimal_policy(**overrides):
    base = {
        "authority_ceiling": "auto-memory",
        "default_authority": "auto-memory",
        "default_scope": "project",
        "default_policy": "auto-hint",
        "include_globs": ["*.md"],
        "exclude_globs": [],
        "status_map": {},
        "max_file_bytes": 1048576,
        "chunked": False,
    }
    base.update(overrides)
    return base


def _approved_policy(**overrides):
    return _minimal_policy(
        authority_ceiling="approved", default_authority="approved",
        default_scope="global", default_policy="auto-body", **overrides,
    )


def _minimal_local(tmp_path, **overrides):
    base = {
        "roots": [],
        "scan_roots": [],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(tmp_path / "state"),
        "db_path": str(tmp_path / "state" / "index.db"),
    }
    base.update(overrides)
    return base


def _write_config(tmp_path, *, policies=None, overrides=None, local=None):
    config_dir = tmp_path / "config"
    policies = policies if policies is not None else {"claude_auto_memory": _minimal_policy()}
    overrides = (
        overrides
        if overrides is not None
        else {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    )
    local = local if local is not None else _minimal_local(tmp_path)
    _write_yaml(config_dir / "source-policies.yaml", policies)
    _write_yaml(config_dir / "metadata-overrides.yaml", overrides)
    local_path = tmp_path / "sources.local.yaml"
    _write_yaml(local_path, local)
    return config_dir, local_path


def test_load_yaml_strict_rejects_duplicate_keys(tmp_path):
    path = tmp_path / "dup.yaml"
    path.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_yaml_strict(path)


def test_load_yaml_strict_missing_file_raises_located_config_error_not_raw_oserror(tmp_path):
    # M1: a missing sources.local.yaml is the most common first-run case; it must be a
    # ConfigError the CLI can catch and print as one line, not a raw FileNotFoundError
    # traceback.
    missing = tmp_path / "does-not-exist.yaml"
    with pytest.raises(ConfigError) as exc_info:
        load_yaml_strict(missing)
    assert str(missing) in str(exc_info.value)


def test_load_yaml_strict_non_utf8_file_raises_located_config_error(tmp_path):
    path = tmp_path / "bad-encoding.yaml"
    path.write_bytes(b"\xff\xfe not valid utf-8")
    with pytest.raises(ConfigError):
        load_yaml_strict(path)


def test_load_yaml_strict_parses_valid_yaml(tmp_path):
    path = tmp_path / "ok.yaml"
    path.write_text("a: 1\nb: two\n", encoding="utf-8")
    assert load_yaml_strict(path) == {"a": 1, "b": "two"}


def test_load_config_minimal_succeeds(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    config = load_config(config_dir, local_path)
    assert config.policies["claude_auto_memory"].authority_ceiling.value == "auto-memory"
    assert config.local.wake.stale_seconds == 60


def test_policy_missing_required_field_raises(tmp_path):
    policy = _minimal_policy()
    del policy["max_file_bytes"]
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_policy_invalid_enum_value_raises(tmp_path):
    policy = _minimal_policy(authority_ceiling="super-admin")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_unknown_top_level_kind_in_source_policies_raises(tmp_path):
    # Wave 2 item 4 / F6 gap: a top-level block in source-policies.yaml keyed by a kind
    # name NOT in KNOWN_KINDS (a typo, e.g. "bogus_kind") used to load silently into
    # config.policies with no check at all — _parse_policies() only validated the FIELDS
    # inside each block, never the kind name itself.
    policy = _minimal_policy()
    config_dir, local_path = _write_config(tmp_path, policies={"bogus_kind": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_authority_exceeding_ceiling_raises(tmp_path):
    policy = _minimal_policy(authority_ceiling="artifact", default_authority="approved")
    config_dir, local_path = _write_config(tmp_path, policies={"superpowers_docs": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_policy_violating_invariant_raises(tmp_path):
    policy = _minimal_policy(default_policy="auto-body")  # auto-body requires authority=approved
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_project_aliases_duplicate_key_raises(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    overrides_text = (
        "documents: {}\n"
        "project_aliases:\n"
        "  claude_project_slug:\n"
        '    "-Users-x-asurada": asurada\n'
        '    "-Users-x-asurada": asurada-dup\n'
    )
    (config_dir / "metadata-overrides.yaml").write_text(overrides_text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_unknown_source_root_id_raises(tmp_path):
    overrides = {
        "documents": {"nonexistent-root": {"some/file.md": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_authority_exceeding_ceiling_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"authority": "approved"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_scope_to_global_on_project_kind_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"scope": "global"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_retrieval_policy_violating_invariant_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"slug/memory/a.md": {"retrieval_policy": "auto-body"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_approved_memory_root_without_canonical_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "approved", "kind": "approved_memory", "path": "/tmp/approved", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_multiple_canonical_approved_memory_roots_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[
            {"source_root_id": "approved-a", "kind": "approved_memory", "path": "/tmp/a", "canonical": True, "required": True},
            {"source_root_id": "approved-b", "kind": "approved_memory", "path": "/tmp/b", "canonical": True, "required": True},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_single_canonical_approved_memory_root_succeeds(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "approved", "kind": "approved_memory", "path": "/tmp/approved", "canonical": True, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"approved_memory": _approved_policy()}, local=local)
    config = load_config(config_dir, local_path)
    assert config.local.roots[0].canonical is True


def test_scan_root_follow_symlinks_true_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_stale_seconds_equal_to_sum_is_rejected(tmp_path):
    local = _minimal_local(
        tmp_path,
        wake={"spawn_timeout_seconds": 5, "lock_wait_seconds": 10, "safety_margin_seconds": 30, "stale_seconds": 45},
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_stale_seconds_one_above_sum_is_accepted(tmp_path):
    local = _minimal_local(
        tmp_path,
        wake={"spawn_timeout_seconds": 5, "lock_wait_seconds": 10, "safety_margin_seconds": 30, "stale_seconds": 46},
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    config = load_config(config_dir, local_path)
    assert config.local.wake.stale_seconds == 46


def test_default_wake_settings_satisfy_stale_seconds_minimum(tmp_path):
    config_dir, local_path = _write_config(tmp_path)
    config = load_config(config_dir, local_path)
    w = config.local.wake
    assert w.stale_seconds > w.spawn_timeout_seconds + w.lock_wait_seconds + w.safety_margin_seconds


def test_include_globs_bare_string_raises(tmp_path):
    # YAML "*.md" is a string; tuple("*.md") would silently iterate its characters
    # instead of erroring, which is exactly the bug this check exists to catch.
    policy = _minimal_policy(include_globs="*.md")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_exclude_globs_bare_string_raises(tmp_path):
    policy = _minimal_policy(exclude_globs="*.md")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_chunked_string_false_raises(tmp_path):
    # bool("false") is True in Python; a YAML string must not be silently accepted.
    policy = _minimal_policy(chunked="false")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_canonical_string_false_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": "false", "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_follow_symlinks_string_false_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": "false"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_max_depth_negative_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": -1, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_max_depth_above_32_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 33, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_exclude_dirs_bare_string_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": "node_modules", "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_max_file_bytes_zero_raises(tmp_path):
    policy = _minimal_policy(max_file_bytes=0)
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_wake_value_zero_raises(tmp_path):
    local = _minimal_local(tmp_path, wake={"lock_wait_seconds": 0})
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_default_policy_validated_against_default_authority_not_ceiling(tmp_path):
    # ceiling=approved would itself allow auto-body, but default_authority=artifact means
    # documents of this kind default to artifact authority, which auto-body does not allow.
    policy = _minimal_policy(authority_ceiling="approved", default_authority="artifact", default_policy="auto-body")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_duplicate_source_root_id_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[
            {"source_root_id": "dup", "kind": "claude_auto_memory", "path": "/tmp/a", "canonical": False, "required": True},
            {"source_root_id": "dup", "kind": "claude_auto_memory", "path": "/tmp/b", "canonical": False, "required": True},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_duplicate_scan_root_id_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[
            {"scan_root_id": "dup", "path": str(tmp_path / "a"), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
            {"scan_root_id": "dup", "path": str(tmp_path / "b"), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_sources_unknown_scan_root_id_raises(tmp_path):
    local = _minimal_local(tmp_path, discovered_sources=[{"kind": "superpowers_docs", "scan_root_id": "does-not-exist"}])
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_duplicate_discovered_source_same_kind_and_scan_root_id_raises(tmp_path):
    # F3: a duplicate (kind, scan_root_id) pair in discovered_sources[] would otherwise
    # just discover and inventory the same repos twice under the identical entry — a
    # config mistake, not a legitimate "scan it from two angles" case (that's two distinct
    # scan_root_ids, which dedupe by common_dir at inventory time instead).
    policy = _minimal_policy(authority_ceiling="artifact", default_authority="artifact", default_scope="project", default_policy="manual-only")
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[
            {"kind": "superpowers_docs", "scan_root_id": "pg"},
            {"kind": "superpowers_docs", "scan_root_id": "pg"},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"superpowers_docs": policy}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_static_source_root_id_containing_colon_raises(tmp_path):
    # F3: generated discovered-repo source_root_ids are always "<kind>:<tag>:<payload>" — a
    # static roots[].source_root_id containing ":" could collide with one of those, so it
    # is rejected outright rather than risking a silent collision later.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "approved_memory:weird", "kind": "claude_auto_memory", "path": str(tmp_path / "a"), "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_static_root_path_as_filesystem_root_raises(tmp_path):
    # Defect: PathNormalizer's boundary regex requires the matched prefix to be followed
    # by "/" or end-of-string -- a prefix of "/" can therefore never usefully match any
    # real absolute path (the character right after it is almost never another "/"), so
    # scanning the entire filesystem as a source root would silently produce a normalizer
    # token that never fires. Reject it at config load time instead.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "whole-disk", "kind": "claude_auto_memory", "path": "/", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_path_as_filesystem_root_raises(tmp_path):
    # Same rule as test_static_root_path_as_filesystem_root_raises, for scan_roots.
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "whole-disk", "path": "/", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_relative_path_absolute_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"/etc/passwd": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_override_relative_path_with_dot_dot_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"../../etc/passwd": {"authority": "artifact"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_sources_kind_policy_with_prefix_less_include_glob_raises(tmp_path):
    # Wave 2 item 2: a discovered-source kind's policy include_glob with no non-empty
    # literal directory prefix (e.g. "*.md", "**/*.md") would force the bounded walk to
    # fall back to walking the whole checkout (including .git/) — that must fail loudly at
    # config load time instead. Shipped discovered policies (superpowers_docs,
    # remember_notes) all have prefixes; this exercises a future/misconfigured one.
    policy = _minimal_policy(
        authority_ceiling="artifact", default_authority="artifact", default_scope="project",
        default_policy="manual-only", include_globs=["*.md"],
    )
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": "superpowers_docs", "scan_root_id": "pg"}],
    )
    config_dir, local_path = _write_config(tmp_path, policies={"superpowers_docs": policy}, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def _discovered_superpowers_local(tmp_path):
    return _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": "superpowers_docs", "scan_root_id": "pg"}],
    )


def _artifact_policy(**overrides):
    return _minimal_policy(
        authority_ceiling="artifact", default_authority="artifact", default_scope="project",
        default_policy="manual-only", **overrides,
    )


@pytest.mark.parametrize(
    "glob_field, pattern",
    [
        ("include_globs", "../outside/*.md"),
        ("include_globs", "./docs/*.md"),
        ("include_globs", "docs//x/*.md"),
        ("include_globs", "docs/superpowers/../../outside/*.md"),
        ("include_globs", "docs/./plans/*.md"),
        ("include_globs", "/abs/docs/*.md"),
        ("include_globs", "docs/plans/"),
        ("include_globs", ""),
        ("include_globs", "docs/pla\x00ns/*.md"),
        ("exclude_globs", "../outside/*.md"),
        ("exclude_globs", "docs//x.md"),
    ],
)
def test_non_canonical_glob_in_a_discovered_kind_policy_raises_located_error(tmp_path, glob_field, pattern):
    # Wave 4 W3: _has_non_empty_literal_prefix() only checked that the FIRST segment was
    # not a wildcard, so "../outside/*.md" loaded and the fd walker then opened ".." and
    # enumerated the checkout's sibling directory. Every include/exclude glob must be a
    # canonical relative POSIX pattern: no absolute path, no empty segment, no "." or ".."
    # segment, no NUL.
    fields = {"include_globs": ["docs/superpowers/plans/*.md"], "exclude_globs": []}
    fields[glob_field] = [pattern] if glob_field == "exclude_globs" else ["docs/superpowers/plans/*.md", pattern]
    config_dir, local_path = _write_config(
        tmp_path, policies={"superpowers_docs": _artifact_policy(**fields)}, local=_discovered_superpowers_local(tmp_path),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "superpowers_docs" in str(excinfo.value)
    assert glob_field in str(excinfo.value)


def test_non_canonical_glob_in_a_static_kind_policy_raises(tmp_path):
    # Same rule for every source kind, not only the discovered ones.
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": _minimal_policy(include_globs=["../*.md"])})
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "claude_auto_memory.include_globs" in str(excinfo.value)


def test_discovered_sources_kind_policy_with_no_include_globs_raises(tmp_path):
    # Wave 4 self-audit (same class as W3): an EMPTY include_globs list passed the
    # prefix-less check vacuously, and the bounded walk then fell back to the "" prefix --
    # the whole checkout, .git/ included -- with no include filter at all.
    config_dir, local_path = _write_config(
        tmp_path, policies={"superpowers_docs": _artifact_policy(include_globs=[])}, local=_discovered_superpowers_local(tmp_path),
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "superpowers_docs" in str(excinfo.value)


@pytest.mark.parametrize("relative_path", ["./a.md", "a//b.md", "a/./b.md", "a.md/", ""])
def test_documents_override_with_non_canonical_relative_path_raises(tmp_path, relative_path):
    # Wave 4 self-audit (same class as W3): an override keyed by a non-canonical
    # relative_path ("./a.md") loaded fine but could never match the canonical
    # relative_path enumeration produces ("a.md"), so the override silently did nothing.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": str(tmp_path / "m"), "canonical": False, "required": False}],
    )
    overrides = {
        "documents": {"auto-mem": {relative_path: {"retrieval_policy": "excluded"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


@pytest.mark.parametrize("bad_name", ["node_modules/x", "", ".", "..", "/abs", "a\x00b"])
def test_scan_root_exclude_dirs_entry_that_is_not_a_single_directory_name_raises(tmp_path, bad_name):
    # Wave 4 self-audit: exclude_dirs entries are compared against one directory entry's
    # NAME during discovery and slug indexing, so "node_modules/x" (or "", ".", "..") can
    # never match anything -- a silently ineffective exclusion. Reject at load.
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [bad_name], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "exclude_dirs" in str(excinfo.value)


def test_discovered_sources_unknown_kind_raises(tmp_path):
    # Must fail at load time, not three calls later with a bare KeyError out of
    # run_inventory()'s ADAPTERS[kind]/config.policies[kind] lookups.
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": "unknown_kind", "scan_root_id": "pg"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_relative_path_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "relative/path", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_relative_path_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": "relative/path", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_state_dir_relative_path_raises(tmp_path):
    local = _minimal_local(tmp_path, state_dir="relative/state")
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_db_path_relative_path_raises(tmp_path):
    local = _minimal_local(tmp_path, db_path="relative/index.db")
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_claude_project_slug_aliases_bare_string_raises(tmp_path):
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": "not-a-mapping"}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "repo-local:bad",
        "repo-local:ABCDEF0123456789",
        "git-error:0123456789abcdef",
        "dir:",
    ],
    ids=["empty", "repo-local-bad-hex", "repo-local-uppercase-hex", "git-error-tag", "dir-empty-payload"],
)
def test_claude_project_slug_alias_value_rejects_invalid_forms(tmp_path, value):
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {"some-slug": value}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "project_aliases.claude_project_slug[some-slug]" in str(excinfo.value)


@pytest.mark.parametrize(
    "value",
    ["repo-local:0123456789abcdef", "dir:0123456789abcdef", "asurada"],
    ids=["canonical-repo-local", "canonical-dir", "custom-untagged-name"],
)
def test_claude_project_slug_alias_value_accepts_valid_forms(tmp_path, value):
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {"some-slug": value}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    config = load_config(config_dir, local_path)
    assert config.overrides.claude_slug_aliases["some-slug"] == value


def test_documents_override_rejects_generated_discovered_source_root_id(tmp_path):
    # B: a documents override must name a STATIC root declared in roots[] -- a generated
    # "{kind}:repo:{identity}" id (discovery.repo_source_root_id()'s format) is never one of
    # those, so this must hit the existing "unknown source_root_id" ConfigError.
    overrides = {
        "documents": {
            "superpowers_docs:repo:repo-local:0123456789abcdef": {"a.md": {"authority": "approved"}}
        },
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "unknown source_root_id" in str(excinfo.value)


@pytest.mark.parametrize("value", [{}, {"repo-local:0123456789abcdef": "acme"}, "not-a-mapping"])
def test_project_aliases_repo_identity_namespace_no_longer_exists(tmp_path, value):
    # Spec v3.3: repo identity is local and never aliased, so project_aliases accepts only
    # claude_project_slug; a leftover repo_identity block is an unknown key, not ignored.
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}, "repo_identity": value}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config_dir, local_path)
    assert "repo_identity" in str(excinfo.value)


def test_status_map_bare_string_raises(tmp_path):
    policy = _minimal_policy(status_map="not-a-mapping")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_namespace_bare_string_raises(tmp_path):
    overrides = {"documents": "not-a-mapping", "project_aliases": {"claude_project_slug": {}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_entry_value_bare_string_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"a.md": "not-a-mapping"}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_status_map_empty_string_falsey_wrong_type_raises(tmp_path):
    # "" is falsey, same as the {} default — a naive `value or {}` would silently treat it
    # as "not provided" instead of validating its actual (wrong) type.
    policy = _minimal_policy(status_map="")
    config_dir, local_path = _write_config(tmp_path, policies={"claude_auto_memory": policy})
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_empty_list_falsey_wrong_type_raises(tmp_path):
    overrides = {"documents": [], "project_aliases": {"claude_project_slug": {}}}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_project_aliases_empty_list_falsey_wrong_type_raises(tmp_path):
    overrides = {"documents": {}, "project_aliases": []}
    config_dir, local_path = _write_config(tmp_path, overrides=overrides)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_source_policies_top_level_list_raises(tmp_path):
    config_dir, local_path = _write_config(tmp_path, policies=["not", "a", "mapping"])
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_roots_top_level_mapping_raises(tmp_path):
    local = _minimal_local(tmp_path, roots={"not": "a-list"})
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_roots_entry_bare_string_raises(tmp_path):
    local = _minimal_local(tmp_path, roots=["just-a-string"])
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_source_root_id_numeric_raises(tmp_path):
    # Previously ACCEPTED: `entry["source_root_id"]` was used as-is with no type check, so
    # a YAML integer flowed straight into SourceRoot.source_root_id (typed as str).
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": 123, "kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_scan_root_id_numeric_raises(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": 123, "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_missing_source_root_id_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"kind": "claude_auto_memory", "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_scan_root_missing_scan_root_id_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_missing_state_dir_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(tmp_path)
    del local["state_dir"]
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_missing_db_path_raises_config_error_not_bare_keyerror(tmp_path):
    local = _minimal_local(tmp_path)
    del local["db_path"]
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_root_kind_unhashable_list_raises_config_error_not_bare_typeerror(tmp_path):
    # Previously: `kind not in KNOWN_KINDS` with kind=[] raised a bare
    # `TypeError: unhashable type: 'list'` (membership-testing a list against a frozenset),
    # instead of a ConfigError naming the field.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "r", "kind": [], "path": "/tmp/x", "canonical": False, "required": True}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_discovered_source_kind_unhashable_list_raises_config_error_not_bare_typeerror(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": [], "scan_root_id": "pg"}],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_config_error_message_includes_filename_and_indexed_location(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[
            {"scan_root_id": "a", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
            {"scan_root_id": "b", "path": "relative/path", "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False},
        ],
    )
    config_dir, local_path = _write_config(tmp_path, local=local)
    with pytest.raises(ConfigError) as exc_info:
        load_config(config_dir, local_path)
    message = str(exc_info.value)
    assert "sources.local.yaml" in message
    assert "scan_roots[1]" in message
    assert "path" in message


# --- F6: strict loader must reject unknown keys everywhere, not just duplicate keys ---

def test_documents_override_typo_key_raises_instead_of_loading_as_all_none(tmp_path):
    # Sandbox-confirmed bug this fixes: "retreival_policy: excluded" (typo'd "retrieval")
    # used to silently load as an all-None override — the document the user meant to
    # exclude stayed on the kind's default policy instead of raising loudly.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": str(tmp_path / "x"), "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"a.md": {"retreival_policy": "excluded"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def test_documents_override_entry_with_no_fields_raises(tmp_path):
    # An override entry with every field absent is a no-op that looks like configuration —
    # reject it instead of silently loading an all-None DocumentOverride.
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": str(tmp_path / "x"), "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"a.md": {}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    config_dir, local_path = _write_config(tmp_path, overrides=overrides, local=local)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)


def _case_policy_top_level_unknown_key(tmp_path):
    policy = _minimal_policy(bogus_key="x")
    return {"policies": {"claude_auto_memory": policy}}


def _case_status_map_entry_unknown_key(tmp_path):
    policy = _minimal_policy(status_map={"approved": {"review_state": "approved", "bogus_key": "x"}})
    return {"policies": {"claude_auto_memory": policy}}


def _case_metadata_overrides_top_level_unknown_key(tmp_path):
    overrides = {
        "documents": {}, "project_aliases": {"claude_project_slug": {}},
        "bogus_key": "x",
    }
    return {"overrides": overrides}


def _case_documents_entry_unknown_key(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{"source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": str(tmp_path / "x"), "canonical": False, "required": True}],
    )
    overrides = {
        "documents": {"auto-mem": {"a.md": {"authority": "artifact", "bogus_key": "x"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    return {"overrides": overrides, "local": local}


def _case_project_aliases_top_level_unknown_key(tmp_path):
    overrides = {
        "documents": {},
        "project_aliases": {"claude_project_slug": {}, "bogus_key": {}},
    }
    return {"overrides": overrides}


def _case_roots_entry_unknown_key(tmp_path):
    local = _minimal_local(
        tmp_path,
        roots=[{
            "source_root_id": "auto-mem", "kind": "claude_auto_memory", "path": str(tmp_path / "x"),
            "canonical": False, "required": True, "bogus_key": "x",
        }],
    )
    return {"local": local}


def _case_scan_roots_entry_unknown_key(tmp_path):
    local = _minimal_local(
        tmp_path,
        scan_roots=[{
            "scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [],
            "follow_symlinks": False, "bogus_key": "x",
        }],
    )
    return {"local": local}


def _case_discovered_sources_entry_unknown_key(tmp_path):
    policy = _minimal_policy(authority_ceiling="artifact", default_authority="artifact", default_scope="project", default_policy="manual-only")
    local = _minimal_local(
        tmp_path,
        scan_roots=[{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}],
        discovered_sources=[{"kind": "superpowers_docs", "scan_root_id": "pg", "bogus_key": "x"}],
    )
    return {"policies": {"superpowers_docs": policy}, "local": local}


def _case_wake_unknown_key(tmp_path):
    local = _minimal_local(tmp_path, wake={"lock_wait_seconds": 10, "bogus_key": "x"})
    return {"local": local}


def _case_local_top_level_unknown_key(tmp_path):
    local = _minimal_local(tmp_path, bogus_key="x")
    return {"local": local}


_UNKNOWN_KEY_CASES = {
    "policy_top_level": _case_policy_top_level_unknown_key,
    "status_map_entry": _case_status_map_entry_unknown_key,
    "metadata_overrides_top_level": _case_metadata_overrides_top_level_unknown_key,
    "documents_entry": _case_documents_entry_unknown_key,
    "project_aliases_top_level": _case_project_aliases_top_level_unknown_key,
    "roots_entry": _case_roots_entry_unknown_key,
    "scan_roots_entry": _case_scan_roots_entry_unknown_key,
    "discovered_sources_entry": _case_discovered_sources_entry_unknown_key,
    "wake": _case_wake_unknown_key,
    "local_top_level": _case_local_top_level_unknown_key,
}


@pytest.mark.parametrize("case_name", sorted(_UNKNOWN_KEY_CASES))
def test_unknown_key_in_each_mapping_kind_raises(tmp_path, case_name):
    kwargs = _UNKNOWN_KEY_CASES[case_name](tmp_path)
    config_dir, local_path = _write_config(tmp_path, **kwargs)
    with pytest.raises(ConfigError):
        load_config(config_dir, local_path)
