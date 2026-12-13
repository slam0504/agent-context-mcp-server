"""Unit and integration tests for M5: CLI parser, interactive selection, and read-only status."""
from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    run_bash,
    tree_hashes,
)

CLI_LIB = REPO_ROOT / "lib" / "installer-cli.sh"
MCP_WRAPPER_LIB = REPO_ROOT / "lib" / "ac-mcp-config.sh"
FORBIDDEN_BASH_SYNTAX_RE = re.compile(r"declare\s+-A|\bmapfile\b|\breadarray\b")


def _all_entries(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(entry.relative_to(root).as_posix() for entry in root.rglob("*"))


def _make_executable(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_custom_adapter(
    agents_dir: Path,
    agent_id: str,
    *,
    label: str,
    cli_bin: str,
    relpath: str,
    fmt: str = "json",
    hooks: str = "no",
    source_kinds: str = "",
) -> Path:
    agents_dir.mkdir(parents=True, exist_ok=True)
    adapter = agents_dir / f"{agent_id}.sh"
    adapter.write_text(
        f"""# Custom adapter for {agent_id}
agent_{agent_id}_label() {{ printf '%s\\n' {shlex.quote(label)}; }}
agent_{agent_id}_cli_bin() {{ printf '%s\\n' {shlex.quote(cli_bin)}; }}
agent_{agent_id}_mcp_config_relpath() {{ printf '%s\\n' {shlex.quote(relpath)}; }}
agent_{agent_id}_mcp_config_format() {{ printf '%s\\n' {shlex.quote(fmt)}; }}
agent_{agent_id}_hooks_support() {{ printf '%s\\n' {shlex.quote(hooks)}; }}
agent_{agent_id}_source_kinds() {{ printf '%s\\n' {shlex.quote(source_kinds)}; }}
""",
        encoding="utf-8",
    )
    return adapter


def test_cli_lib_bash_syntax_and_no_forbidden_constructs() -> None:
    proc = run_bash(f"bash -n {shlex.quote(str(CLI_LIB))}")
    assert proc.returncode == 0, proc.stderr

    text = CLI_LIB.read_text(encoding="utf-8")
    assert not FORBIDDEN_BASH_SYNTAX_RE.search(text)
    assert "<<<" not in text


def test_sourcing_has_no_side_effects_and_guards_dependencies(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    before = tree_hashes(home)

    proc = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert proc.stderr == ""
    assert tree_hashes(home) == before

    # Verify sourcing again when functions already exist still leaves no side effects
    proc_double = run_bash(
        f"""
source {shlex.quote(str(REPO_ROOT / "lib" / "installer-lib.sh"))}
source {shlex.quote(str(MCP_WRAPPER_LIB))}
source {shlex.quote(str(CLI_LIB))}
type -t ac_cli_parse_args
type -t ac_cli_prompt_agents
type -t ac_cli_prompt_hooks
type -t ac_cli_run_status
""",
        env={"HOME": str(home)},
    )
    assert proc_double.returncode == 0
    assert proc_double.stderr == ""
    assert proc_double.stdout.strip().splitlines() == [
        "function",
        "function",
        "function",
        "function",
    ]


def test_usage_lists_all_supported_flags() -> None:
    proc = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_usage custom-install.sh"
    )
    assert proc.returncode == 0
    assert "Usage: custom-install.sh" in proc.stdout
    expected_flags = [
        "--agents",
        "--home",
        "--config-dir",
        "--local-config",
        "--venv",
        "--python",
        "--approved-memory-dir",
        "--review-memory-dir",
        "--scan-root",
        "--state-dir",
        "--db-path",
        "--with-hooks",
        "--no-hooks",
        "--skip-venv",
        "--skip-rebuild",
        "--non-interactive",
        "--dry-run",
        "--backup",
        "--status",
        "-h, --help",
    ]
    for flag in expected_flags:
        assert flag in proc.stdout, f"Missing {flag} in usage output"


def test_reset_options_restores_all_defaults() -> None:
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
AC_OPT_AGENTS="agy"
AC_OPT_HOME="/tmp/x"
AC_OPT_HOOKS="yes"
AC_OPT_SKIP_VENV=1
AC_OPT_SKIP_REBUILD=1
AC_OPT_NON_INTERACTIVE=1
AC_OPT_DRY_RUN=1
AC_OPT_BACKUP=1
AC_OPT_STATUS=1
AC_OPT_HELP=1
AC_SELECTED_AGENTS="agy"
AC_SELECTED_HOOKS="yes"
ac_cli_reset_options
printf '%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s\\n' \\
  "$AC_OPT_AGENTS" "$AC_OPT_HOME" "$AC_OPT_CONFIG_DIR" "$AC_OPT_LOCAL_CONFIG" \\
  "$AC_OPT_VENV" "$AC_OPT_PYTHON" "$AC_OPT_APPROVED_MEMORY_DIR" "$AC_OPT_REVIEW_MEMORY_DIR" \\
  "$AC_OPT_SCAN_ROOT" "$AC_OPT_STATE_DIR" "$AC_OPT_DB_PATH" "$AC_OPT_HOOKS" \\
  "$AC_OPT_SKIP_VENV" "$AC_OPT_SKIP_REBUILD" "$AC_OPT_NON_INTERACTIVE" "$AC_OPT_DRY_RUN" \\
  "$AC_OPT_BACKUP" "$AC_OPT_STATUS" "$AC_OPT_HELP" "$AC_SELECTED_AGENTS" "$AC_SELECTED_HOOKS"
"""
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "||||||||||||0|0|0|0|0|0|0||"


def test_parse_all_valid_flags_space_and_equals(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args \\
  --agents agy,codex \\
  --home={shlex.quote(str(home))} \\
  --config-dir /tmp/cfg \\
  --local-config=/tmp/local.yaml \\
  --venv /tmp/venv \\
  --python=/usr/bin/python3 \\
  --approved-memory-dir /tmp/app \\
  --review-memory-dir=/tmp/rev \\
  --scan-root /tmp/scan \\
  --state-dir=/tmp/state \\
  --db-path /tmp/index.db \\
  --with-hooks \\
  --skip-venv \\
  --skip-rebuild \\
  --non-interactive \\
  --dry-run \\
  --backup
printf 'AGENTS=%s\\n' "$AC_OPT_AGENTS"
printf 'HOME=%s\\n' "$AC_OPT_HOME"
printf 'CONFIG_DIR=%s\\n' "$AC_OPT_CONFIG_DIR"
printf 'LOCAL_CONFIG=%s\\n' "$AC_OPT_LOCAL_CONFIG"
printf 'VENV=%s\\n' "$AC_OPT_VENV"
printf 'PYTHON=%s\\n' "$AC_OPT_PYTHON"
printf 'APPROVED=%s\\n' "$AC_OPT_APPROVED_MEMORY_DIR"
printf 'REVIEW=%s\\n' "$AC_OPT_REVIEW_MEMORY_DIR"
printf 'SCAN=%s\\n' "$AC_OPT_SCAN_ROOT"
printf 'STATE=%s\\n' "$AC_OPT_STATE_DIR"
printf 'DB=%s\\n' "$AC_OPT_DB_PATH"
printf 'HOOKS=%s\\n' "$AC_OPT_HOOKS"
printf 'FLAGS=%s,%s,%s,%s,%s,%s,%s\\n' \\
  "$AC_OPT_SKIP_VENV" "$AC_OPT_SKIP_REBUILD" "$AC_OPT_NON_INTERACTIVE" \\
  "$AC_OPT_DRY_RUN" "$AC_OPT_BACKUP" "$AC_OPT_STATUS" "$AC_OPT_HELP"
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
    assert lines["AGENTS"] == "agy,codex"
    assert lines["HOME"] == str(home)
    assert lines["CONFIG_DIR"] == "/tmp/cfg"
    assert lines["LOCAL_CONFIG"] == "/tmp/local.yaml"
    assert lines["VENV"] == "/tmp/venv"
    assert lines["PYTHON"] == "/usr/bin/python3"
    assert lines["APPROVED"] == "/tmp/app"
    assert lines["REVIEW"] == "/tmp/rev"
    assert lines["SCAN"] == "/tmp/scan"
    assert lines["STATE"] == "/tmp/state"
    assert lines["DB"] == "/tmp/index.db"
    assert lines["HOOKS"] == "yes"
    assert lines["FLAGS"] == "1,1,1,1,1,0,0"


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["-h"],
        ["--non-interactive", "--help"],
        ["--non-interactive", "--status"],
        ["--no-hooks"],
    ],
)
def test_parse_help_and_status_with_non_interactive_allowed(
    tmp_path: Path, args: list[str]
) -> None:
    home = make_isolated_home(tmp_path)
    quoted = " ".join(shlex.quote(a) for a in args)
    proc = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args {quoted}",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["--unknown-flag"],
        ["--unknown=val"],
        ["positional-arg"],
        ["--home"],
        ["--agents"],
        ["--home", "--dry-run"],
        ["--agents", "--non-interactive"],
        ["--home", ""],
        ["--home", "   "],
        ["--home="],
        ["--agents="],
        ["--dry-run=1"],
        ["--help=yes"],
        ["--with-hooks", "--no-hooks"],
        ["--no-hooks", "--with-hooks"],
        ["--non-interactive"],
        ["--non-interactive", "--dry-run"],
    ],
)
def test_parse_rejects_usage_errors_with_exit_2_and_zero_writes(
    tmp_path: Path, args: list[str]
) -> None:
    home = make_isolated_home(tmp_path)
    before = tree_hashes(home)
    quoted = " ".join(shlex.quote(a) for a in args)
    proc = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args {quoted}",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 2
    assert proc.stderr.strip() != ""
    assert tree_hashes(home) == before


def test_resolve_effective_home_precedence_and_validation(tmp_path: Path) -> None:
    env_home = make_isolated_home(tmp_path, "env_home")
    opt_home = make_isolated_home(tmp_path, "opt_home")

    proc_opt = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args --home {shlex.quote(str(opt_home) + "///")}
ac_cli_resolve_effective_home
""",
        env={"HOME": str(env_home)},
    )
    assert proc_opt.returncode == 0
    assert proc_opt.stdout.strip() == str(opt_home)

    proc_env = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_resolve_effective_home
""",
        env={"HOME": str(env_home) + "/"},
    )
    assert proc_env.returncode == 0
    assert proc_env.stdout.strip() == str(env_home)

    proc_rel = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args --home relative/home
ac_cli_resolve_effective_home
""",
        env={"HOME": str(env_home)},
    )
    assert proc_rel.returncode == 2
    assert "absolute" in proc_rel.stderr.lower()

    proc_empty = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_resolve_effective_home
""",
        env={"HOME": ""},
    )
    assert proc_empty.returncode == 2
    assert proc_empty.stderr.strip() != ""


def test_prompt_agents_interactive_menu_displays_index_id_label_and_cli_status(
    tmp_path: Path,
) -> None:
    home = make_isolated_home(tmp_path)
    bin_dir = tmp_path / "fake-bin"
    _make_executable(bin_dir / "codex")

    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents
printf 'SELECTED=%s\\n' "$AC_SELECTED_AGENTS"
""",
        env={"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"},
        input_text="1,3\n",
    )
    assert proc.returncode == 0, proc.stderr
    assert "1) agy - Antigravity (AGY) (cli: agy: not found)" in proc.stdout
    assert "2) claude - Claude Code (cli: claude: not found)" in proc.stdout
    assert "3) codex - Codex (cli: codex: found)" in proc.stdout
    assert "Select agents (comma-separated numbers or IDs):" in proc.stdout
    assert "SELECTED=agy,codex" in proc.stdout


@pytest.mark.parametrize(
    ("stdin_text", "expected"),
    [
        ("1\n", "agy"),
        ("1,3\n", "agy,codex"),
        ("3, 1\n", "codex,agy"),
        ("agy,codex\n", "agy,codex"),
        ("2,codex\n", "claude,codex"),
        ("1,agy,3,1\n", "agy,codex"),
        ("1,3", "agy,codex"),
    ],
)
def test_prompt_agents_interactive_valid_selections(
    tmp_path: Path, stdin_text: str, expected: str
) -> None:
    home = make_isolated_home(tmp_path)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents >/dev/null
printf '%s\\n' "$AC_SELECTED_AGENTS"
""",
        env={"HOME": str(home)},
        input_text=stdin_text,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == expected


@pytest.mark.parametrize(
    "stdin_text",
    [
        "",
        "\n",
        "   \n",
        "0\n",
        "-1\n",
        "99\n",
        "1,,2\n",
        ",1\n",
        "1,\n",
        "1, ,2\n",
        "unknown\n",
        "1,unknown\n",
    ],
)
def test_prompt_agents_interactive_invalid_inputs_exit_2_zero_writes(
    tmp_path: Path, stdin_text: str
) -> None:
    home = make_isolated_home(tmp_path)
    before = tree_hashes(home)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents
""",
        env={"HOME": str(home)},
        input_text=stdin_text,
    )
    assert proc.returncode == 2
    assert proc.stderr.strip() != ""
    assert tree_hashes(home) == before


@pytest.mark.parametrize(
    "stdin_text",
    [
        "00\n",
        "000\n",
        "9223372036854775808\n",
        "18446744073709551617\n",
        "18446744073709551618\n",
        "99999999999999999999999\n",
        "1,18446744073709551617\n",
    ],
)
def test_prompt_agents_interactive_rejects_overflow_and_zero_indices(
    tmp_path: Path, stdin_text: str
) -> None:
    home = make_isolated_home(tmp_path)
    before = tree_hashes(home)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents
""",
        env={"HOME": str(home)},
        input_text=stdin_text,
    )
    assert proc.returncode == 2
    assert "out of range" in proc.stderr
    assert tree_hashes(home) == before


def test_prompt_agents_non_interactive_and_preselected(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    proc_ok = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args --non-interactive --agents codex,agy,codex
ac_cli_prompt_agents
printf '%s\\n' "$AC_SELECTED_AGENTS"
""",
        env={"HOME": str(home)},
        input_text="should-not-be-read\n",
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    assert proc_ok.stdout.strip() == "codex,agy"

    proc_empty = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
AC_OPT_NON_INTERACTIVE=1
ac_cli_prompt_agents
""",
        env={"HOME": str(home)},
    )
    assert proc_empty.returncode == 2

    proc_bad = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args --non-interactive --agents bogus
ac_cli_prompt_agents
""",
        env={"HOME": str(home)},
    )
    assert proc_bad.returncode == 2


def test_prompt_agents_custom_adapter_via_ac_agents_dir(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    custom_dir = tmp_path / "custom-agents"
    _write_custom_adapter(
        custom_dir,
        "alpha",
        label="Alpha Agent",
        cli_bin="alpha-cli",
        relpath=".alpha/mcp.json",
    )
    _write_custom_adapter(
        custom_dir,
        "zeta",
        label="Zeta Agent",
        cli_bin="zeta-cli",
        relpath=".zeta/mcp.json",
    )
    bin_dir = tmp_path / "bin"
    _make_executable(bin_dir / "zeta-cli")

    proc_num = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents
printf 'SELECTED=%s\\n' "$AC_SELECTED_AGENTS"
""",
        env={
            "HOME": str(home),
            "AC_AGENTS_DIR": str(custom_dir),
            "PATH": f"{bin_dir}:/usr/bin:/bin",
        },
        input_text="2\n",
    )
    assert proc_num.returncode == 0, proc_num.stderr
    assert "1) alpha - Alpha Agent (cli: alpha-cli: not found)" in proc_num.stdout
    assert "2) zeta - Zeta Agent (cli: zeta-cli: found)" in proc_num.stdout
    assert "SELECTED=zeta" in proc_num.stdout

    proc_id = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
ac_cli_prompt_agents >/dev/null
printf '%s\\n' "$AC_SELECTED_AGENTS"
""",
        env={"HOME": str(home), "AC_AGENTS_DIR": str(custom_dir)},
        input_text="alpha,zeta\n",
    )
    assert proc_id.returncode == 0, proc_id.stderr
    assert proc_id.stdout.strip() == "alpha,zeta"


def test_prompt_hooks_skips_when_no_hooks_capable_agent_selected(
    tmp_path: Path,
) -> None:
    home = make_isolated_home(tmp_path)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
AC_OPT_HOOKS="yes"
ac_cli_prompt_hooks "agy,codex"
printf 'HOOKS=%s\\n' "$AC_SELECTED_HOOKS"
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert "Enable hooks" not in proc.stdout
    assert proc.stdout.strip() == "HOOKS=no"


@pytest.mark.parametrize(
    ("stdin_text", "expected_rc", "expected_hooks"),
    [
        ("y\n", 0, "yes"),
        ("Y\n", 0, "yes"),
        ("yes\n", 0, "yes"),
        ("YES\n", 0, "yes"),
        ("Yes\n", 0, "yes"),
        ("\n", 0, "no"),
        ("n\n", 0, "no"),
        ("N\n", 0, "no"),
        ("no\n", 0, "no"),
        ("NO\n", 0, "no"),
        ("No\n", 0, "no"),
        ("maybe\n", 2, None),
    ],
)
def test_prompt_hooks_interactive_responses(
    tmp_path: Path,
    stdin_text: str,
    expected_rc: int,
    expected_hooks: str | None,
) -> None:
    home = make_isolated_home(tmp_path)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_reset_options
rc=0
ac_cli_prompt_hooks "agy,claude" || rc=$?
printf 'HOOKS=%s\\n' "$AC_SELECTED_HOOKS"
exit "$rc"
""",
        env={"HOME": str(home)},
        input_text=stdin_text,
    )
    assert proc.returncode == expected_rc
    assert "Enable hooks for supported agents (claude)? [y/N]:" in proc.stdout
    if expected_rc == 0:
        assert f"HOOKS={expected_hooks}" in proc.stdout
    else:
        assert proc.stderr.strip() != ""


def test_prompt_hooks_flags_and_non_interactive_skip_prompt(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    for flag, expected in [
        ("--with-hooks", "yes"),
        ("--no-hooks", "no"),
        ("--non-interactive --agents claude", "no"),
    ]:
        proc = run_bash(
            f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_parse_args {flag}
ac_cli_prompt_hooks "claude"
printf 'HOOKS=%s\\n' "$AC_SELECTED_HOOKS"
""",
            env={"HOME": str(home)},
            input_text="y\n",
        )
        assert proc.returncode == 0, proc.stderr
        assert "Enable hooks" not in proc.stdout
        assert proc.stdout.strip() == f"HOOKS={expected}"


def test_run_status_read_only_across_states(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = sys.executable
    config_dir = REPO_ROOT / "config"
    local_config = home / ".config" / "agent-context" / "sources.local.yaml"

    # Initial clean home: everything missing / config-absent, zero files or dirs created
    before_hashes = tree_hashes(home)
    before_entries = _all_entries(home)
    proc_absent = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_run_status \\
  {shlex.quote(str(REPO_ROOT))} \\
  {shlex.quote(str(home))} \\
  {shlex.quote(ac_python)} \\
  {shlex.quote(str(config_dir))} \\
  {shlex.quote(str(local_config))}
""",
        env={"HOME": str(home)},
    )
    assert proc_absent.returncode == 0, proc_absent.stderr
    assert "local_config:" in proc_absent.stdout and "(missing)" in proc_absent.stdout
    assert "agy: ac-mcp=config-absent" in proc_absent.stdout
    assert "claude: ac-mcp=config-absent" in proc_absent.stdout
    assert "codex: ac-mcp=config-absent" in proc_absent.stdout
    assert tree_hashes(home) == before_hashes
    assert _all_entries(home) == before_entries

    # Set up mixed states:
    # - local_config present
    # - agy applied (unchanged)
    # - claude exists without agent-context (missing)
    # - codex has conflicting agent-context (conflict)
    local_config.parent.mkdir(parents=True, exist_ok=True)
    local_config.write_text("version: 1\n", encoding="utf-8")

    proc_apply_agy = run_bash(
        f"""
source {shlex.quote(str(MCP_WRAPPER_LIB))}
ac_mcp_apply_agents agy \\
  {shlex.quote(str(home))} \\
  {shlex.quote(str(REPO_ROOT))} \\
  {shlex.quote(ac_python)} \\
  {shlex.quote(str(config_dir))} \\
  {shlex.quote(str(local_config))} \\
  0 0
""",
        env={"HOME": str(home)},
    )
    assert proc_apply_agy.returncode == 0, proc_apply_agy.stderr

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text('{"mcpServers": {"other": {"command": "echo"}}}\n', encoding="utf-8")

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        '[mcp_servers.agent-context]\ncommand = "/old/python"\nargs = ["-m", "old"]\n',
        encoding="utf-8",
    )

    before_mixed_hashes = tree_hashes(home)
    before_mixed_entries = _all_entries(home)
    proc_mixed = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_run_status \\
  {shlex.quote(str(REPO_ROOT))} \\
  {shlex.quote(str(home))} \\
  {shlex.quote(ac_python)} \\
  {shlex.quote(str(config_dir))} \\
  {shlex.quote(str(local_config))}
""",
        env={"HOME": str(home)},
    )
    assert proc_mixed.returncode == 0, proc_mixed.stderr
    assert "(present)" in proc_mixed.stdout
    assert "agy: ac-mcp=unchanged" in proc_mixed.stdout
    assert "claude: ac-mcp=missing" in proc_mixed.stdout
    assert "codex: ac-mcp=conflict" in proc_mixed.stdout
    assert tree_hashes(home) == before_mixed_hashes
    assert _all_entries(home) == before_mixed_entries


def test_run_status_corrupt_config_returns_exit_3_read_only(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = sys.executable
    config_dir = REPO_ROOT / "config"
    local_config = home / ".config" / "agent-context" / "sources.local.yaml"

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text("{not valid json", encoding="utf-8")
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text("[mcp_servers\nbroken toml", encoding="utf-8")

    before_hashes = tree_hashes(home)
    before_entries = _all_entries(home)
    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_run_status \\
  {shlex.quote(str(REPO_ROOT))} \\
  {shlex.quote(str(home))} \\
  {shlex.quote(ac_python)} \\
  {shlex.quote(str(config_dir))} \\
  {shlex.quote(str(local_config))} \\
  agy,claude,codex
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 3
    assert "agy: ac-mcp=config-absent" in proc.stdout
    assert "claude: ac-mcp=invalid" in proc.stdout
    assert "codex: ac-mcp=invalid" in proc.stdout
    assert tree_hashes(home) == before_hashes
    assert _all_entries(home) == before_entries


def test_run_status_invalid_agents_csv_returns_exit_2(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    local_config = home / ".config" / "agent-context" / "sources.local.yaml"
    before_hashes = tree_hashes(home)

    proc = run_bash(
        f"""
source {shlex.quote(str(CLI_LIB))}
ac_cli_run_status \\
  {shlex.quote(str(REPO_ROOT))} \\
  {shlex.quote(str(home))} \\
  {shlex.quote(sys.executable)} \\
  {shlex.quote(str(REPO_ROOT / "config"))} \\
  {shlex.quote(str(local_config))} \\
  nonexistent
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 2
    assert proc.stderr.strip() != ""
    assert tree_hashes(home) == before_hashes
