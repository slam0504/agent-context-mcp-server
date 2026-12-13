"""BDD & unit tests for M6: installer environment, venv/pip/rebuild, and hooks steps."""
from __future__ import annotations

import json
import os
import re
import shlex
import stat
from pathlib import Path

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
    run_bash,
    tree_hashes,
)

STEPS_LIB = REPO_ROOT / "lib" / "installer-steps.sh"
FORBIDDEN_BASH_SYNTAX_RE = re.compile(r"declare\s+-A|\bmapfile\b|\breadarray\b")


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_python_stub(path: Path, major: int, minor: int, micro: int = 0) -> Path:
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


def test_ACINS_S05_1_python_version_preflight_fails_below_313(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S05_1",
        "tests.test_installer_steps::test_ACINS_S05_1_python_version_preflight_fails_below_313",
        "fake",
        "fake python 3.11 and 3.13/3.14 executable stubs in tmp_path with isolated home",
    )
    home = make_isolated_home(tmp_path)
    before_home = tree_hashes(home)

    py311 = _make_python_stub(tmp_path / "stubs" / "python3.11", 3, 11, 9)
    py313 = _make_python_stub(tmp_path / "stubs" / "python3.13", 3, 13, 2)
    py314 = _make_python_stub(tmp_path / "stubs" / "python3.14", 3, 14, 0)

    # AC-ASSERT: ACINS_S05_1 explicit Python < 3.13 fails with exit 3, actionable 3.13+ stderr, and zero home writes
    proc_explicit_old = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python {shlex.quote(str(py311))}',
        env={"HOME": str(home)},
    )
    assert proc_explicit_old.returncode == 3
    assert "3.13" in proc_explicit_old.stderr
    assert tree_hashes(home) == before_home

    # AC-ASSERT: ACINS_S05_1 AC_INSTALL_PYTHON < 3.13 fails with exit 3 without falling back to PATH
    proc_env_old = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python',
        env={
            "HOME": str(home),
            "AC_INSTALL_PYTHON": str(py311),
            "PATH": f"{py314.parent}:/usr/bin:/bin",
        },
    )
    assert proc_env_old.returncode == 3
    assert "3.13" in proc_env_old.stderr
    assert tree_hashes(home) == before_home

    # AC-ASSERT: ACINS_S05_1 PATH containing only < 3.13 python3 fails with exit 3 and actionable message
    old_only_bin = tmp_path / "old-bin"
    _make_python_stub(old_only_bin / "python3", 3, 12, 4)
    proc_path_old = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python',
        env={"HOME": str(home), "AC_INSTALL_PYTHON": "", "PATH": f"{old_only_bin}:/bin"},
    )
    assert proc_path_old.returncode == 3
    assert "3.13" in proc_path_old.stderr
    assert tree_hashes(home) == before_home

    # AC-ASSERT: ACINS_S05_1 missing python executable fails with exit 3
    proc_missing = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python {shlex.quote(str(tmp_path / "no-such-python"))}',
        env={"HOME": str(home)},
    )
    assert proc_missing.returncode == 3
    assert "3.13" in proc_missing.stderr

    # AC-ASSERT: ACINS_S05_1 candidate priority is explicit arg > AC_INSTALL_PYTHON > python3.14 > python3.13 > python3
    path_bin = tmp_path / "path-bin"
    p_314 = _make_python_stub(path_bin / "python3.14", 3, 14, 1)
    p_313 = _make_python_stub(path_bin / "python3.13", 3, 13, 1)
    _make_python_stub(path_bin / "python3", 3, 13, 0)

    proc_prio_explicit = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python {shlex.quote(str(py313))}',
        env={
            "HOME": str(home),
            "AC_INSTALL_PYTHON": str(py314),
            "PATH": f"{path_bin}:/bin",
        },
    )
    assert proc_prio_explicit.returncode == 0, proc_prio_explicit.stderr
    assert proc_prio_explicit.stdout.strip() == str(py313)

    proc_prio_env = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python',
        env={
            "HOME": str(home),
            "AC_INSTALL_PYTHON": str(py313),
            "PATH": f"{path_bin}:/bin",
        },
    )
    assert proc_prio_env.returncode == 0, proc_prio_env.stderr
    assert proc_prio_env.stdout.strip() == str(py313)

    proc_prio_path = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python',
        env={"HOME": str(home), "AC_INSTALL_PYTHON": "", "PATH": f"{path_bin}:/bin"},
    )
    assert proc_prio_path.returncode == 0, proc_prio_path.stderr
    assert proc_prio_path.stdout.strip() == str(p_314)

    p_314.unlink()
    proc_prio_313 = run_bash(
        f'source {shlex.quote(str(STEPS_LIB))}; ac_step_check_python',
        env={"HOME": str(home), "AC_INSTALL_PYTHON": "", "PATH": f"{path_bin}:/bin"},
    )
    assert proc_prio_313.returncode == 0, proc_prio_313.stderr
    assert proc_prio_313.stdout.strip() == str(p_313)


def test_ACINS_S05_2_venv_mcp_install_and_rebuild_steps(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S05_2",
        "tests.test_installer_steps::test_ACINS_S05_2_venv_mcp_install_and_rebuild_steps",
        "fake",
        "tmp_path stub scripts recording venv, pip [mcp], rebuild, and skip/dry-run flags",
    )
    home = make_isolated_home(tmp_path)
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    venv_dir = tmp_path / "venv"
    config_dir = home / ".config" / "agent-context"
    local_config = config_dir / "sources.local.yaml"
    base_python = _make_python_stub(tmp_path / "bin" / "python3.14", 3, 14, 0)
    calls_log = tmp_path / "calls.jsonl"

    venv_stub = _write_executable(
        tmp_path / "stubs" / "venv_stub.sh",
        f"""#!/bin/sh
printf 'VENV|%s|%s|%s\\n' "$1" "$2" "$3" >> {shlex.quote(str(calls_log))}
mkdir -p "$1/bin"
cat > "$1/bin/python" <<'EOF'
#!/bin/sh
echo "stub-venv-python"
EOF
chmod +x "$1/bin/python"
""",
    )
    pip_stub = _write_executable(
        tmp_path / "stubs" / "pip_stub.sh",
        f"""#!/bin/sh
printf 'PIP|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )
    rebuild_stub = _write_executable(
        tmp_path / "stubs" / "rebuild_stub.sh",
        f"""#!/bin/sh
printf 'REBUILD|%s|%s|%s|%s\\n' "$1" "$2" "$3" "$4" >> {shlex.quote(str(calls_log))}
""",
    )

    # AC-ASSERT: ACINS_S05_2 installer-steps.sh passes bash -n, avoids Bash 4+ syntax, and sources cleanly
    assert STEPS_LIB.is_file(), f"missing {STEPS_LIB}"
    syntax = run_bash(f'bash -n {shlex.quote(str(STEPS_LIB))}', env={"HOME": str(home)})
    assert syntax.returncode == 0, syntax.stderr
    assert not FORBIDDEN_BASH_SYNTAX_RE.search(STEPS_LIB.read_text(encoding="utf-8"))
    source_check = run_bash(
        f'set -euo pipefail; source {shlex.quote(str(STEPS_LIB))}',
        env={"HOME": str(home)},
    )
    assert source_check.returncode == 0, source_check.stderr
    assert source_check.stdout == ""
    assert source_check.stderr == ""

    # AC-ASSERT: ACINS_S05_2 default flow runs venv creation, pip install with [mcp], and rebuild in order
    proc_run = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(venv_dir))} {shlex.quote(str(base_python))} 0
ac_py={shlex.quote(str(venv_dir / "bin" / "python"))}
ac_step_rebuild_index "$ac_py" {shlex.quote(str(repo_root))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 0
""",
        env={
            "HOME": str(home),
            "AC_INSTALL_VENV_CMD": str(venv_stub),
            "AC_INSTALL_PIP_CMD": str(pip_stub),
            "AC_INSTALL_REBUILD_CMD": str(rebuild_stub),
        },
    )
    assert proc_run.returncode == 0, proc_run.stderr
    lines = calls_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3, lines
    assert lines[0] == f"VENV|{venv_dir}|{base_python}|0"
    assert lines[1] == f"PIP|install -e {repo_root}[mcp]"
    assert "[mcp]" in lines[1]
    assert lines[2] == f"REBUILD|{venv_dir / 'bin' / 'python'}|{repo_root}|{config_dir}|{local_config}"

    # AC-ASSERT: ACINS_S05_2 default pip/rebuild commands pass [mcp] and --config-dir/--local-config
    calls_log.unlink()
    default_venv = tmp_path / "default-venv"
    _write_executable(
        default_venv / "bin" / "pip",
        f"""#!/bin/sh
printf 'DEFAULT_PIP|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )
    fake_ac_python = _write_executable(
        default_venv / "bin" / "python",
        f"""#!/bin/sh
if [ "${{1:-}}" = "-c" ]; then
    case "${{2:-}}" in
        *"(3, 13)"*) exit 0 ;;
        *"version_info"*) echo "3.14.0"; exit 0 ;;
    esac
fi
printf 'DEFAULT_REBUILD|%s|%s\\n' "${{PYTHONPATH:-}}" "$*" >> {shlex.quote(str(calls_log))}
""",
    )
    proc_defaults = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(default_venv))} {shlex.quote(str(base_python))} 0
ac_step_rebuild_index {shlex.quote(str(fake_ac_python))} {shlex.quote(str(repo_root))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 0
""",
        env={"HOME": str(home)},
    )
    assert proc_defaults.returncode == 0, proc_defaults.stderr
    default_lines = calls_log.read_text(encoding="utf-8").splitlines()
    assert default_lines == [
        f"DEFAULT_PIP|install -e {repo_root}[mcp]",
        f"DEFAULT_REBUILD|{repo_root / 'src'}|-B -m agent_context.cli rebuild --config-dir {config_dir} --local-config {local_config}",
    ]

    # AC-ASSERT: ACINS_S05_2 skip flags and dry-run skip venv/pip/rebuild cleanly without side effects
    calls_log.unlink()
    proc_skip = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(tmp_path / "unused-venv"))} {shlex.quote(str(base_python))} 0
ac_step_rebuild_index {shlex.quote(str(base_python))} {shlex.quote(str(repo_root))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 0
""",
        env={
            "HOME": str(home),
            "AC_INSTALL_SKIP_VENV": "1",
            "AC_INSTALL_SKIP_REBUILD": "1",
            "AC_INSTALL_VENV_CMD": str(venv_stub),
            "AC_INSTALL_PIP_CMD": str(pip_stub),
            "AC_INSTALL_REBUILD_CMD": str(rebuild_stub),
        },
    )
    assert proc_skip.returncode == 0, proc_skip.stderr
    assert "[SKIP]" in proc_skip.stdout
    assert not calls_log.exists()

    dry_venv = tmp_path / "dry-venv"
    proc_dry = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(dry_venv))} {shlex.quote(str(base_python))} 1
ac_step_rebuild_index {shlex.quote(str(base_python))} {shlex.quote(str(repo_root))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 1
""",
        env={
            "HOME": str(home),
            "AC_INSTALL_PIP_CMD": str(pip_stub),
            "AC_INSTALL_REBUILD_CMD": str(rebuild_stub),
        },
    )
    assert proc_dry.returncode == 0, proc_dry.stderr
    assert "[DRY-RUN]" in proc_dry.stdout
    assert not dry_venv.exists()
    assert not calls_log.exists()


def test_ACINS_S05_3_capability_gated_hooks_application(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S05_3",
        "tests.test_installer_steps::test_ACINS_S05_3_capability_gated_hooks_application",
        "fake",
        "isolated home with existing custom Claude settings.json and non-hook agents agy,codex",
    )
    home = make_isolated_home(tmp_path, "home_claude")
    settings_path = home / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    initial_settings = {
        "env": {"CUSTOM_VAR": "keep-me"},
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/user-pre-hook"}]}
            ],
            "PostToolUse": [
                {"matcher": "Read", "hooks": [{"type": "command", "command": "/usr/local/bin/user-post-hook"}]}
            ],
        },
    }
    settings_path.write_text(json.dumps(initial_settings, indent=2) + "\n", encoding="utf-8")
    settings_path.chmod(0o644)

    config_dir = home / ".config" / "agent-context"
    local_config = config_dir / "sources.local.yaml"
    stub_ac_python = _write_executable(tmp_path / "bin" / "ac-python-stub", "#!/bin/sh\nexit 0\n")

    # AC-ASSERT: ACINS_S05_3 selecting agy,claude,codex with hooks enabled merges Claude hooks, preserves custom hooks and 0600 mode, and skips agy/codex
    proc_claude = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_apply_hooks "agy,claude,codex" {shlex.quote(str(home))} {shlex.quote(str(stub_ac_python))} {shlex.quote(str(REPO_ROOT))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 1 0 1
""",
        env={"HOME": str(home)},
    )
    assert proc_claude.returncode == 0, proc_claude.stderr
    assert "[SKIP] hooks for agy" in proc_claude.stdout
    assert "[SKIP] hooks for codex" in proc_claude.stdout

    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["env"] == {"CUSTOM_VAR": "keep-me"}
    assert merged["hooks"]["PreToolUse"] == initial_settings["hooks"]["PreToolUse"]
    post_entries = merged["hooks"]["PostToolUse"]
    assert post_entries[0] == initial_settings["hooks"]["PostToolUse"][0]
    assert any(
        entry.get("matcher") == "Write|Edit|NotebookEdit"
        and any(
            str(stub_ac_python) in item.get("command", "") and "hook post-tool-use" in item.get("command", "")
            for item in entry.get("hooks", [])
        )
        for entry in post_entries
    )
    session_entries = merged["hooks"]["SessionStart"]
    assert any(
        any(
            str(stub_ac_python) in item.get("command", "") and "hook session-start" in item.get("command", "")
            for item in entry.get("hooks", [])
        )
        for entry in session_entries
    )
    assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600
    backups = list(settings_path.parent.glob("settings.json.bak-*"))
    assert len(backups) == 1
    assert not (home / ".gemini").exists()
    assert not (home / ".codex").exists()

    # AC-ASSERT: ACINS_S05_3 selecting only agy,codex skips hooks cleanly with zero files created
    home_no_hooks = make_isolated_home(tmp_path, "home_non_hooks")
    before_no_hooks = tree_hashes(home_no_hooks)
    proc_non_hooks = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_apply_hooks "agy,codex" {shlex.quote(str(home_no_hooks))} {shlex.quote(str(stub_ac_python))} {shlex.quote(str(REPO_ROOT))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 1 0 0
""",
        env={"HOME": str(home_no_hooks)},
    )
    assert proc_non_hooks.returncode == 0, proc_non_hooks.stderr
    assert "[SKIP] hooks for agy" in proc_non_hooks.stdout
    assert "[SKIP] hooks for codex" in proc_non_hooks.stdout
    assert tree_hashes(home_no_hooks) == before_no_hooks

    # AC-ASSERT: ACINS_S05_3 enable_hooks=0 or dry_run=1 does not modify settings.json
    home_disabled = make_isolated_home(tmp_path, "home_disabled")
    proc_disabled = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_apply_hooks "claude" {shlex.quote(str(home_disabled))} {shlex.quote(str(stub_ac_python))} {shlex.quote(str(REPO_ROOT))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 0 0 0
ac_step_apply_hooks "claude" {shlex.quote(str(home_disabled))} {shlex.quote(str(stub_ac_python))} {shlex.quote(str(REPO_ROOT))} {shlex.quote(str(config_dir))} {shlex.quote(str(local_config))} 1 1 0
""",
        env={"HOME": str(home_disabled)},
    )
    assert proc_disabled.returncode == 0, proc_disabled.stderr
    assert "[SKIP]" in proc_disabled.stdout
    assert tree_hashes(home_disabled) == {}


def test_setup_venv_dry_run_does_not_invoke_venv_cmd_stub(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    base_python = _make_python_stub(tmp_path / "bin" / "python3.14", 3, 14, 0)
    sentinel = tmp_path / "stub-invoked"

    fail_venv_stub = _write_executable(
        tmp_path / "stubs" / "fail_venv.sh",
        f"""#!/bin/sh
printf 'unexpected venv call: %s\\n' "$*" > {shlex.quote(str(sentinel))}
exit 42
""",
    )
    fail_pip_stub = _write_executable(
        tmp_path / "stubs" / "fail_pip.sh",
        f"""#!/bin/sh
printf 'unexpected pip call: %s\\n' "$*" > {shlex.quote(str(sentinel))}
exit 43
""",
    )

    dry_venv = tmp_path / "dry-venv"
    proc_new = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(dry_venv))} {shlex.quote(str(base_python))} 1
""",
        env={
            "HOME": str(home),
            "AC_INSTALL_VENV_CMD": str(fail_venv_stub),
            "AC_INSTALL_PIP_CMD": str(fail_pip_stub),
        },
    )
    assert proc_new.returncode == 0, proc_new.stderr
    assert "[DRY-RUN] create venv:" in proc_new.stdout
    assert "[DRY-RUN] install package:" in proc_new.stdout
    assert not sentinel.exists()
    assert not dry_venv.exists()

    existing_venv = tmp_path / "existing-valid-venv"
    _make_python_stub(existing_venv / "bin" / "python", 3, 14, 1)
    before_existing = tree_hashes(existing_venv)
    proc_existing = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(existing_venv))} {shlex.quote(str(base_python))} 1
""",
        env={
            "HOME": str(home),
            "AC_INSTALL_VENV_CMD": str(fail_venv_stub),
            "AC_INSTALL_PIP_CMD": str(fail_pip_stub),
        },
    )
    assert proc_existing.returncode == 0, proc_existing.stderr
    assert "[DRY-RUN] reuse existing venv:" in proc_existing.stdout
    assert "[DRY-RUN] install package:" in proc_existing.stdout
    assert not sentinel.exists()
    assert tree_hashes(existing_venv) == before_existing


def test_setup_venv_rejects_existing_venv_below_python_313(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    base_python = _make_python_stub(tmp_path / "bin" / "python3.14", 3, 14, 0)
    calls_log = tmp_path / "calls.log"

    pip_stub = _write_executable(
        tmp_path / "stubs" / "pip_stub.sh",
        f"""#!/bin/sh
printf 'PIP|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )
    venv_stub = _write_executable(
        tmp_path / "stubs" / "venv_stub.sh",
        f"""#!/bin/sh
printf 'VENV|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )

    old_venv = tmp_path / "old-venv"
    _make_python_stub(old_venv / "bin" / "python", 3, 12, 8)
    _write_executable(
        old_venv / "bin" / "pip",
        f"""#!/bin/sh
printf 'DEFAULT_PIP|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )

    for dry_run in ("0", "1"):
        proc_old = run_bash(
            f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(old_venv))} {shlex.quote(str(base_python))} {dry_run}
""",
            env={
                "HOME": str(home),
                "AC_INSTALL_VENV_CMD": str(venv_stub),
                "AC_INSTALL_PIP_CMD": str(pip_stub),
            },
        )
        assert proc_old.returncode == 3
        assert "3.13" in proc_old.stderr
        assert "3.12.8" in proc_old.stderr
        assert not calls_log.exists()

        proc_old_default_pip = run_bash(
            f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(old_venv))} {shlex.quote(str(base_python))} {dry_run}
""",
            env={"HOME": str(home)},
        )
        assert proc_old_default_pip.returncode == 3
        assert "3.13" in proc_old_default_pip.stderr
        assert not calls_log.exists()

    proc_venv_py_old = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_venv_python {shlex.quote(str(old_venv))} {shlex.quote(str(base_python))}
""",
        env={"HOME": str(home)},
    )
    assert proc_venv_py_old.returncode == 3
    assert "3.13" in proc_venv_py_old.stderr
    assert proc_venv_py_old.stdout == ""

    valid_venv = tmp_path / "valid-venv"
    valid_venv_py = _make_python_stub(valid_venv / "bin" / "python", 3, 14, 2)
    _write_executable(
        valid_venv / "bin" / "pip",
        f"""#!/bin/sh
printf 'DEFAULT_PIP|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
""",
    )
    failing_base_python = _write_executable(
        tmp_path / "bin" / "failing-base-python",
        f"""#!/bin/sh
printf 'BASE_VENV_CREATE|%s\\n' "$*" >> {shlex.quote(str(calls_log))}
exit 99
""",
    )
    proc_valid = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(STEPS_LIB))}
ac_step_setup_venv {shlex.quote(str(repo_root))} {shlex.quote(str(valid_venv))} {shlex.quote(str(failing_base_python))} 0
resolved_py=$(ac_step_venv_python {shlex.quote(str(valid_venv))} {shlex.quote(str(failing_base_python))})
printf 'RESOLVED|%s\\n' "$resolved_py"
""",
        env={"HOME": str(home)},
    )
    assert proc_valid.returncode == 0, proc_valid.stderr
    assert f"RESOLVED|{valid_venv_py}" in proc_valid.stdout.splitlines()
    assert calls_log.read_text(encoding="utf-8").splitlines() == [
        f"DEFAULT_PIP|install -e {repo_root}[mcp]"
    ]
