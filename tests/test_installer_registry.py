"""BDD & unit tests for M1: agent-neutral adapter registry and installer-lib.sh."""
from __future__ import annotations

import re
from pathlib import Path

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
    run_bash,
)

FORBIDDEN_BASH_SYNTAX_RE = re.compile(r"declare\s+-A|\bmapfile\b|\breadarray\b")


def test_ACINS_S01_1_builtin_adapters_and_bash32_compat(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S01_1",
        "tests.test_installer_registry::test_ACINS_S01_1_builtin_adapters_and_bash32_compat",
        "fake",
        "isolated home reading repo agents.d/*.sh and lib/installer-lib.sh via system bash",
    )
    home = make_isolated_home(tmp_path)
    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    adapter_paths = [
        REPO_ROOT / "agents.d" / "agy.sh",
        REPO_ROOT / "agents.d" / "claude.sh",
        REPO_ROOT / "agents.d" / "codex.sh",
        REPO_ROOT / "agents.d" / "pi.sh",
    ]
    all_shell_files = [lib_path, *adapter_paths]

    # AC-ASSERT: ACINS_S01_1 all built-in shell files exist, pass bash -n, and avoid Bash 4+ syntax
    for path in all_shell_files:
        assert path.is_file(), f"missing shell file: {path}"
        syntax_check = run_bash(f'bash -n "{path}"', env={"HOME": str(home)})
        assert syntax_check.returncode == 0, f"bash -n failed for {path}: {syntax_check.stderr}"
        text = path.read_text(encoding="utf-8")
        assert not FORBIDDEN_BASH_SYNTAX_RE.search(text), f"forbidden Bash 4+ syntax in {path}"

    # AC-ASSERT: ACINS_S01_1 sourcing installer-lib.sh and adapters has no stdout/stderr side effects
    side_effect_check = run_bash(
        f'set -euo pipefail; source "{lib_path}"; '
        'for id in agy claude codex pi; do source "$(ac_agents_dir)/${id}.sh"; done',
        env={"HOME": str(home)},
    )
    assert side_effect_check.returncode == 0, side_effect_check.stderr
    assert side_effect_check.stdout == ""
    assert side_effect_check.stderr == ""

    # AC-ASSERT: ACINS_S01_1 ac_agent_list enumerates built-in adapters sorted and loads exact contracts
    inspect_script = f"""
set -euo pipefail
source "{lib_path}"
echo "LIST:$(ac_agent_list | tr '\\n' ',')"
for id in agy claude codex pi; do
    ac_load_agent "$id"
    printf 'AGENT:%s|%s|%s|%s|%s|%s|%s\\n' \\
        "$id" \\
        "$(ac_agent_label "$id")" \\
        "$(ac_agent_cli_bin "$id")" \\
        "$(ac_agent_mcp_config_relpath "$id")" \\
        "$(ac_agent_mcp_config_format "$id")" \\
        "$(ac_agent_hooks_support "$id")" \\
        "$(ac_agent_source_kinds "$id")"
done
"""
    proc = run_bash(inspect_script, env={"HOME": str(home)})
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    lines = proc.stdout.splitlines()
    assert lines[0] == "LIST:agy,claude,codex,pi,"
    assert lines[1:] == [
        "AGENT:agy|Antigravity (AGY)|agy|.gemini/config/mcp_config.json|json|no|",
        "AGENT:claude|Claude Code|claude|.claude.json|json|yes|claude_auto_memory",
        "AGENT:codex|Codex|codex|.codex/config.toml|toml|no|codex_rollout_summaries codex_raw_memories",
        "AGENT:pi|Pi|pi|.pi/agent/mcp.json|json|yes|",
    ]


def test_ACINS_S01_2_custom_adapter_via_ac_agents_dir(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S01_2",
        "tests.test_installer_registry::test_ACINS_S01_2_custom_adapter_via_ac_agents_dir",
        "fake",
        "tmp_path custom.sh loaded via AC_AGENTS_DIR with isolated home",
    )
    home = make_isolated_home(tmp_path)
    agents_dir = tmp_path / "custom-agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "custom.sh").write_text(
        """
agent_custom_label() { printf '%s\\n' "Custom Agent"; }
agent_custom_cli_bin() { printf '%s\\n' "custom-cli"; }
agent_custom_mcp_config_relpath() { printf '%s\\n' ".custom/mcp.json"; }
agent_custom_mcp_config_format() { printf '%s\\n' "json"; }
agent_custom_hooks_support() { printf '%s\\n' "no"; }
agent_custom_source_kinds() { printf '%s\\n' "custom_mem"; }
""".lstrip(),
        encoding="utf-8",
    )

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    script = f"""
set -euo pipefail
source "{lib_path}"
printf 'DIR:%s\\n' "$(ac_agents_dir)"
printf 'LIST:%s\\n' "$(ac_agent_list | tr '\\n' ',')"
ac_agent_exists custom
ac_load_agent custom
printf 'FIELDS:%s|%s|%s|%s|%s|%s\\n' \\
    "$(ac_agent_label custom)" \\
    "$(ac_agent_cli_bin custom)" \\
    "$(ac_agent_mcp_config_relpath custom)" \\
    "$(ac_agent_mcp_config_format custom)" \\
    "$(ac_agent_hooks_support custom)" \\
    "$(ac_agent_source_kinds custom)"
"""
    # Trailing slash in AC_AGENTS_DIR must be stripped cleanly
    proc = run_bash(script, env={"HOME": str(home), "AC_AGENTS_DIR": f"{agents_dir}/"})
    # AC-ASSERT: ACINS_S01_2 custom adapter in AC_AGENTS_DIR is discovered and loaded without modifying core
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    assert proc.stdout.splitlines() == [
        f"DIR:{agents_dir}",
        "LIST:custom,",
        "FIELDS:Custom Agent|custom-cli|.custom/mcp.json|json|no|custom_mem",
    ]


def test_ACINS_S01_3_missing_contract_function_fails_loudly(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S01_3",
        "tests.test_installer_registry::test_ACINS_S01_3_missing_contract_function_fails_loudly",
        "fake",
        "tmp_path broken.sh missing required contract functions",
    )
    home = make_isolated_home(tmp_path)
    agents_dir = tmp_path / "broken-agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "broken.sh").write_text(
        """
agent_broken_label() { printf '%s\\n' "Broken"; }
agent_broken_cli_bin() { printf '%s\\n' "broken"; }
agent_broken_mcp_config_relpath() { printf '%s\\n' ".broken.json"; }
agent_broken_mcp_config_format() { printf '%s\\n' "json"; }
agent_broken_hooks_support() { printf '%s\\n' "no"; }
""".lstrip(),
        encoding="utf-8",
    )
    (agents_dir / "broken_fmt.sh").write_text(
        """
agent_broken_fmt_label() { printf '%s\\n' "Broken Format"; }
agent_broken_fmt_cli_bin() { printf '%s\\n' "broken-fmt"; }
agent_broken_fmt_mcp_config_relpath() { printf '%s\\n' ".broken.toml"; }
agent_broken_fmt_hooks_support() { printf '%s\\n' "no"; }
agent_broken_fmt_source_kinds() { :; }
""".lstrip(),
        encoding="utf-8",
    )

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    proc1 = run_bash(
        f'source "{lib_path}"; ac_load_agent broken',
        env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)},
    )
    # AC-ASSERT: ACINS_S01_3 missing agent_broken_source_kinds fails non-zero and names the missing function
    assert proc1.returncode != 0
    assert "agent_broken_source_kinds" in proc1.stderr

    proc2 = run_bash(
        f'source "{lib_path}"; ac_load_agent broken_fmt',
        env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)},
    )
    # AC-ASSERT: ACINS_S01_3 missing agent_broken_fmt_mcp_config_format fails non-zero and names it
    assert proc2.returncode != 0
    assert "agent_broken_fmt_mcp_config_format" in proc2.stderr


def test_installer_lib_validation_and_invalid_adapter_values(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "bad_fmt.sh").write_text(
        """
agent_bad_fmt_label() { printf '%s\\n' "Bad Fmt"; }
agent_bad_fmt_cli_bin() { printf '%s\\n' "bad"; }
agent_bad_fmt_mcp_config_relpath() { printf '%s\\n' ".bad.yaml"; }
agent_bad_fmt_mcp_config_format() { printf '%s\\n' "yaml"; }
agent_bad_fmt_hooks_support() { printf '%s\\n' "no"; }
agent_bad_fmt_source_kinds() { :; }
""".lstrip(),
        encoding="utf-8",
    )
    (agents_dir / "bad_hooks.sh").write_text(
        """
agent_bad_hooks_label() { printf '%s\\n' "Bad Hooks"; }
agent_bad_hooks_cli_bin() { printf '%s\\n' "bad"; }
agent_bad_hooks_mcp_config_relpath() { printf '%s\\n' ".bad.json"; }
agent_bad_hooks_mcp_config_format() { printf '%s\\n' "json"; }
agent_bad_hooks_hooks_support() { printf '%s\\n' "maybe"; }
agent_bad_hooks_source_kinds() { :; }
""".lstrip(),
        encoding="utf-8",
    )

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    id_script = f"""
source "{lib_path}"
for bad in "" "../etc" "bad-id" "UPPER" "a/b" "a b"; do
    if ac_valid_agent_id "$bad"; then
        echo "UNEXPECTED_VALID:$bad"
        exit 1
    fi
done
ac_valid_agent_id "valid_id_1"
! ac_agent_exists "../etc"
! ac_agent_exists "nonexistent"
"""
    proc_ids = run_bash(id_script, env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)})
    assert proc_ids.returncode == 0, proc_ids.stdout + proc_ids.stderr

    proc_fmt = run_bash(
        f'source "{lib_path}"; ac_load_agent bad_fmt',
        env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)},
    )
    assert proc_fmt.returncode != 0
    assert "yaml" in proc_fmt.stderr or "mcp_config_format" in proc_fmt.stderr

    proc_hooks = run_bash(
        f'source "{lib_path}"; ac_load_agent bad_hooks',
        env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)},
    )
    assert proc_hooks.returncode != 0
    assert "maybe" in proc_hooks.stderr or "hooks_support" in proc_hooks.stderr


def test_installer_lib_utility_helpers(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_cli = bin_dir / "fake-agent-bin"
    fake_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_cli.chmod(0o755)

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    script = f"""
set -euo pipefail
source "{lib_path}"
printf 'TRIM:%s\\n' "$(ac_trim_ws '  hello world  ')"
printf 'STRIP:%s\\n' "$(ac_strip_trailing_slash '/tmp/foo///')"
printf 'ROOT_STRIP:%s\\n' "$(ac_strip_trailing_slash '/')"
ac_csv_has "claude" "agy, claude , codex"
! ac_csv_has "other" "agy,claude,codex"
printf 'NORM:%s\\n' "$(ac_normalize_agents_csv ' codex, agy , codex , claude ')"
printf 'CLI:%s\\n' "$(ac_resolve_cli_bin fake-agent-bin)"
test -n "$(ac_python_bin)"
"""
    proc = run_bash(
        script,
        env={"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"},
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r}\nstderr={proc.stderr!r}"
    assert proc.stdout.splitlines() == [
        "TRIM:hello world",
        "STRIP:/tmp/foo",
        "ROOT_STRIP:/",
        "NORM:codex,agy,claude",
        f"CLI:{fake_cli}",
    ]

    # Empty entry or unknown agent in ac_normalize_agents_csv must fail with exit code 2
    proc_empty = run_bash(
        f'source "{lib_path}"; ac_normalize_agents_csv "agy,,codex"',
        env={"HOME": str(home)},
    )
    assert proc_empty.returncode == 2

    proc_unknown = run_bash(
        f'source "{lib_path}"; ac_normalize_agents_csv "agy,unknown_agent"',
        env={"HOME": str(home)},
    )
    assert proc_unknown.returncode == 2


def test_reload_incomplete_adapter_does_not_reuse_stale_functions(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    incomplete_dir = tmp_path / "incomplete-agents"
    incomplete_dir.mkdir(parents=True, exist_ok=True)
    (incomplete_dir / "claude.sh").write_text(
        """
agent_claude_label() { printf '%s\\n' "Incomplete Claude"; }
agent_claude_cli_bin() { printf '%s\\n' "claude"; }
agent_claude_mcp_config_relpath() { printf '%s\\n' ".claude.json"; }
agent_claude_mcp_config_format() { printf '%s\\n' "json"; }
""".lstrip(),
        encoding="utf-8",
    )

    override_dir = tmp_path / "override-agents"
    override_dir.mkdir(parents=True, exist_ok=True)
    (override_dir / "claude.sh").write_text(
        """
agent_claude_label() { printf '%s\\n' "Claude Override"; }
agent_claude_cli_bin() { printf '%s\\n' "claude-alt"; }
agent_claude_mcp_config_relpath() { printf '%s\\n' ".claude-alt.json"; }
agent_claude_mcp_config_format() { printf '%s\\n' "json"; }
agent_claude_hooks_support() { printf '%s\\n' "no"; }
agent_claude_source_kinds() { :; }
""".lstrip(),
        encoding="utf-8",
    )

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    script = f"""
source "{lib_path}"
ac_load_agent claude || exit 90
printf 'FIRST_HOOKS:%s\\n' "$(ac_agent_hooks_support claude)"

export AC_AGENTS_DIR="{incomplete_dir}"
if ac_load_agent claude; then
    echo "UNEXPECTED_LOAD_SUCCESS"
    exit 91
fi
if [ -n "$(type -t agent_claude_label 2>/dev/null || true)" ]; then
    echo "STALE_FUNC_REMAINED"
    exit 92
fi
if out=$(ac_agent_hooks_support claude 2>/dev/null); then
    echo "STALE_HOOKS:$out"
    exit 93
fi
if out=$(ac_agent_source_kinds claude 2>/dev/null); then
    echo "STALE_SOURCES:$out"
    exit 94
fi
if out=$(ac_agent_label claude 2>/dev/null); then
    echo "STALE_LABEL:$out"
    exit 95
fi

export AC_AGENTS_DIR="{override_dir}"
printf 'OVERRIDE:%s|%s\\n' "$(ac_agent_label claude)" "$(ac_agent_hooks_support claude)"
"""
    proc = run_bash(script, env={"HOME": str(home)})
    assert proc.returncode == 0, f"stdout={proc.stdout!r}\nstderr={proc.stderr!r}"
    assert proc.stdout.splitlines() == [
        "FIRST_HOOKS:yes",
        "OVERRIDE:Claude Override|no",
    ]
    assert "agent_claude_hooks_support" in proc.stderr


def test_getter_fails_after_partial_adapter_load_failure(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    agents_dir = tmp_path / "partial-agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "partial.sh").write_text(
        """
agent_partial_label() { printf '%s\\n' "Partial Agent"; }
agent_partial_cli_bin() { printf '%s\\n' "partial"; }
agent_partial_mcp_config_relpath() { printf '%s\\n' ".partial.json"; }
agent_partial_mcp_config_format() { printf '%s\\n' "json"; }
agent_partial_hooks_support() { printf '%s\\n' "no"; }
""".lstrip(),
        encoding="utf-8",
    )
    (agents_dir / "partial_bad.sh").write_text(
        """
agent_partial_bad_label() { printf '%s\\n' "Partial Bad"; }
agent_partial_bad_cli_bin() { printf '%s\\n' "partial-bad"; }
agent_partial_bad_mcp_config_relpath() { printf '%s\\n' ".partial-bad.json"; }
agent_partial_bad_mcp_config_format() { printf '%s\\n' "json"; }
agent_partial_bad_hooks_support() { printf '%s\\n' "maybe"; }
agent_partial_bad_source_kinds() { :; }
""".lstrip(),
        encoding="utf-8",
    )

    lib_path = REPO_ROOT / "lib" / "installer-lib.sh"
    script = f"""
source "{lib_path}"

if ac_load_agent partial; then
    echo "UNEXPECTED_PARTIAL_LOAD"
    exit 91
fi
if [ -n "$(type -t agent_partial_label 2>/dev/null || true)" ]; then
    echo "LEAKED_PARTIAL_FUNC"
    exit 92
fi
if out=$(ac_agent_label partial 2>/dev/null); then
    echo "LEAKED_LABEL:$out"
    exit 93
fi

if ac_load_agent partial_bad; then
    echo "UNEXPECTED_BAD_LOAD"
    exit 94
fi
if [ -n "$(type -t agent_partial_bad_cli_bin 2>/dev/null || true)" ]; then
    echo "LEAKED_BAD_FUNC"
    exit 95
fi
if out=$(ac_agent_cli_bin partial_bad 2>/dev/null); then
    echo "LEAKED_CLI:$out"
    exit 96
fi
"""
    proc = run_bash(script, env={"HOME": str(home), "AC_AGENTS_DIR": str(agents_dir)})
    assert proc.returncode == 0, f"stdout={proc.stdout!r}\nstderr={proc.stderr!r}"
    assert proc.stdout == ""
    assert "agent_partial_source_kinds" in proc.stderr
    assert "maybe" in proc.stderr
