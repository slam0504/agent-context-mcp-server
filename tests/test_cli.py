import json
from pathlib import Path

import yaml

from agent_context.cli import main


def _write_minimal_project_config(tmp_path):
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    approved_dir = tmp_path / "approved"
    approved_dir.mkdir()
    (approved_dir / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")

    local = {
        "roots": [{"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved_dir), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    return config_dir, local_path


def test_main_without_command_prints_help_and_returns_zero(capsys):
    assert main([]) == 0
    captured = capsys.readouterr()
    assert "usage" in captured.out.lower()


def test_cli_inventory_writes_json_output_file(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.json"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 0
    data = json.loads(output_path.read_text(encoding="utf-8"))
    assert data["sources"][0]["file_count"] == 1


def test_cli_inventory_writes_markdown_output_file(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.md"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "markdown", "--output", str(output_path),
    ])

    assert exit_code == 0
    text = output_path.read_text(encoding="utf-8")
    assert "approved-memory" in text


def test_cli_inventory_returns_nonzero_on_enumeration_error(tmp_path):
    config_dir, local_path = _write_minimal_project_config(tmp_path)
    local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
    local_data["roots"][0]["path"] = str(tmp_path / "does-not-exist")
    local_path.write_text(yaml.safe_dump(local_data), encoding="utf-8")

    exit_code = main(["inventory", "--config-dir", str(config_dir), "--local-config", str(local_path), "--format", "json"])

    assert exit_code == 1


def test_cli_inventory_returns_exit_2_with_stderr_message_for_missing_local_config(tmp_path, capsys):
    # M1: a missing sources.local.yaml is the most common first-run case. Sandbox-confirmed
    # bug this fixes: it used to end in a raw FileNotFoundError traceback. ConfigError must
    # be caught by the CLI, printed as one line to stderr, and return exit code 2 — distinct
    # from exit 1 (enumeration errors) so scripts can tell "bad config" apart from
    # "config loaded but some source failed".
    config_dir, _ = _write_minimal_project_config(tmp_path)
    missing_local = tmp_path / "does-not-exist.yaml"

    exit_code = main(["inventory", "--config-dir", str(config_dir), "--local-config", str(missing_local)])

    assert exit_code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "does-not-exist.yaml" in captured.err
    assert "Traceback" not in captured.err


def test_cli_inventory_nested_permission_error_fails_only_that_source(tmp_path, monkeypatch):
    # Full end-to-end regression for spec 3.8's "來源列舉錯誤只讓該 source 失敗，其他 source
    # 照常處理": a nested PermissionError under ONE root must fail only that root's source,
    # while a second clean root still completes normally, and the CLI exits non-zero overall.
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    blocked_root = tmp_path / "blocked_root"
    blocked_dir = blocked_root / "blocked"
    blocked_dir.mkdir(parents=True)
    (blocked_dir / "inner.md").write_text("---\nname: x\n---\nBody.\n", encoding="utf-8")
    clean_root = tmp_path / "clean_root"
    clean_root.mkdir()
    (clean_root / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")

    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == blocked_dir:
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    local = {
        "roots": [
            {"source_root_id": "blocked-root", "kind": "approved_memory", "path": str(blocked_root), "canonical": True, "required": True},
            {"source_root_id": "clean-root", "kind": "approved_memory", "path": str(clean_root), "canonical": False, "required": True},
        ],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    output_path = tmp_path / "out.json"

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 1
    data = json.loads(output_path.read_text(encoding="utf-8"))
    by_id = {src["source_root_id"]: src for src in data["sources"]}
    assert by_id["blocked-root"]["enumeration_error"] is not None
    assert by_id["clean-root"]["enumeration_error"] is None
    assert by_id["clean-root"]["file_count"] == 1


def test_cli_inventory_returns_nonzero_on_slug_index_error_even_with_no_enumeration_error(tmp_path, monkeypatch):
    # slug_index_errors is a report-level failure independent of any single source's
    # enumeration_error (build_slug_index() runs off config.local.scan_roots regardless of
    # roots/discovered_sources) — the CLI must still exit non-zero for it.
    import os

    config_dir, local_path = _write_minimal_project_config(tmp_path)
    local_data = yaml.safe_load(local_path.read_text(encoding="utf-8"))
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    (blocked / "inner").mkdir()
    local_data["scan_roots"] = [{"scan_root_id": "pg", "path": str(tmp_path), "max_depth": 5, "exclude_dirs": [], "follow_symlinks": False}]
    local_path.write_text(yaml.safe_dump(local_data), encoding="utf-8")

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)

    exit_code = main(["inventory", "--config-dir", str(config_dir), "--local-config", str(local_path), "--format", "json"])

    assert exit_code == 1


def test_cli_inventory_duplicate_source_root_id_exits_3_without_writing_a_report(tmp_path, monkeypatch, capsys):
    # Wave 4 W1: a duplicate source_root_id is an internal invariant violation, not a
    # per-source enumeration problem -- the CLI must fail loudly (one stderr line, exit 3,
    # distinct from 1 = "report written, some source failed" and 2 = "bad config") and
    # must not write a report that downstream steps could mistake for a usable result.
    import agent_context.inventory as inventory_module

    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.json"

    def _colliding_run_inventory(config):
        raise inventory_module.DuplicateSourceRootIdError(["superpowers_docs:repo:repo-local:0123456789abcdef"])

    monkeypatch.setattr(inventory_module, "run_inventory", _colliding_run_inventory)

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 3
    assert not output_path.exists()
    captured = capsys.readouterr()
    assert "superpowers_docs:repo:repo-local:0123456789abcdef" in captured.err
    assert "Traceback" not in captured.err


def test_cli_inventory_repo_identity_hash_collision_exits_3_naming_both_locations(tmp_path, monkeypatch, capsys):
    # Spec v3.3: two locations hashing to one repo identity are never merged; the run fails
    # loudly (exit 3, no report written) and names both locations.
    from pathlib import Path

    import agent_context.inventory as inventory_module
    from agent_context.ownership.identity import RepoIdentityCollisionError

    config_dir, local_path = _write_minimal_project_config(tmp_path)
    output_path = tmp_path / "out.json"

    def _colliding_run_inventory(config):
        raise RepoIdentityCollisionError("repo-local:0123456789abcdef", [Path("/r/a/.git"), Path("/r/b/.git")])

    monkeypatch.setattr(inventory_module, "run_inventory", _colliding_run_inventory)

    exit_code = main([
        "inventory", "--config-dir", str(config_dir), "--local-config", str(local_path),
        "--format", "json", "--output", str(output_path),
    ])

    assert exit_code == 3
    assert not output_path.exists()
    err = capsys.readouterr().err
    assert "/r/a/.git" in err and "/r/b/.git" in err


def test_hook_exits_zero_with_empty_stdout_when_the_entry_cannot_be_imported(monkeypatch, capfd):
    import builtins

    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "agent_context.hooks.entry":
            raise ImportError("boom")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)

    assert main(["hook", "user-prompt-submit"]) == 0
    captured = capfd.readouterr()
    assert captured.out == "" and "boom" in captured.err


def test_hook_exits_zero_with_empty_stdout_when_run_hook_raises_before_its_own_guard(monkeypatch, capfd):
    from agent_context.hooks import entry

    def exploding(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(entry, "run_hook", exploding)

    assert main(["hook", "user-prompt-submit"]) == 0
    assert capfd.readouterr().out == ""
