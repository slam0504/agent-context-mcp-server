"""BDD, integration, rollback, and unit tests for M8: uninstall.sh and lib/ac_hooks_remove.py."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path

from tests.installer_support import (
    BASH_BIN,
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
    tree_hashes,
)

INSTALL_SH: Path = REPO_ROOT / "install.sh"
UNINSTALL_SH: Path = REPO_ROOT / "uninstall.sh"
HOOKS_REMOVE_PY: Path = REPO_ROOT / "lib" / "ac_hooks_remove.py"


def _tree_dirs(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(
        entry.relative_to(root).as_posix()
        for entry in root.rglob("*")
        if entry.is_dir() and not entry.is_symlink()
    )


def _tree_modes(root: Path) -> dict[str, int]:
    if not root.exists():
        return {}
    modes: dict[str, int] = {}
    for entry in sorted(root.rglob("*")):
        if entry.is_file() and not entry.is_symlink():
            modes[entry.relative_to(root).as_posix()] = stat.S_IMODE(entry.lstat().st_mode)
    return modes


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_python_stub(path: Path, major: int = 3, minor: int = 14, micro: int = 0) -> Path:
    return _write_executable(
        path,
        f"""#!/bin/sh
if [ "${{1:-}}" = "-V" ] || [ "${{1:-}}" = "--version" ]; then
    echo "Python {major}.{minor}.{micro}"
    exit 0
fi
if [ "${{1:-}}" = "-c" ]; then
    case "${{2:-}}" in
        *"(3, 13)"*) exit 0 ;;
        *"version_info"*) echo "{major}.{minor}.{micro}"; exit 0 ;;
    esac
fi
exit 0
""",
    )


def _run_install(
    args: list[str],
    *,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    assert INSTALL_SH.is_file(), f"missing installer script: {INSTALL_SH}"
    proc_env = os.environ.copy()
    for key in (
        "BASH_ENV",
        "ENV",
        "AC_AGENTS_DIR",
        "AC_INSTALL_PYTHON",
        "AC_INSTALL_VENV_CMD",
        "AC_INSTALL_PIP_CMD",
        "AC_INSTALL_REBUILD_CMD",
        "AC_INSTALL_SKIP_VENV",
        "AC_INSTALL_SKIP_PIP",
        "AC_INSTALL_SKIP_REBUILD",
    ):
        proc_env.pop(key, None)
    for key, value in env.items():
        proc_env[key] = str(value)
    return subprocess.run(
        [BASH_BIN, str(INSTALL_SH), *args],
        cwd=REPO_ROOT,
        env=proc_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_uninstall(
    args: list[str],
    *,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    assert UNINSTALL_SH.is_file(), f"missing uninstaller script: {UNINSTALL_SH}"
    proc_env = os.environ.copy()
    for key in ("BASH_ENV", "ENV", "AC_AGENTS_DIR"):
        proc_env.pop(key, None)
    proc_env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env is not None:
        for key, value in env.items():
            proc_env[key] = str(value)
    return subprocess.run(
        [BASH_BIN, str(UNINSTALL_SH), *args],
        cwd=REPO_ROOT,
        env=proc_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_hooks_remove(args: list[str]) -> subprocess.CompletedProcess[str]:
    assert HOOKS_REMOVE_PY.is_file(), f"missing hooks remove helper: {HOOKS_REMOVE_PY}"
    proc_env = os.environ.copy()
    proc_env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-I", str(HOOKS_REMOVE_PY), *args],
        cwd=REPO_ROOT,
        env=proc_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _install_all_agents_with_hooks(tmp_path: Path, home: Path) -> Path:
    """Run real install.sh for agy,claude,codex with hooks into an isolated home."""
    py_stub = _make_python_stub(tmp_path / f"py-stub-{home.name}")
    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--skip-venv",
            "--skip-rebuild",
            "--python",
            str(py_stub),
            "--home",
            str(home),
        ],
        env={
            "HOME": str(home),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    assert proc.returncode == 0, f"install.sh failed: stdout={proc.stdout!r}\nstderr={proc.stderr!r}"
    return py_stub


def _seed_user_entries_before_install(home: Path) -> dict[str, Path]:
    """Seed other MCP servers, exact JSON numbers, TOML comments, custom hooks, and sibling files."""
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text(
        '{\n'
        '  "bigInt": 9007199254740993,\n'
        '  "exactFloat": 1.0,\n'
        '  "sciNum": 1e20,\n'
        '  "mcpServers": {\n'
        '    "other-server": {\n'
        '      "command": "/usr/local/bin/other-mcp",\n'
        '      "args": ["--port", "8080"]\n'
        '    }\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text(
        '{\n'
        '  "theme": "dark",\n'
        '  "quota": 1e20,\n'
        '  "mcpServers": {\n'
        '    "other-claude-mcp": {\n'
        '      "command": "/usr/local/bin/other-claude",\n'
        '      "args": ["--stdio"]\n'
        '    }\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        "# User top comment\n"
        'model = "gpt-5"\n'
        "\n"
        "[other_section]\n"
        "enabled = true\n"
        "\n"
        "[mcp_servers.other-codex-mcp]\n"
        'command = "/usr/local/bin/other-codex"\n'
        'args = ["--serve"]\n',
        encoding="utf-8",
    )

    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        '{\n'
        '  "telemetryRatio": 1.0,\n'
        '  "largeCounter": 9007199254740993,\n'
        '  "hooks": {\n'
        '    "PreToolUse": [\n'
        '      {\n'
        '        "matcher": "Bash",\n'
        '        "hooks": [\n'
        '          {"type": "command", "command": "/usr/local/bin/pre-hook"}\n'
        '        ]\n'
        '      }\n'
        '    ],\n'
        '    "PostToolUse": [\n'
        '      {\n'
        '        "matcher": "Write|Edit|NotebookEdit",\n'
        '        "hooks": [\n'
        '          {"type": "command", "command": "echo \\"agent-context custom notice\\""}\n'
        '        ]\n'
        '      }\n'
        '    ],\n'
        '    "SessionStart": [\n'
        '      {\n'
        '        "hooks": [\n'
        '          {"type": "command", "command": "/usr/local/bin/my-agent-context-helper --start"}\n'
        '        ]\n'
        '      }\n'
        '    ]\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )
    settings_path.chmod(0o600)

    sibling_file = home / ".config" / "agent-context" / "custom.txt"
    sibling_file.parent.mkdir(parents=True, exist_ok=True)
    sibling_file.write_text("keep this unrelated sibling file\n", encoding="utf-8")

    return {
        "agy_cfg": agy_cfg,
        "claude_cfg": claude_cfg,
        "codex_cfg": codex_cfg,
        "settings_path": settings_path,
        "sibling_file": sibling_file,
        "local_cfg": home / ".config" / "agent-context" / "sources.local.yaml",
    }


def test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S06_1",
        "tests.test_installer_uninstall::test_ACINS_S06_1_preview_default_zero_writes_and_purge_requires_yes",
        "fake",
        "isolated temp home installed via real install.sh then tested with uninstall.sh default preview, --purge-config alone, and --yes --dry-run",
    )
    home = make_isolated_home(tmp_path, "home-s06-1")
    _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    before_hashes = tree_hashes(home)
    before_dirs = _tree_dirs(home)

    # 1. Default preview (no --yes): exit 0, previews removals, zero writes
    proc_preview = _run_uninstall(
        ["--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_1 default uninstall.sh previews planned removals without modifying any files or directories
    assert proc_preview.returncode == 0, proc_preview.stderr
    assert "agy" in proc_preview.stdout
    assert "claude" in proc_preview.stdout
    assert "codex" in proc_preview.stdout
    assert "would remove" in proc_preview.stdout
    assert "--yes" in proc_preview.stdout
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs

    # 2. --purge-config without --yes: exit 2, stderr error, zero writes
    proc_purge_only = _run_uninstall(
        ["--home", str(home), "--python", str(py_stub), "--purge-config"],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_1 --purge-config without --yes exits 2 with stderr message and leaves home untouched
    assert proc_purge_only.returncode == 2
    assert proc_purge_only.stderr.strip() != ""
    assert "--yes" in proc_purge_only.stderr
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs

    # 3. --yes --dry-run: exit 0, preview-only, zero writes
    proc_dry = _run_uninstall(
        ["--home", str(home), "--python", str(py_stub), "--yes", "--dry-run"],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_1 --yes --dry-run exits 0 with zero writes
    assert proc_dry.returncode == 0, proc_dry.stderr
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs


def test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent(
    tmp_path: Path,
) -> None:
    record_data_source(
        "ACINS_S06_2",
        "tests.test_installer_uninstall::test_ACINS_S06_2_yes_removes_only_agent_context_mcp_and_hooks_and_is_idempotent",
        "fake",
        "isolated temp home with mixed user/installer MCP servers, exact JSON numbers, custom/mixed Claude hooks, idempotent re-run, and absent home",
    )
    home = make_isolated_home(tmp_path, "home-s06-2")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    # Inject a mixed PostToolUse entry containing BOTH a user hook AND the installer hook
    settings_data = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    installer_post_cmd = None
    for entry in settings_data["hooks"]["PostToolUse"]:
        for item in entry.get("hooks", []):
            if "agent_context.cli" in item.get("command", ""):
                installer_post_cmd = item["command"]
    assert installer_post_cmd is not None

    settings_data["hooks"]["PostToolUse"].append(
        {
            "matcher": "Write|Edit|NotebookEdit",
            "hooks": [
                {"type": "command", "command": "/usr/local/bin/user-mixed-hook"},
                {"type": "command", "command": installer_post_cmd},
            ],
        }
    )
    # Preserve exact JSON numbers in settings.json before running uninstall
    raw_settings = json.dumps(settings_data, indent=2) + "\n"
    assert "9007199254740993" in raw_settings
    paths["settings_path"].write_text(raw_settings, encoding="utf-8")
    paths["settings_path"].chmod(0o600)

    # First --yes uninstall
    proc_first = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_2 --yes removes only agent-context MCP entries and installer hooks while preserving other configs and sources.local.yaml
    assert proc_first.returncode == 0, proc_first.stderr

    agy_raw = paths["agy_cfg"].read_text(encoding="utf-8")
    agy_parsed = json.loads(agy_raw)
    assert "agent-context" not in agy_parsed["mcpServers"]
    assert agy_parsed["mcpServers"]["other-server"]["command"] == "/usr/local/bin/other-mcp"
    assert "9007199254740993" in agy_raw
    assert '"exactFloat": 1.0' in agy_raw
    assert '"sciNum": 1e20' in agy_raw

    claude_raw = paths["claude_cfg"].read_text(encoding="utf-8")
    claude_parsed = json.loads(claude_raw)
    assert "agent-context" not in claude_parsed["mcpServers"]
    assert claude_parsed["mcpServers"]["other-claude-mcp"]["command"] == "/usr/local/bin/other-claude"
    assert '"quota": 1e20' in claude_raw

    codex_raw = paths["codex_cfg"].read_text(encoding="utf-8")
    codex_parsed = tomllib.loads(codex_raw)
    assert "agent-context" not in codex_parsed.get("mcp_servers", {})
    assert codex_parsed["mcp_servers"]["other-codex-mcp"]["command"] == "/usr/local/bin/other-codex"
    assert codex_parsed["other_section"] == {"enabled": True}
    assert "# User top comment" in codex_raw

    after_settings_raw = paths["settings_path"].read_text(encoding="utf-8")
    after_settings = json.loads(after_settings_raw)
    assert stat.S_IMODE(paths["settings_path"].stat().st_mode) == 0o600
    assert "9007199254740993" in after_settings_raw
    assert '"telemetryRatio": 1.0' in after_settings_raw
    assert after_settings["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/pre-hook"}]}
    ]
    post_cmds = [
        item["command"]
        for entry in after_settings["hooks"]["PostToolUse"]
        for item in entry["hooks"]
    ]
    assert 'echo "agent-context custom notice"' in post_cmds
    assert "/usr/local/bin/user-mixed-hook" in post_cmds
    assert all("agent_context.cli" not in c for c in post_cmds)

    session_cmds = [
        item["command"]
        for entry in after_settings["hooks"]["SessionStart"]
        for item in entry["hooks"]
    ]
    assert session_cmds == ["/usr/local/bin/my-agent-context-helper --start"]

    # sources.local.yaml and sibling files MUST remain untouched
    assert paths["local_cfg"].is_file()
    assert paths["sibling_file"].is_file()

    # Second --yes uninstall (idempotent, must not rewrite unchanged files)
    after_first_hashes = tree_hashes(home)
    after_first_dirs = _tree_dirs(home)
    before_mtimes = {
        key: paths[key].stat().st_mtime_ns
        for key in ("agy_cfg", "claude_cfg", "codex_cfg", "settings_path", "local_cfg")
    }
    proc_second = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_2 repeated --yes uninstall is idempotent and does not rewrite already-clean files
    assert proc_second.returncode == 0, proc_second.stderr
    assert tree_hashes(home) == after_first_hashes
    assert _tree_dirs(home) == after_first_dirs
    for key, prev_mtime in before_mtimes.items():
        assert paths[key].stat().st_mtime_ns == prev_mtime, f"file unexpectedly rewritten: {key}"

    # Absent home: exit 0 and zero files created
    absent_home = tmp_path / "never-existed-home"
    proc_absent = _run_uninstall(["--yes", "--home", str(absent_home)], env={"HOME": str(absent_home)})
    assert proc_absent.returncode == 0, proc_absent.stderr
    assert not absent_home.exists()


def test_ACINS_S06_3_yes_purge_config_removes_sources_local_only(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S06_3",
        "tests.test_installer_uninstall::test_ACINS_S06_3_yes_purge_config_removes_sources_local_only",
        "fake",
        "isolated temp home with installed MCP/hooks/sources.local.yaml plus unrelated sibling yaml, approved memory note, and index.db",
    )
    home = make_isolated_home(tmp_path, "home-s06-3")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    keep_yaml = home / ".config" / "agent-context" / "keep.yaml"
    keep_yaml.write_text("custom: true\n", encoding="utf-8")
    approved_note = home / ".config" / "agent-context" / "memories" / "approved" / "note.md"
    approved_note.parent.mkdir(parents=True, exist_ok=True)
    approved_note.write_text("# Approved Note\n", encoding="utf-8")
    index_db = home / ".local" / "state" / "agent-context" / "index.db"
    index_db.parent.mkdir(parents=True, exist_ok=True)
    index_db.write_bytes(b"sqlite-placeholder-bytes")

    proc = _run_uninstall(
        ["--yes", "--purge-config", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_3 --yes --purge-config removes MCP, hooks, and sources.local.yaml while keeping sibling config, memories, and index.db untouched
    assert proc.returncode == 0, proc.stderr
    assert not paths["local_cfg"].exists()
    assert keep_yaml.read_text(encoding="utf-8") == "custom: true\n"
    assert approved_note.read_text(encoding="utf-8") == "# Approved Note\n"
    assert index_db.read_bytes() == b"sqlite-placeholder-bytes"
    assert paths["sibling_file"].read_text(encoding="utf-8") == "keep this unrelated sibling file\n"

    assert "agent-context" not in json.loads(paths["agy_cfg"].read_text(encoding="utf-8"))["mcpServers"]
    assert "agent-context" not in json.loads(paths["claude_cfg"].read_text(encoding="utf-8"))["mcpServers"]
    assert "agent-context" not in tomllib.loads(paths["codex_cfg"].read_text(encoding="utf-8")).get("mcp_servers", {})

    # Re-run --yes --purge-config when sources.local.yaml is already gone -> idempotent exit 0
    after_hashes = tree_hashes(home)
    proc_rerun = _run_uninstall(
        ["--yes", "--purge-config", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    # AC-ASSERT: ACINS_S06_3 re-running --yes --purge-config is idempotent when sources.local.yaml is absent
    assert proc_rerun.returncode == 0, proc_rerun.stderr
    assert tree_hashes(home) == after_hashes


def test_subset_agents_uninstall_leaves_unselected_untouched(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path, "home-subset")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    agy_before = paths["agy_cfg"].read_bytes()
    codex_before = paths["codex_cfg"].read_bytes()

    proc = _run_uninstall(
        ["--yes", "--agents", "claude", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr

    # claude MCP + hooks removed
    assert "agent-context" not in json.loads(paths["claude_cfg"].read_text(encoding="utf-8"))["mcpServers"]
    settings = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    for event in ("PostToolUse", "SessionStart"):
        for entry in settings["hooks"].get(event, []):
            for item in entry.get("hooks", []):
                assert "agent_context.cli" not in item.get("command", "")

    # agy and codex untouched byte-for-byte
    assert paths["agy_cfg"].read_bytes() == agy_before
    assert paths["codex_cfg"].read_bytes() == codex_before


def test_backup_creates_backups_only_for_modified_files(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path, "home-backup")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    # Remove agent-context from codex beforehand so codex is unchanged
    codex_before = (
        "# User only\n"
        "[mcp_servers.other-codex-mcp]\n"
        'command = "/usr/local/bin/other-codex"\n'
    )
    paths["codex_cfg"].write_text(codex_before, encoding="utf-8")

    agy_before = paths["agy_cfg"].read_bytes()
    claude_before = paths["claude_cfg"].read_bytes()
    settings_before = paths["settings_path"].read_bytes()

    proc = _run_uninstall(
        ["--yes", "--backup", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr

    agy_baks = list(paths["agy_cfg"].parent.glob("mcp_config.json.bak.*"))
    claude_baks = list(paths["claude_cfg"].parent.glob(".claude.json.bak.*"))
    settings_baks = list(paths["settings_path"].parent.glob("settings.json.bak.*"))
    codex_baks = list(paths["codex_cfg"].parent.glob("config.toml.bak.*"))

    assert len(agy_baks) == 1 and agy_baks[0].read_bytes() == agy_before
    assert len(claude_baks) == 1 and claude_baks[0].read_bytes() == claude_before
    assert len(settings_baks) == 1 and settings_baks[0].read_bytes() == settings_before
    assert codex_baks == []


def test_custom_adapter_via_ac_agents_dir_preview_and_remove(tmp_path: Path) -> None:
    custom_dir = tmp_path / "custom-agents"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "myagent.sh").write_text(
        """# Custom agent adapter
agent_myagent_label() { printf '%s\\n' "My Custom Agent"; }
agent_myagent_cli_bin() { printf '%s\\n' "myagent-cli"; }
agent_myagent_mcp_config_relpath() { printf '%s\\n' ".myagent/mcp.json"; }
agent_myagent_mcp_config_format() { printf '%s\\n' "json"; }
agent_myagent_hooks_support() { printf '%s\\n' "no"; }
agent_myagent_source_kinds() { :; }
""",
        encoding="utf-8",
    )

    home = make_isolated_home(tmp_path, "home-custom")
    custom_cfg = home / ".myagent" / "mcp.json"
    custom_cfg.parent.mkdir(parents=True, exist_ok=True)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    custom_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/venv/bin/python",
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg),
                        ],
                        "env": {
                            "PYTHONPATH": str(REPO_ROOT / "src"),
                        },
                    },
                    "keep-me": {"command": "/usr/local/bin/keep"},
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    env = {"HOME": str(home), "AC_AGENTS_DIR": str(custom_dir)}
    before = tree_hashes(home)

    proc_prev = _run_uninstall(["--home", str(home), "--venv-dir", "/opt/venv"], env=env)
    assert proc_prev.returncode == 0, proc_prev.stderr
    assert "myagent" in proc_prev.stdout
    assert "would remove" in proc_prev.stdout
    assert tree_hashes(home) == before

    proc_yes = _run_uninstall(["--yes", "--home", str(home), "--venv-dir", "/opt/venv"], env=env)
    assert proc_yes.returncode == 0, proc_yes.stderr
    parsed = json.loads(custom_cfg.read_text(encoding="utf-8"))
    assert "agent-context" not in parsed["mcpServers"]
    assert parsed["mcpServers"]["keep-me"]["command"] == "/usr/local/bin/keep"


def test_corrupt_config_or_settings_preflight_fails_closed_zero_writes(tmp_path: Path) -> None:
    # Subcase A: corrupt TOML in codex blocks agy & claude removal
    home_toml = make_isolated_home(tmp_path, "home-corrupt-toml")
    paths_toml = _seed_user_entries_before_install(home_toml)
    py_stub_toml = _install_all_agents_with_hooks(tmp_path, home_toml)
    paths_toml["codex_cfg"].write_text("[mcp_servers.broken\n", encoding="utf-8")

    before_toml = tree_hashes(home_toml)
    proc_toml = _run_uninstall(
        ["--yes", "--home", str(home_toml), "--python", str(py_stub_toml)],
        env={"HOME": str(home_toml)},
    )
    assert proc_toml.returncode == 3
    assert proc_toml.stderr.strip() != ""
    assert tree_hashes(home_toml) == before_toml

    # Subcase B: corrupt settings.json blocks ALL MCP removals
    home_hooks = make_isolated_home(tmp_path, "home-corrupt-hooks")
    paths_hooks = _seed_user_entries_before_install(home_hooks)
    py_stub_hooks = _install_all_agents_with_hooks(tmp_path, home_hooks)
    paths_hooks["settings_path"].write_text("{corrupt json", encoding="utf-8")

    before_hooks = tree_hashes(home_hooks)
    proc_hooks = _run_uninstall(
        ["--yes", "--home", str(home_hooks), "--python", str(py_stub_hooks)],
        env={"HOME": str(home_hooks)},
    )
    assert proc_hooks.returncode == 3
    assert proc_hooks.stderr.strip() != ""
    assert tree_hashes(home_hooks) == before_hooks


def test_path_overlap_preflight_fails_closed_zero_writes(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path, "home-overlap")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    before = tree_hashes(home)
    proc = _run_uninstall(
        [
            "--yes",
            "--purge-config",
            "--home",
            str(home),
            "--python",
            str(py_stub),
            "--local-config",
            str(paths["claude_cfg"]),
        ],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 3
    assert proc.stderr.strip() != ""
    assert tree_hashes(home) == before


def test_invalid_cli_flags_and_arguments_exit_2_zero_writes(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path, "home-invalid-cli")
    _seed_user_entries_before_install(home)
    _install_all_agents_with_hooks(tmp_path, home)

    before = tree_hashes(home)
    before_dirs = _tree_dirs(home)

    cases = [
        ["--unknown-flag", "--home", str(home)],
        ["--agents", "nonexistent", "--home", str(home)],
        ["--agents", "claude,claude", "--home", str(home)],
        ["--agents", "", "--home", str(home)],
        ["--agents", "--yes", "--home", str(home)],
        ["--home", "relative/path"],
        ["--home", "/"],
        ["--local-config", "relative/sources.local.yaml", "--home", str(home)],
        ["--venv-dir", "relative/venv", "--home", str(home)],
        ["--venv-dir", "/", "--home", str(home)],
        ["--venv-dir=", "--home", str(home)],
        ["--venv-dir", "--yes", "--home", str(home)],
        ["--venv", "relative/venv", "--home", str(home)],
        ["--python", "relative/python", "--home", str(home)],
        ["--python", "/", "--home", str(home)],
        ["--python", "/opt/venv/bin/python/", "--home", str(home)],
        ["--python=", "--home", str(home)],
        ["--python", "--yes", "--home", str(home)],
        ["--venv-dir", "/opt/venv", "--python", "/opt/venv/bin/python", "--home", str(home)],
        ["--venv", "/opt/venv", "--python", "/opt/venv/bin/python", "--home", str(home)],
        ["--purge-config", "--dry-run", "--home", str(home)],
        ["--yes=1", "--home", str(home)],
        ["extra-positional", "--home", str(home)],
    ]
    for cli_args in cases:
        proc = _run_uninstall(cli_args, env={"HOME": str(home)})
        assert proc.returncode == 2, f"{cli_args}: rc={proc.returncode}, stderr={proc.stderr!r}"
        assert proc.stderr.strip() != "", f"{cli_args}: expected stderr"
        assert tree_hashes(home) == before, f"{cli_args}: modified files"
        assert _tree_dirs(home) == before_dirs, f"{cli_args}: modified dirs"

    # --help prints all supported flags and exits 0
    proc_help = _run_uninstall(["--help"], env={"HOME": str(home)})
    assert proc_help.returncode == 0
    for flag in (
        "--yes",
        "--purge-config",
        "--agents",
        "--home",
        "--config-dir",
        "--local-config",
        "--venv-dir",
        "--python",
        "--backup",
        "--dry-run",
        "--help",
    ):
        assert flag in proc_help.stdout
    assert tree_hashes(home) == before


def test_unwritable_parent_preflight_and_mid_uninstall_rollback(tmp_path: Path) -> None:
    # Part 1: preflight catches unwritable .claude dir before any writes (exit 3)
    home_ro = make_isolated_home(tmp_path, "home-ro-preflight")
    paths_ro = _seed_user_entries_before_install(home_ro)
    py_stub_ro = _install_all_agents_with_hooks(tmp_path, home_ro)

    before_ro = tree_hashes(home_ro)
    claude_dir_ro = paths_ro["settings_path"].parent
    try:
        claude_dir_ro.chmod(0o555)
        proc_ro = _run_uninstall(
            ["--yes", "--home", str(home_ro), "--python", str(py_stub_ro)],
            env={"HOME": str(home_ro)},
        )
        assert proc_ro.returncode == 3, proc_ro.stderr
        assert proc_ro.stderr.strip() != ""
    finally:
        claude_dir_ro.chmod(0o755)
    assert tree_hashes(home_ro) == before_ro

    # Part 2: real OS PermissionError mid-uninstall at Step 2 (hooks) rolls back Step 1 MCP configs & new backups
    home_rb_hooks = make_isolated_home(tmp_path, "home-rb-hooks")
    paths_rb = _seed_user_entries_before_install(home_rb_hooks)
    py_stub_rb = _install_all_agents_with_hooks(tmp_path, home_rb_hooks)
    # Pre-existing user backup must survive rollback untouched
    prior_bak = paths_rb["agy_cfg"].parent / "mcp_config.json.bak.1000"
    prior_bak.write_text("prior-user-backup\n", encoding="utf-8")

    before_rb_hashes = tree_hashes(home_rb_hooks)
    before_rb_modes = _tree_modes(home_rb_hooks)

    wrapper_dir = tmp_path / "wrap-hooks-fail"
    claude_dir_rb = paths_rb["settings_path"].parent
    _write_executable(
        wrapper_dir / "python3",
        f"""#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        *ac_hooks_remove.py) saw_hooks=1 ;;
        --apply) saw_apply=1 ;;
    esac
done
if [ "${{saw_hooks:-0}}" = "1" ] && [ "${{saw_apply:-0}}" = "1" ]; then
    chmod 0555 '{claude_dir_rb}'
fi
exec '{sys.executable}' "$@"
""",
    )

    try:
        proc_rb = _run_uninstall(
            ["--yes", "--backup", "--home", str(home_rb_hooks), "--python", str(py_stub_rb)],
            env={
                "HOME": str(home_rb_hooks),
                "PATH": f"{wrapper_dir}:{os.environ.get('PATH', '')}",
            },
        )
        assert proc_rb.returncode != 0
        assert proc_rb.stderr.strip() != ""
    finally:
        claude_dir_rb.chmod(0o755)

    assert tree_hashes(home_rb_hooks) == before_rb_hashes
    assert _tree_modes(home_rb_hooks) == before_rb_modes
    assert prior_bak.read_text(encoding="utf-8") == "prior-user-backup\n"

    # Part 3: real OS PermissionError mid-uninstall at Step 3 (purge) rolls back Step 1 MCP + Step 2 hooks & backups
    home_rb_purge = make_isolated_home(tmp_path, "home-rb-purge")
    paths_purge = _seed_user_entries_before_install(home_rb_purge)
    py_stub_purge = _install_all_agents_with_hooks(tmp_path, home_rb_purge)
    prior_settings_bak = paths_purge["settings_path"].parent / "settings.json.bak.1000"
    prior_settings_bak.write_text("prior-settings-backup\n", encoding="utf-8")

    before_purge_hashes = tree_hashes(home_rb_purge)
    before_purge_modes = _tree_modes(home_rb_purge)

    wrapper_purge_dir = tmp_path / "wrap-purge-fail"
    local_cfg_dir = paths_purge["local_cfg"].parent
    _write_executable(
        wrapper_purge_dir / "python3",
        f"""#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        *ac_hooks_remove.py) saw_hooks=1 ;;
        --apply) saw_apply=1 ;;
    esac
done
'{sys.executable}' "$@"
rc=$?
if [ "$rc" -eq 0 ] && [ "${{saw_hooks:-0}}" = "1" ] && [ "${{saw_apply:-0}}" = "1" ]; then
    chmod 0555 '{local_cfg_dir}'
fi
exit "$rc"
""",
    )

    try:
        proc_rb_purge = _run_uninstall(
            [
                "--yes",
                "--purge-config",
                "--backup",
                "--home",
                str(home_rb_purge),
                "--python",
                str(py_stub_purge),
            ],
            env={
                "HOME": str(home_rb_purge),
                "PATH": f"{wrapper_purge_dir}:{os.environ.get('PATH', '')}",
            },
        )
        assert proc_rb_purge.returncode != 0
        assert proc_rb_purge.stderr.strip() != ""
    finally:
        local_cfg_dir.chmod(0o755)

    assert tree_hashes(home_rb_purge) == before_purge_hashes
    assert _tree_modes(home_rb_purge) == before_purge_modes
    assert prior_settings_bak.read_text(encoding="utf-8") == "prior-settings-backup\n"


def test_ac_hooks_remove_unit_validation_precision_and_backup(tmp_path: Path) -> None:
    ownership_args = [
        "--ac-python",
        "/opt/ac/.venv/bin/python",
        "--ac-root",
        "/opt/ac",
        "--config-dir",
        "/opt/ac/config",
        "--local-config",
        "/opt/home/.config/agent-context/sources.local.yaml",
    ]

    # 0. Missing or invalid ownership arguments rejected with exit 2
    dummy_settings = tmp_path / "dummy.json"
    for bad_args in (
        ["--settings", str(dummy_settings), "--check"],
        ["--settings", str(dummy_settings), "--ac-root", "/opt/ac", "--check"],
        [
            "--settings",
            str(dummy_settings),
            "--ac-root",
            "/opt/ac",
            "--config-dir",
            "/opt/ac/config",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
        [
            "--settings",
            str(dummy_settings),
            "--ac-python",
            "relative/python",
            "--ac-root",
            "/opt/ac",
            "--config-dir",
            "/opt/ac/config",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
        [
            "--settings",
            str(dummy_settings),
            "--ac-python",
            "/",
            "--ac-root",
            "/opt/ac",
            "--config-dir",
            "/opt/ac/config",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
        [
            "--settings",
            str(dummy_settings),
            "--ac-python",
            "/opt/ac/.venv/bin/python/",
            "--ac-root",
            "/opt/ac",
            "--config-dir",
            "/opt/ac/config",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
        [
            "--settings",
            str(dummy_settings),
            "--ac-python",
            "/opt/ac/.venv/bin/python",
            "--ac-root",
            "relative/ac",
            "--config-dir",
            "/opt/ac/config",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
        [
            "--settings",
            str(dummy_settings),
            "--ac-python",
            "/opt/ac/.venv/bin/python",
            "--ac-root",
            "/opt/ac",
            "--config-dir",
            "/",
            "--local-config",
            "/opt/home/sources.local.yaml",
            "--check",
        ],
    ):
        p_usage = _run_hooks_remove(bad_args)
        assert p_usage.returncode == 2, f"{bad_args}: rc={p_usage.returncode}"
        assert p_usage.stderr.strip() != ""

    # 1. Absent file -> exit 0, prints absent, no file created
    absent_file = tmp_path / "missing" / "settings.json"
    p_absent = _run_hooks_remove(["--settings", str(absent_file), *ownership_args, "--check"])
    assert p_absent.returncode == 0
    assert p_absent.stdout.strip() == "absent"
    assert not absent_file.exists()

    # 2. Duplicate keys rejected (exit 3)
    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"a": 1, "a": 2}\n', encoding="utf-8")
    p_dup = _run_hooks_remove(["--settings", str(dup_file), *ownership_args, "--apply"])
    assert p_dup.returncode == 3
    assert dup_file.read_text(encoding="utf-8") == '{"a": 1, "a": 2}\n'

    # 3. NaN rejected (exit 3)
    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"score": NaN}\n', encoding="utf-8")
    p_nan = _run_hooks_remove(["--settings", str(nan_file), *ownership_args, "--apply"])
    assert p_nan.returncode == 3
    assert nan_file.read_text(encoding="utf-8") == '{"score": NaN}\n'

    # 4. Non-object hooks rejected (exit 3)
    bad_hooks = tmp_path / "bad_hooks.json"
    bad_hooks.write_text('{"hooks": ["not-an-object"]}\n', encoding="utf-8")
    p_bad = _run_hooks_remove(["--settings", str(bad_hooks), *ownership_args, "--check"])
    assert p_bad.returncode == 3

    # 5. Directory target rejected (exit 3)
    dir_target = tmp_path / "as_dir"
    dir_target.mkdir()
    p_dir = _run_hooks_remove(["--settings", str(dir_target), *ownership_args, "--check"])
    assert p_dir.returncode == 3

    # 6. Precision removal, exact JSON number preservation, 0o600 mode preservation,
    #    pre-existing empty entry untouched, --check, --dry-run, and --backup
    settings = tmp_path / "settings.json"
    orig_text = (
        '{\n'
        '  "big": 9007199254740993,\n'
        '  "flt": 1.0,\n'
        '  "sci": 1e20,\n'
        '  "hooks": {\n'
        '    "PostToolUse": [\n'
        '      {"matcher": "Write|Edit|NotebookEdit", "hooks": []},\n'
        '      {\n'
        '        "matcher": "Write|Edit|NotebookEdit",\n'
        '        "hooks": [\n'
        '          {"type": "command", "command": "PYTHONPATH=/opt/ac/src /opt/ac/.venv/bin/python -B -m agent_context.cli hook post-tool-use --config-dir /opt/ac/config --local-config /opt/home/.config/agent-context/sources.local.yaml"}\n'
        '        ]\n'
        '      }\n'
        '    ],\n'
        '    "SessionStart": [\n'
        '      {\n'
        '        "hooks": [\n'
        '          {"type": "command", "command": "PYTHONPATH=/opt/ac/src /opt/ac/.venv/bin/python -B -m agent_context.cli hook session-start --config-dir /opt/ac/config --local-config /opt/home/.config/agent-context/sources.local.yaml"}\n'
        '        ]\n'
        '      }\n'
        '    ]\n'
        '  }\n'
        '}\n'
    )
    settings.write_text(orig_text, encoding="utf-8")
    settings.chmod(0o600)

    p_check = _run_hooks_remove(["--settings", str(settings), *ownership_args, "--check"])
    assert p_check.returncode == 0
    assert p_check.stdout.strip() == "would-remove"
    assert settings.read_text(encoding="utf-8") == orig_text

    p_dry = _run_hooks_remove(
        ["--settings", str(settings), *ownership_args, "--apply", "--dry-run", "--backup"]
    )
    assert p_dry.returncode == 0
    assert p_dry.stdout.strip() == "would-remove"
    assert settings.read_text(encoding="utf-8") == orig_text
    assert list(tmp_path.glob("settings.json.bak.*")) == []

    p_apply = _run_hooks_remove(["--settings", str(settings), *ownership_args, "--apply", "--backup"])
    assert p_apply.returncode == 0, p_apply.stderr
    assert p_apply.stdout.strip() == "removed"
    baks = list(tmp_path.glob("settings.json.bak.*"))
    assert len(baks) == 1
    assert baks[0].read_text(encoding="utf-8") == orig_text
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600

    updated_raw = settings.read_text(encoding="utf-8")
    assert '"big": 9007199254740993' in updated_raw
    assert '"flt": 1.0' in updated_raw
    assert '"sci": 1e20' in updated_raw
    updated = json.loads(updated_raw)
    # Pre-existing empty entry preserved; SessionStart dropped because it became empty
    assert updated["hooks"] == {"PostToolUse": [{"matcher": "Write|Edit|NotebookEdit", "hooks": []}]}

    # Re-apply -> unchanged, no new backup, mtime unchanged
    mtime_before = settings.stat().st_mtime_ns
    p_re = _run_hooks_remove(["--settings", str(settings), *ownership_args, "--apply", "--backup"])
    assert p_re.returncode == 0
    assert p_re.stdout.strip() == "unchanged"
    assert settings.stat().st_mtime_ns == mtime_before
    assert len(list(tmp_path.glob("settings.json.bak.*"))) == 1

    # 7. Quoted paths with spaces match, while shell-chained commands are NOT removed
    tricky = tmp_path / "tricky_settings.json"
    tricky.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Write|Edit|NotebookEdit",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": (
                                        "PYTHONPATH='/opt/my ac/src' '/opt/my ac/.venv/bin/python' -B -m agent_context.cli "
                                        "hook post-tool-use --config-dir '/opt/my ac/config' "
                                        "--local-config '/opt/my home/.config/agent-context/sources.local.yaml'"
                                    ),
                                },
                                {
                                    "type": "command",
                                    "command": (
                                        "PYTHONPATH='/opt/my ac/src' '/opt/my ac/.venv/bin/python' -B -m agent_context.cli "
                                        "hook post-tool-use --config-dir '/opt/my ac/config' "
                                        "--local-config '/opt/my home/.config/agent-context/sources.local.yaml' "
                                        "&& /usr/local/bin/custom-after"
                                    ),
                                },
                            ],
                        }
                    ]
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    p_tricky = _run_hooks_remove(
        [
            "--settings",
            str(tricky),
            "--ac-python",
            "/opt/my ac/.venv/bin/python",
            "--ac-root",
            "/opt/my ac",
            "--config-dir",
            "/opt/my ac/config",
            "--local-config",
            "/opt/my home/.config/agent-context/sources.local.yaml",
            "--apply",
        ]
    )
    assert p_tricky.returncode == 0
    assert p_tricky.stdout.strip() == "removed"
    tricky_after = json.loads(tricky.read_text(encoding="utf-8"))
    remaining_cmds = [item["command"] for item in tricky_after["hooks"]["PostToolUse"][0]["hooks"]]
    assert remaining_cmds == [
        (
            "PYTHONPATH='/opt/my ac/src' '/opt/my ac/.venv/bin/python' -B -m agent_context.cli "
            "hook post-tool-use --config-dir '/opt/my ac/config' "
            "--local-config '/opt/my home/.config/agent-context/sources.local.yaml' "
            "&& /usr/local/bin/custom-after"
        )
    ]

    # 8. Symlink loop rejected with exit 3
    loop_a = tmp_path / "loop_a.json"
    loop_b = tmp_path / "loop_b.json"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    p_loop = _run_hooks_remove(["--settings", str(loop_a), *ownership_args, "--check"])
    assert p_loop.returncode == 3

    # 9. Unreadable settings file rejected with exit 3
    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text("{}\n", encoding="utf-8")
    try:
        unreadable.chmod(0o000)
        p_unreadable = _run_hooks_remove(["--settings", str(unreadable), *ownership_args, "--check"])
        assert p_unreadable.returncode == 3
    finally:
        unreadable.chmod(0o600)


def test_b1_foreign_mcp_entries_preserved_in_json_and_toml(tmp_path: Path) -> None:
    """B1 regression: foreign agent-context MCP entries in JSON and TOML are never removed."""
    home = make_isolated_home(tmp_path, "home-b1-foreign")
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    claude_cfg = home / ".claude.json"
    codex_cfg = home / ".codex" / "config.toml"

    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/other-ac/.venv/bin/python",
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            "/opt/other-ac/config",
                            "--local-config",
                            "/opt/other-home/.config/agent-context/sources.local.yaml",
                        ],
                        "env": {"PYTHONPATH": "/opt/other-ac/src"},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    claude_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/user-owned/custom-mcp",
                        "args": ["--stdio"],
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        "# User-owned foreign agent-context entry\n"
        "[mcp_servers.agent-context]\n"
        'command = "/opt/user-ac/.venv/bin/python"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        f'"{REPO_ROOT / "config"}", "--local-config", "/opt/user-sources.yaml"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        'PYTHONPATH = "/opt/user-ac/src"\n',
        encoding="utf-8",
    )

    before_bytes = {
        "agy": agy_cfg.read_bytes(),
        "claude": claude_cfg.read_bytes(),
        "codex": codex_cfg.read_bytes(),
    }
    before_mtimes = {
        "agy": agy_cfg.stat().st_mtime_ns,
        "claude": claude_cfg.stat().st_mtime_ns,
        "codex": codex_cfg.stat().st_mtime_ns,
    }

    proc_prev = _run_uninstall(["--home", str(home)], env={"HOME": str(home)})
    assert proc_prev.returncode == 0, proc_prev.stderr
    assert "[KEEP]" in proc_prev.stdout
    assert "not managed by this installation" in proc_prev.stdout
    assert agy_cfg.read_bytes() == before_bytes["agy"]
    assert claude_cfg.read_bytes() == before_bytes["claude"]
    assert codex_cfg.read_bytes() == before_bytes["codex"]

    proc_yes = _run_uninstall(["--yes", "--backup", "--home", str(home)], env={"HOME": str(home)})
    assert proc_yes.returncode == 0, proc_yes.stderr
    assert "[KEEP] agy MCP" in proc_yes.stdout
    assert "[KEEP] claude MCP" in proc_yes.stdout
    assert "[KEEP] codex MCP" in proc_yes.stdout
    assert agy_cfg.read_bytes() == before_bytes["agy"]
    assert claude_cfg.read_bytes() == before_bytes["claude"]
    assert codex_cfg.read_bytes() == before_bytes["codex"]
    assert agy_cfg.stat().st_mtime_ns == before_mtimes["agy"]
    assert claude_cfg.stat().st_mtime_ns == before_mtimes["claude"]
    assert codex_cfg.stat().st_mtime_ns == before_mtimes["codex"]
    assert list(agy_cfg.parent.glob("*.bak.*")) == []
    assert list(claude_cfg.parent.glob(".claude.json.bak.*")) == []
    assert list(codex_cfg.parent.glob("*.bak.*")) == []

    # Extra key / extra env var / unexpected TOML subtable also classified as foreign and preserved
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    agy_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/venv/bin/python",
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg),
                        ],
                        "env": {
                            "PYTHONPATH": str(REPO_ROOT / "src"),
                            "USER_CUSTOM_VAR": "keep",
                        },
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    codex_cfg.write_text(
        "[mcp_servers.agent-context]\n"
        'command = "/opt/venv/bin/python"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        f'"{REPO_ROOT / "config"}", "--local-config", "{local_cfg}"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        f'PYTHONPATH = "{REPO_ROOT / "src"}"\n'
        "\n"
        "[mcp_servers.agent-context.extra]\n"
        "keep = true\n",
        encoding="utf-8",
    )
    agy_extra_before = agy_cfg.read_bytes()
    codex_extra_before = codex_cfg.read_bytes()

    proc_extra = _run_uninstall(
        ["--yes", "--home", str(home), "--venv-dir", "/opt/venv"],
        env={"HOME": str(home)},
    )
    assert proc_extra.returncode == 0, proc_extra.stderr
    assert agy_cfg.read_bytes() == agy_extra_before
    assert codex_cfg.read_bytes() == codex_extra_before


def test_b1_mixed_mcp_ownership_removes_only_managed_entry(tmp_path: Path) -> None:
    """B1 regression: removes ONLY this installer's agy entry while preserving foreign claude & codex entries."""
    home = make_isolated_home(tmp_path, "home-b1-mixed")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    # Replace claude and codex agent-context entries with foreign entries; keep agy managed
    paths["claude_cfg"].write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/user-owned/custom-mcp",
                        "args": ["--custom"],
                    },
                    "other-claude-mcp": {
                        "command": "/usr/local/bin/other-claude",
                        "args": ["--stdio"],
                    },
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    paths["codex_cfg"].write_text(
        "# Foreign codex entry\n"
        "[mcp_servers.agent-context]\n"
        'command = "/opt/foreign/.venv/bin/python"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        '"/opt/foreign/config", "--local-config", "/opt/foreign/sources.local.yaml"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        'PYTHONPATH = "/opt/foreign/src"\n',
        encoding="utf-8",
    )

    claude_before = paths["claude_cfg"].read_bytes()
    codex_before = paths["codex_cfg"].read_bytes()
    claude_mtime = paths["claude_cfg"].stat().st_mtime_ns
    codex_mtime = paths["codex_cfg"].stat().st_mtime_ns

    proc = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert "[OK] mcp (agy): removed" in proc.stdout
    assert "[KEEP] claude MCP" in proc.stdout
    assert "[KEEP] codex MCP" in proc.stdout

    # agy managed entry removed, other-server preserved
    agy_parsed = json.loads(paths["agy_cfg"].read_text(encoding="utf-8"))
    assert "agent-context" not in agy_parsed["mcpServers"]
    assert agy_parsed["mcpServers"]["other-server"]["command"] == "/usr/local/bin/other-mcp"

    # Foreign claude and codex configs untouched byte-for-byte
    assert paths["claude_cfg"].read_bytes() == claude_before
    assert paths["codex_cfg"].read_bytes() == codex_before
    assert paths["claude_cfg"].stat().st_mtime_ns == claude_mtime
    assert paths["codex_cfg"].stat().st_mtime_ns == codex_mtime


def test_b2_foreign_hooks_preserved_unit_and_cli(tmp_path: Path) -> None:
    """B2 regression: direct unit & CLI checks preserve hooks belonging to other installations."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("ac_hooks_remove_mod", HOOKS_REMOVE_PY)
    assert spec is not None and spec.loader is not None
    hooks_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hooks_mod)

    expected_ac_python = "/opt/this-ac/.venv/bin/python"
    expected_ac_root = "/opt/this-ac"
    expected_config_dir = "/opt/this-ac/config"
    expected_local_config = "/opt/this-home/.config/agent-context/sources.local.yaml"

    foreign_settings = {
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                "PYTHONPATH=/opt/user-ac/src /opt/user-ac/.venv/bin/python "
                                "-B -m agent_context.cli hook session-start "
                                "--config-dir /opt/user-config --local-config /opt/user-sources.yaml"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                "agent-context hook session-start "
                                f"--config-dir {expected_config_dir} --local-config {expected_local_config}"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"FOO=1 PYTHONPATH={expected_ac_root}/src {expected_ac_root}/.venv/bin/python "
                                "-B -m agent_context.cli hook session-start "
                                f"--config-dir {expected_config_dir} --local-config {expected_local_config}"
                            ),
                        },
                    ]
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "Write|Edit|NotebookEdit",
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                "PYTHONPATH=/opt/user-ac/src /opt/user-ac/.venv/bin/python "
                                "-B -m agent_context.cli hook post-tool-use "
                                "--config-dir /opt/user-config --local-config /opt/user-sources.yaml"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={expected_ac_root}/src {expected_ac_root}/.venv/bin/python "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {expected_config_dir} --local-config /opt/other-sources.yaml"
                            ),
                        },
                        {
                            "type": "command",
                            "timeout": 5000,
                            "command": (
                                f"PYTHONPATH={expected_ac_root}/src {expected_ac_root}/.venv/bin/python "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {expected_config_dir} --local-config {expected_local_config}"
                            ),
                        },
                    ],
                }
            ],
        }
    }

    after, changed = hooks_mod.remove_installer_hooks(
        foreign_settings,
        expected_ac_python=expected_ac_python,
        expected_config_dir=expected_config_dir,
        expected_local_config=expected_local_config,
        expected_ac_root=expected_ac_root,
    )
    assert changed is False
    assert after == foreign_settings

    settings_file = tmp_path / "foreign_settings.json"
    raw_before = json.dumps(foreign_settings, indent=2) + "\n"
    settings_file.write_text(raw_before, encoding="utf-8")
    mtime_before = settings_file.stat().st_mtime_ns

    cli_args = [
        "--settings",
        str(settings_file),
        "--ac-python",
        expected_ac_python,
        "--ac-root",
        expected_ac_root,
        "--config-dir",
        expected_config_dir,
        "--local-config",
        expected_local_config,
    ]
    p_check = _run_hooks_remove([*cli_args, "--check"])
    assert p_check.returncode == 0, p_check.stderr
    assert p_check.stdout.strip() == "unchanged"

    p_apply = _run_hooks_remove([*cli_args, "--apply", "--backup"])
    assert p_apply.returncode == 0, p_apply.stderr
    assert p_apply.stdout.strip() == "unchanged"
    assert settings_file.read_text(encoding="utf-8") == raw_before
    assert settings_file.stat().st_mtime_ns == mtime_before
    assert list(tmp_path.glob("foreign_settings.json.bak.*")) == []


def test_b2_mixed_hooks_ownership_removes_only_this_installation(tmp_path: Path) -> None:
    """B2 regression E2E: uninstall.sh removes ONLY this installation's hooks and keeps /opt/user-ac hooks."""
    home = make_isolated_home(tmp_path, "home-b2-mixed")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    foreign_post_cmd = (
        "PYTHONPATH=/opt/user-ac/src /opt/user-ac/.venv/bin/python "
        "-B -m agent_context.cli hook post-tool-use "
        "--config-dir /opt/user-config --local-config /opt/user-sources.yaml"
    )
    foreign_session_cmd = (
        "PYTHONPATH=/opt/user-ac/src /opt/user-ac/.venv/bin/python "
        "-B -m agent_context.cli hook session-start "
        "--config-dir /opt/user-config --local-config /opt/user-sources.yaml"
    )

    settings_data = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    # Add foreign hooks as standalone entries AND mixed inside this installation's wrapper entries
    for entry in settings_data["hooks"]["PostToolUse"]:
        if any(str(REPO_ROOT / "config") in item.get("command", "") for item in entry.get("hooks", [])):
            entry["hooks"].append({"type": "command", "command": foreign_post_cmd})
    settings_data["hooks"]["PostToolUse"].append(
        {
            "matcher": "Write|Edit|NotebookEdit",
            "hooks": [{"type": "command", "command": foreign_post_cmd}],
        }
    )
    settings_data["hooks"]["SessionStart"].append(
        {
            "hooks": [{"type": "command", "command": foreign_session_cmd}],
        }
    )
    paths["settings_path"].write_text(json.dumps(settings_data, indent=2) + "\n", encoding="utf-8")
    paths["settings_path"].chmod(0o600)

    proc = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr

    after = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    post_cmds = [
        item["command"]
        for entry in after["hooks"]["PostToolUse"]
        for item in entry["hooks"]
    ]
    session_cmds = [
        item["command"]
        for entry in after["hooks"]["SessionStart"]
        for item in entry["hooks"]
    ]

    # THIS installation's hooks are completely removed
    assert all(str(REPO_ROOT / "config") not in c for c in post_cmds)
    assert all(str(REPO_ROOT / "config") not in c for c in session_cmds)

    # Foreign /opt/user-ac hooks and user custom hooks are completely preserved
    assert post_cmds.count(foreign_post_cmd) == 2
    assert 'echo "agent-context custom notice"' in post_cmds
    assert foreign_session_cmd in session_cmds
    assert "/usr/local/bin/my-agent-context-helper --start" in session_cmds

    # Second run is idempotent and does not rewrite settings.json
    settings_before_rerun = paths["settings_path"].read_bytes()
    settings_mtime_before_rerun = paths["settings_path"].stat().st_mtime_ns
    proc_rerun = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc_rerun.returncode == 0, proc_rerun.stderr
    assert paths["settings_path"].read_bytes() == settings_before_rerun
    assert paths["settings_path"].stat().st_mtime_ns == settings_mtime_before_rerun


def test_r2_b1_executable_only_replacement_preserved_in_mcp_json_and_toml(tmp_path: Path) -> None:
    """R2 B1 regression: replacing ONLY the MCP executable preserves JSON & TOML byte-for-byte."""
    home = make_isolated_home(tmp_path, "home-r2-b1-mcp")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)
    local_cfg = paths["local_cfg"]

    # Mutate ONLY command -> /opt/user-owned/custom-mcp; keep args & PYTHONPATH 100% identical to THIS installation
    for key in ("agy_cfg", "claude_cfg"):
        data = json.loads(paths[key].read_text(encoding="utf-8"))
        assert data["mcpServers"]["agent-context"]["command"] == str(py_stub)
        data["mcpServers"]["agent-context"]["command"] = "/opt/user-owned/custom-mcp"
        paths[key].write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    codex_raw = paths["codex_cfg"].read_text(encoding="utf-8")
    assert f'command = "{py_stub}"' in codex_raw
    paths["codex_cfg"].write_text(
        codex_raw.replace(f'command = "{py_stub}"', 'command = "/opt/user-owned/custom-mcp"', 1),
        encoding="utf-8",
    )

    before_bytes = {k: paths[k].read_bytes() for k in ("agy_cfg", "claude_cfg", "codex_cfg")}
    before_mtimes = {k: paths[k].stat().st_mtime_ns for k in ("agy_cfg", "claude_cfg", "codex_cfg")}

    proc = _run_uninstall(
        ["--yes", "--backup", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert "[KEEP] agy MCP" in proc.stdout
    assert "[KEEP] claude MCP" in proc.stdout
    assert "[KEEP] codex MCP" in proc.stdout
    for key in ("agy_cfg", "claude_cfg", "codex_cfg"):
        assert paths[key].read_bytes() == before_bytes[key], f"{key} was unexpectedly modified"
        assert paths[key].stat().st_mtime_ns == before_mtimes[key], f"{key} mtime changed"
    assert list(paths["agy_cfg"].parent.glob("*.bak.*")) == []
    assert list(paths["claude_cfg"].parent.glob(".claude.json.bak.*")) == []
    assert list(paths["codex_cfg"].parent.glob("*.bak.*")) == []

    # Default expected executable (<repo>/.venv/bin/python) without --python/--venv-dir:
    # removes entry matching <repo>/.venv/bin/python while preserving /opt/user-owned/custom-mcp
    default_home = make_isolated_home(tmp_path, "home-r2-b1-default-venv")
    default_local_cfg = default_home / ".config" / "agent-context" / "sources.local.yaml"
    default_py = str(REPO_ROOT / ".venv" / "bin" / "python")
    default_agy = default_home / ".gemini" / "config" / "mcp_config.json"
    default_claude = default_home / ".claude.json"
    default_agy.parent.mkdir(parents=True, exist_ok=True)
    default_agy.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": default_py,
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(default_local_cfg),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    },
                    "other": {"command": "/usr/local/bin/other"},
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    default_claude.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": "/opt/user-owned/custom-mcp",
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(default_local_cfg),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    default_claude_before = default_claude.read_bytes()

    proc_default = _run_uninstall(
        ["--yes", "--agents", "agy,claude", "--home", str(default_home)],
        env={"HOME": str(default_home)},
    )
    assert proc_default.returncode == 0, proc_default.stderr
    assert "[OK] mcp (agy): removed" in proc_default.stdout
    assert "[KEEP] claude MCP" in proc_default.stdout
    assert "agent-context" not in json.loads(default_agy.read_text(encoding="utf-8"))["mcpServers"]
    assert default_claude.read_bytes() == default_claude_before
    assert local_cfg.is_file()


def test_r2_b1_executable_only_replacement_preserved_in_claude_hooks_unit_and_e2e(
    tmp_path: Path,
) -> None:
    """R2 B1 regression: replacing ONLY the hook executable preserves Claude hooks (unit & E2E)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("ac_hooks_remove_r2", HOOKS_REMOVE_PY)
    assert spec is not None and spec.loader is not None
    hooks_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hooks_mod)

    expected_ac_root = "/opt/this-ac"
    expected_ac_python = "/opt/this-ac/.venv/bin/python"
    expected_config_dir = "/opt/this-ac/config"
    expected_local_config = "/opt/this-home/.config/agent-context/sources.local.yaml"

    # Part 1: Direct unit test where ONLY the executable is /opt/user-owned/custom-hook
    custom_only_settings = {
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": "Write|Edit|NotebookEdit",
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={expected_ac_root}/src /opt/user-owned/custom-hook "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {expected_config_dir} --local-config {expected_local_config}"
                            ),
                        }
                    ],
                }
            ],
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={expected_ac_root}/src /opt/user-owned/custom-hook "
                                "-B -m agent_context.cli hook session-start "
                                f"--config-dir {expected_config_dir} --local-config {expected_local_config}"
                            ),
                        }
                    ]
                }
            ],
        }
    }
    after_unit, changed_unit = hooks_mod.remove_installer_hooks(
        custom_only_settings,
        expected_ac_python=expected_ac_python,
        expected_config_dir=expected_config_dir,
        expected_local_config=expected_local_config,
        expected_ac_root=expected_ac_root,
    )
    assert changed_unit is False
    assert after_unit == custom_only_settings

    # Part 2: E2E with ONLY executable replaced in settings.json -> preserved byte-for-byte
    home = make_isolated_home(tmp_path, "home-r2-b1-hooks")
    paths = _seed_user_entries_before_install(home)
    py_stub = _install_all_agents_with_hooks(tmp_path, home)

    orig_settings_text = paths["settings_path"].read_text(encoding="utf-8")
    assert str(py_stub) in orig_settings_text
    custom_settings_text = orig_settings_text.replace(str(py_stub), "/opt/user-owned/custom-hook")
    paths["settings_path"].write_text(custom_settings_text, encoding="utf-8")
    paths["settings_path"].chmod(0o600)

    before_bytes = paths["settings_path"].read_bytes()
    before_mtime = paths["settings_path"].stat().st_mtime_ns

    proc_custom_only = _run_uninstall(
        ["--yes", "--backup", "--agents", "claude", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc_custom_only.returncode == 0, proc_custom_only.stderr
    assert "[OK] hooks (claude): unchanged" in proc_custom_only.stdout
    assert paths["settings_path"].read_bytes() == before_bytes
    assert paths["settings_path"].stat().st_mtime_ns == before_mtime
    assert list(paths["settings_path"].parent.glob("settings.json.bak.*")) == []

    # Part 3: Mixed genuine installer hook + custom-hook (identical paths) -> ONLY genuine hook removed
    home_mixed = make_isolated_home(tmp_path, "home-r2-b1-hooks-mixed")
    paths_mixed = _seed_user_entries_before_install(home_mixed)
    py_stub_mixed = _install_all_agents_with_hooks(tmp_path, home_mixed)

    mixed_data = json.loads(paths_mixed["settings_path"].read_text(encoding="utf-8"))
    custom_post_cmd = None
    custom_session_cmd = None
    for entry in mixed_data["hooks"]["PostToolUse"]:
        for item in list(entry.get("hooks", [])):
            if str(py_stub_mixed) in item.get("command", ""):
                custom_post_cmd = item["command"].replace(str(py_stub_mixed), "/opt/user-owned/custom-hook", 1)
                entry["hooks"].append({"type": "command", "command": custom_post_cmd})
    for entry in mixed_data["hooks"]["SessionStart"]:
        for item in list(entry.get("hooks", [])):
            if str(py_stub_mixed) in item.get("command", ""):
                custom_session_cmd = item["command"].replace(str(py_stub_mixed), "/opt/user-owned/custom-hook", 1)
                entry["hooks"].append({"type": "command", "command": custom_session_cmd})
    assert custom_post_cmd is not None and custom_session_cmd is not None
    paths_mixed["settings_path"].write_text(json.dumps(mixed_data, indent=2) + "\n", encoding="utf-8")

    proc_mixed = _run_uninstall(
        ["--yes", "--agents", "claude", "--home", str(home_mixed), "--python", str(py_stub_mixed)],
        env={"HOME": str(home_mixed)},
    )
    assert proc_mixed.returncode == 0, proc_mixed.stderr
    assert "[OK] hooks (claude): removed" in proc_mixed.stdout

    after_mixed = json.loads(paths_mixed["settings_path"].read_text(encoding="utf-8"))
    remaining_post = [
        item["command"]
        for entry in after_mixed["hooks"]["PostToolUse"]
        for item in entry["hooks"]
    ]
    remaining_session = [
        item["command"]
        for entry in after_mixed["hooks"]["SessionStart"]
        for item in entry["hooks"]
    ]
    assert custom_post_cmd in remaining_post
    assert custom_session_cmd in remaining_session
    assert all(str(py_stub_mixed) not in c for c in remaining_post)
    assert all(str(py_stub_mixed) not in c for c in remaining_session)


def test_r2_b1_symlinked_venv_python_non_conflation_mcp_and_hooks(tmp_path: Path) -> None:
    """R2 B1 regression: <venv>/bin/python symlink does NOT conflate with its underlying real binary target."""
    # Create underlying real Python target and a venv symlink pointing to it (like real Python venvs)
    real_target_py = _make_python_stub(tmp_path / "real-py-dir" / "python3.14")
    real_target_same_base = _make_python_stub(tmp_path / "real-py-same-base" / "python")

    venv_dir = tmp_path / "my-venv"
    venv_bin = venv_dir / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    venv_python = venv_bin / "python"
    venv_python.symlink_to(real_target_py)

    # Also create a parent-dir symlink to verify (realpath(dirname), basename) matching works
    alias_venv = tmp_path / "alias-venv"
    alias_venv.symlink_to(venv_dir)
    alias_venv_python = alias_venv / "bin" / "python"

    # Sanity check: realpath of venv_python equals realpath of real_target_py
    assert os.path.realpath(venv_python) == os.path.realpath(real_target_py)

    home = make_isolated_home(tmp_path, "home-r2-b1-symlink")
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    claude_cfg = home / ".claude.json"
    codex_cfg = home / ".codex" / "config.toml"
    settings_path = home / ".claude" / "settings.json"

    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    # agy uses <alias-venv>/bin/python (parent symlink -> MUST be removed)
    agy_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(alias_venv_python),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    },
                    "keep-agy": {"command": "/usr/local/bin/keep-agy"},
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # claude uses underlying real_target_py directly -> MUST be preserved (NOT conflated!)
    claude_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(real_target_py),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # codex uses underlying real_target_py directly -> MUST be preserved (NOT conflated!)
    codex_cfg.write_text(
        "[mcp_servers.agent-context]\n"
        f'command = "{real_target_py}"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        f'"{REPO_ROOT / "config"}", "--local-config", "{local_cfg}"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        f'PYTHONPATH = "{REPO_ROOT / "src"}"\n',
        encoding="utf-8",
    )

    # settings.json contains BOTH <venv>/bin/python hook (remove) AND real_target_py hook (keep!)
    venv_post_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {venv_python} -B -m agent_context.cli "
        f"hook post-tool-use --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    target_post_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {real_target_py} -B -m agent_context.cli "
        f"hook post-tool-use --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    alias_session_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {alias_venv_python} -B -m agent_context.cli "
        f"hook session-start --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    target_session_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {real_target_py} -B -m agent_context.cli "
        f"hook session-start --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Write|Edit|NotebookEdit",
                            "hooks": [
                                {"type": "command", "command": venv_post_cmd},
                                {"type": "command", "command": target_post_cmd},
                            ],
                        }
                    ],
                    "SessionStart": [
                        {
                            "hooks": [
                                {"type": "command", "command": alias_session_cmd},
                                {"type": "command", "command": target_session_cmd},
                            ]
                        }
                    ],
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    claude_before = claude_cfg.read_bytes()
    codex_before = codex_cfg.read_bytes()

    # Run with --venv-dir <venv_dir>
    proc = _run_uninstall(
        ["--yes", "--home", str(home), "--venv-dir", str(venv_dir)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert "[OK] mcp (agy): removed" in proc.stdout
    assert "[KEEP] claude MCP" in proc.stdout
    assert "[KEEP] codex MCP" in proc.stdout
    assert "[OK] hooks (claude): removed" in proc.stdout

    # agy removed; claude & codex preserved byte-for-byte
    assert "agent-context" not in json.loads(agy_cfg.read_text(encoding="utf-8"))["mcpServers"]
    assert claude_cfg.read_bytes() == claude_before
    assert codex_cfg.read_bytes() == codex_before

    # hooks: ONLY venv_python & alias_venv_python hooks removed; real_target_py hooks preserved!
    after_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    post_cmds = [
        item["command"]
        for entry in after_settings["hooks"]["PostToolUse"]
        for item in entry["hooks"]
    ]
    session_cmds = [
        item["command"]
        for entry in after_settings["hooks"]["SessionStart"]
        for item in entry["hooks"]
    ]
    assert post_cmds == [target_post_cmd]
    assert session_cmds == [target_session_cmd]

    # Also test same-basename symlink target (venv2/bin/python -> real-py-same-base/python) with --venv alias
    venv2_dir = tmp_path / "my-venv-same-base"
    (venv2_dir / "bin").mkdir(parents=True, exist_ok=True)
    venv2_python = venv2_dir / "bin" / "python"
    venv2_python.symlink_to(real_target_same_base)

    home2 = make_isolated_home(tmp_path, "home-r2-b1-same-base")
    local_cfg2 = home2 / ".config" / "agent-context" / "sources.local.yaml"
    agy_cfg2 = home2 / ".gemini" / "config" / "mcp_config.json"
    claude_cfg2 = home2 / ".claude.json"
    agy_cfg2.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg2.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(venv2_python),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg2),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    claude_cfg2.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(real_target_same_base),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(REPO_ROOT / "config"),
                            "--local-config",
                            str(local_cfg2),
                        ],
                        "env": {"PYTHONPATH": str(REPO_ROOT / "src")},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    claude2_before = claude_cfg2.read_bytes()

    proc2 = _run_uninstall(
        ["--yes", "--agents", "agy,claude", "--home", str(home2), "--venv", str(venv2_dir)],
        env={"HOME": str(home2)},
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "[OK] mcp (agy): removed" in proc2.stdout
    assert "[KEEP] claude MCP" in proc2.stdout
    assert "agent-context" not in json.loads(agy_cfg2.read_text(encoding="utf-8"))["mcpServers"]
    assert claude_cfg2.read_bytes() == claude2_before


def test_r3_b1_symlink_dotdot_paths_preserved_in_mcp_and_hooks(tmp_path: Path) -> None:
    """R3 B1 regression: symlink + '..' paths whose lexical normpath matches expected paths MUST be preserved."""
    base = tmp_path.resolve()
    nested = base / "other" / "nested"
    nested.mkdir(parents=True, exist_ok=True)
    jump = base / "jump"
    jump.symlink_to(nested)

    expected_venv = base / "ac" / ".venv"
    expected_py = _make_python_stub(expected_venv / "bin" / "python")
    sym_dotdot_py = f"{jump}/../ac/.venv/bin/python"
    assert os.path.normpath(sym_dotdot_py) == str(expected_py)
    assert os.path.realpath(os.path.split(sym_dotdot_py)[0]) != os.path.realpath(
        str(expected_py.parent)
    )

    home = make_isolated_home(base, "home-r3-b1")
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    sym_dotdot_local_cfg = f"{jump}/../home-r3-b1/.config/agent-context/sources.local.yaml"
    assert os.path.normpath(sym_dotdot_local_cfg) == str(local_cfg)
    assert os.path.realpath(sym_dotdot_local_cfg) != os.path.realpath(str(local_cfg))

    ups = "../" * (len(jump.parts) - 1)
    repo_cfg = REPO_ROOT / "config"
    repo_src = REPO_ROOT / "src"
    sym_dotdot_repo_cfg = f"{jump}/{ups}{str(repo_cfg).lstrip('/')}"
    sym_dotdot_repo_src = f"{jump}/{ups}{str(repo_src).lstrip('/')}"
    assert os.path.normpath(sym_dotdot_repo_cfg) == str(repo_cfg)
    assert os.path.realpath(sym_dotdot_repo_cfg) != os.path.realpath(str(repo_cfg))
    assert os.path.normpath(sym_dotdot_repo_src) == str(repo_src)
    assert os.path.realpath(sym_dotdot_repo_src) != os.path.realpath(str(repo_src))

    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    claude_cfg = home / ".claude.json"
    codex_cfg = home / ".codex" / "config.toml"
    settings_path = home / ".claude" / "settings.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. MCP JSON (agy, claude) + 2. MCP TOML (codex) with symlink+.. executable
    mcp_json_payload = (
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": sym_dotdot_py,
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(repo_cfg),
                            "--local-config",
                            str(local_cfg),
                        ],
                        "env": {"PYTHONPATH": str(repo_src)},
                    }
                }
            },
            indent=2,
        )
        + "\n"
    )
    agy_cfg.write_text(mcp_json_payload, encoding="utf-8")
    claude_cfg.write_text(mcp_json_payload, encoding="utf-8")
    codex_cfg.write_text(
        "[mcp_servers.agent-context]\n"
        f'command = "{sym_dotdot_py}"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        f'"{repo_cfg}", "--local-config", "{local_cfg}"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        f'PYTHONPATH = "{repo_src}"\n',
        encoding="utf-8",
    )

    # 3. Claude hooks E2E with symlink+.. in executable, --config-dir, --local-config, and PYTHONPATH
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Write|Edit|NotebookEdit",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={repo_src} {sym_dotdot_py} "
                                        "-B -m agent_context.cli hook post-tool-use "
                                        f"--config-dir {repo_cfg} --local-config {local_cfg}"
                                    ),
                                },
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={repo_src} {expected_py} "
                                        "-B -m agent_context.cli hook post-tool-use "
                                        f"--config-dir {sym_dotdot_repo_cfg} --local-config {local_cfg}"
                                    ),
                                },
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={repo_src} {expected_py} "
                                        "-B -m agent_context.cli hook post-tool-use "
                                        f"--config-dir {repo_cfg} --local-config {sym_dotdot_local_cfg}"
                                    ),
                                },
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={sym_dotdot_repo_src} {expected_py} "
                                        "-B -m agent_context.cli hook post-tool-use "
                                        f"--config-dir {repo_cfg} --local-config {local_cfg}"
                                    ),
                                },
                            ],
                        }
                    ],
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={repo_src} {sym_dotdot_py} "
                                        "-B -m agent_context.cli hook session-start "
                                        f"--config-dir {repo_cfg} --local-config {local_cfg}"
                                    ),
                                },
                                {
                                    "type": "command",
                                    "command": (
                                        f"PYTHONPATH={sym_dotdot_repo_src} {expected_py} "
                                        "-B -m agent_context.cli hook session-start "
                                        f"--config-dir {repo_cfg} --local-config {local_cfg}"
                                    ),
                                },
                            ]
                        }
                    ],
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    agy_before = agy_cfg.read_bytes()
    claude_before = claude_cfg.read_bytes()
    codex_before = codex_cfg.read_bytes()
    settings_before = settings_path.read_bytes()

    proc = _run_uninstall(
        ["--yes", "--backup", "--home", str(home), "--venv-dir", str(expected_venv)],
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert "[KEEP] agy MCP" in proc.stdout
    assert "[KEEP] claude MCP" in proc.stdout
    assert "[KEEP] codex MCP" in proc.stdout
    assert "[OK] hooks (claude): unchanged" in proc.stdout

    assert agy_cfg.read_bytes() == agy_before
    assert claude_cfg.read_bytes() == claude_before
    assert codex_cfg.read_bytes() == codex_before
    assert settings_path.read_bytes() == settings_before
    assert list(home.rglob("*.bak.*")) == []

    # 4. MCP JSON + TOML with exact executable but symlink+.. in --config-dir, --local-config, PYTHONPATH
    home2 = make_isolated_home(base, "home-r3-b1-args")
    local_cfg2 = home2 / ".config" / "agent-context" / "sources.local.yaml"
    sym_dotdot_local_cfg2 = f"{jump}/../home-r3-b1-args/.config/agent-context/sources.local.yaml"
    assert os.path.normpath(sym_dotdot_local_cfg2) == str(local_cfg2)
    assert os.path.realpath(sym_dotdot_local_cfg2) != os.path.realpath(str(local_cfg2))

    agy_cfg2 = home2 / ".gemini" / "config" / "mcp_config.json"
    claude_cfg2 = home2 / ".claude.json"
    codex_cfg2 = home2 / ".codex" / "config.toml"
    agy_cfg2.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg2.parent.mkdir(parents=True, exist_ok=True)

    agy_cfg2.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(expected_py),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            sym_dotdot_repo_cfg,
                            "--local-config",
                            str(local_cfg2),
                        ],
                        "env": {"PYTHONPATH": str(repo_src)},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    claude_cfg2.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": str(expected_py),
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            str(repo_cfg),
                            "--local-config",
                            sym_dotdot_local_cfg2,
                        ],
                        "env": {"PYTHONPATH": str(repo_src)},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    codex_cfg2.write_text(
        "[mcp_servers.agent-context]\n"
        f'command = "{expected_py}"\n'
        'args = ["-B", "-m", "agent_context.cli", "mcp", "--config-dir", '
        f'"{repo_cfg}", "--local-config", "{local_cfg2}"]\n'
        "\n"
        "[mcp_servers.agent-context.env]\n"
        f'PYTHONPATH = "{sym_dotdot_repo_src}"\n',
        encoding="utf-8",
    )

    agy2_before = agy_cfg2.read_bytes()
    claude2_before = claude_cfg2.read_bytes()
    codex2_before = codex_cfg2.read_bytes()

    proc2 = _run_uninstall(
        ["--yes", "--home", str(home2), "--venv-dir", str(expected_venv)],
        env={"HOME": str(home2)},
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "[KEEP] agy MCP" in proc2.stdout
    assert "[KEEP] claude MCP" in proc2.stdout
    assert "[KEEP] codex MCP" in proc2.stdout
    assert agy_cfg2.read_bytes() == agy2_before
    assert claude_cfg2.read_bytes() == claude2_before
    assert codex_cfg2.read_bytes() == codex2_before

    # 5. Claude hooks unit verification (remove_installer_hooks + path helpers directly)
    import importlib.util

    spec = importlib.util.spec_from_file_location("ac_hooks_remove_r3_b1", HOOKS_REMOVE_PY)
    assert spec is not None and spec.loader is not None
    hooks_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hooks_mod)
    unit_ac_root = base / "ac"
    unit_cfg_dir = unit_ac_root / "config"
    unit_src_dir = unit_ac_root / "src"
    unit_local_cfg = base / "home-unit" / ".config" / "agent-context" / "sources.local.yaml"

    sym_unit_cfg = f"{jump}/../ac/config"
    sym_unit_src = f"{jump}/../ac/src"
    sym_unit_local = f"{jump}/../home-unit/.config/agent-context/sources.local.yaml"

    assert hooks_mod._exec_paths_match(sym_dotdot_py, str(expected_py)) is False
    assert hooks_mod._paths_match(sym_unit_cfg, str(unit_cfg_dir)) is False
    assert hooks_mod._paths_match(sym_unit_src, str(unit_src_dir)) is False
    assert hooks_mod._paths_match(sym_unit_local, str(unit_local_cfg)) is False

    unit_settings = {
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": "Write|Edit|NotebookEdit",
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={unit_src_dir} {sym_dotdot_py} "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {unit_cfg_dir} --local-config {unit_local_cfg}"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={unit_src_dir} {expected_py} "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {sym_unit_cfg} --local-config {unit_local_cfg}"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={unit_src_dir} {expected_py} "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {unit_cfg_dir} --local-config {sym_unit_local}"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={sym_unit_src} {expected_py} "
                                "-B -m agent_context.cli hook post-tool-use "
                                f"--config-dir {unit_cfg_dir} --local-config {unit_local_cfg}"
                            ),
                        },
                    ],
                }
            ],
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={unit_src_dir} {sym_dotdot_py} "
                                "-B -m agent_context.cli hook session-start "
                                f"--config-dir {unit_cfg_dir} --local-config {unit_local_cfg}"
                            ),
                        },
                        {
                            "type": "command",
                            "command": (
                                f"PYTHONPATH={sym_unit_src} {expected_py} "
                                "-B -m agent_context.cli hook session-start "
                                f"--config-dir {sym_unit_cfg} --local-config {sym_unit_local}"
                            ),
                        },
                    ]
                }
            ],
        }
    }
    after_unit, changed_unit = hooks_mod.remove_installer_hooks(
        unit_settings,
        expected_ac_python=str(expected_py),
        expected_config_dir=str(unit_cfg_dir),
        expected_local_config=str(unit_local_cfg),
        expected_ac_root=str(unit_ac_root),
    )
    assert changed_unit is False
    assert after_unit == unit_settings


def test_final_b1_custom_config_dir_install_and_uninstall_preserves_foreign(
    tmp_path: Path,
) -> None:
    """Final Audit B1 regression: install.sh --config-dir pairs cleanly with uninstall.sh --config-dir."""
    custom_cfg = tmp_path / "custom-config"
    custom_cfg.mkdir(parents=True, exist_ok=True)
    for fname in (
        "source-policies.yaml",
        "metadata-overrides.yaml",
        "auto-hint.yaml",
        "ranker.yaml",
    ):
        src_yaml = REPO_ROOT / "config" / fname
        if src_yaml.is_file():
            shutil.copy2(src_yaml, custom_cfg / fname)

    home = make_isolated_home(tmp_path, "home-final-b1-config-dir")
    paths = _seed_user_entries_before_install(home)
    py_stub = _make_python_stub(tmp_path / "py-stub-final-b1")

    # 1. Install with real install.sh using custom --config-dir
    proc_install = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--skip-venv",
            "--skip-rebuild",
            "--config-dir",
            str(custom_cfg),
            "--python",
            str(py_stub),
            "--home",
            str(home),
        ],
        env={
            "HOME": str(home),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    assert proc_install.returncode == 0, (
        f"install.sh failed: stdout={proc_install.stdout!r}\nstderr={proc_install.stderr!r}"
    )

    # Confirm custom_cfg was written into all 3 MCP configs and Claude hooks
    agy_installed = json.loads(paths["agy_cfg"].read_text(encoding="utf-8"))
    claude_installed = json.loads(paths["claude_cfg"].read_text(encoding="utf-8"))
    codex_installed = tomllib.loads(paths["codex_cfg"].read_text(encoding="utf-8"))
    assert str(custom_cfg) in agy_installed["mcpServers"]["agent-context"]["args"]
    assert str(custom_cfg) in claude_installed["mcpServers"]["agent-context"]["args"]
    assert str(custom_cfg) in codex_installed["mcp_servers"]["agent-context"]["args"]
    assert str(custom_cfg) in paths["settings_path"].read_text(encoding="utf-8")

    # 2. Seed foreign-config-dir hook (/opt/other-config) alongside custom_cfg hook + custom user hooks
    local_cfg = paths["local_cfg"]
    other_cfg_post_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {py_stub} -B -m agent_context.cli "
        f"hook post-tool-use --config-dir /opt/other-config --local-config {local_cfg}"
    )
    other_cfg_session_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {py_stub} -B -m agent_context.cli "
        f"hook session-start --config-dir /opt/other-config --local-config {local_cfg}"
    )
    settings_data = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    settings_data["hooks"]["PostToolUse"].append(
        {
            "matcher": "Write|Edit|NotebookEdit",
            "hooks": [{"type": "command", "command": other_cfg_post_cmd}],
        }
    )
    settings_data["hooks"]["SessionStart"].append(
        {
            "hooks": [{"type": "command", "command": other_cfg_session_cmd}],
        }
    )
    paths["settings_path"].write_text(json.dumps(settings_data, indent=2) + "\n", encoding="utf-8")
    paths["settings_path"].chmod(0o600)

    # 3. Preview with --config-dir shows config_dir and would remove, with zero writes
    before_preview = tree_hashes(home)
    proc_preview = _run_uninstall(
        ["--home", str(home), "--python", str(py_stub), "--config-dir", str(custom_cfg)],
        env={"HOME": str(home)},
    )
    assert proc_preview.returncode == 0, proc_preview.stderr
    assert f"config_dir: {custom_cfg}" in proc_preview.stdout
    assert "would remove" in proc_preview.stdout
    assert tree_hashes(home) == before_preview

    # 4. Uninstall WITHOUT --config-dir (defaults to <repo>/config) MUST preserve <custom_cfg> MCP & hooks
    before_default_uninstall = tree_hashes(home)
    proc_without_flag = _run_uninstall(
        ["--yes", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc_without_flag.returncode == 0, proc_without_flag.stderr
    assert "[KEEP] agy MCP" in proc_without_flag.stdout
    assert "[KEEP] claude MCP" in proc_without_flag.stdout
    assert "[KEEP] codex MCP" in proc_without_flag.stdout
    assert "[OK] hooks (claude): unchanged" in proc_without_flag.stdout
    assert tree_hashes(home) == before_default_uninstall

    # Also seed a default <repo>/config hook to prove --config-dir <custom_cfg> preserves it as foreign
    default_cfg_post_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {py_stub} -B -m agent_context.cli "
        f"hook post-tool-use --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    default_cfg_session_cmd = (
        f"PYTHONPATH={REPO_ROOT / 'src'} {py_stub} -B -m agent_context.cli "
        f"hook session-start --config-dir {REPO_ROOT / 'config'} --local-config {local_cfg}"
    )
    settings_data = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    settings_data["hooks"]["PostToolUse"].append(
        {
            "matcher": "Write|Edit|NotebookEdit",
            "hooks": [{"type": "command", "command": default_cfg_post_cmd}],
        }
    )
    settings_data["hooks"]["SessionStart"].append(
        {
            "hooks": [{"type": "command", "command": default_cfg_session_cmd}],
        }
    )
    paths["settings_path"].write_text(json.dumps(settings_data, indent=2) + "\n", encoding="utf-8")
    paths["settings_path"].chmod(0o600)

    # 5. Uninstall WITH --config-dir <custom_cfg>/ (trailing slash stripped) removes ONLY custom_cfg entries
    proc_with_flag = _run_uninstall(
        ["--yes", "--config-dir", f"{custom_cfg}/", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc_with_flag.returncode == 0, proc_with_flag.stderr
    assert "[OK] mcp (agy): removed" in proc_with_flag.stdout
    assert "[OK] mcp (claude): removed" in proc_with_flag.stdout
    assert "[OK] mcp (codex): removed" in proc_with_flag.stdout
    assert "[OK] hooks (claude): removed" in proc_with_flag.stdout

    # All 3 agents' agent-context MCP entries removed while other MCP servers preserved
    agy_after = json.loads(paths["agy_cfg"].read_text(encoding="utf-8"))
    assert "agent-context" not in agy_after["mcpServers"]
    assert agy_after["mcpServers"]["other-server"]["command"] == "/usr/local/bin/other-mcp"

    claude_after = json.loads(paths["claude_cfg"].read_text(encoding="utf-8"))
    assert "agent-context" not in claude_after["mcpServers"]
    assert claude_after["mcpServers"]["other-claude-mcp"]["command"] == "/usr/local/bin/other-claude"

    codex_after = tomllib.loads(paths["codex_cfg"].read_text(encoding="utf-8"))
    assert "agent-context" not in codex_after.get("mcp_servers", {})
    assert codex_after["mcp_servers"]["other-codex-mcp"]["command"] == "/usr/local/bin/other-codex"

    # Claude hooks: custom_cfg hooks removed; user hooks + foreign-config-dir hooks preserved
    settings_after = json.loads(paths["settings_path"].read_text(encoding="utf-8"))
    post_cmds = [
        item["command"]
        for entry in settings_after["hooks"]["PostToolUse"]
        for item in entry["hooks"]
    ]
    session_cmds = [
        item["command"]
        for entry in settings_after["hooks"]["SessionStart"]
        for item in entry["hooks"]
    ]
    assert all(str(custom_cfg) not in c for c in post_cmds)
    assert all(str(custom_cfg) not in c for c in session_cmds)
    assert 'echo "agent-context custom notice"' in post_cmds
    assert other_cfg_post_cmd in post_cmds
    assert default_cfg_post_cmd in post_cmds
    assert "/usr/local/bin/my-agent-context-helper --start" in session_cmds
    assert other_cfg_session_cmd in session_cmds
    assert default_cfg_session_cmd in session_cmds

    # 6. Idempotent on 2nd run (--config-dir=<custom_cfg> syntax too)
    after_first_hashes = tree_hashes(home)
    after_first_dirs = _tree_dirs(home)
    before_mtimes = {
        key: paths[key].stat().st_mtime_ns
        for key in ("agy_cfg", "claude_cfg", "codex_cfg", "settings_path", "local_cfg")
    }
    proc_second = _run_uninstall(
        ["--yes", f"--config-dir={custom_cfg}", "--home", str(home), "--python", str(py_stub)],
        env={"HOME": str(home)},
    )
    assert proc_second.returncode == 0, proc_second.stderr
    assert tree_hashes(home) == after_first_hashes
    assert _tree_dirs(home) == after_first_dirs
    for key, prev_mtime in before_mtimes.items():
        assert paths[key].stat().st_mtime_ns == prev_mtime, f"file unexpectedly rewritten: {key}"

    # 7. Invalid --config-dir values exit 2 with non-empty stderr and zero writes
    invalid_cases = [
        ["--config-dir", "", "--home", str(home)],
        ["--config-dir=", "--home", str(home)],
        ["--config-dir", "rel/cfg", "--home", str(home)],
        ["--config-dir", "/", "--home", str(home)],
        ["--config-dir", "/tmp/bad\npath", "--home", str(home)],
        ["--config-dir", "/tmp/bad\rpath", "--home", str(home)],
        ["--config-dir", "--yes", "--home", str(home)],
        ["--home", str(home), "--config-dir"],
    ]
    for cli_args in invalid_cases:
        proc_bad = _run_uninstall(cli_args, env={"HOME": str(home)})
        assert proc_bad.returncode == 2, (
            f"{cli_args}: expected rc=2, got {proc_bad.returncode}, stderr={proc_bad.stderr!r}"
        )
        assert proc_bad.stderr.strip() != "", f"{cli_args}: expected non-empty stderr"
        assert tree_hashes(home) == after_first_hashes, f"{cli_args}: modified files"
        assert _tree_dirs(home) == after_first_dirs, f"{cli_args}: modified dirs"

    # 8. --help lists --config-dir
    proc_help = _run_uninstall(["--help"], env={"HOME": str(home)})
    assert proc_help.returncode == 0, proc_help.stderr
    assert "--config-dir" in proc_help.stdout
    assert tree_hashes(home) == after_first_hashes
