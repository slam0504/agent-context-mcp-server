"""BDD & unit tests for M2: stdlib JSON/TOML MCP config helper (lib/ac_mcp_config.py)."""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
)

HELPER_PATH: Path = REPO_ROOT / "lib" / "ac_mcp_config.py"
FORBIDDEN_TOKENS: tuple[str, ...] = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


def _run_helper(
    *args: str,
    python_bin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke lib/ac_mcp_config.py under -B -I (isolated stdlib mode)."""
    exe = python_bin or sys.executable
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [exe, "-B", "-I", str(HELPER_PATH), *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _fake_runtime_paths(tmp_path: Path) -> dict[str, str]:
    """Return isolated fake absolute paths for ac_python, ac_root, config_dir, and local_config."""
    ac_root = tmp_path / "ac-repo"
    ac_python = tmp_path / "venv" / "bin" / "python"
    ac_config_dir = ac_root / "config"
    ac_local_config = tmp_path / "xdg" / "agent-context" / "sources.local.yaml"
    return {
        "ac_python": str(ac_python),
        "ac_root": str(ac_root),
        "ac_config_dir": str(ac_config_dir),
        "ac_local_config": str(ac_local_config),
        "pythonpath": f"{ac_root}/src",
    }


def _assert_safe_mcp_entry(entry: dict[str, object], paths: dict[str, str]) -> None:
    assert "cwd" not in entry
    assert entry["command"] == paths["ac_python"]
    expected_args = [
        "-B",
        "-m",
        "agent_context.cli",
        "mcp",
        "--config-dir",
        paths["ac_config_dir"],
        "--local-config",
        paths["ac_local_config"],
    ]
    assert entry["args"] == expected_args
    assert entry["env"] == {"PYTHONPATH": paths["pythonpath"]}

    serialized = json.dumps(entry, ensure_ascii=False)
    for token in FORBIDDEN_TOKENS:
        assert token not in serialized, f"forbidden token {token!r} leaked into MCP entry"


def test_ACINS_S02_1_json_apply_preserves_servers_and_is_idempotent(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S02_1",
        "tests.test_installer_mcp_config::test_ACINS_S02_1_json_apply_preserves_servers_and_is_idempotent",
        "fake",
        "isolated tmp_path JSON configs for agy (new file) and claude (pre-existing servers)",
    )
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # 1. AGY: newly created file under missing parent directories (.gemini/config/mcp_config.json)
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    check_absent = _run_helper(
        "--format", "json",
        "--config-path", str(agy_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--check",
    )
    # AC-ASSERT: ACINS_S02_1 missing JSON config reports config-absent without creating files
    assert check_absent.returncode == 0, check_absent.stderr
    assert check_absent.stdout.strip() == "config-absent"
    assert not agy_cfg.exists()

    apply_agy = _run_helper(
        "--format", "json",
        "--config-path", str(agy_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_1 first apply creates JSON with 0600 mode and safe agent-context entry
    assert apply_agy.returncode == 0, apply_agy.stderr
    assert apply_agy.stdout.strip() == "created"
    assert stat.S_IMODE(agy_cfg.stat().st_mode) == 0o600
    agy_data = json.loads(agy_cfg.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(agy_data["mcpServers"]["agent-context"], paths)

    # 2. Claude: existing .claude.json with top-level settings and another MCP server
    claude_cfg = home / ".claude.json"
    original_claude = {
        "theme": "dark",
        "projects": {"/Users/example/demo": {"trusted": True}},
        "mcpServers": {
            "other-server": {
                "command": "/Users/example/bin/other-mcp",
                "args": ["--stdio"],
                "env": {"FOO": "bar"},
            }
        },
    }
    claude_cfg.write_text(json.dumps(original_claude, indent=2) + "\n", encoding="utf-8")
    claude_cfg.chmod(0o644)

    apply_claude_1 = _run_helper(
        "--format", "json",
        "--config-path", str(claude_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
    )
    # AC-ASSERT: ACINS_S02_1 updating existing JSON preserves other servers, top-level keys, and file mode
    assert apply_claude_1.returncode == 0, apply_claude_1.stderr
    assert apply_claude_1.stdout.strip() == "updated"
    assert stat.S_IMODE(claude_cfg.stat().st_mode) == 0o644
    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "dark"
    assert claude_data["projects"] == original_claude["projects"]
    assert claude_data["mcpServers"]["other-server"] == original_claude["mcpServers"]["other-server"]
    _assert_safe_mcp_entry(claude_data["mcpServers"]["agent-context"], paths)

    bytes_after_first = claude_cfg.read_bytes()
    apply_claude_2 = _run_helper(
        "--format", "json",
        "--config-path", str(claude_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_1 second apply is idempotent (unchanged) with identical file bytes
    assert apply_claude_2.returncode == 0, apply_claude_2.stderr
    assert apply_claude_2.stdout.strip() == "unchanged"
    assert claude_cfg.read_bytes() == bytes_after_first


def test_ACINS_S02_2_toml_apply_preserves_tables_comments_and_is_idempotent(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S02_2",
        "tests.test_installer_mcp_config::test_ACINS_S02_2_toml_apply_preserves_tables_comments_and_is_idempotent",
        "fake",
        "isolated tmp_path Codex TOML config with existing sections, comments, and other MCP server",
    )
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # 1. Newly created TOML file gets 0600 permissions
    fresh_toml = home / ".codex-fresh" / "config.toml"
    apply_fresh = _run_helper(
        "--format", "toml",
        "--config-path", str(fresh_toml),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert apply_fresh.returncode == 0, apply_fresh.stderr
    assert apply_fresh.stdout.strip() == "created"
    assert stat.S_IMODE(fresh_toml.stat().st_mode) == 0o600

    # 2. Existing Codex TOML with top-level keys, comments, other tables, and another MCP server
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    initial_toml = (
        "# User Codex settings\n"
        'model = "gpt-5"\n'
        "\n"
        "[features]\n"
        "shell_snapshot = true\n"
        "\n"
        "# Keep this third-party server comment\n"
        "[mcp_servers.other-tool]\n"
        'command = "/Users/example/bin/other-tool"\n'
        'args = ["--serve"]\n'
        "\n"
        "[mcp_servers.other-tool.env]\n"
        'TOKEN = "keep-me"\n'
        "\n"
        "[[profiles]]\n"
        'name = "default"\n'
    )
    codex_cfg.write_text(initial_toml, encoding="utf-8")

    apply_1 = _run_helper(
        "--format", "toml",
        "--config-path", str(codex_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_2 TOML apply registers [mcp_servers.agent-context] while preserving existing content
    assert apply_1.returncode == 0, apply_1.stderr
    assert apply_1.stdout.strip() == "updated"
    updated_text = codex_cfg.read_text(encoding="utf-8")
    assert "# User Codex settings" in updated_text
    assert "# Keep this third-party server comment" in updated_text
    assert "[mcp_servers.agent-context]" in updated_text

    parsed = tomllib.loads(updated_text)
    assert parsed["model"] == "gpt-5"
    assert parsed["features"] == {"shell_snapshot": True}
    assert parsed["profiles"] == [{"name": "default"}]
    assert parsed["mcp_servers"]["other-tool"] == {
        "command": "/Users/example/bin/other-tool",
        "args": ["--serve"],
        "env": {"TOKEN": "keep-me"},
    }
    _assert_safe_mcp_entry(parsed["mcp_servers"]["agent-context"], paths)

    bytes_after_first = codex_cfg.read_bytes()
    apply_2 = _run_helper(
        "--format", "toml",
        "--config-path", str(codex_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_2 repeated TOML apply reports unchanged and preserves exact bytes
    assert apply_2.returncode == 0, apply_2.stderr
    assert apply_2.stdout.strip() == "unchanged"
    assert codex_cfg.read_bytes() == bytes_after_first


def test_ACINS_S02_3_conflict_fail_closed_and_backup_override(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S02_3",
        "tests.test_installer_mcp_config::test_ACINS_S02_3_conflict_fail_closed_and_backup_override",
        "fake",
        "isolated tmp_path conflicting JSON and TOML configs tested without and with --backup",
    )
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # --- JSON conflict ---
    json_cfg = home / ".claude.json"
    json_conflict_text = json.dumps(
        {
            "mcpServers": {
                "other": {"command": "/Users/example/other", "args": []},
                "agent-context": {
                    "command": "/Users/example/old-venv/bin/python",
                    "args": ["-m", "agent_context.cli", "mcp"],
                },
            }
        },
        indent=2,
    ) + "\n"
    json_cfg.write_text(json_conflict_text, encoding="utf-8")
    json_orig_bytes = json_cfg.read_bytes()

    json_check = _run_helper(
        "--format", "json",
        "--config-path", str(json_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--check",
    )
    assert json_check.returncode == 0
    assert json_check.stdout.strip() == "conflict"

    json_no_backup = _run_helper(
        "--format", "json",
        "--config-path", str(json_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_3 JSON conflict without --backup exits 4 with zero writes and no backup
    assert json_no_backup.returncode == 4
    assert json_no_backup.stdout.strip() == "conflict"
    assert json_cfg.read_bytes() == json_orig_bytes
    assert list(home.glob(".claude.json.bak.*")) == []

    json_with_backup = _run_helper(
        "--format", "json",
        "--config-path", str(json_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
        "--backup",
    )
    # AC-ASSERT: ACINS_S02_3 JSON conflict with --backup creates exact backup and atomically updates
    assert json_with_backup.returncode == 0, json_with_backup.stderr
    assert json_with_backup.stdout.strip() == "updated"
    json_backups = list(home.glob(".claude.json.bak.*"))
    assert len(json_backups) == 1
    assert json_backups[0].read_bytes() == json_orig_bytes
    json_updated = json.loads(json_cfg.read_text(encoding="utf-8"))
    assert json_updated["mcpServers"]["other"] == {"command": "/Users/example/other", "args": []}
    _assert_safe_mcp_entry(json_updated["mcpServers"]["agent-context"], paths)

    # --- TOML conflict ---
    toml_cfg = home / ".codex" / "config.toml"
    toml_cfg.parent.mkdir(parents=True, exist_ok=True)
    toml_conflict_text = (
        "# Top comment\n"
        "[mcp_servers.agent-context]\n"
        'command = "/Users/example/old-venv/bin/python"\n'
        'args = ["-m", "agent_context.cli", "mcp"]\n'
        "\n"
        "[mcp_servers.agent-context.extra]\n"
        "obsolete = true\n"
        "\n"
        "# Preserve comment before other server\n"
        "[mcp_servers.other]\n"
        'command = "/Users/example/other"\n'
        "args = []\n"
    )
    toml_cfg.write_text(toml_conflict_text, encoding="utf-8")
    toml_orig_bytes = toml_cfg.read_bytes()

    toml_no_backup = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    # AC-ASSERT: ACINS_S02_3 TOML conflict without --backup exits 4 with zero writes and no backup
    assert toml_no_backup.returncode == 4
    assert toml_no_backup.stdout.strip() == "conflict"
    assert toml_cfg.read_bytes() == toml_orig_bytes
    assert list(toml_cfg.parent.glob("config.toml.bak.*")) == []

    toml_with_backup = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
        "--backup",
    )
    # AC-ASSERT: ACINS_S02_3 TOML conflict with --backup creates exact backup and updates cleanly
    assert toml_with_backup.returncode == 0, toml_with_backup.stderr
    assert toml_with_backup.stdout.strip() == "updated"
    toml_backups = list(toml_cfg.parent.glob("config.toml.bak.*"))
    assert len(toml_backups) == 1
    assert toml_backups[0].read_bytes() == toml_orig_bytes
    toml_updated_text = toml_cfg.read_text(encoding="utf-8")
    assert "# Top comment" in toml_updated_text
    assert "# Preserve comment before other server" in toml_updated_text
    toml_parsed = tomllib.loads(toml_updated_text)
    assert toml_parsed["mcp_servers"]["other"] == {"command": "/Users/example/other", "args": []}
    _assert_safe_mcp_entry(toml_parsed["mcp_servers"]["agent-context"], paths)
    assert "extra" not in toml_parsed["mcp_servers"]["agent-context"]


def test_corrupt_json_and_toml_fail_closed(tmp_path: Path) -> None:
    assert HELPER_PATH.is_file(), f"missing helper: {HELPER_PATH}"
    paths = _fake_runtime_paths(tmp_path)

    bad_json_samples = {
        "syntax.json": "{not valid json\n",
        "array_root.json": '["not", "an", "object"]\n',
        "bad_servers_type.json": '{"mcpServers": "not-an-object"}\n',
    }
    for name, content in bad_json_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            res = _run_helper("--format", "json", "--config-path", str(cfg), *extra, *mode_flags)
            assert res.returncode == 3, f"{name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
            assert "Error:" in res.stderr
            assert cfg.read_bytes() == orig

    bad_toml_samples = {
        "syntax.toml": "[mcp_servers.agent-context\ncommand = 'x'\n",
        "dup_table.toml": "[mcp_servers]\na = 1\n[mcp_servers]\nb = 2\n",
        "bad_servers_type.toml": 'mcp_servers = "not-a-table"\n',
    }
    for name, content in bad_toml_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            res = _run_helper("--format", "toml", "--config-path", str(cfg), *extra, *mode_flags)
            assert res.returncode == 3, f"{name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
            assert "Error:" in res.stderr
            assert cfg.read_bytes() == orig

    # Directory as config_path must fail closed with exit 3
    dir_cfg = tmp_path / "a-dir"
    dir_cfg.mkdir()
    res_dir = _run_helper(
        "--format", "json",
        "--config-path", str(dir_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert res_dir.returncode == 3
    assert "Error:" in res_dir.stderr


def test_unsafe_values_and_forbidden_tokens_exit_3(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    cfg = tmp_path / "mcp.json"
    local_cfg = paths["ac_local_config"]

    unsafe_cases = [
        # Relative paths
        (
            "--config-path", "relative/mcp.json",
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", "venv/bin/python",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", "relative/root",
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", "relative/sources.local.yaml",
        ),
        # Control chars / shell metachars
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", "/Users/example/bad\nroot",
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", "/Users/example/$HOME/root",
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", "/Users/example/`id`/root",
            "--ac-local-config", local_cfg,
        ),
        # System pythons
        (
            "--config-path", str(cfg),
            "--ac-python", "/usr/bin/python",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", "/usr/bin/python3",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", "/usr/bin/python3.13",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", "/bin/python",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", "/bin/python3",
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
        ),
        # Invalid server name
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
            "--server-name", "-bad",
        ),
        (
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", local_cfg,
            "--server-name", "bad name",
        ),
    ]
    for token in FORBIDDEN_TOKENS:
        unsafe_cases.append(
            (
                "--config-path", str(cfg),
                "--ac-python", paths["ac_python"],
                "--ac-root", paths["ac_root"],
                "--ac-local-config", local_cfg,
                "--ac-config-dir", f"/Users/example/{token}/config",
            )
        )

    for case_args in unsafe_cases:
        res = _run_helper("--format", "json", *case_args, "--apply")
        assert res.returncode == 3, f"expected rc=3 for {case_args}, got rc={res.returncode} stderr={res.stderr!r}"
        assert not cfg.exists()


def test_cli_usage_errors_and_mutually_exclusive_modes(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    cfg = tmp_path / "mcp.json"

    help_res = _run_helper("--help")
    assert help_res.returncode == 0
    assert "--remove" in help_res.stdout and "--apply" in help_res.stdout and "--check" in help_res.stdout

    bad_invocations = [
        (),
        (
            "--format", "yaml", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
        ),
        ("--format", "json", "--config-path", str(cfg), "--apply"),  # missing --ac-python/--ac-root/--ac-local-config
        (
            "--format", "json", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--check",
        ),  # missing --ac-local-config
        (
            "--format", "json", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--apply",
        ),  # missing --ac-local-config
        (
            "--format", "json", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--check", "--apply",
        ),
        (
            "--format", "json", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--check", "--remove",
        ),
        (
            "--format", "json", "--config-path", str(cfg),
            "--ac-python", paths["ac_python"], "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--apply", "--remove",
        ),
        ("--format", "json", "--config-path", str(cfg), "--unknown-flag"),
    ]
    for args in bad_invocations:
        res = _run_helper(*args)
        assert res.returncode == 2, f"expected rc=2 for {args}, got rc={res.returncode} stderr={res.stderr!r}"
        assert not cfg.exists()

    # build_expected_entry directly rejects missing/empty ac_local_config
    mod = _load_helper_module()
    with pytest.raises(ValueError):
        mod.build_expected_entry(paths["ac_python"], paths["ac_root"], None, None)
    with pytest.raises(ValueError):
        mod.build_expected_entry(paths["ac_python"], paths["ac_root"], None, "")


def test_remove_preserves_other_servers_and_is_idempotent(tmp_path: Path) -> None:
    # --- JSON --remove (without --ac-python / --ac-root) ---
    missing_json = tmp_path / "missing.json"
    res_missing = _run_helper("--format", "json", "--config-path", str(missing_json), "--remove")
    assert res_missing.returncode == 0
    assert res_missing.stdout.strip() == "absent"
    assert not missing_json.exists()

    json_cfg = tmp_path / "claude.json"
    json_cfg.write_text(
        json.dumps(
            {
                "theme": "light",
                "mcpServers": {
                    "keep-me": {"command": "/Users/example/keep", "args": []},
                    "agent-context": {"command": "/Users/example/ac", "args": ["-B"]},
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    orig_json_bytes = json_cfg.read_bytes()

    # --dry-run does not modify or back up
    res_dry = _run_helper("--format", "json", "--config-path", str(json_cfg), "--remove", "--dry-run", "--backup")
    assert res_dry.returncode == 0
    assert res_dry.stdout.strip() == "removed"
    assert json_cfg.read_bytes() == orig_json_bytes
    assert list(tmp_path.glob("claude.json.bak.*")) == []

    # Real --remove --backup removes only agent-context and keeps backup
    res_rm = _run_helper("--format", "json", "--config-path", str(json_cfg), "--remove", "--backup")
    assert res_rm.returncode == 0, res_rm.stderr
    assert res_rm.stdout.strip() == "removed"
    assert len(list(tmp_path.glob("claude.json.bak.*"))) == 1
    after_rm = json.loads(json_cfg.read_text(encoding="utf-8"))
    assert after_rm == {"theme": "light", "mcpServers": {"keep-me": {"command": "/Users/example/keep", "args": []}}}

    # Repeated --remove is idempotent (absent, zero writes, no second backup)
    bytes_after_rm = json_cfg.read_bytes()
    res_rm2 = _run_helper("--format", "json", "--config-path", str(json_cfg), "--remove", "--backup")
    assert res_rm2.returncode == 0
    assert res_rm2.stdout.strip() == "absent"
    assert json_cfg.read_bytes() == bytes_after_rm
    assert len(list(tmp_path.glob("claude.json.bak.*"))) == 1

    # --- TOML --remove: standard tables + .env + comments preservation ---
    missing_toml = tmp_path / "missing.toml"
    res_missing_t = _run_helper("--format", "toml", "--config-path", str(missing_toml), "--remove")
    assert res_missing_t.returncode == 0
    assert res_missing_t.stdout.strip() == "absent"

    toml_sections = tmp_path / "sections.toml"
    toml_sections.write_text(
        "# Header comment\n"
        'model = "gpt-5"\n'
        "\n"
        "[mcp_servers.agent-context]\n"
        'command = "/Users/example/venv/bin/python"\n'
        'args = ["-B"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        'PYTHONPATH = "/Users/example/repo/src"\n'
        "\n"
        "# Comment for other server\n"
        "[mcp_servers.other]\n"
        'command = "/Users/example/other"\n'
        "args = []\n",
        encoding="utf-8",
    )
    res_ts = _run_helper("--format", "toml", "--config-path", str(toml_sections), "--remove")
    assert res_ts.returncode == 0, res_ts.stderr
    assert res_ts.stdout.strip() == "removed"
    ts_text = toml_sections.read_text(encoding="utf-8")
    assert "# Header comment" in ts_text
    assert "# Comment for other server" in ts_text
    ts_parsed = tomllib.loads(ts_text)
    assert ts_parsed["model"] == "gpt-5"
    assert "agent-context" not in ts_parsed["mcp_servers"]
    assert ts_parsed["mcp_servers"]["other"] == {"command": "/Users/example/other", "args": []}

    # Idempotent second remove
    ts_bytes = toml_sections.read_bytes()
    res_ts2 = _run_helper("--format", "toml", "--config-path", str(toml_sections), "--remove")
    assert res_ts2.returncode == 0
    assert res_ts2.stdout.strip() == "absent"
    assert toml_sections.read_bytes() == ts_bytes

    # --- TOML --remove: inline table forms (first, middle, last, sole) ---
    inline_cases = [
        (
            "inline_first.toml",
            'mcp_servers = { "agent-context" = { command = "/Users/example/ac" }, other = { command = "/Users/example/o" } }\n',
            {"other": {"command": "/Users/example/o"}},
        ),
        (
            "inline_mid.toml",
            'mcp_servers = { a = { command = "/Users/example/a" }, "agent-context" = { command = "/Users/example/ac" }, b = { command = "/Users/example/b" } }\n',
            {"a": {"command": "/Users/example/a"}, "b": {"command": "/Users/example/b"}},
        ),
        (
            "inline_last.toml",
            'mcp_servers = { other = { command = "/Users/example/o" }, "agent-context" = { command = "/Users/example/ac" } }\n',
            {"other": {"command": "/Users/example/o"}},
        ),
        (
            "inline_sole.toml",
            'mcp_servers = { "agent-context" = { command = "/Users/example/ac" } }\n',
            {},
        ),
    ]
    for fname, content, expected_servers in inline_cases:
        f = tmp_path / fname
        f.write_text(content, encoding="utf-8")
        res = _run_helper("--format", "toml", "--config-path", str(f), "--remove")
        assert res.returncode == 0, f"{fname}: rc={res.returncode} stderr={res.stderr!r}"
        assert res.stdout.strip() == "removed"
        parsed = tomllib.loads(f.read_text(encoding="utf-8"))
        assert parsed["mcp_servers"] == expected_servers

    # --- TOML --remove: dotted keys inside [mcp_servers] ---
    dotted_toml = tmp_path / "dotted.toml"
    dotted_toml.write_text(
        "[mcp_servers]\n"
        'other = { command = "/Users/example/o" }\n'
        'agent-context.command = "/Users/example/ac"\n'
        'agent-context.args = ["-B"]\n',
        encoding="utf-8",
    )
    res_dot = _run_helper("--format", "toml", "--config-path", str(dotted_toml), "--remove")
    assert res_dot.returncode == 0, res_dot.stderr
    assert res_dot.stdout.strip() == "removed"
    parsed_dot = tomllib.loads(dotted_toml.read_text(encoding="utf-8"))
    assert parsed_dot["mcp_servers"] == {"other": {"command": "/Users/example/o"}}


def test_check_states_dry_run_and_default_config_dir(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    cfg = tmp_path / "nested" / "mcp.json"

    # Omitting --ac-local-config is rejected with exit 2 and zero writes in both --check and --apply
    for mode_flag in ("--check", "--apply"):
        missing_local = _run_helper(
            "--format", "json",
            "--config-path", str(cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            mode_flag,
        )
        assert missing_local.returncode == 2
        assert "--ac-local-config" in missing_local.stderr
        assert not cfg.parent.exists()

    # --dry-run creates neither parent dir nor file
    dry = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
        "--dry-run",
    )
    assert dry.returncode == 0
    assert dry.stdout.strip() == "created"
    assert not cfg.parent.exists()

    # Apply without --ac-config-dir uses <ac_root>/config and explicitly emits --local-config
    real = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert real.returncode == 0
    assert real.stdout.strip() == "created"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(data["mcpServers"]["agent-context"], paths)

    # --check returns unchanged
    chk = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--check",
    )
    assert chk.returncode == 0
    assert chk.stdout.strip() == "unchanged"


def _probe_python_interpreter(python_bin: str) -> tuple[tuple[int, int, int], bool]:
    """Probe an interpreter under -B -I and return ((major, minor, micro), has_tomllib)."""
    res = subprocess.run(
        [
            python_bin,
            "-B",
            "-I",
            "-c",
            (
                "import importlib.util, sys; "
                "v = sys.version_info; "
                "print(f'{v[0]}.{v[1]}.{v[2]} {importlib.util.find_spec(\"tomllib\") is not None}')"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"failed to probe {python_bin}: {res.stderr!r}"
    ver_str, has_tomllib_str = res.stdout.strip().split()
    parts = tuple(int(p) for p in ver_str.split("."))
    assert len(parts) == 3
    return (parts[0], parts[1], parts[2]), (has_tomllib_str == "True")


def test_stdlib_isolated_python_compatibility(tmp_path: Path) -> None:
    """Verify lib/ac_mcp_config.py runs cleanly under isolated stdlib Python (-B -I) and record version."""
    sys_py = Path("/usr/bin/python3")
    target_py = str(sys_py) if sys_py.is_file() else sys.executable
    py_ver, has_tomllib = _probe_python_interpreter(target_py)
    ver_str = ".".join(str(x) for x in py_ver)
    assert py_ver >= (3, 9, 0), f"expected Python >= 3.9, got {ver_str} ({target_py})"
    assert has_tomllib == (py_ver >= (3, 11, 0)), (
        f"unexpected tomllib availability={has_tomllib} for Python {ver_str} ({target_py})"
    )
    print(f"tested_interpreter={target_py} version={ver_str} has_tomllib={has_tomllib}")

    paths = _fake_runtime_paths(tmp_path)
    toml_cfg = tmp_path / "py_stdlib.toml"
    toml_cfg.write_text(
        "# Stdlib isolated TOML test\n"
        "[mcp_servers.other]\n"
        'command = "/Users/example/other"\n'
        "args = []\n",
        encoding="utf-8",
    )

    r_check = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--check",
        python_bin=target_py,
    )
    assert r_check.returncode == 0, r_check.stderr
    assert r_check.stdout.strip() == "missing"

    r_apply = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
        python_bin=target_py,
    )
    assert r_apply.returncode == 0, r_apply.stderr
    assert r_apply.stdout.strip() == "updated"

    parsed = tomllib.loads(toml_cfg.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(parsed["mcp_servers"]["agent-context"], paths)

    r_idem = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
        python_bin=target_py,
    )
    assert r_idem.returncode == 0
    assert r_idem.stdout.strip() == "unchanged"

    r_rm = _run_helper(
        "--format", "toml",
        "--config-path", str(toml_cfg),
        "--remove",
        python_bin=target_py,
    )
    assert r_rm.returncode == 0, r_rm.stderr
    assert r_rm.stdout.strip() == "removed"
    parsed_after = tomllib.loads(toml_cfg.read_text(encoding="utf-8"))
    assert "agent-context" not in parsed_after["mcp_servers"]
    assert parsed_after["mcp_servers"]["other"] == {"command": "/Users/example/other", "args": []}


def test_symlink_binary_garbage_and_toml_inline_apply(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)

    # 1. Symlink config_path updates target atomically without replacing the symlink
    target = tmp_path / "real-claude.json"
    target.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    link = tmp_path / "link-claude.json"
    link.symlink_to(target)
    res_sym = _run_helper(
        "--format", "json",
        "--config-path", str(link),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert res_sym.returncode == 0, res_sym.stderr
    assert res_sym.stdout.strip() == "updated"
    assert link.is_symlink()
    assert link.resolve() == target.resolve()
    data = json.loads(target.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(data["mcpServers"]["agent-context"], paths)

    # 2. Non-UTF-8 binary garbage fails closed with exit 3 and leaves bytes unchanged
    bin_cfg = tmp_path / "garbage.toml"
    garbage_bytes = b"\xff\xfe\x00\x80not-utf8"
    bin_cfg.write_bytes(garbage_bytes)
    res_bin = _run_helper(
        "--format", "toml",
        "--config-path", str(bin_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert res_bin.returncode == 3
    assert bin_cfg.read_bytes() == garbage_bytes

    # 3. TOML inline mcp_servers table supports apply, idempotency, conflict, and --backup
    inline_cfg = tmp_path / "inline-apply.toml"
    inline_cfg.write_text(
        'mcp_servers = { other = { command = "/Users/example/other", args = [] } }\n',
        encoding="utf-8",
    )
    r1 = _run_helper(
        "--format", "toml",
        "--config-path", str(inline_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout.strip() == "updated"
    parsed_inline = tomllib.loads(inline_cfg.read_text(encoding="utf-8"))
    assert parsed_inline["mcp_servers"]["other"] == {"command": "/Users/example/other", "args": []}
    _assert_safe_mcp_entry(parsed_inline["mcp_servers"]["agent-context"], paths)

    r2 = _run_helper(
        "--format", "toml",
        "--config-path", str(inline_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert r2.returncode == 0
    assert r2.stdout.strip() == "unchanged"


def _load_helper_module():
    spec = importlib.util.spec_from_file_location("ac_mcp_config_test_mod", HELPER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_strict_json_rejects_nan_infinity_and_duplicate_keys(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    invalid_samples = {
        "nan.json": '{"temperature": NaN, "mcpServers": {}}\n',
        "inf.json": '{"limit": Infinity, "mcpServers": {}}\n',
        "neg_inf.json": '{"limit": -Infinity, "mcpServers": {}}\n',
        "dup_top.json": '{"mcpServers":{"keep":{"command":"keep"}},"mcpServers":{}}\n',
        "dup_nested.json": '{"mcpServers":{"keep":{"command":"a","command":"b"}}}\n',
    }
    for name, content in invalid_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            res = _run_helper("--format", "json", "--config-path", str(cfg), *extra, *mode_flags)
            assert res.returncode == 3, f"{name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
            assert "Error:" in res.stderr
            assert cfg.read_bytes() == orig
            assert list(tmp_path.glob(f"{name}.bak.*")) == []


def test_toml_fallback_parser_rejects_invalid_unicode_escapes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()
    monkeypatch.setattr(mod, "tomllib", None)

    bad_unicode_samples = {
        "surrogate_low.toml": 'unrelated = "\\uD800"\n',
        "surrogate_high.toml": 'unrelated = "\\uDFFF"\n',
        "surrogate_big_u.toml": 'unrelated = "\\U0000D800"\n',
        "out_of_range.toml": 'unrelated = "\\U00110000"\n',
    }
    for name, content in bad_unicode_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            argv = ["ac_mcp_config.py", "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags]
            rc = mod.main(argv)
            captured = capsys.readouterr()
            assert rc == 3, f"{name} {mode_flags}: rc={rc} stderr={captured.err!r}"
            assert "invalid Unicode scalar value" in captured.err
            assert cfg.read_bytes() == orig
            assert list(tmp_path.glob(f"{name}.bak.*")) == []

    # Valid Unicode escapes remain accepted in fallback parser
    valid_cfg = tmp_path / "valid_unicode.toml"
    valid_cfg.write_text('unrelated = "\\u4E2D\\U0001F600"\n', encoding="utf-8")
    rc_ok = mod.main(
        [
            "ac_mcp_config.py",
            "--format", "toml",
            "--config-path", str(valid_cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--check",
        ]
    )
    cap_ok = capsys.readouterr()
    assert rc_ok == 0, cap_ok.err
    assert cap_ok.out.strip() == "missing"

    # Also verify via real subprocess under /usr/bin/python3 when it is Python < 3.11 (no tomllib)
    sys_py = Path("/usr/bin/python3")
    if sys_py.is_file():
        ver = subprocess.run(
            [str(sys_py), "-B", "-I", "-c", "import sys; print(sys.version_info < (3, 11))"],
            capture_output=True,
            text=True,
            check=False,
        )
        if ver.returncode == 0 and ver.stdout.strip() == "True":
            for name in ("surrogate_low.toml", "out_of_range.toml"):
                cfg = tmp_path / name
                orig = cfg.read_bytes()
                for mode_flags in (("--check",), ("--apply",), ("--remove",)):
                    extra = (
                        []
                        if "--remove" in mode_flags
                        else [
                            "--ac-python", paths["ac_python"],
                            "--ac-root", paths["ac_root"],
                            "--ac-local-config", paths["ac_local_config"],
                        ]
                    )
                    res = _run_helper(
                        "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags,
                        python_bin=str(sys_py),
                    )
                    assert res.returncode == 3, f"py39 {name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
                    assert "invalid Unicode scalar value" in res.stderr
                    assert cfg.read_bytes() == orig


def test_toml_fallback_parser_enforces_inline_table_and_comment_strictness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()
    monkeypatch.setattr(mod, "tomllib", None)

    invalid_samples = {
        "inline_trailing_comma.toml": "x={a=1,}\n",
        "inline_newline.toml": "x={\na=1\n}\n",
        "comment_del.toml": "x=1 # bad\x7fcomment\n",
        "inline_comment.toml": "x={a=1 # nope\n}\n",
        "inline_empty_newline.toml": "x={\n}\n",
        "explicit_table_reopen_dotted.toml": "[a.b]\nc = 1\n[a]\nb.d = 2\n",
    }
    for name, content in invalid_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            argv = ["ac_mcp_config.py", "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags]
            rc = mod.main(argv)
            captured = capsys.readouterr()
            assert rc == 3, f"{name} {mode_flags}: rc={rc} stderr={captured.err!r}"
            assert "Error:" in captured.err
            assert cfg.read_bytes() == orig
            assert list(tmp_path.glob(f"{name}.bak.*")) == []

    # Valid single-line empty {} and populated inline tables remain accepted without tomllib
    valid_inline_cfg = tmp_path / "valid_inline.toml"
    valid_inline_cfg.write_text(
        'empty = {}\n'
        'empty_ws = { \t }\n'
        'single = { a = 1, b = "ok" }\n'
        'mcp_servers = {}\n',
        encoding="utf-8",
    )
    rc_chk = mod.main(
        [
            "ac_mcp_config.py",
            "--format", "toml",
            "--config-path", str(valid_inline_cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--check",
        ]
    )
    cap_chk = capsys.readouterr()
    assert rc_chk == 0, cap_chk.err
    assert cap_chk.out.strip() == "missing"

    rc_apply = mod.main(
        [
            "ac_mcp_config.py",
            "--format", "toml",
            "--config-path", str(valid_inline_cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--apply",
        ]
    )
    cap_apply = capsys.readouterr()
    assert rc_apply == 0, cap_apply.err
    assert cap_apply.out.strip() == "updated"
    parsed_valid = tomllib.loads(valid_inline_cfg.read_text(encoding="utf-8"))
    assert parsed_valid["empty"] == {}
    assert parsed_valid["empty_ws"] == {}
    assert parsed_valid["single"] == {"a": 1, "b": "ok"}
    _assert_safe_mcp_entry(parsed_valid["mcp_servers"]["agent-context"], paths)

    # Also verify via real subprocess under /usr/bin/python3 when it is Python < 3.11 (no tomllib)
    sys_py = Path("/usr/bin/python3")
    if sys_py.is_file():
        ver = subprocess.run(
            [str(sys_py), "-B", "-I", "-c", "import sys; print(sys.version_info < (3, 11))"],
            capture_output=True,
            text=True,
            check=False,
        )
        if ver.returncode == 0 and ver.stdout.strip() == "True":
            for name in ("inline_trailing_comma.toml", "inline_newline.toml", "comment_del.toml"):
                cfg = tmp_path / name
                orig = cfg.read_bytes()
                for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
                    extra = (
                        []
                        if "--remove" in mode_flags
                        else [
                            "--ac-python", paths["ac_python"],
                            "--ac-root", paths["ac_root"],
                            "--ac-local-config", paths["ac_local_config"],
                        ]
                    )
                    res = _run_helper(
                        "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags,
                        python_bin=str(sys_py),
                    )
                    assert res.returncode == 3, f"py39 {name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
                    assert "Error:" in res.stderr
                    assert cfg.read_bytes() == orig


def test_toml_fallback_parser_enforces_ascii_lexical_strictness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()
    monkeypatch.setattr(mod, "tomllib", None)

    invalid_samples = {
        "fullwidth_date.toml": "x=２０２４-０１-０１\n",
        "fullwidth_time.toml": "x = １２:００:００\n",
        "fullwidth_datetime.toml": "x = ２０２４-０１-０１T１２:００:００Z\n",
        "fullwidth_datetime_space.toml": "x = ２０２４-０１-０１ １２:００:００\n",
        "ascii_date_fullwidth_time.toml": "x = 2024-01-01 １２:００:００\n",
        "arabic_indic_date.toml": "x = ٢٠٢٤-٠١-٠١\n",
        "fullwidth_int.toml": "x = １２３\n",
        "fullwidth_float.toml": "x = １.５\n",
        "fullwidth_bare_key.toml": "ｋｅｙ = 1\n",
        "unicode_bare_key.toml": "café = 1\n",
        "second_60_datetime.toml": "x = 2024-01-01T23:59:60Z\n",
        "second_60_time.toml": "x = 23:59:60\n",
        "bare_cr_only.toml": "\r",
        "nbsp_only.toml": "\u00a0",
    }
    for name, content in invalid_samples.items():
        cfg = tmp_path / name
        cfg.write_text(content, encoding="utf-8")
        orig = cfg.read_bytes()
        for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            argv = ["ac_mcp_config.py", "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags]
            rc = mod.main(argv)
            captured = capsys.readouterr()
            assert rc == 3, f"{name} {mode_flags}: rc={rc} stderr={captured.err!r}"
            assert "Error:" in captured.err
            assert cfg.read_bytes() == orig
            assert list(tmp_path.glob(f"{name}.bak.*")) == []

    # Valid ASCII dates/times/datetimes/numbers remain accepted without tomllib
    valid_cfg = tmp_path / "valid_ascii_lexical.toml"
    valid_cfg.write_text(
        "d = 2024-02-29\n"
        "dt_z = 2024-01-01T12:00:00Z\n"
        "dt_sp = 2024-01-01 12:00:00+08:00\n"
        "tm = 07:32:00.123456\n"
        "num = 1_000\n"
        "hx = 0xdead_beef\n"
        "fl = +inf\n"
        "nn = -nan\n",
        encoding="utf-8",
    )
    rc_ok = mod.main(
        [
            "ac_mcp_config.py",
            "--format", "toml",
            "--config-path", str(valid_cfg),
            "--ac-python", paths["ac_python"],
            "--ac-root", paths["ac_root"],
            "--ac-local-config", paths["ac_local_config"],
            "--check",
        ]
    )
    cap_ok = capsys.readouterr()
    assert rc_ok == 0, cap_ok.err
    assert cap_ok.out.strip() == "missing"

    # Differential parity check against stdlib tomllib.loads on tricky TOML 1.0 lexical/structural cases
    differential_cases = [
        "x=２０２４-０１-０１\n",
        "x=１２:００:００\n",
        "x=２０２４-０１-０１T１２:００:００Z\n",
        "x=２０２４-０１-０１ １２:００:００\n",
        "x=2024-01-01 １２:００:００\n",
        "x=2024-01-01T12:00:00.５\n",
        "x=2024-01-01T12:00:00+０８:００\n",
        "x=٢٠٢٤-٠١-٠١\n",
        "x=１２３\n",
        "x=１.５\n",
        "ｋｅｙ=1\n",
        "abcé=1\n",
        "x=2024-01-01T12:00:00Z\n",
        "x=2024-01-01 12:00:00\n",
        "x=2024-01-01T25:00:00\n",
        "x=2024-01-01T23:59:60Z\n",
        "x=23:59:60\n",
        "x=2023-02-29\n",
        "x=2024-02-29\n",
        "x=0000-01-01\n",
        "x=2024-01-01T12:00:00+24:00\n",
        "x=2024-01-01T12:00\n",
        "x=12:00:00Z\n",
        "x=01\n",
        "x=1_\n",
        "x=_1\n",
        "x=1._0\n",
        "x=1_.0\n",
        "x=0x_1\n",
        "x=+0x1\n",
        "x=1e_1\n",
        "x=1e01\n",
        "x=inf\n",
        "x=+nan\n",
        "x=nan\n",
        "x=Inf\n",
        "a = '\x7f'\n",
        'a = "\x7f"\n',
        'a = """\x7f"""\n',
        "a = '''\x7f'''\n",
        'a = "\\uD800"\n',
        'a = "\\u００４１"\n',
        'a = """hello""""\n',
        'a = """hello"""""\n',
        'a = """hello""""""\n',
        "a = '''hello''''''\n",
        'a = """\\\n  ok"""\n',
        'a = """\\  no_nl"""\n',
        "x={a=1,}\n",
        "x={\na=1\n}\n",
        "x={a=[\n1,\n2,\n]}\n",
        "[a.b]\nc=1\n[a]\nb.d=2\n",
        "[a.b.c]\nx=1\n[a]\nb.y=2\n",
        "a.b=1\n[a]\nc=2\n",
        "a={b=1}\n[a.c]\nd=2\n",
        "\r",
        "\x0c",
        "\u00a0",
    ]
    for sample in differential_cases:
        try:
            tomllib.loads(sample)
            expected_ok = True
        except Exception:
            expected_ok = False
        try:
            mod._TomlParser(sample).parse()
            actual_ok = True
        except mod.ConfigParseError:
            actual_ok = False
        assert actual_ok == expected_ok, f"tomllib parity mismatch on {sample!r}: expected={expected_ok}, actual={actual_ok}"

    # Verify via real subprocess under /usr/bin/python3 when it lacks tomllib (e.g. macOS Python 3.9.6)
    sys_py = Path("/usr/bin/python3")
    if sys_py.is_file():
        _, has_tomllib = _probe_python_interpreter(str(sys_py))
        if not has_tomllib:
            py39_samples = (
                "fullwidth_date.toml",
                "fullwidth_time.toml",
                "fullwidth_datetime.toml",
                "fullwidth_int.toml",
                "fullwidth_float.toml",
                "fullwidth_bare_key.toml",
            )
            for name in py39_samples:
                cfg = tmp_path / name
                orig = cfg.read_bytes()
                for mode_flags in (("--check",), ("--apply",), ("--apply", "--backup"), ("--remove",)):
                    extra = (
                        []
                        if "--remove" in mode_flags
                        else [
                            "--ac-python", paths["ac_python"],
                            "--ac-root", paths["ac_root"],
                            "--ac-local-config", paths["ac_local_config"],
                        ]
                    )
                    res = _run_helper(
                        "--format", "toml", "--config-path", str(cfg), *extra, *mode_flags,
                        python_bin=str(sys_py),
                    )
                    assert res.returncode == 3, f"py39 {name} {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
                    assert "Error:" in res.stderr
                    assert cfg.read_bytes() == orig
                    assert list(tmp_path.glob(f"{name}.bak.*")) == []


def test_io_error_exits_1(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)

    # Deterministic I/O error even under root: parent path component is a regular file (ENOTDIR/EEXIST)
    blocker = tmp_path / "parent-is-file"
    blocker.write_text("not a directory\n", encoding="utf-8")
    blocker_orig = blocker.read_bytes()
    blocked_cfg = blocker / "mcp.json"
    res_blocked = _run_helper(
        "--format", "json",
        "--config-path", str(blocked_cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply",
    )
    assert res_blocked.returncode == 1, (
        f"expected rc=1 for parent-is-file I/O failure, got rc={res_blocked.returncode} stderr={res_blocked.stderr!r}"
    )
    assert "Error:" in res_blocked.stderr
    assert blocker.read_bytes() == blocker_orig

    # Also verify read-only parent directory EACCES when running as non-root
    if os.geteuid() != 0:
        ro_dir = tmp_path / "readonly"
        ro_dir.mkdir()
        ro_dir.chmod(0o500)
        try:
            cfg = ro_dir / "mcp.json"
            res = _run_helper(
                "--format", "json",
                "--config-path", str(cfg),
                "--ac-python", paths["ac_python"],
                "--ac-root", paths["ac_root"],
                "--ac-local-config", paths["ac_local_config"],
                "--apply",
            )
            assert res.returncode == 1, f"expected rc=1 for I/O failure, got rc={res.returncode} stderr={res.stderr!r}"
            assert "Error:" in res.stderr
        finally:
            ro_dir.chmod(0o700)


def test_json_preserves_exact_numeric_literals_across_apply_and_remove(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    cfg = tmp_path / "precise.json"
    initial_text = (
        '{"precise":9007199254740993.0,"dec":0.1234567890123456789,'
        '"huge":1e400,"neg_zero":-0.0,"neg_int_zero":-0,'
        '"nested":[1,true,false,null,{"big":9007199254740993.0,"tiny":1e-400}],'
        '"mcpServers":{"keep":{"command":"keep"}}}\n'
    )
    cfg.write_text(initial_text, encoding="utf-8")
    orig_bytes = cfg.read_bytes()

    # 1. --check reports missing without modifying or backing up
    res_check = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--check",
    )
    assert res_check.returncode == 0, res_check.stderr
    assert res_check.stdout.strip() == "missing"
    assert cfg.read_bytes() == orig_bytes
    assert list(tmp_path.glob("precise.json.bak.*")) == []

    # 2. --apply --dry-run --backup succeeds cleanly with zero writes and zero backups
    res_dry = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply", "--dry-run", "--backup",
    )
    assert res_dry.returncode == 0, res_dry.stderr
    assert res_dry.stdout.strip() == "updated"
    assert cfg.read_bytes() == orig_bytes
    assert list(tmp_path.glob("precise.json.bak.*")) == []

    # 3. --apply --backup creates exact backup and preserves all numeric literals verbatim
    res_apply = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply", "--backup",
    )
    assert res_apply.returncode == 0, res_apply.stderr
    assert res_apply.stdout.strip() == "updated"
    backups_after_apply = list(tmp_path.glob("precise.json.bak.*"))
    assert len(backups_after_apply) == 1
    assert backups_after_apply[0].read_bytes() == orig_bytes

    after_apply_text = cfg.read_text(encoding="utf-8")
    expected_snippets = (
        '"precise": 9007199254740993.0',
        '"dec": 0.1234567890123456789',
        '"huge": 1e400',
        '"neg_zero": -0.0',
        '"neg_int_zero": -0',
        '"big": 9007199254740993.0',
        '"tiny": 1e-400',
    )
    for snippet in expected_snippets:
        assert snippet in after_apply_text, f"missing exact numeric literal {snippet!r} after apply:\n{after_apply_text}"
    parsed_apply = json.loads(after_apply_text, parse_float=str, parse_int=str)
    assert parsed_apply["mcpServers"]["keep"] == {"command": "keep"}
    _assert_safe_mcp_entry(parsed_apply["mcpServers"]["agent-context"], paths)

    # 4. Repeated --apply is idempotent (exact same bytes, no extra backup)
    bytes_after_apply = cfg.read_bytes()
    res_idem = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--ac-python", paths["ac_python"],
        "--ac-root", paths["ac_root"],
        "--ac-config-dir", paths["ac_config_dir"],
        "--ac-local-config", paths["ac_local_config"],
        "--apply", "--backup",
    )
    assert res_idem.returncode == 0, res_idem.stderr
    assert res_idem.stdout.strip() == "unchanged"
    assert cfg.read_bytes() == bytes_after_apply
    assert len(list(tmp_path.glob("precise.json.bak.*"))) == 1

    # 5. --remove --backup removes only agent-context and still preserves all numeric literals verbatim
    res_rm = _run_helper(
        "--format", "json",
        "--config-path", str(cfg),
        "--remove", "--backup",
    )
    assert res_rm.returncode == 0, res_rm.stderr
    assert res_rm.stdout.strip() == "removed"
    assert len(list(tmp_path.glob("precise.json.bak.*"))) == 2
    after_rm_text = cfg.read_text(encoding="utf-8")
    for snippet in expected_snippets:
        assert snippet in after_rm_text, f"missing exact numeric literal {snippet!r} after remove:\n{after_rm_text}"
    parsed_rm = json.loads(after_rm_text, parse_float=str, parse_int=str)
    assert parsed_rm["mcpServers"] == {"keep": {"command": "keep"}}

    # 6. Direct serializer unit checks for strictness and bool-vs-int handling
    mod = _load_helper_module()
    assert mod._dumps_strict_json({"b": True, "f": False, "n": None, "i": 1, "e": [], "o": {}}) == (
        '{\n  "b": true,\n  "f": false,\n  "n": null,\n  "i": 1,\n  "e": [],\n  "o": {}\n}'
    )
    for bad_val in (float("nan"), float("inf"), float("-inf"), {1: "non-str-key"}, object()):
        with pytest.raises(mod.ConfigParseError):
            mod._dumps_strict_json(bad_val)
    cyclic: list[object] = []
    cyclic.append(cyclic)
    with pytest.raises(mod.ConfigParseError):
        mod._dumps_strict_json(cyclic)


def test_json_serialization_failure_preflights_before_backup_and_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()

    # 1. Forced serialization failures (ConfigParseError and unexpected ValueError) must exit 3
    #    before any backup or write in --check, --dry-run, --apply --backup, and --remove --backup
    for exc_factory in (
        lambda: mod.ConfigParseError("forced serializer error"),
        lambda: ValueError("forced unexpected value error"),
    ):
        def _failing_dumps(_value, indent=2, _factory=exc_factory):
            raise _factory()

        monkeypatch.setattr(mod, "_dumps_strict_json", _failing_dumps)

        cfg_missing = tmp_path / f"fail_missing_{id(exc_factory)}.json"
        cfg_missing.write_text('{"mcpServers": {"keep": {"command": "keep"}}}\n', encoding="utf-8")
        orig_missing = cfg_missing.read_bytes()

        cfg_conflict = tmp_path / f"fail_conflict_{id(exc_factory)}.json"
        cfg_conflict.write_text(
            '{"mcpServers": {"agent-context": {"command": "/Users/example/old"}}}\n',
            encoding="utf-8",
        )
        orig_conflict = cfg_conflict.read_bytes()

        for cfg, orig, mode_matrix in (
            (
                cfg_missing,
                orig_missing,
                (("--check",), ("--apply", "--dry-run", "--backup"), ("--apply", "--backup")),
            ),
            (
                cfg_conflict,
                orig_conflict,
                (
                    ("--check",),
                    ("--apply", "--dry-run", "--backup"),
                    ("--apply", "--backup"),
                    ("--remove", "--dry-run", "--backup"),
                    ("--remove", "--backup"),
                ),
            ),
        ):
            for mode_flags in mode_matrix:
                extra = (
                    []
                    if "--remove" in mode_flags
                    else [
                        "--ac-python", paths["ac_python"],
                        "--ac-root", paths["ac_root"],
                        "--ac-local-config", paths["ac_local_config"],
                    ]
                )
                rc = mod.main(
                    ["ac_mcp_config.py", "--format", "json", "--config-path", str(cfg), *extra, *mode_flags]
                )
                captured = capsys.readouterr()
                assert rc == 3, f"{cfg.name} {mode_flags}: rc={rc} stderr={captured.err!r}"
                assert "Error:" in captured.err
                assert cfg.read_bytes() == orig
                assert list(tmp_path.glob(f"{cfg.name}.bak.*")) == []

    # 2. Real subprocess: lone UTF-16 surrogate escape (\uD800) fails UTF-8 serialization preflight
    #    with exit 3 and zero backups across all modes
    surrogate_cfg = tmp_path / "lone_surrogate.json"
    surrogate_cfg.write_text(
        '{"bad": "\\uD800", "mcpServers": {"agent-context": {"command": "/Users/example/old"}}}\n',
        encoding="utf-8",
    )
    surrogate_orig = surrogate_cfg.read_bytes()
    for mode_flags in (
        ("--check",),
        ("--apply", "--dry-run", "--backup"),
        ("--apply", "--backup"),
        ("--remove", "--backup"),
    ):
        extra = (
            []
            if "--remove" in mode_flags
            else [
                "--ac-python", paths["ac_python"],
                "--ac-root", paths["ac_root"],
                "--ac-local-config", paths["ac_local_config"],
            ]
        )
        res = _run_helper("--format", "json", "--config-path", str(surrogate_cfg), *extra, *mode_flags)
        assert res.returncode == 3, f"lone_surrogate {mode_flags}: rc={res.returncode} stderr={res.stderr!r}"
        assert "Error:" in res.stderr
        assert surrogate_cfg.read_bytes() == surrogate_orig
        assert list(tmp_path.glob("lone_surrogate.json.bak.*")) == []


def test_write_staging_failure_skips_backup_and_cleans_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()

    backup_calls: list[str] = []
    real_create_backup = mod.create_backup_file

    def _spy_backup(real_path: str) -> str:
        backup_calls.append(real_path)
        return real_create_backup(real_path)

    def _failing_fsync(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(mod, "create_backup_file", _spy_backup)
    monkeypatch.setattr(mod.os, "fsync", _failing_fsync)

    cases = (
        (
            "json_apply_existing",
            "json",
            "mcp.json",
            '{"mcpServers": {"agent-context": {"command": "/Users/example/old"}, "keep": {"command": "keep"}}}\n',
            ("--apply", "--backup"),
        ),
        (
            "json_apply_blank",
            "json",
            "blank.json",
            "   \n",
            ("--apply", "--backup"),
        ),
        (
            "json_remove",
            "json",
            "rm.json",
            '{"mcpServers": {"agent-context": {"command": "/Users/example/old"}, "keep": {"command": "keep"}}}\n',
            ("--remove", "--backup"),
        ),
        (
            "toml_apply_existing",
            "toml",
            "config.toml",
            '[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n\n[mcp_servers.keep]\ncommand = "keep"\n',
            ("--apply", "--backup"),
        ),
        (
            "toml_apply_blank",
            "toml",
            "blank.toml",
            "  \n",
            ("--apply", "--backup"),
        ),
        (
            "toml_remove",
            "toml",
            "rm.toml",
            '[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n\n[mcp_servers.keep]\ncommand = "keep"\n',
            ("--remove", "--backup"),
        ),
    )

    for case_name, fmt, filename, content, mode_flags in cases:
        case_dir = tmp_path / case_name
        case_dir.mkdir()
        cfg = case_dir / filename
        cfg.write_text(content, encoding="utf-8")
        orig_bytes = cfg.read_bytes()
        backup_calls.clear()

        extra = (
            []
            if "--remove" in mode_flags
            else [
                "--ac-python", paths["ac_python"],
                "--ac-root", paths["ac_root"],
                "--ac-local-config", paths["ac_local_config"],
            ]
        )
        rc = mod.main(
            ["ac_mcp_config.py", "--format", fmt, "--config-path", str(cfg), *extra, *mode_flags]
        )
        captured = capsys.readouterr()
        assert rc == 1, f"{case_name}: expected rc=1, got {rc} stderr={captured.err!r}"
        assert captured.out == "", f"{case_name}: unexpected stdout {captured.out!r}"
        assert "Error:" in captured.err
        assert backup_calls == [], f"{case_name}: backup must not run before staging succeeds"
        assert cfg.read_bytes() == orig_bytes
        assert sorted(p.name for p in case_dir.iterdir()) == [filename], (
            f"{case_name}: leftover files in dir: {sorted(p.name for p in case_dir.iterdir())}"
        )

    # New config inside non-existent nested directory: staging failure must also clean up empty dirs
    for fmt, rel_sub in (("json", "nested_json/sub/mcp.json"), ("toml", "nested_toml/sub/config.toml")):
        top_dir = tmp_path / rel_sub.split("/", 1)[0]
        cfg = tmp_path / rel_sub
        assert not top_dir.exists()
        rc = mod.main(
            [
                "ac_mcp_config.py",
                "--format", fmt,
                "--config-path", str(cfg),
                "--ac-python", paths["ac_python"],
                "--ac-root", paths["ac_root"],
                "--ac-local-config", paths["ac_local_config"],
                "--apply", "--backup",
            ]
        )
        captured = capsys.readouterr()
        assert rc == 1, f"{rel_sub}: expected rc=1, got {rc} stderr={captured.err!r}"
        assert captured.out == ""
        assert "Error:" in captured.err
        assert not cfg.exists()
        assert not top_dir.exists(), f"{rel_sub}: newly created parent dir should be rolled back"


def test_backup_and_replace_failure_rolls_back_all_written_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _fake_runtime_paths(tmp_path)
    mod = _load_helper_module()

    cases = (
        (
            "json_apply_existing",
            "json",
            "mcp.json",
            '{"mcpServers": {"agent-context": {"command": "/Users/example/old"}, "keep": {"command": "keep"}}}\n',
            ("--apply", "--backup"),
        ),
        (
            "json_apply_blank",
            "json",
            "blank.json",
            "   \n",
            ("--apply", "--backup"),
        ),
        (
            "json_remove",
            "json",
            "rm.json",
            '{"mcpServers": {"agent-context": {"command": "/Users/example/old"}, "keep": {"command": "keep"}}}\n',
            ("--remove", "--backup"),
        ),
        (
            "toml_apply_existing",
            "toml",
            "config.toml",
            '[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n\n[mcp_servers.keep]\ncommand = "keep"\n',
            ("--apply", "--backup"),
        ),
        (
            "toml_apply_blank",
            "toml",
            "blank.toml",
            "  \n",
            ("--apply", "--backup"),
        ),
        (
            "toml_remove",
            "toml",
            "rm.toml",
            '[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n\n[mcp_servers.keep]\ncommand = "keep"\n',
            ("--remove", "--backup"),
        ),
    )

    # Part A: Failure midway through backup copy must leave zero .bak.* or .tmp files
    def _failing_copyfileobj(src, dst, _length=0) -> None:
        chunk = src.read(4)
        if chunk:
            dst.write(chunk)
            dst.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as mp:
        mp.setattr(mod.shutil, "copyfileobj", _failing_copyfileobj)
        for case_name, fmt, filename, content, mode_flags in cases:
            case_dir = tmp_path / f"mid_bak_{case_name}"
            case_dir.mkdir()
            cfg = case_dir / filename
            cfg.write_text(content, encoding="utf-8")
            orig_bytes = cfg.read_bytes()

            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            rc = mod.main(
                ["ac_mcp_config.py", "--format", fmt, "--config-path", str(cfg), *extra, *mode_flags]
            )
            captured = capsys.readouterr()
            assert rc == 1, f"mid_bak_{case_name}: expected rc=1, got {rc} stderr={captured.err!r}"
            assert captured.out == ""
            assert "Error:" in captured.err
            assert cfg.read_bytes() == orig_bytes
            assert sorted(p.name for p in case_dir.iterdir()) == [filename], (
                f"mid_bak_{case_name}: leftover files: {sorted(p.name for p in case_dir.iterdir())}"
            )

    # Part B: Failure during final os.replace AFTER backup succeeded on disk must roll back
    #         the backup file and clean up the staged temp file
    real_replace = os.replace
    for case_name, fmt, filename, content, mode_flags in cases:
        case_dir = tmp_path / f"fail_replace_{case_name}"
        case_dir.mkdir()
        cfg = case_dir / filename
        cfg.write_text(content, encoding="utf-8")
        orig_bytes = cfg.read_bytes()
        target_real = os.path.realpath(str(cfg))
        intercepted = {"count": 0, "backup_seen": False}

        def _failing_target_replace(
            src: str,
            dst: str,
            _target=target_real,
            _case_dir=case_dir,
            _filename=filename,
            _orig_bytes=orig_bytes,
            _state=intercepted,
        ) -> None:
            if os.path.realpath(dst) == _target:
                _state["count"] += 1
                backups_present = list(_case_dir.glob(f"{_filename}.bak.*"))
                assert len(backups_present) == 1, (
                    f"expected 1 backup on disk before final replace, got {backups_present}"
                )
                assert backups_present[0].read_bytes() == _orig_bytes
                assert os.path.exists(src)
                _state["backup_seen"] = True
                raise OSError(errno.ENOSPC, "No space left on device")
            real_replace(src, dst)

        with monkeypatch.context() as mp:
            mp.setattr(mod.os, "replace", _failing_target_replace)
            extra = (
                []
                if "--remove" in mode_flags
                else [
                    "--ac-python", paths["ac_python"],
                    "--ac-root", paths["ac_root"],
                    "--ac-local-config", paths["ac_local_config"],
                ]
            )
            rc = mod.main(
                ["ac_mcp_config.py", "--format", fmt, "--config-path", str(cfg), *extra, *mode_flags]
            )
            captured = capsys.readouterr()

        assert intercepted["count"] == 1, f"fail_replace_{case_name}: final os.replace not reached"
        assert intercepted["backup_seen"] is True
        assert rc == 1, f"fail_replace_{case_name}: expected rc=1, got {rc} stderr={captured.err!r}"
        assert captured.out == ""
        assert "Error:" in captured.err
        assert cfg.read_bytes() == orig_bytes
        assert sorted(p.name for p in case_dir.iterdir()) == [filename], (
            f"fail_replace_{case_name}: backup or tmp not rolled back: "
            f"{sorted(p.name for p in case_dir.iterdir())}"
        )
