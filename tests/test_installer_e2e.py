"""End-to-end BDD and integration tests for M7: install.sh."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Mapping
from pathlib import Path

from agent_context.config.loader import load_config
from agent_context.runtime.observe import classify_db
from agent_context.store.schema import (
    create_schema,
    create_temp_database,
    open_reader,
    publish_temp_database,
)
from tests.installer_support import (
    BASH_BIN,
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
    tree_hashes,
)

INSTALL_SH: Path = REPO_ROOT / "install.sh"
CONFIG_DIR: Path = REPO_ROOT / "config"
FORBIDDEN_MCP_KEYWORDS: tuple[str, ...] = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


def _all_entries(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(entry.relative_to(root).as_posix() for entry in root.rglob("*"))


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_python_stub(path: Path, major: int = 3, minor: int = 14, micro: int = 0) -> Path:
    """Create a shell stub mimicking python -c version_info checks."""
    supports_313 = 1 if (major, minor) >= (3, 13) else 0
    return _write_executable(
        path,
        f"""#!/bin/sh
if [ "${{1:-}}" = "-V" ] || [ "${{1:-}}" = "--version" ]; then
    echo "Python {major}.{minor}.{micro}"
    exit 0
fi
if [ "${{1:-}}" = "-c" ]; then
    case "${{2:-}}" in
        *"(3, 13)"*)
            if [ "{supports_313}" -eq 1 ]; then
                exit 0
            fi
            exit 1
            ;;
        *"version_info"*)
            echo "{major}.{minor}.{micro}"
            exit 0
            ;;
    esac
fi
exit 0
""",
    )


def _make_installer_stubs(tmp_path: Path) -> dict[str, Path]:
    """Create isolated Python/venv/pip/rebuild stubs and a call log."""
    stubs_dir = tmp_path / "stubs"
    calls_log = tmp_path / "stub_calls.log"
    base_py = _make_python_stub(stubs_dir / "python3.14", 3, 14, 0)

    venv_stub = _write_executable(
        stubs_dir / "venv_stub.sh",
        f"""#!/bin/sh
set -eu
printf 'VENV|%s|%s|%s\\n' "$1" "$2" "$3" >> '{calls_log}'
if [ ! -x "$1/bin/python" ]; then
    mkdir -p "$1/bin"
    cat > "$1/bin/python" <<'PYEOF'
#!/bin/sh
if [ "${{1:-}}" = "-c" ]; then
    case "${{2:-}}" in
        *"(3, 13)"*) exit 0 ;;
        *"version_info"*) echo "3.14.0"; exit 0 ;;
    esac
fi
exit 0
PYEOF
    chmod +x "$1/bin/python"
fi
""",
    )
    pip_stub = _write_executable(
        stubs_dir / "pip_stub.sh",
        f"""#!/bin/sh
set -eu
printf 'PIP|%s\\n' "$*" >> '{calls_log}'
""",
    )
    rebuild_stub = _write_executable(
        stubs_dir / "rebuild_stub.sh",
        f"""#!/bin/sh
set -eu
printf 'REBUILD|%s|%s|%s|%s\\n' "$1" "$2" "$3" "$4" >> '{calls_log}'
""",
    )
    return {
        "python": base_py,
        "venv_cmd": venv_stub,
        "pip_cmd": pip_stub,
        "rebuild_cmd": rebuild_stub,
        "calls_log": calls_log,
    }


def _stub_env(stubs: Mapping[str, Path], home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
        "AC_INSTALL_PYTHON": str(stubs["python"]),
        "AC_INSTALL_VENV_CMD": str(stubs["venv_cmd"]),
        "AC_INSTALL_PIP_CMD": str(stubs["pip_cmd"]),
        "AC_INSTALL_REBUILD_CMD": str(stubs["rebuild_cmd"]),
    }
    if extra:
        env.update(extra)
    return env


def _run_install(
    args: list[str],
    *,
    env: Mapping[str, str],
    input_text: str | None = None,
    script_path: Path = INSTALL_SH,
) -> subprocess.CompletedProcess[str]:
    assert script_path.is_file(), f"missing installer script: {script_path}"
    proc_env = os.environ.copy()
    proc_env.pop("BASH_ENV", None)
    proc_env.pop("ENV", None)
    proc_env.pop("AC_AGENTS_DIR", None)
    proc_env.pop("AC_INSTALL_PYTHON", None)
    proc_env.pop("AC_INSTALL_VENV_CMD", None)
    proc_env.pop("AC_INSTALL_PIP_CMD", None)
    proc_env.pop("AC_INSTALL_REBUILD_CMD", None)
    proc_env.pop("AC_INSTALL_SKIP_VENV", None)
    proc_env.pop("AC_INSTALL_SKIP_PIP", None)
    proc_env.pop("AC_INSTALL_SKIP_REBUILD", None)
    for key, value in env.items():
        proc_env[key] = str(value)
    return subprocess.run(
        [BASH_BIN, str(script_path), *args],
        cwd=REPO_ROOT,
        env=proc_env,
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_safe_mcp_entry(
    entry: dict[str, object],
    *,
    expected_python: Path,
    expected_local_config: Path,
) -> None:
    assert entry["command"] == str(expected_python)
    args = entry["args"]
    assert isinstance(args, list)
    assert args == [
        "-B",
        "-m",
        "agent_context.cli",
        "mcp",
        "--config-dir",
        str(CONFIG_DIR),
        "--local-config",
        str(expected_local_config),
    ]
    env = entry["env"]
    assert isinstance(env, dict)
    assert env == {"PYTHONPATH": str(REPO_ROOT / "src")}
    serialized = json.dumps(entry)
    for forbidden in FORBIDDEN_MCP_KEYWORDS:
        assert forbidden not in serialized


def test_ACINS_S04_1_interactive_stdin_numbers_and_ids(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S04_1",
        "tests.test_installer_e2e::test_ACINS_S04_1_interactive_stdin_numbers_and_ids",
        "fake",
        "isolated temp homes with piped stdin selections (1,3 and agy,claude + hooks=n) and AC_INSTALL_* stubs",
    )
    stubs = _make_installer_stubs(tmp_path)

    # Subcase 1: select by numbers (1,3 -> agy,codex)
    home_num = make_isolated_home(tmp_path, "home-numbers")
    venv_num = tmp_path / "venv-numbers"
    fake_bin = tmp_path / "fake-cli-bin"
    _write_executable(fake_bin / "codex", "#!/bin/sh\nexit 0\n")

    proc_num = _run_install(
        ["--home", str(home_num), "--venv", str(venv_num)],
        env=_stub_env(stubs, home_num, {"PATH": f"{fake_bin}:/usr/bin:/bin"}),
        input_text="1,3\n",
    )
    # AC-ASSERT: ACINS_S04_1 interactive menu lists available agents with CLI detection status and installs selected numbers
    assert proc_num.returncode == 0, proc_num.stderr
    assert "Available agents:" in proc_num.stdout
    assert "1) agy - Antigravity (AGY) (cli: agy: not found)" in proc_num.stdout
    assert "2) claude - Claude Code (cli: claude: not found)" in proc_num.stdout
    assert "3) codex - Codex (cli: codex: found)" in proc_num.stdout

    agy_cfg = home_num / ".gemini" / "config" / "mcp_config.json"
    claude_cfg = home_num / ".claude.json"
    codex_cfg = home_num / ".codex" / "config.toml"
    local_cfg_num = home_num / ".config" / "agent-context" / "sources.local.yaml"

    assert agy_cfg.is_file()
    assert codex_cfg.is_file()
    assert not claude_cfg.exists()
    assert not (home_num / ".claude").exists()

    agy_data = json.loads(agy_cfg.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(
        agy_data["mcpServers"]["agent-context"],
        expected_python=venv_num / "bin" / "python",
        expected_local_config=local_cfg_num,
    )
    codex_data = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(
        codex_data["mcp_servers"]["agent-context"],
        expected_python=venv_num / "bin" / "python",
        expected_local_config=local_cfg_num,
    )

    loaded_num = load_config(CONFIG_DIR, local_cfg_num)
    roots_num = {r.kind: r for r in loaded_num.local.roots}
    assert roots_num["approved_memory"].required is True
    assert roots_num["claude_auto_memory"].required is False
    assert roots_num["codex_rollout_summaries"].required is True
    assert roots_num["codex_raw_memories"].required is True
    assert loaded_num.local.auto_hint.mode == "off"
    assert loaded_num.local.auto_hint.log_prompt_text is False

    # Subcase 2: select by comma-separated IDs (agy,claude) and answer 'n' to hooks prompt
    home_ids = make_isolated_home(tmp_path, "home-ids")
    venv_ids = tmp_path / "venv-ids"
    proc_ids = _run_install(
        ["--home", str(home_ids), "--venv", str(venv_ids)],
        env=_stub_env(stubs, home_ids),
        input_text="agy,claude\nn\n",
    )
    # AC-ASSERT: ACINS_S04_1 interactive selection by IDs installs only agy and claude, respects hooks=no, and passes load_config
    assert proc_ids.returncode == 0, proc_ids.stderr
    assert "Enable hooks for supported agents (claude)? [y/N]:" in proc_ids.stdout

    local_cfg_ids = home_ids / ".config" / "agent-context" / "sources.local.yaml"
    assert (home_ids / ".gemini" / "config" / "mcp_config.json").is_file()
    assert (home_ids / ".claude.json").is_file()
    assert not (home_ids / ".codex").exists()
    assert not (home_ids / ".claude" / "settings.json").exists()

    claude_data = json.loads((home_ids / ".claude.json").read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(
        claude_data["mcpServers"]["agent-context"],
        expected_python=venv_ids / "bin" / "python",
        expected_local_config=local_cfg_ids,
    )

    loaded_ids = load_config(CONFIG_DIR, local_cfg_ids)
    roots_ids = {r.kind: r for r in loaded_ids.local.roots}
    assert roots_ids["claude_auto_memory"].required is True
    assert roots_ids["codex_rollout_summaries"].required is False
    assert roots_ids["codex_raw_memories"].required is False
    assert loaded_ids.local.auto_hint.mode == "off"
    assert loaded_ids.local.auto_hint.log_prompt_text is False


def test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S04_2",
        "tests.test_installer_e2e::test_ACINS_S04_2_non_interactive_dry_run_install_idempotent_and_status",
        "fake",
        "isolated temp home exercising real install.sh --dry-run, formal install, idempotent re-run, and read-only --status",
    )
    stubs = _make_installer_stubs(tmp_path)
    home = make_isolated_home(tmp_path, "home-e2e")
    venv_dir = tmp_path / "venv-e2e"
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"

    # 1. Dry-run: zero writes anywhere
    before_dry_hashes = tree_hashes(home)
    before_dry_entries = _all_entries(home)
    proc_dry = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--home",
            str(home),
            "--venv",
            str(venv_dir),
            "--dry-run",
        ],
        env=_stub_env(stubs, home),
    )
    # AC-ASSERT: ACINS_S04_2 --dry-run previews planned actions and creates zero files or directories
    assert proc_dry.returncode == 0, proc_dry.stderr
    assert "[DRY-RUN]" in proc_dry.stdout
    assert "[DRY-RUN] init required source dir:" in proc_dry.stdout
    assert "[DRY-RUN] init required source file:" in proc_dry.stdout
    assert tree_hashes(home) == before_dry_hashes
    assert _all_entries(home) == before_dry_entries
    assert not venv_dir.exists()
    assert not stubs["calls_log"].exists()

    # 2. Formal install
    proc_install = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--home",
            str(home),
            "--venv",
            str(venv_dir),
        ],
        env=_stub_env(stubs, home),
    )
    # AC-ASSERT: ACINS_S04_2 formal install creates all 3 MCP configs without forbidden flags and valid sources.local.yaml
    assert proc_install.returncode == 0, proc_install.stderr
    assert local_cfg.is_file()

    expected_py = venv_dir / "bin" / "python"
    agy_data = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    claude_data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    codex_data = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))

    _assert_safe_mcp_entry(
        agy_data["mcpServers"]["agent-context"],
        expected_python=expected_py,
        expected_local_config=local_cfg,
    )
    _assert_safe_mcp_entry(
        claude_data["mcpServers"]["agent-context"],
        expected_python=expected_py,
        expected_local_config=local_cfg,
    )
    _assert_safe_mcp_entry(
        codex_data["mcp_servers"]["agent-context"],
        expected_python=expected_py,
        expected_local_config=local_cfg,
    )

    loaded = load_config(CONFIG_DIR, local_cfg)
    roots = {r.kind: r for r in loaded.local.roots}
    assert roots["approved_memory"].required is True
    assert roots["claude_auto_memory"].required is True
    assert roots["codex_rollout_summaries"].required is True
    assert roots["codex_raw_memories"].required is True
    assert loaded.local.auto_hint.mode == "off"
    assert loaded.local.auto_hint.log_prompt_text is False

    assert (home / ".config" / "agent-context" / "memories" / "approved").is_dir()
    assert (home / "playground").is_dir()
    assert (home / ".claude" / "projects").is_dir()
    assert (home / ".codex" / "memories" / "rollout_summaries").is_dir()
    assert (home / ".codex" / "memories" / "raw_memories.md").is_file()

    stub_lines = stubs["calls_log"].read_text(encoding="utf-8").splitlines()
    assert len(stub_lines) == 3
    assert stub_lines[0].startswith(f"VENV|{venv_dir}|")
    assert stub_lines[1] == f"PIP|install -e {REPO_ROOT}[mcp]"
    assert stub_lines[2].startswith(f"REBUILD|{expected_py}|{REPO_ROOT}|{CONFIG_DIR}|")
    assert stub_lines[2].endswith("/sources.local.yaml")

    # 3. Idempotent re-run
    after_first_hashes = tree_hashes(home)
    after_first_entries = _all_entries(home)
    proc_rerun = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--home",
            str(home),
            "--venv",
            str(venv_dir),
        ],
        env=_stub_env(stubs, home),
    )
    # AC-ASSERT: ACINS_S04_2 re-running install.sh is idempotent with identical file hashes
    assert proc_rerun.returncode == 0, proc_rerun.stderr
    assert tree_hashes(home) == after_first_hashes
    assert _all_entries(home) == after_first_entries

    # 4. Read-only --status check
    proc_status = _run_install(
        ["--status", "--home", str(home), "--venv", str(venv_dir)],
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    # AC-ASSERT: ACINS_S04_2 --status is read-only and reports unchanged for all 3 installed agents
    assert proc_status.returncode == 0, proc_status.stderr
    assert "(present)" in proc_status.stdout
    assert "agy: ac-mcp=unchanged" in proc_status.stdout
    assert "claude: ac-mcp=unchanged" in proc_status.stdout
    assert "codex: ac-mcp=unchanged" in proc_status.stdout
    assert tree_hashes(home) == after_first_hashes
    assert _all_entries(home) == after_first_entries


def test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S04_3",
        "tests.test_installer_e2e::test_ACINS_S04_3_invalid_agent_empty_selection_and_unknown_flag_zero_writes",
        "fake",
        "isolated temp home testing unknown agent ID, empty stdin selection, and unknown flag for exit 2 and zero writes",
    )
    stubs = _make_installer_stubs(tmp_path)
    home = make_isolated_home(tmp_path, "home-invalid")
    sentinel = home / "existing.txt"
    sentinel.write_text("keep-me\n", encoding="utf-8")
    venv_dir = tmp_path / "venv-invalid"

    before_hashes = tree_hashes(home)
    before_entries = _all_entries(home)

    cases: list[tuple[str, list[str], str | None]] = [
        (
            "unknown-agent",
            ["--non-interactive", "--agents", "nonexistent", "--home", str(home), "--venv", str(venv_dir)],
            None,
        ),
        (
            "empty-stdin-newline",
            ["--home", str(home), "--venv", str(venv_dir)],
            "\n",
        ),
        (
            "empty-stdin-eof",
            ["--home", str(home), "--venv", str(venv_dir)],
            "",
        ),
        (
            "unknown-flag",
            ["--no-such-flag", "--home", str(home)],
            None,
        ),
        (
            "non-interactive-missing-agents",
            ["--non-interactive", "--home", str(home)],
            None,
        ),
    ]

    for label, cli_args, stdin_text in cases:
        proc = _run_install(cli_args, env=_stub_env(stubs, home), input_text=stdin_text)
        # AC-ASSERT: ACINS_S04_3 invalid input exits 2 with stderr message and leaves home file tree hashes untouched
        assert proc.returncode == 2, f"{label}: rc={proc.returncode}, stderr={proc.stderr!r}"
        assert proc.stderr.strip() != "", label
        assert tree_hashes(home) == before_hashes, label
        assert _all_entries(home) == before_entries, label
        assert not venv_dir.exists(), label
        assert not stubs["calls_log"].exists(), label


def test_individual_agent_installs_and_claude_with_hooks(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. agy only
    home_agy = make_isolated_home(tmp_path, "home-agy")
    venv_agy = tmp_path / "venv-agy"
    proc_agy = _run_install(
        ["--non-interactive", "--agents", "agy", "--home", str(home_agy), "--venv", str(venv_agy)],
        env=_stub_env(stubs, home_agy),
    )
    assert proc_agy.returncode == 0, proc_agy.stderr
    assert (home_agy / ".gemini" / "config" / "mcp_config.json").is_file()
    assert not (home_agy / ".claude.json").exists()
    assert not (home_agy / ".codex").exists()
    cfg_agy = load_config(CONFIG_DIR, home_agy / ".config" / "agent-context" / "sources.local.yaml")
    roots_agy = {r.kind: r for r in cfg_agy.local.roots}
    assert roots_agy["claude_auto_memory"].required is False
    assert roots_agy["codex_rollout_summaries"].required is False
    assert roots_agy["codex_raw_memories"].required is False

    # 2. claude only with --with-hooks (preserving existing custom hooks & 0600 permissions)
    home_claude = make_isolated_home(tmp_path, "home-claude")
    venv_claude = tmp_path / "venv-claude"
    settings_path = home_claude / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    existing_settings = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/custom-pre"}]}
            ]
        }
    }
    settings_path.write_text(json.dumps(existing_settings, indent=2) + "\n", encoding="utf-8")

    proc_claude = _run_install(
        [
            "--non-interactive",
            "--agents",
            "claude",
            "--with-hooks",
            "--home",
            str(home_claude),
            "--venv",
            str(venv_claude),
        ],
        env=_stub_env(stubs, home_claude),
    )
    assert proc_claude.returncode == 0, proc_claude.stderr
    assert (home_claude / ".claude.json").is_file()
    assert not (home_claude / ".gemini").exists()
    assert not (home_claude / ".codex").exists()
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["hooks"]["PreToolUse"] == existing_settings["hooks"]["PreToolUse"]
    assert "PostToolUse" in merged["hooks"]
    assert "SessionStart" in merged["hooks"]
    assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600

    # 3. codex only (with --with-hooks should still skip hooks cleanly)
    home_codex = make_isolated_home(tmp_path, "home-codex")
    venv_codex = tmp_path / "venv-codex"
    proc_codex = _run_install(
        [
            "--non-interactive",
            "--agents",
            "codex",
            "--with-hooks",
            "--home",
            str(home_codex),
            "--venv",
            str(venv_codex),
        ],
        env=_stub_env(stubs, home_codex),
    )
    assert proc_codex.returncode == 0, proc_codex.stderr
    assert (home_codex / ".codex" / "config.toml").is_file()
    assert not (home_codex / ".gemini").exists()
    assert not (home_codex / ".claude.json").exists()
    assert not (home_codex / ".claude").exists()


def test_conflict_without_backup_zero_writes_and_with_backup_succeeds(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # Subcase A: MCP conflict on codex blocks entire install (including sources.local.yaml and agy)
    home_mcp = make_isolated_home(tmp_path, "home-mcp-conflict")
    venv_mcp = tmp_path / "venv-mcp-conflict"
    codex_cfg = home_mcp / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    orig_codex = (
        '[other_section]\nkeep = true\n\n'
        '[mcp_servers.agent-context]\ncommand = "/old/python"\nargs = ["-m", "old"]\n'
    )
    codex_cfg.write_text(orig_codex, encoding="utf-8")

    before_mcp_hashes = tree_hashes(home_mcp)
    before_mcp_entries = _all_entries(home_mcp)

    proc_fail = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,codex",
            "--home",
            str(home_mcp),
            "--venv",
            str(venv_mcp),
        ],
        env=_stub_env(stubs, home_mcp),
    )
    assert proc_fail.returncode == 4
    assert "--backup" in proc_fail.stderr
    assert tree_hashes(home_mcp) == before_mcp_hashes
    assert _all_entries(home_mcp) == before_mcp_entries
    assert not venv_mcp.exists()
    assert not stubs["calls_log"].exists()

    proc_ok = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,codex",
            "--backup",
            "--home",
            str(home_mcp),
            "--venv",
            str(venv_mcp),
        ],
        env=_stub_env(stubs, home_mcp),
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    codex_baks = list(codex_cfg.parent.glob("config.toml.bak.*"))
    assert len(codex_baks) == 1
    assert codex_baks[0].read_text(encoding="utf-8") == orig_codex
    updated_codex = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert updated_codex["other_section"] == {"keep": True}
    _assert_safe_mcp_entry(
        updated_codex["mcp_servers"]["agent-context"],
        expected_python=venv_mcp / "bin" / "python",
        expected_local_config=home_mcp / ".config" / "agent-context" / "sources.local.yaml",
    )
    assert (home_mcp / ".gemini" / "config" / "mcp_config.json").is_file()

    # Subcase B: sources.local.yaml conflict blocks entire install until --backup is supplied
    home_src = make_isolated_home(tmp_path, "home-sources-conflict")
    venv_src = tmp_path / "venv-sources-conflict"
    local_cfg = home_src / ".config" / "agent-context" / "sources.local.yaml"
    local_cfg.parent.mkdir(parents=True, exist_ok=True)
    orig_sources = b"roots: []\n# user custom conflict\n"
    local_cfg.write_bytes(orig_sources)

    before_src_hashes = tree_hashes(home_src)
    before_src_entries = _all_entries(home_src)

    proc_src_fail = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_src),
            "--venv",
            str(venv_src),
        ],
        env=_stub_env(stubs, home_src),
    )
    assert proc_src_fail.returncode == 4
    assert "--backup" in proc_src_fail.stderr
    assert tree_hashes(home_src) == before_src_hashes
    assert _all_entries(home_src) == before_src_entries
    assert not venv_src.exists()

    proc_src_ok = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--backup",
            "--home",
            str(home_src),
            "--venv",
            str(venv_src),
        ],
        env=_stub_env(stubs, home_src),
    )
    assert proc_src_ok.returncode == 0, proc_src_ok.stderr
    src_baks = list(local_cfg.parent.glob("sources.local.yaml.bak.*"))
    assert len(src_baks) == 1
    assert src_baks[0].read_bytes() == orig_sources
    loaded_src = load_config(CONFIG_DIR, local_cfg)
    assert loaded_src.local.auto_hint.mode == "off"
    assert (home_src / ".gemini" / "config" / "mcp_config.json").is_file()


def test_corrupt_claude_settings_with_hooks_fails_preflight_zero_writes(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)
    home = make_isolated_home(tmp_path, "home-corrupt-hooks")
    venv_dir = tmp_path / "venv-corrupt-hooks"

    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text("{corrupt json", encoding="utf-8")

    before_hashes = tree_hashes(home)
    before_entries = _all_entries(home)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home),
            "--venv",
            str(venv_dir),
        ],
        env=_stub_env(stubs, home),
    )
    assert proc.returncode == 3
    assert proc.stderr.strip() != ""
    assert tree_hashes(home) == before_hashes
    assert _all_entries(home) == before_entries
    assert not venv_dir.exists()
    assert not stubs["calls_log"].exists()


def test_python_below_313_fails_preflight_zero_writes(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)
    py311 = _make_python_stub(tmp_path / "old-py" / "python3.11", 3, 11, 8)
    home = make_isolated_home(tmp_path, "home-old-py")
    venv_dir = tmp_path / "venv-old-py"

    before_hashes = tree_hashes(home)
    before_entries = _all_entries(home)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--python",
            str(py311),
            "--home",
            str(home),
            "--venv",
            str(venv_dir),
        ],
        env=_stub_env(stubs, home),
    )
    assert proc.returncode == 3
    assert "3.13" in proc.stderr
    assert tree_hashes(home) == before_hashes
    assert _all_entries(home) == before_entries
    assert not venv_dir.exists()
    assert not stubs["calls_log"].exists()


def test_custom_adapter_via_ac_agents_dir_end_to_end(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)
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

    # Non-interactive install + status
    home_ni = make_isolated_home(tmp_path, "home-custom-ni")
    venv_ni = tmp_path / "venv-custom-ni"
    proc_ni = _run_install(
        [
            "--non-interactive",
            "--agents",
            "myagent",
            "--home",
            str(home_ni),
            "--venv",
            str(venv_ni),
        ],
        env=_stub_env(stubs, home_ni, {"AC_AGENTS_DIR": str(custom_dir)}),
    )
    assert proc_ni.returncode == 0, proc_ni.stderr
    custom_cfg = home_ni / ".myagent" / "mcp.json"
    local_cfg = home_ni / ".config" / "agent-context" / "sources.local.yaml"
    assert custom_cfg.is_file()
    _assert_safe_mcp_entry(
        json.loads(custom_cfg.read_text(encoding="utf-8"))["mcpServers"]["agent-context"],
        expected_python=venv_ni / "bin" / "python",
        expected_local_config=local_cfg,
    )
    assert load_config(CONFIG_DIR, local_cfg).local.auto_hint.mode == "off"

    proc_status = _run_install(
        ["--status", "--home", str(home_ni), "--venv", str(venv_ni)],
        env={"HOME": str(home_ni), "PYTHONDONTWRITEBYTECODE": "1", "AC_AGENTS_DIR": str(custom_dir)},
    )
    assert proc_status.returncode == 0, proc_status.stderr
    assert "myagent: ac-mcp=unchanged" in proc_status.stdout

    # Interactive install
    home_int = make_isolated_home(tmp_path, "home-custom-int")
    venv_int = tmp_path / "venv-custom-int"
    proc_int = _run_install(
        ["--home", str(home_int), "--venv", str(venv_int)],
        env=_stub_env(stubs, home_int, {"AC_AGENTS_DIR": str(custom_dir)}),
        input_text="1\n",
    )
    assert proc_int.returncode == 0, proc_int.stderr
    assert "1) myagent - My Custom Agent" in proc_int.stdout
    assert (home_int / ".myagent" / "mcp.json").is_file()


def test_help_skip_flags_and_symlink_invocation(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)
    home = make_isolated_home(tmp_path, "home-misc")

    # --help
    before_hashes = tree_hashes(home)
    proc_help = _run_install(["--help"], env={"HOME": str(home)})
    assert proc_help.returncode == 0, proc_help.stderr
    assert "--agents" in proc_help.stdout
    assert "--status" in proc_help.stdout
    assert "--dry-run" in proc_help.stdout
    assert tree_hashes(home) == before_hashes

    # --skip-venv --skip-rebuild via symlinked install.sh
    symlink_path = tmp_path / "bin" / "ac-install-link"
    symlink_path.parent.mkdir(parents=True, exist_ok=True)
    symlink_path.symlink_to(INSTALL_SH)

    proc_skip = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home),
            "--python",
            str(stubs["python"]),
            "--skip-venv",
            "--skip-rebuild",
        ],
        env=_stub_env(stubs, home),
        script_path=symlink_path,
    )
    assert proc_skip.returncode == 0, proc_skip.stderr
    assert "[SKIP] venv setup" in proc_skip.stdout
    assert "[SKIP] index rebuild" in proc_skip.stdout
    assert not stubs["calls_log"].exists()
    agy_data = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(
        agy_data["mcpServers"]["agent-context"],
        expected_python=stubs["python"],
        expected_local_config=home / ".config" / "agent-context" / "sources.local.yaml",
    )


def _tree_dirs(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(
        entry.relative_to(root).as_posix()
        for entry in root.rglob("*")
        if entry.is_dir() and not entry.is_symlink()
    )


def _prepare_preexisting_configs(home: Path) -> dict[str, Path]:
    """Populate pre-existing conflicting configs, modes, and prior backups in home."""
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    local_cfg.parent.mkdir(parents=True, exist_ok=True)
    local_cfg.write_bytes(b"roots: []\n# pre-existing custom sources\n")
    local_cfg.chmod(0o640)
    (local_cfg.parent / "sources.local.yaml.bak.1000").write_bytes(b"old-sources-backup\n")

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "agent-context": {
                        "command": "/old/python",
                        "args": ["-m", "old"],
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (home / ".claude.json.bak.1000").write_text("old-claude-backup\n", encoding="utf-8")

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        '[other_section]\nkeep = true\n\n'
        '[mcp_servers.agent-context]\ncommand = "/old/python"\nargs = ["-m", "old"]\n',
        encoding="utf-8",
    )
    (codex_cfg.parent / "config.toml.bak.1000").write_text("old-codex-backup\n", encoding="utf-8")

    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/custom-pre"}]}
                    ]
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    settings_path.chmod(0o644)
    (settings_path.parent / "settings.json.bak-20250101T000000Z").write_text(
        "old-hooks-backup\n", encoding="utf-8"
    )
    return {
        "local_cfg": local_cfg,
        "claude_cfg": claude_cfg,
        "codex_cfg": codex_cfg,
        "settings_path": settings_path,
    }


def test_install_rolls_back_all_prior_writes_when_later_step_fails(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1a. Failure at pip (after sources written & new venv created) on fresh install
    home_pip_fresh = make_isolated_home(tmp_path, "home-rb-pip-fresh")
    venv_pip_fresh = tmp_path / "venv-rb-pip-fresh"
    failing_pip = _write_executable(
        tmp_path / "stubs-fail" / "pip_fail.sh",
        "#!/bin/sh\necho 'simulated pip failure' >&2\nexit 7\n",
    )
    before_hashes = tree_hashes(home_pip_fresh)
    before_dirs = _tree_dirs(home_pip_fresh)
    before_entries = _all_entries(home_pip_fresh)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_pip_fresh),
            "--venv",
            str(venv_pip_fresh),
        ],
        env=_stub_env(stubs, home_pip_fresh, {"AC_INSTALL_PIP_CMD": str(failing_pip)}),
    )
    assert proc.returncode == 7, proc.stderr
    assert tree_hashes(home_pip_fresh) == before_hashes
    assert _tree_dirs(home_pip_fresh) == before_dirs
    assert _all_entries(home_pip_fresh) == before_entries
    assert not venv_pip_fresh.exists()

    # 1b. Failure at pip on --backup update with pre-existing configs AND pre-existing venv
    # Mutate existing files, delete a file and symlink, and create new files/dirs in venv_dir before failing.
    home_pip_bak = make_isolated_home(tmp_path, "home-rb-pip-bak")
    paths_pip_bak = _prepare_preexisting_configs(home_pip_bak)
    venv_pip_existing = tmp_path / "venv-rb-pip-existing"
    _make_python_stub(venv_pip_existing / "bin" / "python", 3, 14, 0)
    (venv_pip_existing / "bin" / "python3").symlink_to("python")
    (venv_pip_existing / "bin" / "ext_env").symlink_to("/usr/bin/env")
    site_pkgs = venv_pip_existing / "lib" / "python3.14" / "site-packages"
    site_pkgs.mkdir(parents=True, exist_ok=True)
    (site_pkgs / "existing_pkg.py").write_text("VERSION = '1.0'\n", encoding="utf-8")
    (site_pkgs / "to_delete.py").write_text("KEEP = True\n", encoding="utf-8")
    ro_dir = venv_pip_existing / "ro_meta"
    ro_dir.mkdir(parents=True, exist_ok=True)
    ro_file = ro_dir / "info.txt"
    ro_file.write_text("readonly-metadata\n", encoding="utf-8")
    ro_file.chmod(0o444)
    ro_dir.chmod(0o555)
    venv_sentinel = venv_pip_existing / "user_sentinel.txt"
    venv_sentinel.write_text("keep-existing-venv\n", encoding="utf-8")

    mutating_failing_pip = _write_executable(
        tmp_path / "stubs-fail" / "pip_mutate_and_fail.sh",
        f"""#!/bin/sh
set -eu
printf 'MUTATED = True\\n' > '{site_pkgs}/existing_pkg.py'
printf 'corrupted-sentinel\\n' > '{venv_sentinel}'
rm -f '{site_pkgs}/to_delete.py' '{venv_pip_existing}/bin/python3'
mkdir -p '{site_pkgs}/partial_pkg'
printf 'BROKEN = 1\\n' > '{site_pkgs}/partial_pkg/mod.py'
ln -s 'partial_pkg/mod.py' '{site_pkgs}/stray_link'
echo 'simulated pip mutation then failure' >&2
exit 7
""",
    )

    before_hashes = tree_hashes(home_pip_bak)
    before_dirs = _tree_dirs(home_pip_bak)
    before_entries = _all_entries(home_pip_bak)
    before_venv_hashes = tree_hashes(venv_pip_existing)
    before_venv_dirs = _tree_dirs(venv_pip_existing)
    before_venv_entries = _all_entries(venv_pip_existing)

    try:
        proc = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude,codex",
                "--with-hooks",
                "--backup",
                "--home",
                str(home_pip_bak),
                "--venv",
                str(venv_pip_existing),
            ],
            env=_stub_env(stubs, home_pip_bak, {"AC_INSTALL_PIP_CMD": str(mutating_failing_pip)}),
        )
        assert proc.returncode == 7, proc.stderr
        assert tree_hashes(home_pip_bak) == before_hashes
        assert _tree_dirs(home_pip_bak) == before_dirs
        assert _all_entries(home_pip_bak) == before_entries
        assert stat.S_IMODE(paths_pip_bak["local_cfg"].stat().st_mode) == 0o640
        assert tree_hashes(venv_pip_existing) == before_venv_hashes
        assert _tree_dirs(venv_pip_existing) == before_venv_dirs
        assert _all_entries(venv_pip_existing) == before_venv_entries
        assert stat.S_IMODE(ro_dir.stat().st_mode) == 0o555
        assert stat.S_IMODE(ro_file.stat().st_mode) == 0o444
        assert venv_sentinel.read_text(encoding="utf-8") == "keep-existing-venv\n"
    finally:
        if ro_dir.exists():
            ro_dir.chmod(0o755)
        if ro_file.exists():
            ro_file.chmod(0o644)

    # 2a. Failure at hooks (after sources + venv + MCP written) on fresh install
    home_hooks_fresh = make_isolated_home(tmp_path, "home-rb-hooks-fresh")
    venv_hooks_fresh = tmp_path / "venv-rb-hooks-fresh"
    corrupt_hooks_pip = _write_executable(
        tmp_path / "stubs-fail" / "pip_corrupt_hooks_fresh.sh",
        f"""#!/bin/sh
set -eu
mkdir -p '{home_hooks_fresh}/.claude'
printf '{{corrupt-mid-run' > '{home_hooks_fresh}/.claude/settings.json'
""",
    )
    before_hashes = tree_hashes(home_hooks_fresh)
    before_dirs = _tree_dirs(home_hooks_fresh)
    before_entries = _all_entries(home_hooks_fresh)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_hooks_fresh),
            "--venv",
            str(venv_hooks_fresh),
        ],
        env=_stub_env(stubs, home_hooks_fresh, {"AC_INSTALL_PIP_CMD": str(corrupt_hooks_pip)}),
    )
    assert proc.returncode != 0
    assert tree_hashes(home_hooks_fresh) == before_hashes
    assert _tree_dirs(home_hooks_fresh) == before_dirs
    assert _all_entries(home_hooks_fresh) == before_entries
    assert not venv_hooks_fresh.exists()

    # 2b. Failure at hooks (after sources + MCP updated with backups) on --backup update
    home_hooks_bak = make_isolated_home(tmp_path, "home-rb-hooks-bak")
    paths_hooks_bak = _prepare_preexisting_configs(home_hooks_bak)
    venv_hooks_bak = tmp_path / "venv-rb-hooks-bak"
    corrupt_hooks_bak_pip = _write_executable(
        tmp_path / "stubs-fail" / "pip_corrupt_hooks_bak.sh",
        f"""#!/bin/sh
set -eu
printf '{{corrupt-mid-run' > '{home_hooks_bak}/.claude/settings.json'
""",
    )
    before_hashes = tree_hashes(home_hooks_bak)
    before_dirs = _tree_dirs(home_hooks_bak)
    before_entries = _all_entries(home_hooks_bak)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--backup",
            "--home",
            str(home_hooks_bak),
            "--venv",
            str(venv_hooks_bak),
        ],
        env=_stub_env(stubs, home_hooks_bak, {"AC_INSTALL_PIP_CMD": str(corrupt_hooks_bak_pip)}),
    )
    assert proc.returncode != 0
    assert tree_hashes(home_hooks_bak) == before_hashes
    assert _tree_dirs(home_hooks_bak) == before_dirs
    assert _all_entries(home_hooks_bak) == before_entries
    assert stat.S_IMODE(paths_hooks_bak["local_cfg"].stat().st_mode) == 0o640
    assert stat.S_IMODE(paths_hooks_bak["settings_path"].stat().st_mode) == 0o644
    assert not venv_hooks_bak.exists()

    # 3a. Failure at rebuild (after sources + venv + MCP + hooks written & staged state/DB mutated) on fresh install
    home_reb_fresh = make_isolated_home(tmp_path, "home-rb-step5-fresh")
    venv_reb_fresh = tmp_path / "venv-rb-step5-fresh"
    state_dir_fresh = home_reb_fresh / ".local" / "state" / "agent-context"
    failing_rebuild_fresh = _write_executable(
        tmp_path / "stubs-fail" / "step5_fail_fresh.sh",
        f"""#!{sys.executable}
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
state_dir = cfg.local.state_dir
db_path = cfg.local.db_path
state_dir.mkdir(parents=True, exist_ok=True)
db_path.parent.mkdir(parents=True, exist_ok=True)
db_path.write_bytes(b"partial-db")
Path(f"{{db_path}}-wal").write_bytes(b"partial-wal")
Path(f"{{db_path}}-shm").write_bytes(b"partial-shm")
(state_dir / "writer.lock").write_bytes(b"lock")
sys.stderr.write("simulated step5 failure\\n")
raise SystemExit(9)
""",
    )
    before_hashes = tree_hashes(home_reb_fresh)
    before_dirs = _tree_dirs(home_reb_fresh)
    before_entries = _all_entries(home_reb_fresh)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_reb_fresh),
            "--venv",
            str(venv_reb_fresh),
        ],
        env=_stub_env(stubs, home_reb_fresh, {"AC_INSTALL_REBUILD_CMD": str(failing_rebuild_fresh)}),
    )
    assert proc.returncode == 9, proc.stderr
    assert not state_dir_fresh.exists()
    assert tree_hashes(home_reb_fresh) == before_hashes
    assert _tree_dirs(home_reb_fresh) == before_dirs
    assert _all_entries(home_reb_fresh) == before_entries
    assert not venv_reb_fresh.exists()

    # 3b. Failure at rebuild on --backup update (after sources + MCP + hooks updated with backups & staged DB mutated)
    home_reb_bak = make_isolated_home(tmp_path, "home-rb-step5-bak")
    paths_reb_bak = _prepare_preexisting_configs(home_reb_bak)
    venv_reb_bak = tmp_path / "venv-rb-step5-bak"
    state_dir_bak = home_reb_bak / ".local" / "state" / "agent-context"
    failing_rebuild_bak = _write_executable(
        tmp_path / "stubs-fail" / "step5_fail_bak.sh",
        f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
cfg.local.state_dir.mkdir(parents=True, exist_ok=True)
cfg.local.db_path.parent.mkdir(parents=True, exist_ok=True)
cfg.local.db_path.write_bytes(b"partial-db")
Path(f"{{cfg.local.db_path}}-wal").write_bytes(b"partial-wal")
Path(f"{{cfg.local.db_path}}-shm").write_bytes(b"partial-shm")
sys.stderr.write("simulated step5 failure\\n")
raise SystemExit(9)
""",
    )
    before_hashes = tree_hashes(home_reb_bak)
    before_dirs = _tree_dirs(home_reb_bak)
    before_entries = _all_entries(home_reb_bak)

    proc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--backup",
            "--home",
            str(home_reb_bak),
            "--venv",
            str(venv_reb_bak),
        ],
        env=_stub_env(stubs, home_reb_bak, {"AC_INSTALL_REBUILD_CMD": str(failing_rebuild_bak)}),
    )
    assert proc.returncode == 9, proc.stderr
    assert not state_dir_bak.exists()
    assert tree_hashes(home_reb_bak) == before_hashes
    assert _tree_dirs(home_reb_bak) == before_dirs
    assert _all_entries(home_reb_bak) == before_entries
    assert stat.S_IMODE(paths_reb_bak["local_cfg"].stat().st_mode) == 0o640
    assert stat.S_IMODE(paths_reb_bak["settings_path"].stat().st_mode) == 0o644
    assert not venv_reb_bak.exists()


def test_install_preflight_rejects_overlapping_target_paths_zero_writes(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. Direct overlap: --agents claude --local-config <home>/.claude.json (real run + --dry-run + skip flags)
    home_direct = make_isolated_home(tmp_path, "home-overlap-direct")
    venv_direct = tmp_path / "venv-overlap-direct"
    before_hashes = tree_hashes(home_direct)
    before_dirs = _tree_dirs(home_direct)
    before_entries = _all_entries(home_direct)

    for extra_flags in (
        [],
        ["--dry-run"],
        ["--skip-venv", "--skip-rebuild"],
    ):
        proc = _run_install(
            [
                "--non-interactive",
                "--agents",
                "claude",
                "--local-config",
                str(home_direct / ".claude.json"),
                "--home",
                str(home_direct),
                "--venv",
                str(venv_direct),
                *extra_flags,
            ],
            env=_stub_env(stubs, home_direct),
        )
        assert proc.returncode == 3, f"flags={extra_flags}: rc={proc.returncode}, stderr={proc.stderr!r}"
        assert "overlapping" in proc.stderr.lower()
        assert "sources" in proc.stderr
        assert "mcp:claude" in proc.stderr
        assert tree_hashes(home_direct) == before_hashes
        assert _tree_dirs(home_direct) == before_dirs
        assert _all_entries(home_direct) == before_entries
        assert not venv_direct.exists()
        assert not stubs["calls_log"].exists()

    # 2. Symlink aliasing: <home>/sources-alias.yaml -> <home>/.claude.json
    home_sym = make_isolated_home(tmp_path, "home-overlap-symlink")
    venv_sym = tmp_path / "venv-overlap-symlink"
    alias_link = home_sym / "sources-alias.yaml"
    alias_link.symlink_to(home_sym / ".claude.json")
    before_hashes = tree_hashes(home_sym)
    before_dirs = _tree_dirs(home_sym)
    before_entries = _all_entries(home_sym)

    proc_sym = _run_install(
        [
            "--non-interactive",
            "--agents",
            "claude",
            "--local-config",
            str(alias_link),
            "--home",
            str(home_sym),
            "--venv",
            str(venv_sym),
        ],
        env=_stub_env(stubs, home_sym),
    )
    assert proc_sym.returncode == 3, proc_sym.stderr
    assert "overlapping" in proc_sym.stderr.lower()
    assert "sources" in proc_sym.stderr
    assert "mcp:claude" in proc_sym.stderr
    assert tree_hashes(home_sym) == before_hashes
    assert _tree_dirs(home_sym) == before_dirs
    assert _all_entries(home_sym) == before_entries
    assert not venv_sym.exists()
    assert not stubs["calls_log"].exists()

    # 3. Custom adapter overlapping an existing agent's MCP config path
    custom_dir = tmp_path / "overlap-agents"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "claude.sh").write_text(
        (REPO_ROOT / "agents.d" / "claude.sh").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (custom_dir / "dupagent.sh").write_text(
        """# Overlapping custom adapter
agent_dupagent_label() { printf '%s\\n' "Duplicate Agent"; }
agent_dupagent_cli_bin() { printf '%s\\n' "dupagent"; }
agent_dupagent_mcp_config_relpath() { printf '%s\\n' ".claude.json"; }
agent_dupagent_mcp_config_format() { printf '%s\\n' "json"; }
agent_dupagent_hooks_support() { printf '%s\\n' "no"; }
agent_dupagent_source_kinds() { :; }
""",
        encoding="utf-8",
    )
    home_dup = make_isolated_home(tmp_path, "home-overlap-adapter")
    venv_dup = tmp_path / "venv-overlap-adapter"
    before_hashes = tree_hashes(home_dup)
    before_dirs = _tree_dirs(home_dup)
    before_entries = _all_entries(home_dup)

    proc_dup = _run_install(
        [
            "--non-interactive",
            "--agents",
            "claude,dupagent",
            "--home",
            str(home_dup),
            "--venv",
            str(venv_dup),
        ],
        env=_stub_env(stubs, home_dup, {"AC_AGENTS_DIR": str(custom_dir)}),
    )
    assert proc_dup.returncode == 3, proc_dup.stderr
    assert "overlapping" in proc_dup.stderr.lower()
    assert "mcp:claude" in proc_dup.stderr
    assert "mcp:dupagent" in proc_dup.stderr
    assert tree_hashes(home_dup) == before_hashes
    assert _tree_dirs(home_dup) == before_dirs
    assert _all_entries(home_dup) == before_entries
    assert not venv_dup.exists()
    assert not stubs["calls_log"].exists()

    # 4. --local-config overlapping Claude hooks settings.json and --db-path overlapping MCP config
    home_misc_ov = make_isolated_home(tmp_path, "home-overlap-hooks-db")
    venv_misc_ov = tmp_path / "venv-overlap-hooks-db"
    before_hashes = tree_hashes(home_misc_ov)
    before_dirs = _tree_dirs(home_misc_ov)
    before_entries = _all_entries(home_misc_ov)

    proc_hooks_ov = _run_install(
        [
            "--non-interactive",
            "--agents",
            "claude",
            "--with-hooks",
            "--local-config",
            str(home_misc_ov / ".claude" / "settings.json"),
            "--home",
            str(home_misc_ov),
            "--venv",
            str(venv_misc_ov),
        ],
        env=_stub_env(stubs, home_misc_ov),
    )
    assert proc_hooks_ov.returncode == 3, proc_hooks_ov.stderr
    assert "overlapping" in proc_hooks_ov.stderr.lower()
    assert "sources" in proc_hooks_ov.stderr
    assert "hooks:claude" in proc_hooks_ov.stderr
    assert tree_hashes(home_misc_ov) == before_hashes
    assert _tree_dirs(home_misc_ov) == before_dirs
    assert _all_entries(home_misc_ov) == before_entries

    proc_db_ov = _run_install(
        [
            "--non-interactive",
            "--agents",
            "claude",
            "--db-path",
            str(home_misc_ov / ".claude.json"),
            "--home",
            str(home_misc_ov),
            "--venv",
            str(venv_misc_ov),
        ],
        env=_stub_env(stubs, home_misc_ov),
    )
    assert proc_db_ov.returncode == 3, proc_db_ov.stderr
    assert "overlapping" in proc_db_ov.stderr.lower()
    assert "mcp:claude" in proc_db_ov.stderr
    assert "db" in proc_db_ov.stderr
    assert tree_hashes(home_misc_ov) == before_hashes
    assert _tree_dirs(home_misc_ov) == before_dirs
    assert _all_entries(home_misc_ov) == before_entries
    assert not venv_misc_ov.exists()
    assert not stubs["calls_log"].exists()


def test_existing_venv_mutations_rolled_back_on_later_step_failure_and_symlink_venv(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. Pre-existing venv mutated by succeeding pip, then later step (rebuild) fails
    home_later = make_isolated_home(tmp_path, "home-venv-later-fail")
    venv_later = tmp_path / "venv-existing-later-fail"
    _make_python_stub(venv_later / "bin" / "python", 3, 14, 0)
    (venv_later / "bin" / "python3").symlink_to("python")
    (venv_later / "bin" / "dangling").symlink_to("/nonexistent/original/target")
    site_pkgs = venv_later / "lib" / "python3.14" / "site-packages"
    site_pkgs.mkdir(parents=True, exist_ok=True)
    (site_pkgs / "existing.py").write_text("OLD = 1\n", encoding="utf-8")
    (site_pkgs / "removed_by_pip.py").write_text("REMOVE = 1\n", encoding="utf-8")

    mutating_ok_pip = _write_executable(
        tmp_path / "stubs-venv-rb" / "pip_mutate_ok.sh",
        f"""#!/bin/sh
set -eu
printf 'NEW = 2\\n' > '{site_pkgs}/existing.py'
rm -f '{site_pkgs}/removed_by_pip.py' '{venv_later}/bin/dangling'
mkdir -p '{site_pkgs}/installed_pkg'
printf 'INSTALLED = True\\n' > '{site_pkgs}/installed_pkg/__init__.py'
printf '#!/bin/sh\\necho cli\\n' > '{venv_later}/bin/agent-context'
chmod +x '{venv_later}/bin/agent-context'
""",
    )
    failing_rebuild = _write_executable(
        tmp_path / "stubs-venv-rb" / "rebuild_fail.sh",
        "#!/bin/sh\necho 'simulated later rebuild failure' >&2\nexit 9\n",
    )

    before_home_hashes = tree_hashes(home_later)
    before_home_dirs = _tree_dirs(home_later)
    before_home_entries = _all_entries(home_later)
    before_venv_hashes = tree_hashes(venv_later)
    before_venv_dirs = _tree_dirs(venv_later)
    before_venv_entries = _all_entries(venv_later)

    proc_later = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_later),
            "--venv",
            str(venv_later),
        ],
        env=_stub_env(
            stubs,
            home_later,
            {
                "AC_INSTALL_PIP_CMD": str(mutating_ok_pip),
                "AC_INSTALL_REBUILD_CMD": str(failing_rebuild),
            },
        ),
    )
    assert proc_later.returncode == 9, proc_later.stderr
    assert tree_hashes(home_later) == before_home_hashes
    assert _tree_dirs(home_later) == before_home_dirs
    assert _all_entries(home_later) == before_home_entries
    assert tree_hashes(venv_later) == before_venv_hashes
    assert _tree_dirs(venv_later) == before_venv_dirs
    assert _all_entries(venv_later) == before_venv_entries

    # 2. Pre-existing symlinked venv_dir -> real_venv; pip mutates target and fails
    home_sym = make_isolated_home(tmp_path, "home-venv-sym-fail")
    real_venv = tmp_path / "real-venv-target"
    _make_python_stub(real_venv / "bin" / "python", 3, 14, 0)
    (real_venv / "bin" / "python3").symlink_to("python")
    (real_venv / "marker.txt").write_text("real-venv-original\n", encoding="utf-8")
    venv_link = tmp_path / "venv-symlink"
    venv_link.symlink_to(real_venv)

    mutating_sym_pip = _write_executable(
        tmp_path / "stubs-venv-rb" / "pip_mutate_sym_fail.sh",
        f"""#!/bin/sh
set -eu
printf 'mutated-through-symlink\\n' > '{venv_link}/marker.txt'
printf 'extra\\n' > '{venv_link}/new_file.txt'
exit 7
""",
    )

    before_sym_home_hashes = tree_hashes(home_sym)
    before_sym_home_dirs = _tree_dirs(home_sym)
    before_real_venv_hashes = tree_hashes(real_venv)
    before_real_venv_dirs = _tree_dirs(real_venv)
    before_real_venv_entries = _all_entries(real_venv)

    proc_sym = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_sym),
            "--venv",
            str(venv_link),
        ],
        env=_stub_env(stubs, home_sym, {"AC_INSTALL_PIP_CMD": str(mutating_sym_pip)}),
    )
    assert proc_sym.returncode == 7, proc_sym.stderr
    assert venv_link.is_symlink()
    assert os.readlink(venv_link) == str(real_venv)
    assert tree_hashes(home_sym) == before_sym_home_hashes
    assert _tree_dirs(home_sym) == before_sym_home_dirs
    assert tree_hashes(real_venv) == before_real_venv_hashes
    assert _tree_dirs(real_venv) == before_real_venv_dirs
    assert _all_entries(real_venv) == before_real_venv_entries


def test_step5_rollback_covers_real_runtime_and_preexisting_state_and_db(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. REAL agent_context.cli rebuild against a pre-existing corrupt/unrecognized DB
    #    with a fresh (non-existent) state_dir -> creates dirty/, requests/pending/,
    #    processing/, logs/, writer.lock, status.json, then rejects DB (exit 1).
    #    Installer must roll back ALL runtime dirs/files, configs, venv, and keep corrupt DB untouched.
    home_real = make_isolated_home(tmp_path, "home-rb-real-runtime")
    (home_real / ".config" / "agent-context" / "memories" / "approved").mkdir(parents=True, exist_ok=True)
    venv_real = tmp_path / "venv-rb-real-runtime"
    state_dir_real = home_real / ".local" / "state" / "agent-context"
    ext_db_dir_real = tmp_path / "external-corrupt-db-real"
    ext_db_dir_real.mkdir(parents=True, exist_ok=True)
    corrupt_db_real = ext_db_dir_real / "corrupt.db"
    corrupt_db_real.write_bytes(b"this is not an sqlite database\n" * 16)
    corrupt_db_real.chmod(0o640)

    runtime_created_log = tmp_path / "real_runtime_created_entries.txt"
    live_untouched_log = tmp_path / "real_runtime_live_state_exists.txt"
    real_rebuild_wrapper = _write_executable(
        tmp_path / "stubs-rb" / "real_rebuild.sh",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
stage_state = cfg.local.state_dir
if stage_state.is_dir():
    entries = ["."] + sorted(f"./{{p.relative_to(stage_state).as_posix()}}" for p in stage_state.rglob("*"))
    Path({str(runtime_created_log)!r}).write_text("\\n".join(entries) + "\\n", encoding="utf-8")
Path({str(live_untouched_log)!r}).write_text(
    "exists" if Path({str(state_dir_real)!r}).exists() else "absent",
    encoding="utf-8",
)
raise SystemExit(proc.returncode)
""",
    )

    before_home_hashes = tree_hashes(home_real)
    before_home_dirs = _tree_dirs(home_real)
    before_home_entries = _all_entries(home_real)
    before_ext_hashes = tree_hashes(ext_db_dir_real)
    before_ext_dirs = _tree_dirs(ext_db_dir_real)
    before_ext_entries = _all_entries(ext_db_dir_real)

    proc_real = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_real),
            "--venv",
            str(venv_real),
            "--state-dir",
            str(state_dir_real),
            "--db-path",
            str(corrupt_db_real),
        ],
        env=_stub_env(stubs, home_real, {"AC_INSTALL_REBUILD_CMD": str(real_rebuild_wrapper)}),
    )
    assert proc_real.returncode == 1, f"stdout={proc_real.stdout!r}\nstderr={proc_real.stderr!r}"
    # Prove the real runtime ran in isolated stage, created runtime subdirs & pending request,
    # rejected corrupt DB, and NEVER touched live state_dir
    assert runtime_created_log.is_file()
    assert live_untouched_log.read_text(encoding="utf-8") == "absent"
    runtime_entries = set(runtime_created_log.read_text(encoding="utf-8").splitlines())
    assert "./dirty" in runtime_entries
    assert "./requests/pending" in runtime_entries
    assert "./processing" in runtime_entries
    assert "./logs" in runtime_entries
    assert "./writer.lock" in runtime_entries
    assert any(entry.startswith("./requests/pending/") for entry in runtime_entries)
    assert not state_dir_real.exists()
    assert not (home_real / ".local").exists()
    assert not venv_real.exists()
    assert tree_hashes(home_real) == before_home_hashes
    assert _tree_dirs(home_real) == before_home_dirs
    assert _all_entries(home_real) == before_home_entries
    assert tree_hashes(ext_db_dir_real) == before_ext_hashes
    assert _tree_dirs(ext_db_dir_real) == before_ext_dirs
    assert _all_entries(ext_db_dir_real) == before_ext_entries
    assert stat.S_IMODE(corrupt_db_real.stat().st_mode) == 0o640

    # 2. Fresh state_dir + pre-existing external DB where staged rebuild mutates configured state/DB,
    #    creates sidecars & temp build files before failing -> live state_dir never created, live DB untouched.
    home_fresh_ext = make_isolated_home(tmp_path, "home-rb-fresh-ext")
    venv_fresh_ext = tmp_path / "venv-rb-fresh-ext"
    state_fresh_ext = home_fresh_ext / ".local" / "state" / "agent-context"
    ext_dir_2 = tmp_path / "external-db-mutated"
    ext_dir_2.mkdir(parents=True, exist_ok=True)
    ext_db_2 = ext_dir_2 / "index.db"
    ext_db_2.write_bytes(b"original-external-db-bytes\n")
    ext_db_2.chmod(0o640)

    mutating_rebuild_ext = _write_executable(
        tmp_path / "stubs-rb" / "rebuild_mutate_ext.sh",
        f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
st = cfg.local.state_dir
db = cfg.local.db_path
for rel in ("dirty", "requests/pending", "processing", "logs"):
    (st / rel).mkdir(parents=True, exist_ok=True)
(st / "requests/pending/manual-1.json").write_text("req\\n", encoding="utf-8")
(st / "logs/runtime.log").write_text("log\\n", encoding="utf-8")
(st / "writer.lock").write_text("lock\\n", encoding="utf-8")
(st / "status.json").write_text("{{}}\\n", encoding="utf-8")
db.parent.mkdir(parents=True, exist_ok=True)
db.write_bytes(b"mutated-db-bytes\\n")
Path(f"{{db}}-wal").write_bytes(b"wal\\n")
Path(f"{{db}}-shm").write_bytes(b"shm\\n")
Path(f"{{db}}-journal").write_bytes(b"journal\\n")
(db.parent / f".{{db.name}}.build-leftover").write_bytes(b"tmpbuild\\n")
raise SystemExit(9)
""",
    )

    before_home_hashes = tree_hashes(home_fresh_ext)
    before_home_dirs = _tree_dirs(home_fresh_ext)
    before_home_entries = _all_entries(home_fresh_ext)
    before_ext_hashes = tree_hashes(ext_dir_2)
    before_ext_dirs = _tree_dirs(ext_dir_2)
    before_ext_entries = _all_entries(ext_dir_2)

    proc_ext = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_fresh_ext),
            "--venv",
            str(venv_fresh_ext),
            "--state-dir",
            str(state_fresh_ext),
            "--db-path",
            str(ext_db_2),
        ],
        env=_stub_env(stubs, home_fresh_ext, {"AC_INSTALL_REBUILD_CMD": str(mutating_rebuild_ext)}),
    )
    assert proc_ext.returncode == 9, proc_ext.stderr
    assert not state_fresh_ext.exists()
    assert not venv_fresh_ext.exists()
    assert tree_hashes(home_fresh_ext) == before_home_hashes
    assert _tree_dirs(home_fresh_ext) == before_home_dirs
    assert _all_entries(home_fresh_ext) == before_home_entries
    assert tree_hashes(ext_dir_2) == before_ext_hashes
    assert _tree_dirs(ext_dir_2) == before_ext_dirs
    assert _all_entries(ext_dir_2) == before_ext_entries
    assert stat.S_IMODE(ext_db_2.stat().st_mode) == 0o640

    # 3. Pre-existing state_dir (with files, subdirs, symlinks) + pre-existing DB INSIDE state_dir
    home_pre_in = make_isolated_home(tmp_path, "home-rb-pre-state-in")
    venv_pre_in = tmp_path / "venv-rb-pre-state-in"
    state_pre_in = home_pre_in / ".local" / "state" / "agent-context"
    (state_pre_in / "logs").mkdir(parents=True, exist_ok=True)
    (state_pre_in / "keep_dir").mkdir(parents=True, exist_ok=True)
    (state_pre_in / "status.json").write_text('{"old_status": 1}\n', encoding="utf-8")
    (state_pre_in / "logs" / "old.log").write_text("old-log-line\n", encoding="utf-8")
    (state_pre_in / "keep_dir" / "note.txt").write_text("keep-me\n", encoding="utf-8")
    (state_pre_in / "note_link").symlink_to("keep_dir/note.txt")
    db_inside = state_pre_in / "index.db"
    db_inside.write_bytes(b"preexisting-inside-db\n")
    db_inside.chmod(0o640)
    (state_pre_in / "index.db-wal").write_bytes(b"preexisting-wal\n")

    mutating_rebuild_in = _write_executable(
        tmp_path / "stubs-rb" / "rebuild_mutate_pre_in.sh",
        f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
st = cfg.local.state_dir
db = cfg.local.db_path
# Confirm staged rebuild received pre-existing status.json and DB bytes
assert (st / "status.json").read_text(encoding="utf-8") == '{{"old_status": 1}}\\n'
assert db.read_bytes() == b"preexisting-inside-db\\n"
assert Path(f"{{db}}-wal").read_bytes() == b"preexisting-wal\\n"
for rel in ("dirty", "requests/pending", "processing"):
    (st / rel).mkdir(parents=True, exist_ok=True)
(st / "requests/pending/req-2.json").write_text("req-2\\n", encoding="utf-8")
(st / "status.json").write_text('{{"corrupted": true}}\\n', encoding="utf-8")
db.write_bytes(b"overwritten-db\\n")
Path(f"{{db}}-wal").write_bytes(b"overwritten-wal\\n")
Path(f"{{db}}-shm").write_bytes(b"new-shm\\n")
raise SystemExit(9)
""",
    )

    before_home_hashes = tree_hashes(home_pre_in)
    before_home_dirs = _tree_dirs(home_pre_in)
    before_home_entries = _all_entries(home_pre_in)
    before_state_hashes = tree_hashes(state_pre_in)
    before_state_dirs = _tree_dirs(state_pre_in)
    before_state_entries = _all_entries(state_pre_in)

    proc_pre_in = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,codex",
            "--home",
            str(home_pre_in),
            "--venv",
            str(venv_pre_in),
            "--state-dir",
            str(state_pre_in),
            "--db-path",
            str(db_inside),
        ],
        env=_stub_env(stubs, home_pre_in, {"AC_INSTALL_REBUILD_CMD": str(mutating_rebuild_in)}),
    )
    assert proc_pre_in.returncode == 9, proc_pre_in.stderr
    assert not venv_pre_in.exists()
    assert tree_hashes(home_pre_in) == before_home_hashes
    assert _tree_dirs(home_pre_in) == before_home_dirs
    assert _all_entries(home_pre_in) == before_home_entries
    assert tree_hashes(state_pre_in) == before_state_hashes
    assert _tree_dirs(state_pre_in) == before_state_dirs
    assert _all_entries(state_pre_in) == before_state_entries
    assert stat.S_IMODE(db_inside.stat().st_mode) == 0o640

    # 4. Pre-existing state_dir + pre-existing corrupt DB OUTSIDE state_dir with REAL agent_context.cli rebuild
    home_pre_out = make_isolated_home(tmp_path, "home-rb-pre-state-out")
    venv_pre_out = tmp_path / "venv-rb-pre-state-out"
    state_pre_out = tmp_path / "preexisting-state-out"
    (state_pre_out / "existing_sub").mkdir(parents=True, exist_ok=True)
    (state_pre_out / "existing_sub" / "keep.txt").write_text("state-keep\n", encoding="utf-8")
    (state_pre_out / "status.json").write_text('{"gen": 42}\n', encoding="utf-8")
    ext_dir_4 = tmp_path / "preexisting-db-out"
    ext_dir_4.mkdir(parents=True, exist_ok=True)
    db_outside = ext_dir_4 / "outside.db"
    db_outside.write_bytes(b"preexisting-outside-corrupt-db\n" * 8)
    db_outside.chmod(0o640)

    before_home_hashes = tree_hashes(home_pre_out)
    before_home_dirs = _tree_dirs(home_pre_out)
    before_state_hashes = tree_hashes(state_pre_out)
    before_state_dirs = _tree_dirs(state_pre_out)
    before_state_entries = _all_entries(state_pre_out)
    before_ext_hashes = tree_hashes(ext_dir_4)
    before_ext_dirs = _tree_dirs(ext_dir_4)
    before_ext_entries = _all_entries(ext_dir_4)

    proc_pre_out = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--no-hooks",
            "--skip-venv",
            "--python",
            sys.executable,
            "--home",
            str(home_pre_out),
            "--venv",
            str(venv_pre_out),
            "--state-dir",
            str(state_pre_out),
            "--db-path",
            str(db_outside),
        ],
        env={"HOME": str(home_pre_out), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc_pre_out.returncode == 1, proc_pre_out.stderr
    assert not venv_pre_out.exists()
    assert tree_hashes(home_pre_out) == before_home_hashes
    assert _tree_dirs(home_pre_out) == before_home_dirs
    assert tree_hashes(state_pre_out) == before_state_hashes
    assert _tree_dirs(state_pre_out) == before_state_dirs
    assert _all_entries(state_pre_out) == before_state_entries
    assert tree_hashes(ext_dir_4) == before_ext_hashes
    assert _tree_dirs(ext_dir_4) == before_ext_dirs
    assert _all_entries(ext_dir_4) == before_ext_entries
    assert stat.S_IMODE(db_outside.stat().st_mode) == 0o640

    # 5. Unreadable (chmod 000) pre-existing DB fails closed during snapshot prep before any writes
    home_unreadable = make_isolated_home(tmp_path, "home-rb-unreadable-db")
    venv_unreadable = tmp_path / "venv-rb-unreadable-db"
    state_unreadable = home_unreadable / ".local" / "state" / "agent-context"
    unreadable_dir = tmp_path / "unreadable-db-dir"
    unreadable_dir.mkdir(parents=True, exist_ok=True)
    unreadable_db = unreadable_dir / "locked.db"
    unreadable_db.write_bytes(b"secret-locked-db\n")
    unreadable_db.chmod(0o000)

    before_home_hashes = tree_hashes(home_unreadable)
    before_home_dirs = _tree_dirs(home_unreadable)
    before_home_entries = _all_entries(home_unreadable)
    before_calls = stubs["calls_log"].read_text(encoding="utf-8") if stubs["calls_log"].is_file() else ""

    try:
        proc_unreadable = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy",
                "--home",
                str(home_unreadable),
                "--venv",
                str(venv_unreadable),
                "--state-dir",
                str(state_unreadable),
                "--db-path",
                str(unreadable_db),
            ],
            env=_stub_env(stubs, home_unreadable),
        )
        assert proc_unreadable.returncode == 3, proc_unreadable.stderr
        assert (stubs["calls_log"].read_text(encoding="utf-8") if stubs["calls_log"].is_file() else "") == before_calls
        assert tree_hashes(home_unreadable) == before_home_hashes
        assert _tree_dirs(home_unreadable) == before_home_dirs
        assert _all_entries(home_unreadable) == before_home_entries
        assert not venv_unreadable.exists()
        assert not state_unreadable.exists()
    finally:
        unreadable_db.chmod(0o644)


def _write_lock_holder_script(script_path: Path) -> Path:
    """Create a standalone Python helper that acquires flock(LOCK_EX) on writer.lock,
    optionally writes a live runtime marker file, records its PID & ready sentinel,
    and holds the lock until terminated."""
    return _write_executable(
        script_path,
        f"""#!{sys.executable}
import fcntl
import os
import signal
import sys
import time

lock_path = sys.argv[1]
ready_path = sys.argv[2]
pid_path = sys.argv[3]
marker_path = sys.argv[4] if len(sys.argv) > 4 else ""
marker_text = sys.argv[5] if len(sys.argv) > 5 else ""

stop = False

def _handle(_signum, _frame):
    global stop
    stop = True

signal.signal(signal.SIGTERM, _handle)
signal.signal(signal.SIGINT, _handle)

os.makedirs(os.path.dirname(lock_path), exist_ok=True)
fh = open(lock_path, "a+")
fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
if marker_path:
    with open(marker_path, "w", encoding="utf-8") as mf:
        mf.write(marker_text)
with open(pid_path, "w", encoding="utf-8") as pf:
    pf.write(str(os.getpid()))
with open(ready_path, "w", encoding="utf-8") as rf:
    rf.write("ready\\n")
try:
    while not stop:
        time.sleep(0.05)
finally:
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()
""",
    )


def _assert_writer_lock_held(lock_path: Path) -> None:
    """Verify via non-blocking flock probe that another process currently holds LOCK_EX on lock_path."""
    fd = os.open(lock_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno in (11, 35):  # EAGAIN on Linux/macOS
                return
            raise
        fcntl.flock(fd, fcntl.LOCK_UN)
        raise AssertionError(f"expected writer.lock to still be locked: {lock_path}")
    finally:
        os.close(fd)


def _assert_writer_lock_not_held(lock_path: Path) -> None:
    """Verify via non-blocking flock probe that no process currently holds LOCK_EX on lock_path."""
    fd = os.open(lock_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _terminate_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _wait_for_file(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            return
        time.sleep(0.02)
    raise TimeoutError(f"timed out waiting for {path}")


def test_writer_lock_coordination_and_inplace_inode_preserving_rollback(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)
    lock_holder_script = _write_lock_holder_script(tmp_path / "helpers" / "hold_lock.py")

    # 1. Active writer holds writer.lock BEFORE install.sh starts -> preflight fails closed (exit 3),
    #    zero writes anywhere, lock inode unchanged, lock still held; --skip-rebuild still succeeds.
    home_pre = make_isolated_home(tmp_path, "home-lock-before")
    venv_pre = tmp_path / "venv-lock-before"
    state_pre = home_pre / ".local" / "state" / "agent-context"
    state_pre.mkdir(parents=True, exist_ok=True)
    lock_pre = state_pre / "writer.lock"
    lock_pre.write_bytes(b"active-writer-lock\n")
    orig_ino_pre = lock_pre.stat().st_ino
    ext_db_dir_pre = tmp_path / "db-lock-before"
    ext_db_dir_pre.mkdir(parents=True, exist_ok=True)
    ext_db_pre = ext_db_dir_pre / "index.db"
    ext_db_pre.write_bytes(b"preexisting-db\n")

    ready_pre = tmp_path / "ready_pre"
    pid_pre = tmp_path / "pid_pre"
    holder_pre = subprocess.Popen(
        [str(lock_holder_script), str(lock_pre), str(ready_pre), str(pid_pre)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_file(ready_pre)
        _assert_writer_lock_held(lock_pre)

        before_home_hashes = tree_hashes(home_pre)
        before_home_dirs = _tree_dirs(home_pre)
        before_home_entries = _all_entries(home_pre)
        before_state_hashes = tree_hashes(state_pre)
        before_db_hashes = tree_hashes(ext_db_dir_pre)

        proc_pre = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude",
                "--home",
                str(home_pre),
                "--venv",
                str(venv_pre),
                "--state-dir",
                str(state_pre),
                "--db-path",
                str(ext_db_pre),
            ],
            env=_stub_env(stubs, home_pre),
        )
        assert proc_pre.returncode == 3, f"rc={proc_pre.returncode}, stderr={proc_pre.stderr!r}"
        assert "writer.lock" in proc_pre.stderr
        assert holder_pre.poll() is None
        assert lock_pre.stat().st_ino == orig_ino_pre
        _assert_writer_lock_held(lock_pre)
        assert tree_hashes(home_pre) == before_home_hashes
        assert _tree_dirs(home_pre) == before_home_dirs
        assert _all_entries(home_pre) == before_home_entries
        assert tree_hashes(state_pre) == before_state_hashes
        assert tree_hashes(ext_db_dir_pre) == before_db_hashes
        assert not venv_pre.exists()
        assert not stubs["calls_log"].exists()

        # Confirm suggested --skip-rebuild bypasses rebuild safely without disturbing the active writer
        proc_skip = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy",
                "--skip-rebuild",
                "--home",
                str(home_pre),
                "--venv",
                str(venv_pre),
                "--state-dir",
                str(state_pre),
                "--db-path",
                str(ext_db_pre),
            ],
            env=_stub_env(stubs, home_pre),
        )
        assert proc_skip.returncode == 0, proc_skip.stderr
        assert holder_pre.poll() is None
        assert lock_pre.stat().st_ino == orig_ino_pre
        _assert_writer_lock_held(lock_pre)
        assert tree_hashes(state_pre) == before_state_hashes
        assert tree_hashes(ext_db_dir_pre) == before_db_hashes
    finally:
        holder_pre.terminate()
        try:
            holder_pre.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder_pre.kill()
            holder_pre.wait(timeout=5)

    # 2. Concurrent writer acquires writer.lock & writes new runtime state DURING Step 2 (pip),
    #    then pip fails -> Steps 1..2 roll back, while state_dir, writer.lock inode, lock lease,
    #    and new runtime_live_marker.txt are 100% preserved untouched.
    home_mid_pip = make_isolated_home(tmp_path, "home-lock-mid-pip")
    venv_mid_pip = tmp_path / "venv-lock-mid-pip"
    state_mid_pip = home_mid_pip / ".local" / "state" / "agent-context"
    state_mid_pip.mkdir(parents=True, exist_ok=True)
    lock_mid_pip = state_mid_pip / "writer.lock"
    lock_mid_pip.write_bytes(b"mid-pip-lock\n")
    orig_ino_mid_pip = lock_mid_pip.stat().st_ino
    (state_mid_pip / "status.json").write_text('{"gen": 1}\n', encoding="utf-8")
    live_marker_pip = state_mid_pip / "runtime_live_marker.txt"
    ready_pip = tmp_path / "ready_mid_pip"
    pid_pip = tmp_path / "pid_mid_pip"

    pip_spawn_and_fail = _write_executable(
        tmp_path / "stubs-lock" / "pip_spawn_writer_and_fail.sh",
        f"""#!/bin/sh
set -eu
'{lock_holder_script}' '{lock_mid_pip}' '{ready_pip}' '{pid_pip}' '{live_marker_pip}' 'live-writer-during-pip
' </dev/null >/dev/null 2>&1 &
i=0
while [ ! -f '{ready_pip}' ] && [ "$i" -lt 250 ]; do
    sleep 0.02
    i=$((i + 1))
done
test -f '{ready_pip}'
echo 'simulated pip failure while writer active' >&2
exit 7
""",
    )

    try:
        proc_mid_pip = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude",
                "--with-hooks",
                "--home",
                str(home_mid_pip),
                "--venv",
                str(venv_mid_pip),
                "--state-dir",
                str(state_mid_pip),
            ],
            env=_stub_env(stubs, home_mid_pip, {"AC_INSTALL_PIP_CMD": str(pip_spawn_and_fail)}),
        )
        assert proc_mid_pip.returncode == 7, proc_mid_pip.stderr
        assert not (home_mid_pip / ".config" / "agent-context").exists()
        assert not (home_mid_pip / ".gemini").exists()
        assert not (home_mid_pip / ".claude.json").exists()
        assert not venv_mid_pip.exists()
        assert lock_mid_pip.stat().st_ino == orig_ino_mid_pip
        _assert_writer_lock_held(lock_mid_pip)
        assert live_marker_pip.read_text(encoding="utf-8") == "live-writer-during-pip\n"
        assert (state_mid_pip / "status.json").read_text(encoding="utf-8") == '{"gen": 1}\n'
    finally:
        if pid_pip.is_file():
            _terminate_pid(int(pid_pip.read_text(encoding="utf-8").strip()))

    # 3. Concurrent writer acquires writer.lock during Step 2 (pip succeeds) -> Steps 1..4 succeed,
    #    then Step 5 pre-check detects busy writer.lock (exit 3), rolls back Steps 1..4 completely,
    #    never runs rebuild, and leaves state_dir, writer.lock inode, lock lease, and live marker intact.
    home_pre_s5 = make_isolated_home(tmp_path, "home-lock-pre-step5")
    venv_pre_s5 = tmp_path / "venv-lock-pre-step5"
    state_pre_s5 = home_pre_s5 / ".local" / "state" / "agent-context"
    state_pre_s5.mkdir(parents=True, exist_ok=True)
    lock_pre_s5 = state_pre_s5 / "writer.lock"
    lock_pre_s5.write_bytes(b"pre-step5-lock\n")
    orig_ino_pre_s5 = lock_pre_s5.stat().st_ino
    (state_pre_s5 / "status.json").write_text('{"gen": 2}\n', encoding="utf-8")
    live_marker_s5 = state_pre_s5 / "runtime_live_marker.txt"
    ready_s5 = tmp_path / "ready_pre_s5"
    pid_s5 = tmp_path / "pid_pre_s5"
    rebuild_sentinel_s5 = tmp_path / "rebuild_ran_s5"

    pip_spawn_and_ok = _write_executable(
        tmp_path / "stubs-lock" / "pip_spawn_writer_and_ok.sh",
        f"""#!/bin/sh
set -eu
'{lock_holder_script}' '{lock_pre_s5}' '{ready_s5}' '{pid_s5}' '{live_marker_s5}' 'live-writer-before-step5
' </dev/null >/dev/null 2>&1 &
i=0
while [ ! -f '{ready_s5}' ] && [ "$i" -lt 250 ]; do
    sleep 0.02
    i=$((i + 1))
done
test -f '{ready_s5}'
""",
    )
    rebuild_should_not_run = _write_executable(
        tmp_path / "stubs-lock" / "rebuild_should_not_run.sh",
        f"""#!/bin/sh
touch '{rebuild_sentinel_s5}'
exit 0
""",
    )

    try:
        proc_pre_s5 = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude,codex",
                "--with-hooks",
                "--home",
                str(home_pre_s5),
                "--venv",
                str(venv_pre_s5),
                "--state-dir",
                str(state_pre_s5),
            ],
            env=_stub_env(
                stubs,
                home_pre_s5,
                {
                    "AC_INSTALL_PIP_CMD": str(pip_spawn_and_ok),
                    "AC_INSTALL_REBUILD_CMD": str(rebuild_should_not_run),
                },
            ),
        )
        assert proc_pre_s5.returncode == 3, f"rc={proc_pre_s5.returncode}, stderr={proc_pre_s5.stderr!r}"
        assert "writer.lock" in proc_pre_s5.stderr
        assert not rebuild_sentinel_s5.exists()
        assert not (home_pre_s5 / ".config" / "agent-context").exists()
        assert not (home_pre_s5 / ".gemini").exists()
        assert not (home_pre_s5 / ".claude.json").exists()
        assert not (home_pre_s5 / ".claude").exists()
        assert not (home_pre_s5 / ".codex").exists()
        assert not venv_pre_s5.exists()
        assert lock_pre_s5.stat().st_ino == orig_ino_pre_s5
        _assert_writer_lock_held(lock_pre_s5)
        assert live_marker_s5.read_text(encoding="utf-8") == "live-writer-before-step5\n"
        assert (state_pre_s5 / "status.json").read_text(encoding="utf-8") == '{"gen": 2}\n'
    finally:
        if pid_s5.is_file():
            _terminate_pid(int(pid_s5.read_text(encoding="utf-8").strip()))

    # 4. Step 5 (rebuild) fails on pre-existing state_dir with pre-existing writer.lock (no other writer):
    #    staged rebuild discards stage on failure, leaving live state_dir/DB/ro_sub/writer.lock inode 100% untouched!
    home_inplace = make_isolated_home(tmp_path, "home-lock-inplace-rb")
    venv_inplace = tmp_path / "venv-lock-inplace-rb"
    state_inplace = home_inplace / ".local" / "state" / "agent-context"
    (state_inplace / "keep_dir").mkdir(parents=True, exist_ok=True)
    (state_inplace / "keep_dir" / "note.txt").write_text("keep-me-inplace\n", encoding="utf-8")
    (state_inplace / "note_link").symlink_to("keep_dir/note.txt")
    (state_inplace / "status.json").write_text('{"gen": 7}\n', encoding="utf-8")
    ro_sub = state_inplace / "ro_sub"
    ro_sub.mkdir(parents=True, exist_ok=True)
    ro_file = ro_sub / "ro_file.txt"
    ro_file.write_text("readonly-state-file\n", encoding="utf-8")
    ro_file.chmod(0o444)
    ro_sub.chmod(0o555)
    lock_inplace = state_inplace / "writer.lock"
    lock_inplace.write_bytes(b"original-lock-bytes\n")
    lock_inplace.chmod(0o640)
    orig_ino_inplace = lock_inplace.stat().st_ino
    db_inplace = state_inplace / "index.db"
    db_inplace.write_bytes(b"orig-inplace-db\n")
    db_inplace.chmod(0o640)

    mutating_rebuild_inplace = _write_executable(
        tmp_path / "stubs-lock" / "rebuild_mutate_inplace_fail.sh",
        f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
st = cfg.local.state_dir
db = cfg.local.db_path
for rel in ("dirty", "requests/pending", "processing", "logs"):
    (st / rel).mkdir(parents=True, exist_ok=True)
(st / "requests/pending/x.json").write_text("req-x\\n", encoding="utf-8")
(st / "status.json").write_text("mutated-status\\n", encoding="utf-8")
db.write_bytes(b"mutated-db\\n")
Path(f"{{db}}-wal").write_bytes(b"wal\\n")
raise SystemExit(9)
""",
    )

    before_home_hashes = tree_hashes(home_inplace)
    before_home_dirs = _tree_dirs(home_inplace)
    before_home_entries = _all_entries(home_inplace)
    before_state_hashes = tree_hashes(state_inplace)
    before_state_dirs = _tree_dirs(state_inplace)
    before_state_entries = _all_entries(state_inplace)

    try:
        proc_inplace = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude",
                "--with-hooks",
                "--home",
                str(home_inplace),
                "--venv",
                str(venv_inplace),
                "--state-dir",
                str(state_inplace),
                "--db-path",
                str(db_inplace),
            ],
            env=_stub_env(stubs, home_inplace, {"AC_INSTALL_REBUILD_CMD": str(mutating_rebuild_inplace)}),
        )
        assert proc_inplace.returncode == 9, proc_inplace.stderr
        assert not venv_inplace.exists()
        assert lock_inplace.stat().st_ino == orig_ino_inplace
        assert lock_inplace.read_bytes() == b"original-lock-bytes\n"
        assert stat.S_IMODE(lock_inplace.stat().st_mode) == 0o640
        _assert_writer_lock_not_held(lock_inplace)
        assert stat.S_IMODE(ro_sub.stat().st_mode) == 0o555
        assert stat.S_IMODE(ro_file.stat().st_mode) == 0o444
        assert stat.S_IMODE(db_inplace.stat().st_mode) == 0o640
        assert tree_hashes(state_inplace) == before_state_hashes
        assert _tree_dirs(state_inplace) == before_state_dirs
        assert _all_entries(state_inplace) == before_state_entries
        assert tree_hashes(home_inplace) == before_home_hashes
        assert _tree_dirs(home_inplace) == before_home_dirs
        assert _all_entries(home_inplace) == before_home_entries
    finally:
        if ro_sub.exists():
            ro_sub.chmod(0o755)
        if ro_file.exists():
            ro_file.chmod(0o644)

    # 5. B1 regression: Another writer finishes a committed update & cleanly RELEASES writer.lock
    #    DURING Step 2 (pip succeeds), then Step 5 (rebuild) fails ->
    #    Steps 1..4 roll back completely, AND the writer's committed update (committed_marker.txt,
    #    updated status.json, updated index.db, exact writer.lock inode) is 100% PRESERVED!
    home_commit_gap = make_isolated_home(tmp_path, "home-b1-committed-update")
    venv_commit_gap = tmp_path / "venv-b1-committed-update"
    state_commit_gap = home_commit_gap / ".local" / "state" / "agent-context"
    state_commit_gap.mkdir(parents=True, exist_ok=True)
    lock_commit_gap = state_commit_gap / "writer.lock"
    lock_commit_gap.write_bytes(b"commit-gap-lock\n")
    orig_ino_commit_gap = lock_commit_gap.stat().st_ino
    status_commit_gap = state_commit_gap / "status.json"
    status_commit_gap.write_text('{"status_generation": 1}\n', encoding="utf-8")
    db_commit_gap = state_commit_gap / "index.db"
    db_commit_gap.write_bytes(b"db-generation-1\n")
    marker_commit_gap = state_commit_gap / "committed_marker.txt"

    pip_writer_commits_and_releases = _write_executable(
        tmp_path / "stubs-lock" / "pip_writer_commits_and_releases.py",
        f"""#!{sys.executable}
import fcntl
from pathlib import Path

lock_path = Path({str(lock_commit_gap)!r})
with open(lock_path, "a+") as fh:
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        Path({str(status_commit_gap)!r}).write_text('{{"status_generation": 2, "writer": "committed"}}\\n', encoding="utf-8")
        Path({str(marker_commit_gap)!r}).write_text("committed-before-step5\\n", encoding="utf-8")
        Path({str(db_commit_gap)!r}).write_bytes(b"db-generation-2-committed\\n")
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
""",
    )
    rebuild_fail_after_commit = _write_executable(
        tmp_path / "stubs-lock" / "rebuild_fail_after_commit.py",
        f"""#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.read_bytes() == b"db-generation-2-committed\\n"
cfg.local.db_path.write_bytes(b"failed-staged-overwrite\\n")
(cfg.local.state_dir / "status.json").write_text('{{"status_generation": 999}}\\n', encoding="utf-8")
raise SystemExit(9)
""",
    )

    proc_commit_gap = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_commit_gap),
            "--venv",
            str(venv_commit_gap),
            "--state-dir",
            str(state_commit_gap),
            "--db-path",
            str(db_commit_gap),
        ],
        env=_stub_env(
            stubs,
            home_commit_gap,
            {
                "AC_INSTALL_PIP_CMD": str(pip_writer_commits_and_releases),
                "AC_INSTALL_REBUILD_CMD": str(rebuild_fail_after_commit),
            },
        ),
    )
    assert proc_commit_gap.returncode == 9, proc_commit_gap.stderr
    assert not (home_commit_gap / ".config" / "agent-context").exists()
    assert not (home_commit_gap / "playground").exists()
    assert not (home_commit_gap / ".gemini").exists()
    assert not (home_commit_gap / ".claude.json").exists()
    assert not (home_commit_gap / ".claude").exists()
    assert not venv_commit_gap.exists()
    assert lock_commit_gap.stat().st_ino == orig_ino_commit_gap
    _assert_writer_lock_not_held(lock_commit_gap)
    assert marker_commit_gap.read_text(encoding="utf-8") == "committed-before-step5\n"
    assert status_commit_gap.read_text(encoding="utf-8") == '{"status_generation": 2, "writer": "committed"}\n'
    assert db_commit_gap.read_bytes() == b"db-generation-2-committed\n"

    # 6a. B1 continuous LOCK_EX proof during Step 5 + concurrent dirty/ preservation on FAILURE
    home_cont_fail = make_isolated_home(tmp_path, "home-b1-cont-fail")
    venv_cont_fail = tmp_path / "venv-b1-cont-fail"
    state_cont_fail = home_cont_fail / ".local" / "state" / "agent-context"
    (state_cont_fail / "dirty").mkdir(parents=True, exist_ok=True)
    lock_cont_fail = state_cont_fail / "writer.lock"
    lock_cont_fail.write_bytes(b"cont-fail-lock\n")
    orig_ino_cont_fail = lock_cont_fail.stat().st_ino
    status_cont_fail = state_cont_fail / "status.json"
    status_cont_fail.write_text('{"status_generation": 3}\n', encoding="utf-8")
    db_cont_fail = state_cont_fail / "index.db"
    db_cont_fail.write_bytes(b"cont-fail-orig-db\n")
    hook_file_fail = state_cont_fail / "dirty" / "concurrent_hook.json"
    probe_result_fail = tmp_path / "probe_lock_fail.txt"

    probe_script = _write_executable(
        tmp_path / "helpers" / "probe_lock.py",
        f"""#!{sys.executable}
import errno, fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
try:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)):
            print("LOCKED")
            raise SystemExit(0)
        raise
    fcntl.flock(fd, fcntl.LOCK_UN)
    print("UNLOCKED")
    raise SystemExit(1)
finally:
    os.close(fd)
""",
    )

    rebuild_probe_and_fail = _write_executable(
        tmp_path / "stubs-lock" / "rebuild_probe_and_fail.py",
        f"""#!{sys.executable}
import subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

probe = subprocess.run([{str(probe_script)!r}, {str(lock_cont_fail)!r}], capture_output=True, text=True, check=False)
Path({str(probe_result_fail)!r}).write_text(probe.stdout.strip(), encoding="utf-8")
Path({str(hook_file_fail)!r}).write_text('{{"event": "post_tool_use"}}\\n', encoding="utf-8")
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
cfg.local.db_path.write_bytes(b"staged-failed-db\\n")
(cfg.local.state_dir / "status.json").write_text('{{"status_generation": 99}}\\n', encoding="utf-8")
raise SystemExit(9)
""",
    )

    proc_cont_fail = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_cont_fail),
            "--venv",
            str(venv_cont_fail),
            "--state-dir",
            str(state_cont_fail),
            "--db-path",
            str(db_cont_fail),
        ],
        env=_stub_env(stubs, home_cont_fail, {"AC_INSTALL_REBUILD_CMD": str(rebuild_probe_and_fail)}),
    )
    assert proc_cont_fail.returncode == 9, proc_cont_fail.stderr
    assert probe_result_fail.read_text(encoding="utf-8") == "LOCKED"
    assert hook_file_fail.read_text(encoding="utf-8") == '{"event": "post_tool_use"}\n'
    assert db_cont_fail.read_bytes() == b"cont-fail-orig-db\n"
    assert status_cont_fail.read_text(encoding="utf-8") == '{"status_generation": 3}\n'
    assert lock_cont_fail.stat().st_ino == orig_ino_cont_fail
    _assert_writer_lock_not_held(lock_cont_fail)
    assert not (home_cont_fail / ".config" / "agent-context").exists()
    assert not (home_cont_fail / ".gemini").exists()
    assert not venv_cont_fail.exists()

    # 6b. B1 continuous LOCK_EX proof during Step 5 + concurrent dirty/ preservation on REAL rebuild SUCCESS
    home_cont_ok = make_isolated_home(tmp_path, "home-b1-cont-ok")
    state_cont_ok = home_cont_ok / ".local" / "state" / "agent-context"
    (state_cont_ok / "dirty").mkdir(parents=True, exist_ok=True)
    (state_cont_ok / "logs").mkdir(parents=True, exist_ok=True)
    lock_cont_ok = state_cont_ok / "writer.lock"
    lock_cont_ok.write_bytes(b"cont-ok-lock\n")
    orig_ino_cont_ok = lock_cont_ok.stat().st_ino
    status_cont_ok = state_cont_ok / "status.json"
    status_cont_ok.write_text('{"schema_version": 1, "status_generation": 5}\n', encoding="utf-8")
    (state_cont_ok / "logs" / "worker.log").write_text("prior-log-line\n", encoding="utf-8")
    db_cont_ok = state_cont_ok / "index.db"
    hook_file_ok = state_cont_ok / "dirty" / "concurrent_hook.json"
    probe_result_ok = tmp_path / "probe_lock_ok.txt"

    rebuild_probe_and_real = _write_executable(
        tmp_path / "stubs-lock" / "rebuild_probe_and_real.py",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path

probe = subprocess.run([{str(probe_script)!r}, {str(lock_cont_ok)!r}], capture_output=True, text=True, check=False)
Path({str(probe_result_ok)!r}).write_text(probe.stdout.strip(), encoding="utf-8")
Path({str(hook_file_ok)!r}).write_text('{{"event": "concurrent_hook_during_real_rebuild"}}\\n', encoding="utf-8")
env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
raise SystemExit(proc.returncode)
""",
    )

    proc_cont_ok = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--skip-venv",
            "--python",
            sys.executable,
            "--home",
            str(home_cont_ok),
            "--state-dir",
            str(state_cont_ok),
            "--db-path",
            str(db_cont_ok),
        ],
        env={
            "HOME": str(home_cont_ok),
            "PYTHONDONTWRITEBYTECODE": "1",
            "AC_INSTALL_REBUILD_CMD": str(rebuild_probe_and_real),
        },
    )
    assert proc_cont_ok.returncode == 0, f"stdout={proc_cont_ok.stdout!r}\nstderr={proc_cont_ok.stderr!r}"
    assert probe_result_ok.read_text(encoding="utf-8") == "LOCKED"
    assert db_cont_ok.is_file()
    assert classify_db(db_cont_ok) == "ok"
    conn = open_reader(db_cont_ok)
    try:
        row = conn.execute("SELECT schema_version FROM meta").fetchone()
        assert row is not None and row[0] >= 1
    finally:
        conn.close()
    assert json.loads(status_cont_ok.read_text(encoding="utf-8"))["state"] == "idle"
    assert (state_cont_ok / "logs" / "worker.log").read_text(encoding="utf-8").startswith("prior-log-line\n")
    assert lock_cont_ok.stat().st_ino == orig_ino_cont_ok
    _assert_writer_lock_not_held(lock_cont_ok)
    assert hook_file_ok.read_text(encoding="utf-8") == '{"event": "concurrent_hook_during_real_rebuild"}\n'


def test_preflight_and_step5_reject_state_dir_symlinks_zero_writes(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. Exact B2 scenario: <state_dir>/requests/pending -> <external_dir> with corrupt DB
    #    and real agent_context.cli rebuild wired in -> rejected in preflight (exit 3), zero writes.
    home_pending = make_isolated_home(tmp_path, "home-sym-pending")
    (home_pending / ".config" / "agent-context" / "memories" / "approved").mkdir(parents=True, exist_ok=True)
    venv_pending = tmp_path / "venv-sym-pending"
    state_pending = home_pending / ".local" / "state" / "agent-context"
    external_pending = tmp_path / "external-pending-target"
    external_pending.mkdir(parents=True, exist_ok=True)
    (external_pending / "existing_ext.txt").write_text("do-not-touch\n", encoding="utf-8")
    (state_pending / "requests").mkdir(parents=True, exist_ok=True)
    (state_pending / "requests" / "pending").symlink_to(external_pending)

    ext_db_dir = tmp_path / "external-corrupt-db-b2"
    ext_db_dir.mkdir(parents=True, exist_ok=True)
    corrupt_db = ext_db_dir / "corrupt.db"
    corrupt_db.write_bytes(b"not-a-valid-sqlite-database\n" * 16)

    rebuild_ran_flag = tmp_path / "b2_rebuild_ran"
    real_rebuild_wrapper = _write_executable(
        tmp_path / "stubs-b2" / "real_rebuild_b2.sh",
        f"""#!/bin/sh
set -u
touch '{rebuild_ran_flag}'
env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$2/src" '{sys.executable}' -B -m agent_context.cli rebuild --config-dir "$3" --local-config "$4"
""",
    )

    before_home_hashes = tree_hashes(home_pending)
    before_home_dirs = _tree_dirs(home_pending)
    before_state_hashes = tree_hashes(state_pending)
    before_state_dirs = _tree_dirs(state_pending)
    before_ext_hashes = tree_hashes(external_pending)
    before_ext_dirs = _tree_dirs(external_pending)
    before_db_hashes = tree_hashes(ext_db_dir)
    before_db_dirs = _tree_dirs(ext_db_dir)

    proc_pending = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--with-hooks",
            "--home",
            str(home_pending),
            "--venv",
            str(venv_pending),
            "--state-dir",
            str(state_pending),
            "--db-path",
            str(corrupt_db),
        ],
        env=_stub_env(stubs, home_pending, {"AC_INSTALL_REBUILD_CMD": str(real_rebuild_wrapper)}),
    )
    assert proc_pending.returncode == 3, f"rc={proc_pending.returncode}, stderr={proc_pending.stderr!r}"
    assert "symlink" in proc_pending.stderr.lower()
    assert not rebuild_ran_flag.exists()
    assert not venv_pending.exists()
    assert not stubs["calls_log"].exists()
    assert tree_hashes(home_pending) == before_home_hashes
    assert _tree_dirs(home_pending) == before_home_dirs
    assert tree_hashes(state_pending) == before_state_hashes
    assert _tree_dirs(state_pending) == before_state_dirs
    assert tree_hashes(external_pending) == before_ext_hashes
    assert _tree_dirs(external_pending) == before_ext_dirs
    assert tree_hashes(ext_db_dir) == before_db_hashes
    assert _tree_dirs(ext_db_dir) == before_db_dirs

    # 2. <state_dir>/dirty -> <external_dir> rejected in preflight (exit 3), zero writes
    home_dirty = make_isolated_home(tmp_path, "home-sym-dirty")
    venv_dirty = tmp_path / "venv-sym-dirty"
    state_dirty = home_dirty / ".local" / "state" / "agent-context"
    state_dirty.mkdir(parents=True, exist_ok=True)
    ext_dirty = tmp_path / "external-dirty-target"
    ext_dirty.mkdir(parents=True, exist_ok=True)
    (ext_dirty / "keep.txt").write_text("ext-dirty\n", encoding="utf-8")
    (state_dirty / "dirty").symlink_to(ext_dirty)

    before_home_hashes = tree_hashes(home_dirty)
    before_home_dirs = _tree_dirs(home_dirty)
    before_ext_hashes = tree_hashes(ext_dirty)
    before_ext_dirs = _tree_dirs(ext_dirty)

    proc_dirty = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_dirty),
            "--venv",
            str(venv_dirty),
            "--state-dir",
            str(state_dirty),
        ],
        env=_stub_env(stubs, home_dirty),
    )
    assert proc_dirty.returncode == 3, proc_dirty.stderr
    assert "symlink" in proc_dirty.stderr.lower()
    assert not venv_dirty.exists()
    assert tree_hashes(home_dirty) == before_home_hashes
    assert _tree_dirs(home_dirty) == before_home_dirs
    assert tree_hashes(ext_dirty) == before_ext_hashes
    assert _tree_dirs(ext_dirty) == before_ext_dirs

    # 3. Symlinked state_dir itself -> <external_dir> rejected in preflight (exit 3), zero writes
    home_self = make_isolated_home(tmp_path, "home-sym-self")
    venv_self = tmp_path / "venv-sym-self"
    ext_self = tmp_path / "external-state-root"
    ext_self.mkdir(parents=True, exist_ok=True)
    (ext_self / "keep.txt").write_text("ext-root\n", encoding="utf-8")
    state_self = home_self / ".local" / "state" / "agent-context"
    state_self.parent.mkdir(parents=True, exist_ok=True)
    state_self.symlink_to(ext_self)

    before_home_hashes = tree_hashes(home_self)
    before_home_dirs = _tree_dirs(home_self)
    before_ext_hashes = tree_hashes(ext_self)
    before_ext_dirs = _tree_dirs(ext_self)

    proc_self = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_self),
            "--venv",
            str(venv_self),
            "--state-dir",
            str(state_self),
        ],
        env=_stub_env(stubs, home_self),
    )
    assert proc_self.returncode == 3, proc_self.stderr
    assert "symlink" in proc_self.stderr.lower()
    assert not venv_self.exists()
    assert tree_hashes(home_self) == before_home_hashes
    assert _tree_dirs(home_self) == before_home_dirs
    assert tree_hashes(ext_self) == before_ext_hashes
    assert _tree_dirs(ext_self) == before_ext_dirs

    # 4. Escaping regular-file symlink and dangling escaping symlink inside state_dir rejected in preflight (exit 3)
    home_esc = make_isolated_home(tmp_path, "home-sym-escape")
    venv_esc = tmp_path / "venv-sym-escape"
    state_esc = home_esc / ".local" / "state" / "agent-context"
    state_esc.mkdir(parents=True, exist_ok=True)
    outside_secret = tmp_path / "outside-secret.txt"
    outside_secret.write_text("secret\n", encoding="utf-8")
    (state_esc / "escape_link").symlink_to(outside_secret)

    before_home_hashes = tree_hashes(home_esc)
    proc_esc = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_esc),
            "--venv",
            str(venv_esc),
            "--state-dir",
            str(state_esc),
        ],
        env=_stub_env(stubs, home_esc),
    )
    assert proc_esc.returncode == 3, proc_esc.stderr
    assert "escapes" in proc_esc.stderr.lower() or "symlink" in proc_esc.stderr.lower()
    assert not venv_esc.exists()
    assert tree_hashes(home_esc) == before_home_hashes

    (state_esc / "escape_link").unlink()
    (state_esc / "dangling_escape").symlink_to(tmp_path / "nonexistent-outside-target")
    before_home_hashes = tree_hashes(home_esc)
    proc_dang = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--home",
            str(home_esc),
            "--venv",
            str(venv_esc),
            "--state-dir",
            str(state_esc),
        ],
        env=_stub_env(stubs, home_esc),
    )
    assert proc_dang.returncode == 3, proc_dang.stderr
    assert "escapes" in proc_dang.stderr.lower() or "symlink" in proc_dang.stderr.lower()
    assert not venv_esc.exists()
    assert tree_hashes(home_esc) == before_home_hashes

    # 5. Symlink appearing mid-run (after preflight, before Step 5) is caught before rebuild,
    #    rolls back Steps 1..4 cleanly, and leaves external_dir untouched.
    home_mid_sym = make_isolated_home(tmp_path, "home-sym-midrun")
    venv_mid_sym = tmp_path / "venv-sym-midrun"
    state_mid_sym = home_mid_sym / ".local" / "state" / "agent-context"
    state_mid_sym.mkdir(parents=True, exist_ok=True)
    ext_mid_sym = tmp_path / "external-midrun-target"
    ext_mid_sym.mkdir(parents=True, exist_ok=True)
    (ext_mid_sym / "keep.txt").write_text("midrun-ext\n", encoding="utf-8")
    mid_rebuild_flag = tmp_path / "mid_sym_rebuild_ran"

    pip_inject_symlink = _write_executable(
        tmp_path / "stubs-b2" / "pip_inject_symlink.sh",
        f"""#!/bin/sh
set -eu
mkdir -p '{state_mid_sym}/requests'
ln -s '{ext_mid_sym}' '{state_mid_sym}/requests/pending'
""",
    )
    rebuild_mid_guard = _write_executable(
        tmp_path / "stubs-b2" / "rebuild_mid_guard.sh",
        f"""#!/bin/sh
touch '{mid_rebuild_flag}'
exit 0
""",
    )

    before_ext_hashes = tree_hashes(ext_mid_sym)
    before_ext_dirs = _tree_dirs(ext_mid_sym)

    proc_mid_sym = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_mid_sym),
            "--venv",
            str(venv_mid_sym),
            "--state-dir",
            str(state_mid_sym),
        ],
        env=_stub_env(
            stubs,
            home_mid_sym,
            {
                "AC_INSTALL_PIP_CMD": str(pip_inject_symlink),
                "AC_INSTALL_REBUILD_CMD": str(rebuild_mid_guard),
            },
        ),
    )
    assert proc_mid_sym.returncode == 3, proc_mid_sym.stderr
    assert "symlink" in proc_mid_sym.stderr.lower()
    assert not mid_rebuild_flag.exists()
    assert not (home_mid_sym / ".config" / "agent-context").exists()
    assert not (home_mid_sym / ".gemini").exists()
    assert not (home_mid_sym / ".claude.json").exists()
    assert not (home_mid_sym / ".claude").exists()
    assert not venv_mid_sym.exists()
    assert tree_hashes(ext_mid_sym) == before_ext_hashes
    assert _tree_dirs(ext_mid_sym) == before_ext_dirs


def test_fresh_default_install_real_rebuild_success_and_source_init_rollback(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # 1. Fresh default install with --agents agy and REAL agent_context.cli rebuild (no rebuild stub!)
    fresh_home_agy = make_isolated_home(tmp_path, "fresh-home-real-agy")
    proc_agy = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy",
            "--skip-venv",
            "--python",
            sys.executable,
            "--home",
            str(fresh_home_agy),
        ],
        env={"HOME": str(fresh_home_agy), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc_agy.returncode == 0, f"stdout={proc_agy.stdout!r}\nstderr={proc_agy.stderr!r}"
    db_agy = fresh_home_agy / ".local" / "state" / "agent-context" / "index.db"
    local_cfg_agy = fresh_home_agy / ".config" / "agent-context" / "sources.local.yaml"
    assert db_agy.is_file()
    assert classify_db(db_agy) == "ok"
    conn_agy = open_reader(db_agy)
    try:
        row = conn_agy.execute("SELECT schema_version, index_generation FROM meta").fetchone()
        assert row is not None and row[0] >= 1 and row[1] >= 1
    finally:
        conn_agy.close()
    loaded_agy = load_config(CONFIG_DIR, local_cfg_agy)
    assert loaded_agy.local.auto_hint.mode == "off"
    assert (fresh_home_agy / ".config" / "agent-context" / "memories" / "approved").is_dir()
    assert (fresh_home_agy / "playground").is_dir()
    assert not (fresh_home_agy / ".claude").exists()
    assert not (fresh_home_agy / ".claude.json").exists()
    assert not (fresh_home_agy / ".codex").exists()
    _assert_writer_lock_not_held(fresh_home_agy / ".local" / "state" / "agent-context" / "writer.lock")

    # 2. Fresh default install with --agents agy,claude,codex --no-hooks and REAL agent_context.cli rebuild
    fresh_home_all = make_isolated_home(tmp_path, "fresh-home-real-all")
    proc_all = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--no-hooks",
            "--skip-venv",
            "--python",
            sys.executable,
            "--home",
            str(fresh_home_all),
        ],
        env={"HOME": str(fresh_home_all), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc_all.returncode == 0, f"stdout={proc_all.stdout!r}\nstderr={proc_all.stderr!r}"
    db_all = fresh_home_all / ".local" / "state" / "agent-context" / "index.db"
    local_cfg_all = fresh_home_all / ".config" / "agent-context" / "sources.local.yaml"
    assert db_all.is_file()
    assert classify_db(db_all) == "ok"
    conn_all = open_reader(db_all)
    try:
        row = conn_all.execute("SELECT schema_version, index_generation FROM meta").fetchone()
        assert row is not None and row[0] >= 1 and row[1] >= 1
    finally:
        conn_all.close()
    assert (fresh_home_all / ".config" / "agent-context" / "memories" / "approved").is_dir()
    assert (fresh_home_all / "playground").is_dir()
    assert (fresh_home_all / ".claude" / "projects").is_dir()
    assert (fresh_home_all / ".codex" / "memories" / "rollout_summaries").is_dir()
    raw_mem = fresh_home_all / ".codex" / "memories" / "raw_memories.md"
    assert raw_mem.is_file()
    assert stat.S_IMODE(raw_mem.stat().st_mode) == 0o600

    _assert_safe_mcp_entry(
        json.loads((fresh_home_all / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))[
            "mcpServers"
        ]["agent-context"],
        expected_python=Path(sys.executable),
        expected_local_config=local_cfg_all,
    )
    _assert_safe_mcp_entry(
        json.loads((fresh_home_all / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["agent-context"],
        expected_python=Path(sys.executable),
        expected_local_config=local_cfg_all,
    )
    _assert_safe_mcp_entry(
        tomllib.loads((fresh_home_all / ".codex" / "config.toml").read_text(encoding="utf-8"))["mcp_servers"][
            "agent-context"
        ],
        expected_python=Path(sys.executable),
        expected_local_config=local_cfg_all,
    )
    _assert_writer_lock_not_held(fresh_home_all / ".local" / "state" / "agent-context" / "writer.lock")

    # 3. Fresh install failure rollback removes ALL newly created required source dirs & files
    fresh_home_rb = make_isolated_home(tmp_path, "fresh-home-real-rb")
    corrupt_dir = tmp_path / "fresh-rb-corrupt-db"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    corrupt_db = corrupt_dir / "corrupt.db"
    corrupt_db.write_bytes(b"corrupt-not-sqlite\n" * 16)

    before_rb_hashes = tree_hashes(fresh_home_rb)
    before_rb_dirs = _tree_dirs(fresh_home_rb)
    before_rb_entries = _all_entries(fresh_home_rb)
    before_corrupt_hashes = tree_hashes(corrupt_dir)

    proc_rb = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude,codex",
            "--no-hooks",
            "--skip-venv",
            "--python",
            sys.executable,
            "--home",
            str(fresh_home_rb),
            "--db-path",
            str(corrupt_db),
        ],
        env={"HOME": str(fresh_home_rb), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc_rb.returncode == 1, f"stdout={proc_rb.stdout!r}\nstderr={proc_rb.stderr!r}"
    assert tree_hashes(fresh_home_rb) == before_rb_hashes
    assert _tree_dirs(fresh_home_rb) == before_rb_dirs
    assert _all_entries(fresh_home_rb) == before_rb_entries
    assert tree_hashes(corrupt_dir) == before_corrupt_hashes

    # 4. Preflight rejects conflicting regular file at required source dir (e.g. playground)
    #    and conflicting directory at required source file (raw_memories.md), with exit 3 and zero writes
    home_file_at_dir = make_isolated_home(tmp_path, "home-req-dir-conflict")
    venv_file_at_dir = tmp_path / "venv-req-dir-conflict"
    (home_file_at_dir / "playground").write_text("not-a-directory\n", encoding="utf-8")
    before_hashes = tree_hashes(home_file_at_dir)
    before_dirs = _tree_dirs(home_file_at_dir)
    before_entries = _all_entries(home_file_at_dir)

    for extra_flags in ([], ["--dry-run"]):
        proc_bad_dir = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy",
                "--home",
                str(home_file_at_dir),
                "--venv",
                str(venv_file_at_dir),
                *extra_flags,
            ],
            env=_stub_env(stubs, home_file_at_dir),
        )
        assert proc_bad_dir.returncode == 3, f"flags={extra_flags}: rc={proc_bad_dir.returncode}, stderr={proc_bad_dir.stderr!r}"
        assert "not a directory" in proc_bad_dir.stderr.lower()
        assert tree_hashes(home_file_at_dir) == before_hashes
        assert _tree_dirs(home_file_at_dir) == before_dirs
        assert _all_entries(home_file_at_dir) == before_entries
        assert not venv_file_at_dir.exists()
        assert not stubs["calls_log"].exists()

    home_dir_at_file = make_isolated_home(tmp_path, "home-req-file-conflict")
    venv_dir_at_file = tmp_path / "venv-req-file-conflict"
    (home_dir_at_file / ".codex" / "memories" / "raw_memories.md").mkdir(parents=True, exist_ok=True)
    before_hashes = tree_hashes(home_dir_at_file)
    before_dirs = _tree_dirs(home_dir_at_file)
    before_entries = _all_entries(home_dir_at_file)

    proc_bad_file = _run_install(
        [
            "--non-interactive",
            "--agents",
            "codex",
            "--home",
            str(home_dir_at_file),
            "--venv",
            str(venv_dir_at_file),
        ],
        env=_stub_env(stubs, home_dir_at_file),
    )
    assert proc_bad_file.returncode == 3, proc_bad_file.stderr
    assert "directory" in proc_bad_file.stderr.lower()
    assert tree_hashes(home_dir_at_file) == before_hashes
    assert _tree_dirs(home_dir_at_file) == before_dirs
    assert _all_entries(home_dir_at_file) == before_entries
    assert not venv_dir_at_file.exists()
    assert not stubs["calls_log"].exists()


def _seed_valid_db(db_path: Path, *, with_wal: bool = False) -> None:
    """Create a real WAL-mode agent-context SQLite DB (optionally with an uncheckpointed -wal sidecar)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    temp_db = create_temp_database(db_path)
    create_schema(temp_db.conn)
    temp_db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    publish_temp_database(temp_db, db_path)
    if with_wal:
        scratch_dir = Path(tempfile.mkdtemp(prefix="ac-seed-wal-", dir=str(db_path.parent)))
        try:
            scratch_db = scratch_dir / db_path.name
            shutil.copy2(db_path, scratch_db)
            conn = sqlite3.connect(str(scratch_db), isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE meta SET index_generation = 1")
                conn.execute("COMMIT")
                scratch_wal = scratch_db.with_name(scratch_db.name + "-wal")
                assert scratch_wal.is_file() and scratch_wal.stat().st_size > 0
                shutil.copy2(scratch_db, db_path)
                shutil.copy2(scratch_wal, db_path.with_name(db_path.name + "-wal"))
            finally:
                conn.close()
        finally:
            shutil.rmtree(scratch_dir, ignore_errors=True)


def test_step5_commit_midway_failure_rolls_back_db_and_state_and_preserves_rescue(tmp_path: Path) -> None:
    stubs = _make_installer_stubs(tmp_path)

    # Subcase 1: DB committed, then sidecar commit fails with real OS IsADirectoryError on live index.db-wal
    home_s1 = make_isolated_home(tmp_path, "home-s5d-sub1")
    venv_s1 = tmp_path / "venv-s5d-sub1"
    state_s1 = home_s1 / ".local" / "state" / "agent-context"
    for rel in ("dirty", "requests/pending", "processing", "logs"):
        (state_s1 / rel).mkdir(parents=True, exist_ok=True)
    db_s1 = state_s1 / "index.db"
    _seed_valid_db(db_s1)
    db_s1.chmod(0o640)
    status_s1 = state_s1 / "status.json"
    status_s1.write_text('{"schema_version": 1, "status_generation": 11}\n', encoding="utf-8")
    status_s1.chmod(0o640)
    lock_s1 = state_s1 / "writer.lock"
    lock_s1.write_bytes(b"s1-lock\n")
    lock_s1.chmod(0o640)
    orig_ino_s1 = lock_s1.stat().st_ino
    orig_db_bytes_s1 = db_s1.read_bytes()
    orig_status_bytes_s1 = status_s1.read_bytes()
    stage_checked_s1 = tmp_path / "s1_stage_checked.txt"

    wrapper_s1 = _write_executable(
        tmp_path / "stubs-s5d" / "wrapper_s1.py",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
if proc.returncode != 0:
    raise SystemExit(proc.returncode)
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.is_file()
assert cfg.local.db_path.read_bytes() != {orig_db_bytes_s1!r}
Path(f"{{cfg.local.db_path}}-wal").write_bytes(b"staged-sidecar-wal\\n")
Path({str(stage_checked_s1)!r}).write_text("ok\\n", encoding="utf-8")
Path({str(state_s1 / "index.db-wal")!r}).mkdir()
raise SystemExit(0)
""",
    )

    before_home_hashes_s1 = tree_hashes(home_s1)
    before_home_dirs_s1 = _tree_dirs(home_s1)
    before_state_hashes_s1 = tree_hashes(state_s1)
    before_state_dirs_s1 = _tree_dirs(state_s1)

    proc_s1 = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_s1),
            "--venv",
            str(venv_s1),
            "--state-dir",
            str(state_s1),
            "--db-path",
            str(db_s1),
        ],
        env=_stub_env(stubs, home_s1, {"AC_INSTALL_REBUILD_CMD": str(wrapper_s1)}),
    )
    assert proc_s1.returncode != 0, f"expected failure, stdout={proc_s1.stdout!r}, stderr={proc_s1.stderr!r}"
    assert "directory" in proc_s1.stderr.lower() or "sidecar" in proc_s1.stderr.lower()
    assert stage_checked_s1.read_text(encoding="utf-8") == "ok\n"
    assert db_s1.read_bytes() == orig_db_bytes_s1
    assert stat.S_IMODE(db_s1.stat().st_mode) == 0o640
    assert status_s1.read_bytes() == orig_status_bytes_s1
    assert stat.S_IMODE(status_s1.stat().st_mode) == 0o640
    assert lock_s1.stat().st_ino == orig_ino_s1
    assert stat.S_IMODE(lock_s1.stat().st_mode) == 0o640
    _assert_writer_lock_not_held(lock_s1)
    assert not venv_s1.exists()
    injected_wal_dir_s1 = state_s1 / "index.db-wal"
    assert injected_wal_dir_s1.is_dir()
    injected_wal_dir_s1.rmdir()
    assert tree_hashes(state_s1) == before_state_hashes_s1
    assert _tree_dirs(state_s1) == before_state_dirs_s1
    assert tree_hashes(home_s1) == before_home_hashes_s1
    assert _tree_dirs(home_s1) == before_home_dirs_s1
    assert classify_db(db_s1) == "ok"

    # Subcase 2: External DB committed, then status.json commit fails with real OS PermissionError (state_dir 0o555)
    home_s2 = make_isolated_home(tmp_path, "home-s5d-sub2")
    venv_s2 = tmp_path / "venv-s5d-sub2"
    state_s2 = home_s2 / ".local" / "state" / "agent-context"
    for rel in ("dirty", "requests/pending", "processing", "logs"):
        (state_s2 / rel).mkdir(parents=True, exist_ok=True)
    ext_db_dir_s2 = tmp_path / "ext-db-s5d-sub2"
    ext_db_s2 = ext_db_dir_s2 / "index.db"
    _seed_valid_db(ext_db_s2)
    ext_db_s2.chmod(0o640)
    status_s2 = state_s2 / "status.json"
    status_s2.write_text('{"schema_version": 1, "status_generation": 12}\n', encoding="utf-8")
    status_s2.chmod(0o640)
    lock_s2 = state_s2 / "writer.lock"
    lock_s2.write_bytes(b"s2-lock\n")
    lock_s2.chmod(0o640)
    orig_ino_s2 = lock_s2.stat().st_ino
    orig_db_bytes_s2 = ext_db_s2.read_bytes()
    orig_status_bytes_s2 = status_s2.read_bytes()
    stage_checked_s2 = tmp_path / "s2_stage_checked.txt"

    wrapper_s2 = _write_executable(
        tmp_path / "stubs-s5d" / "wrapper_s2.py",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
if proc.returncode != 0:
    raise SystemExit(proc.returncode)
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.is_file()
assert cfg.local.db_path.read_bytes() != {orig_db_bytes_s2!r}
assert (cfg.local.state_dir / "status.json").read_bytes() != {orig_status_bytes_s2!r}
Path({str(stage_checked_s2)!r}).write_text("ok\\n", encoding="utf-8")
os.chmod({str(state_s2)!r}, 0o555)
raise SystemExit(0)
""",
    )

    before_home_hashes_s2 = tree_hashes(home_s2)
    before_home_dirs_s2 = _tree_dirs(home_s2)
    before_state_hashes_s2 = tree_hashes(state_s2)
    before_state_dirs_s2 = _tree_dirs(state_s2)
    before_ext_hashes_s2 = tree_hashes(ext_db_dir_s2)
    before_ext_dirs_s2 = _tree_dirs(ext_db_dir_s2)

    try:
        proc_s2 = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude",
                "--with-hooks",
                "--home",
                str(home_s2),
                "--venv",
                str(venv_s2),
                "--state-dir",
                str(state_s2),
                "--db-path",
                str(ext_db_s2),
            ],
            env=_stub_env(stubs, home_s2, {"AC_INSTALL_REBUILD_CMD": str(wrapper_s2)}),
        )
        assert proc_s2.returncode != 0, f"expected failure, stdout={proc_s2.stdout!r}, stderr={proc_s2.stderr!r}"
        assert "permission" in proc_s2.stderr.lower()
        assert stage_checked_s2.read_text(encoding="utf-8") == "ok\n"
        assert ext_db_s2.read_bytes() == orig_db_bytes_s2
        assert stat.S_IMODE(ext_db_s2.stat().st_mode) == 0o640
        assert tree_hashes(ext_db_dir_s2) == before_ext_hashes_s2
        assert _tree_dirs(ext_db_dir_s2) == before_ext_dirs_s2
        assert classify_db(ext_db_s2) == "ok"
        assert status_s2.read_bytes() == orig_status_bytes_s2
        assert stat.S_IMODE(status_s2.stat().st_mode) == 0o640
        assert lock_s2.stat().st_ino == orig_ino_s2
        _assert_writer_lock_not_held(lock_s2)
        assert not venv_s2.exists()
    finally:
        if state_s2.exists():
            state_s2.chmod(0o755)
    assert tree_hashes(state_s2) == before_state_hashes_s2
    assert _tree_dirs(state_s2) == before_state_dirs_s2
    assert tree_hashes(home_s2) == before_home_hashes_s2
    assert _tree_dirs(home_s2) == before_home_dirs_s2

    # Subcase 3: DB + status.json committed, then logs/worker.log commit fails (both 0o444 file and 0o555 logs/ dir)
    for label, logs_dir_mode, log_file_mode in (("ro-file", 0o755, 0o444), ("ro-dir", 0o555, 0o644)):
        home_s3 = make_isolated_home(tmp_path, f"home-s5d-sub3-{label}")
        venv_s3 = tmp_path / f"venv-s5d-sub3-{label}"
        state_s3 = home_s3 / ".local" / "state" / "agent-context"
        for rel in ("dirty", "requests/pending", "processing", "logs"):
            (state_s3 / rel).mkdir(parents=True, exist_ok=True)
        db_s3 = state_s3 / "index.db"
        _seed_valid_db(db_s3)
        db_s3.chmod(0o640)
        status_s3 = state_s3 / "status.json"
        status_s3.write_text('{"schema_version": 1, "status_generation": 13}\n', encoding="utf-8")
        status_s3.chmod(0o640)
        lock_s3 = state_s3 / "writer.lock"
        lock_s3.write_bytes(b"s3-lock\n")
        lock_s3.chmod(0o640)
        orig_ino_s3 = lock_s3.stat().st_ino
        logs_dir_s3 = state_s3 / "logs"
        prior_log_s3 = logs_dir_s3 / "a_prior.log"
        prior_log_s3.write_bytes(b"orig-a-prior-log\n")
        prior_log_s3.chmod(0o640)
        worker_log_s3 = logs_dir_s3 / "worker.log"
        worker_log_s3.write_bytes(b"orig-worker-log\n")
        worker_log_s3.chmod(log_file_mode)
        logs_dir_s3.chmod(logs_dir_mode)
        orig_db_bytes_s3 = db_s3.read_bytes()
        orig_status_bytes_s3 = status_s3.read_bytes()
        stage_checked_s3 = tmp_path / f"s3_stage_checked_{label}.txt"

        wrapper_s3 = _write_executable(
            tmp_path / "stubs-s5d" / f"wrapper_s3_{label}.py",
            f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
if proc.returncode != 0:
    raise SystemExit(proc.returncode)
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.is_file()
assert cfg.local.db_path.read_bytes() != {orig_db_bytes_s3!r}
assert (cfg.local.state_dir / "status.json").read_bytes() != {orig_status_bytes_s3!r}
(cfg.local.state_dir / "logs").mkdir(parents=True, exist_ok=True)
(cfg.local.state_dir / "logs" / "a_prior.log").write_text("staged-a-prior-delta\\n", encoding="utf-8")
(cfg.local.state_dir / "logs" / "worker.log").write_text("staged-rebuild-log-line\\n", encoding="utf-8")
Path({str(stage_checked_s3)!r}).write_text("ok\\n", encoding="utf-8")
raise SystemExit(0)
""",
        )

        before_home_hashes_s3 = tree_hashes(home_s3)
        before_home_dirs_s3 = _tree_dirs(home_s3)
        before_state_hashes_s3 = tree_hashes(state_s3)
        before_state_dirs_s3 = _tree_dirs(state_s3)

        try:
            proc_s3 = _run_install(
                [
                    "--non-interactive",
                    "--agents",
                    "agy,claude",
                    "--with-hooks",
                    "--home",
                    str(home_s3),
                    "--venv",
                    str(venv_s3),
                    "--state-dir",
                    str(state_s3),
                    "--db-path",
                    str(db_s3),
                ],
                env=_stub_env(stubs, home_s3, {"AC_INSTALL_REBUILD_CMD": str(wrapper_s3)}),
            )
            assert proc_s3.returncode != 0, f"[{label}] expected failure, stdout={proc_s3.stdout!r}, stderr={proc_s3.stderr!r}"
            assert "permission" in proc_s3.stderr.lower() or "not writable" in proc_s3.stderr.lower()
            assert stage_checked_s3.read_text(encoding="utf-8") == "ok\n"
            assert db_s3.read_bytes() == orig_db_bytes_s3
            assert stat.S_IMODE(db_s3.stat().st_mode) == 0o640
            assert status_s3.read_bytes() == orig_status_bytes_s3
            assert stat.S_IMODE(status_s3.stat().st_mode) == 0o640
            assert prior_log_s3.read_bytes() == b"orig-a-prior-log\n"
            assert stat.S_IMODE(prior_log_s3.stat().st_mode) == 0o640
            assert worker_log_s3.read_bytes() == b"orig-worker-log\n"
            assert stat.S_IMODE(worker_log_s3.stat().st_mode) == log_file_mode
            assert stat.S_IMODE(logs_dir_s3.stat().st_mode) == logs_dir_mode
            assert lock_s3.stat().st_ino == orig_ino_s3
            _assert_writer_lock_not_held(lock_s3)
            assert not venv_s3.exists()
            assert tree_hashes(state_s3) == before_state_hashes_s3
            assert _tree_dirs(state_s3) == before_state_dirs_s3
            assert tree_hashes(home_s3) == before_home_hashes_s3
            assert _tree_dirs(home_s3) == before_home_dirs_s3
            assert classify_db(db_s3) == "ok"
        finally:
            if logs_dir_s3.exists():
                logs_dir_s3.chmod(0o755)
            if worker_log_s3.exists():
                worker_log_s3.chmod(0o644)

    # Subcase 4: Rescue preservation when commit rollback itself cannot restore (real non-empty dir at index.db-wal)
    rescue_tmp_s4 = tmp_path / "isolated-tmp-s5d-sub4"
    rescue_tmp_s4.mkdir(parents=True, exist_ok=True)
    home_s4 = make_isolated_home(tmp_path, "home-s5d-sub4")
    venv_s4 = tmp_path / "venv-s5d-sub4"
    state_s4 = home_s4 / ".local" / "state" / "agent-context"
    for rel in ("dirty", "requests/pending", "processing", "logs"):
        (state_s4 / rel).mkdir(parents=True, exist_ok=True)
    ext_db_dir_s4 = tmp_path / "ext-db-s5d-sub4"
    ext_db_s4 = ext_db_dir_s4 / "index.db"
    ext_wal_s4 = ext_db_dir_s4 / "index.db-wal"
    _seed_valid_db(ext_db_s4, with_wal=True)
    ext_db_s4.chmod(0o640)
    ext_wal_s4.chmod(0o640)
    status_s4 = state_s4 / "status.json"
    status_s4.write_text('{"schema_version": 1, "status_generation": 14}\n', encoding="utf-8")
    status_s4.chmod(0o640)
    lock_s4 = state_s4 / "writer.lock"
    lock_s4.write_bytes(b"s4-lock\n")
    lock_s4.chmod(0o640)
    orig_ino_s4 = lock_s4.stat().st_ino
    orig_db_bytes_s4 = ext_db_s4.read_bytes()
    orig_wal_bytes_s4 = ext_wal_s4.read_bytes()
    orig_status_bytes_s4 = status_s4.read_bytes()
    stage_checked_s4 = tmp_path / "s4_stage_checked.txt"

    wrapper_s4 = _write_executable(
        tmp_path / "stubs-s5d" / "wrapper_s4.py",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
if proc.returncode != 0:
    raise SystemExit(proc.returncode)
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.is_file()
assert cfg.local.db_path.read_bytes() != {orig_db_bytes_s4!r}
Path({str(stage_checked_s4)!r}).write_text("ok\\n", encoding="utf-8")
live_wal = Path({str(ext_wal_s4)!r})
live_wal.unlink()
live_wal.mkdir()
(live_wal / "keep.txt").write_text("blocks-restore\\n", encoding="utf-8")
raise SystemExit(0)
""",
    )

    before_home_hashes_s4 = tree_hashes(home_s4)
    before_home_dirs_s4 = _tree_dirs(home_s4)
    before_state_hashes_s4 = tree_hashes(state_s4)
    before_state_dirs_s4 = _tree_dirs(state_s4)

    proc_s4 = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--home",
            str(home_s4),
            "--venv",
            str(venv_s4),
            "--state-dir",
            str(state_s4),
            "--db-path",
            str(ext_db_s4),
        ],
        env=_stub_env(
            stubs,
            home_s4,
            {
                "TMPDIR": str(rescue_tmp_s4),
                "AC_INSTALL_REBUILD_CMD": str(wrapper_s4),
            },
        ),
    )
    assert proc_s4.returncode != 0, f"expected failure, stdout={proc_s4.stdout!r}, stderr={proc_s4.stderr!r}"
    assert stage_checked_s4.read_text(encoding="utf-8") == "ok\n"
    # Best-effort rollback still restores index.db even though index.db-wal restore failed!
    assert ext_db_s4.read_bytes() == orig_db_bytes_s4
    assert stat.S_IMODE(ext_db_s4.stat().st_mode) == 0o640
    assert (ext_wal_s4 / "keep.txt").read_text(encoding="utf-8") == "blocks-restore\n"
    assert status_s4.read_bytes() == orig_status_bytes_s4
    assert stat.S_IMODE(status_s4.stat().st_mode) == 0o640
    assert lock_s4.stat().st_ino == orig_ino_s4
    _assert_writer_lock_not_held(lock_s4)
    assert not venv_s4.exists()
    assert tree_hashes(state_s4) == before_state_hashes_s4
    assert _tree_dirs(state_s4) == before_state_dirs_s4
    assert tree_hashes(home_s4) == before_home_hashes_s4
    assert _tree_dirs(home_s4) == before_home_dirs_s4

    # Rescue backup preserved outside _AC_RB_DIR inside isolated TMPDIR and printed on stderr
    rescue_dirs = sorted(rescue_tmp_s4.glob("agent-context-install-rescue-*"))
    assert len(rescue_dirs) == 1, f"expected 1 rescue dir in {rescue_tmp_s4}, found {rescue_dirs}; stderr={proc_s4.stderr!r}"
    rescue_dir = rescue_dirs[0]
    assert "rollback incomplete" in proc_s4.stderr.lower()
    assert str(rescue_dir) in proc_s4.stderr
    assert (rescue_dir / "precommit-backup" / "db" / "index.db").read_bytes() == orig_db_bytes_s4
    assert (rescue_dir / "precommit-backup" / "db" / "index.db-wal").read_bytes() == orig_wal_bytes_s4
    manifest_data = json.loads((rescue_dir / "precommit-backup" / "manifest.json").read_text(encoding="utf-8"))
    manifest_paths = {entry["path"] for entry in manifest_data["entries"]}
    assert str(ext_db_s4) in manifest_paths
    assert str(ext_wal_s4) in manifest_paths

    # Subcase 5: Fail-safe rescue preservation when BOTH relocation AND .preserve-rescue marker creation fail
    # (real OS PermissionError via chmod 0o555 on both TMPDIR and $_AC_RB_DIR during an existing install re-run)
    rescue_tmp_s5 = tmp_path / "isolated-tmp-s5d-sub5"
    rescue_tmp_s5.mkdir(parents=True, exist_ok=True)
    home_s5 = make_isolated_home(tmp_path, "home-s5d-sub5")
    state_s5 = home_s5 / ".local" / "state" / "agent-context"
    ext_db_dir_s5 = tmp_path / "ext-db-s5d-sub5"
    ext_db_s5 = ext_db_dir_s5 / "index.db"
    ext_wal_s5 = ext_db_dir_s5 / "index.db-wal"

    # Pre-create matching existing install (sources.local.yaml, MCP configs, Claude hooks, required dirs)
    # so Steps 1..4 roll back cleanly with zero errors on re-run with --skip-venv.
    init_s5 = _run_install(
        [
            "--non-interactive",
            "--agents",
            "agy,claude",
            "--with-hooks",
            "--skip-venv",
            "--skip-rebuild",
            "--python",
            sys.executable,
            "--home",
            str(home_s5),
            "--state-dir",
            str(state_s5),
            "--db-path",
            str(ext_db_s5),
        ],
        env={
            "HOME": str(home_s5),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    assert init_s5.returncode == 0, f"init failed: stdout={init_s5.stdout!r}, stderr={init_s5.stderr!r}"

    for rel in ("dirty", "requests/pending", "processing", "logs"):
        (state_s5 / rel).mkdir(parents=True, exist_ok=True)
    _seed_valid_db(ext_db_s5, with_wal=True)
    ext_db_s5.chmod(0o640)
    ext_wal_s5.chmod(0o640)
    status_s5 = state_s5 / "status.json"
    status_s5.write_text('{"schema_version": 1, "status_generation": 15}\n', encoding="utf-8")
    status_s5.chmod(0o640)
    lock_s5 = state_s5 / "writer.lock"
    lock_s5.write_bytes(b"s5-lock\n")
    lock_s5.chmod(0o640)
    orig_ino_s5 = lock_s5.stat().st_ino
    orig_db_bytes_s5 = ext_db_s5.read_bytes()
    orig_wal_bytes_s5 = ext_wal_s5.read_bytes()
    orig_status_bytes_s5 = status_s5.read_bytes()
    stage_checked_s5 = tmp_path / "s5_stage_checked.txt"

    wrapper_s5 = _write_executable(
        tmp_path / "stubs-s5d" / "wrapper_s5.py",
        f"""#!{sys.executable}
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[2]) / "src"))
from agent_context.config.loader import load_config

env = os.environ.copy()
env["PYTHONDONTWRITEBYTECODE"] = "1"
env["PYTHONPATH"] = str(Path(sys.argv[2]) / "src")
proc = subprocess.run(
    [sys.executable, "-B", "-m", "agent_context.cli", "rebuild", "--config-dir", sys.argv[3], "--local-config", sys.argv[4]],
    env=env,
    check=False,
)
if proc.returncode != 0:
    raise SystemExit(proc.returncode)
cfg = load_config(Path(sys.argv[3]), Path(sys.argv[4]))
assert cfg.local.db_path.is_file()
assert cfg.local.db_path.read_bytes() != {orig_db_bytes_s5!r}
Path({str(stage_checked_s5)!r}).write_text("ok\\n", encoding="utf-8")
live_wal = Path({str(ext_wal_s5)!r})
live_wal.unlink()
live_wal.mkdir()
(live_wal / "keep.txt").write_text("blocks-restore\\n", encoding="utf-8")
stage_root = Path(sys.argv[4]).resolve().parent
rb_dir = stage_root.parent
tmpdir_path = Path({str(rescue_tmp_s5)!r}).resolve()
assert rb_dir.parent == tmpdir_path, f"unexpected rb_dir={{rb_dir}} tmpdir={{tmpdir_path}}"
rb_dir.chmod(0o555)
tmpdir_path.chmod(0o555)
raise SystemExit(0)
""",
    )

    before_home_hashes_s5 = tree_hashes(home_s5)
    before_home_dirs_s5 = _tree_dirs(home_s5)
    before_state_hashes_s5 = tree_hashes(state_s5)
    before_state_dirs_s5 = _tree_dirs(state_s5)

    try:
        proc_s5 = _run_install(
            [
                "--non-interactive",
                "--agents",
                "agy,claude",
                "--with-hooks",
                "--skip-venv",
                "--python",
                sys.executable,
                "--home",
                str(home_s5),
                "--state-dir",
                str(state_s5),
                "--db-path",
                str(ext_db_s5),
            ],
            env={
                "HOME": str(home_s5),
                "PYTHONDONTWRITEBYTECODE": "1",
                "TMPDIR": str(rescue_tmp_s5),
                "AC_INSTALL_REBUILD_CMD": str(wrapper_s5),
            },
        )
        assert proc_s5.returncode == 1, (
            f"expected public exit code 1 (not 91), got {proc_s5.returncode}; "
            f"stdout={proc_s5.stdout!r}, stderr={proc_s5.stderr!r}"
        )
        assert stage_checked_s5.read_text(encoding="utf-8") == "ok\n"

        # Best-effort rollback still restored index.db, status.json, lock inode, and Steps 1..4 cleanly
        assert ext_db_s5.read_bytes() == orig_db_bytes_s5
        assert stat.S_IMODE(ext_db_s5.stat().st_mode) == 0o640
        assert (ext_wal_s5 / "keep.txt").read_text(encoding="utf-8") == "blocks-restore\n"
        assert status_s5.read_bytes() == orig_status_bytes_s5
        assert stat.S_IMODE(status_s5.stat().st_mode) == 0o640
        assert lock_s5.stat().st_ino == orig_ino_s5
        _assert_writer_lock_not_held(lock_s5)
        assert tree_hashes(state_s5) == before_state_hashes_s5
        assert _tree_dirs(state_s5) == before_state_dirs_s5
        assert tree_hashes(home_s5) == before_home_hashes_s5
        assert _tree_dirs(home_s5) == before_home_dirs_s5

        # Relocation AND .preserve-rescue marker creation both failed with real PermissionError,
        # yet outer install.sh preserved $_AC_RB_DIR and step5-stage.*/precommit-backup intact!
        assert list(rescue_tmp_s5.glob("agent-context-install-rescue-*")) == []
        rb_dirs_s5 = sorted(rescue_tmp_s5.glob("ac-install-rollback.*"))
        assert len(rb_dirs_s5) == 1, f"expected preserved rollback dir in {rescue_tmp_s5}, found {rb_dirs_s5}"
        rb_dir_s5 = rb_dirs_s5[0]
        assert not (rb_dir_s5 / ".preserve-rescue").exists()
        stage_dirs_s5 = sorted(rb_dir_s5.glob("step5-stage.*"))
        assert len(stage_dirs_s5) == 1, f"expected preserved step5-stage dir in {rb_dir_s5}, found {stage_dirs_s5}"
        precommit_s5 = stage_dirs_s5[0] / "precommit-backup"
        assert precommit_s5.is_dir()
        assert (precommit_s5 / "db" / "index.db").read_bytes() == orig_db_bytes_s5
        assert (precommit_s5 / "db" / "index.db-wal").read_bytes() == orig_wal_bytes_s5
        assert "failed to relocate rescue backup" in proc_s5.stderr.lower()
        assert "rollback incomplete" in proc_s5.stderr.lower()
        assert str(precommit_s5) in proc_s5.stderr
    finally:
        if rescue_tmp_s5.exists():
            rescue_tmp_s5.chmod(0o755)
            for root, dirs, _files in os.walk(rescue_tmp_s5):
                Path(root).chmod(0o755)
                for dname in dirs:
                    (Path(root) / dname).chmod(0o755)
