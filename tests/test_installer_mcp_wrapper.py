"""BDD & unit tests for M3: multi-agent MCP config shell wrapper (lib/ac-mcp-config.sh)."""
from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    record_data_source,
    run_bash,
    tree_hashes,
)

WRAPPER_LIB: Path = REPO_ROOT / "lib" / "ac-mcp-config.sh"
INSTALLER_LIB: Path = REPO_ROOT / "lib" / "installer-lib.sh"
FORBIDDEN_BASH_SYNTAX_RE = re.compile(r"declare\s+-A|\bmapfile\b|\breadarray\b")
FORBIDDEN_MCP_TOKENS: tuple[str, ...] = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


def _fake_runtime_paths(tmp_path: Path) -> dict[str, str]:
    """Return isolated fake absolute paths for ac_root, ac_python, ac_config_dir, ac_local_config."""
    ac_root = tmp_path / "ac-repo"
    ac_python = tmp_path / "venv" / "bin" / "python"
    ac_config_dir = ac_root / "config"
    ac_local_config = tmp_path / "xdg" / "agent-context" / "sources.local.yaml"
    return {
        "ac_root": str(ac_root),
        "ac_python": str(ac_python),
        "ac_config_dir": str(ac_config_dir),
        "ac_local_config": str(ac_local_config),
        "pythonpath": f"{ac_root}/src",
    }


def _assert_safe_mcp_entry(entry: dict[str, object], paths: dict[str, str]) -> None:
    assert "cwd" not in entry
    assert entry["command"] == paths["ac_python"]
    assert entry["args"] == [
        "-B",
        "-m",
        "agent_context.cli",
        "mcp",
        "--config-dir",
        paths["ac_config_dir"],
        "--local-config",
        paths["ac_local_config"],
    ]
    assert entry["env"] == {"PYTHONPATH": paths["pythonpath"]}
    serialized = json.dumps(entry, ensure_ascii=False)
    for token in FORBIDDEN_MCP_TOKENS:
        assert token not in serialized, f"forbidden token {token!r} leaked into MCP entry"


def _tree_dirs(root: Path) -> list[str]:
    if not root.exists():
        return []
    return [p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_dir()]


def _run_wrapper_fn(
    call_body: str,
    home: Path,
    *,
    extra_env: dict[str, str] | None = None,
    source_installer_first: bool = False,
):
    env: dict[str, str] = {"HOME": str(home)}
    if extra_env:
        env.update(extra_env)
    prefix = f'source "{INSTALLER_LIB}"\n' if source_installer_first else ""
    script = f"""
set -euo pipefail
{prefix}source "{WRAPPER_LIB}"
{call_body}
"""
    return run_bash(script, env=env)


def test_ACINS_S02_4_corrupt_files_and_multi_agent_conflict_fail_closed(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S02_4",
        "tests.test_installer_mcp_wrapper::test_ACINS_S02_4_corrupt_files_and_multi_agent_conflict_fail_closed",
        "fake",
        "isolated tmp_path home testing corrupt JSON/TOML preflight and multi-agent conflict fail-closed",
    )
    paths = _fake_runtime_paths(tmp_path)

    # 1. Corrupt JSON on agy while codex is clean/absent -> fail-closed exit 3, zero writes
    home_corrupt_json = make_isolated_home(tmp_path, "home-corrupt-json")
    agy_cfg = home_corrupt_json / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text('{"mcpServers": {corrupt json\n', encoding="utf-8")
    before_json_hashes = tree_hashes(home_corrupt_json)

    proc_corrupt_json = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home_corrupt_json}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_corrupt_json,
    )
    # AC-ASSERT: ACINS_S02_4 corrupt JSON aborts preflight with rc 3 and leaves all agent files untouched
    assert proc_corrupt_json.returncode == 3, proc_corrupt_json.stderr
    assert tree_hashes(home_corrupt_json) == before_json_hashes
    assert not (home_corrupt_json / ".codex" / "config.toml").exists()

    # 2. Corrupt TOML on codex while agy is clean/absent -> fail-closed exit 3, zero writes
    home_corrupt_toml = make_isolated_home(tmp_path, "home-corrupt-toml")
    codex_cfg = home_corrupt_toml / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text("[mcp_servers.agent-context\nbroken = [1, 2\n", encoding="utf-8")
    before_toml_hashes = tree_hashes(home_corrupt_toml)

    proc_corrupt_toml = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home_corrupt_toml}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_corrupt_toml,
    )
    # AC-ASSERT: ACINS_S02_4 corrupt TOML aborts preflight with rc 3 and leaves agy uncreated and codex untouched
    assert proc_corrupt_toml.returncode == 3, proc_corrupt_toml.stderr
    assert tree_hashes(home_corrupt_toml) == before_toml_hashes
    assert not (home_corrupt_toml / ".gemini" / "config" / "mcp_config.json").exists()

    # 3. Multi-agent agy (absent/clean) + codex (conflicting agent-context) without --backup -> rc 4, zero writes
    home_conflict = make_isolated_home(tmp_path, "home-conflict")
    codex_conflict_cfg = home_conflict / ".codex" / "config.toml"
    codex_conflict_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_conflict_cfg.write_text(
        '[mcp_servers.agent-context]\ncommand = "/Users/example/old/python"\nargs = ["-m", "old"]\n',
        encoding="utf-8",
    )
    before_conflict_hashes = tree_hashes(home_conflict)

    proc_conflict = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home_conflict}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_conflict,
    )
    # AC-ASSERT: ACINS_S02_4 multi-agent conflict without backup fails closed with rc 4 and zero writes across all agents
    assert proc_conflict.returncode == 4, proc_conflict.stderr
    assert "codex" in proc_conflict.stderr
    assert str(codex_conflict_cfg) in proc_conflict.stderr
    assert tree_hashes(home_conflict) == before_conflict_hashes
    assert not (home_conflict / ".gemini" / "config" / "mcp_config.json").exists()

    # 4. Also verify when agy already exists as clean/missing entry while codex conflicts -> still zero writes
    agy_existing = home_conflict / ".gemini" / "config" / "mcp_config.json"
    agy_existing.parent.mkdir(parents=True, exist_ok=True)
    agy_existing.write_text(
        json.dumps({"mcpServers": {"other": {"command": "/Users/example/bin/other"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before_existing_hashes = tree_hashes(home_conflict)

    proc_conflict_2 = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home_conflict}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_conflict,
    )
    # AC-ASSERT: ACINS_S02_4 preflight checks all agents before any write even when earlier agent is writable
    assert proc_conflict_2.returncode == 4, proc_conflict_2.stderr
    assert tree_hashes(home_conflict) == before_existing_hashes


def test_mcp_wrapper_bash32_compat_and_path_resolution(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    assert WRAPPER_LIB.is_file(), f"missing {WRAPPER_LIB}"

    syntax = run_bash(f'bash -n "{WRAPPER_LIB}"', env={"HOME": str(home)})
    assert syntax.returncode == 0, syntax.stderr
    assert not FORBIDDEN_BASH_SYNTAX_RE.search(WRAPPER_LIB.read_text(encoding="utf-8"))

    # Sourcing alone or after installer-lib.sh produces zero stdout/stderr side effects
    side_effects_alone = run_bash(
        f'set -euo pipefail; source "{WRAPPER_LIB}"',
        env={"HOME": str(home)},
    )
    assert side_effects_alone.returncode == 0, side_effects_alone.stderr
    assert side_effects_alone.stdout == ""
    assert side_effects_alone.stderr == ""

    side_effects_after = run_bash(
        f'set -euo pipefail; source "{INSTALLER_LIB}"; source "{WRAPPER_LIB}"',
        env={"HOME": str(home)},
    )
    assert side_effects_after.returncode == 0, side_effects_after.stderr
    assert side_effects_after.stdout == ""
    assert side_effects_after.stderr == ""

    proc = _run_wrapper_fn(
        f"""
ac_mcp_config_path "agy" "{home}/"
ac_mcp_config_path "claude" "{home}"
ac_mcp_config_path "codex" "{home}"
""",
        home,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        f"{home}/.gemini/config/mcp_config.json",
        f"{home}/.claude.json",
        f"{home}/.codex/config.toml",
    ]

    bad_home = _run_wrapper_fn('ac_mcp_config_path "agy" ""', home)
    assert bad_home.returncode != 0

    bad_agent = _run_wrapper_fn(f'ac_mcp_config_path "unknown_agent" "{home}"', home)
    assert bad_agent.returncode != 0


def test_mcp_wrapper_apply_and_idempotent_json_and_toml(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    claude_cfg = home / ".claude.json"
    claude_cfg.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "other-mcp": {
                        "command": "/Users/example/bin/other",
                        "args": ["--stdio"],
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        '# user comment\nmodel = "o3"\n\n[mcp_servers.other]\ncommand = "/Users/example/bin/other"\n',
        encoding="utf-8",
    )

    first_apply = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,claude,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home,
    )
    assert first_apply.returncode == 0, first_apply.stderr
    assert first_apply.stdout.splitlines() == [
        f"[OK] ac-mcp (agy): created {home}/.gemini/config/mcp_config.json",
        f"[OK] ac-mcp (claude): updated {home}/.claude.json",
        f"[OK] ac-mcp (codex): updated {home}/.codex/config.toml",
    ]

    agy_data = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    _assert_safe_mcp_entry(agy_data["mcpServers"]["agent-context"], paths)

    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "dark"
    assert claude_data["mcpServers"]["other-mcp"] == {
        "command": "/Users/example/bin/other",
        "args": ["--stdio"],
    }
    _assert_safe_mcp_entry(claude_data["mcpServers"]["agent-context"], paths)

    codex_text = codex_cfg.read_text(encoding="utf-8")
    assert "# user comment" in codex_text
    codex_data = tomllib.loads(codex_text)
    assert codex_data["model"] == "o3"
    assert codex_data["mcp_servers"]["other"] == {"command": "/Users/example/bin/other"}
    _assert_safe_mcp_entry(codex_data["mcp_servers"]["agent-context"], paths)

    after_first_hashes = tree_hashes(home)

    second_apply = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,claude,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home,
    )
    assert second_apply.returncode == 0, second_apply.stderr
    assert second_apply.stdout.splitlines() == [
        f"[OK] ac-mcp (agy): unchanged {home}/.gemini/config/mcp_config.json",
        f"[OK] ac-mcp (claude): unchanged {home}/.claude.json",
        f"[OK] ac-mcp (codex): unchanged {home}/.codex/config.toml",
    ]
    assert tree_hashes(home) == after_first_hashes


def test_mcp_wrapper_dry_run_writes_nothing(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)
    before_hashes = tree_hashes(home)
    before_dirs = _tree_dirs(home)

    proc = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,claude,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 1 0
""",
        home,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        f"[DRY-RUN] ac-mcp (agy): created {home}/.gemini/config/mcp_config.json",
        f"[DRY-RUN] ac-mcp (claude): created {home}/.claude.json",
        f"[DRY-RUN] ac-mcp (codex): created {home}/.codex/config.toml",
    ]
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs


def test_mcp_wrapper_backup_resolves_conflict_and_creates_backups(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_old = json.dumps({"mcpServers": {"agent-context": {"command": "/Users/example/old-py"}}}, indent=2) + "\n"
    agy_cfg.write_text(agy_old, encoding="utf-8")

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_old = '[mcp_servers.agent-context]\ncommand = "/Users/example/old-py"\n'
    codex_cfg.write_text(codex_old, encoding="utf-8")

    proc = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 1
""",
        home,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        f"[OK] ac-mcp (agy): updated {agy_cfg}",
        f"[OK] ac-mcp (codex): updated {codex_cfg}",
    ]

    agy_backups = list(agy_cfg.parent.glob("mcp_config.json.bak.*"))
    codex_backups = list(codex_cfg.parent.glob("config.toml.bak.*"))
    assert len(agy_backups) == 1
    assert len(codex_backups) == 1
    assert agy_backups[0].read_text(encoding="utf-8") == agy_old
    assert codex_backups[0].read_text(encoding="utf-8") == codex_old

    _assert_safe_mcp_entry(json.loads(agy_cfg.read_text(encoding="utf-8"))["mcpServers"]["agent-context"], paths)
    _assert_safe_mcp_entry(tomllib.loads(codex_cfg.read_text(encoding="utf-8"))["mcp_servers"]["agent-context"], paths)


def test_mcp_wrapper_status_agents_read_only_and_reports_invalid(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # First configure claude cleanly so it reports unchanged
    setup = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "claude" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home,
    )
    assert setup.returncode == 0, setup.stderr

    # Leave agy absent, make codex conflict
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text('[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n', encoding="utf-8")
    before_status = tree_hashes(home)

    status_ok = _run_wrapper_fn(
        f"""
ac_mcp_status_agents "agy,claude,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}"
""",
        home,
    )
    assert status_ok.returncode == 0, status_ok.stderr
    assert status_ok.stdout.splitlines() == [
        f"  agy: ac-mcp=config-absent ({home}/.gemini/config/mcp_config.json)",
        f"  claude: ac-mcp=unchanged ({home}/.claude.json)",
        f"  codex: ac-mcp=conflict ({home}/.codex/config.toml)",
    ]
    assert tree_hashes(home) == before_status

    # Corrupt agy JSON -> status prints invalid for agy, still reports claude, returns rc 3, zero writes
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text("{not valid json", encoding="utf-8")
    before_invalid = tree_hashes(home)

    status_invalid = _run_wrapper_fn(
        f"""
ac_mcp_status_agents "agy,claude" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}"
""",
        home,
    )
    assert status_invalid.returncode == 3
    assert status_invalid.stdout.splitlines() == [
        f"  agy: ac-mcp=invalid ({agy_cfg})",
        f"  claude: ac-mcp=unchanged ({home}/.claude.json)",
    ]
    assert tree_hashes(home) == before_invalid


def test_mcp_wrapper_remove_agents_preflight_dry_run_and_apply(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # Seed claude with other-mcp + agent-context, codex with other + agent-context
    claude_cfg = home / ".claude.json"
    claude_cfg.write_text(
        json.dumps({"mcpServers": {"other": {"command": "/Users/example/bin/other"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text('[mcp_servers.other]\ncommand = "/Users/example/bin/other"\n', encoding="utf-8")

    apply_proc = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "claude,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home,
    )
    assert apply_proc.returncode == 0, apply_proc.stderr

    # Dry-run remove leaves files intact
    before_dry = tree_hashes(home)
    dry_remove = _run_wrapper_fn(
        f'ac_mcp_remove_agents "agy,claude,codex" "{home}" 1 0',
        home,
    )
    assert dry_remove.returncode == 0, dry_remove.stderr
    assert dry_remove.stdout.splitlines() == [
        f"[DRY-RUN] ac-mcp-remove (agy): absent {home}/.gemini/config/mcp_config.json",
        f"[DRY-RUN] ac-mcp-remove (claude): removed {claude_cfg}",
        f"[DRY-RUN] ac-mcp-remove (codex): removed {codex_cfg}",
    ]
    assert tree_hashes(home) == before_dry

    # Corrupt agy JSON blocks remove across ALL agents with rc 3 and zero writes
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text("{corrupt", encoding="utf-8")
    before_corrupt = tree_hashes(home)
    corrupt_remove = _run_wrapper_fn(
        f'ac_mcp_remove_agents "claude,agy" "{home}" 0 0',
        home,
    )
    assert corrupt_remove.returncode == 3
    assert tree_hashes(home) == before_corrupt

    # Remove corrupt agy file, then real remove with backup=1 succeeds and preserves other servers
    agy_cfg.unlink()
    real_remove = _run_wrapper_fn(
        f'ac_mcp_remove_agents "agy,claude,codex" "{home}" 0 1',
        home,
    )
    assert real_remove.returncode == 0, real_remove.stderr
    assert real_remove.stdout.splitlines() == [
        f"[OK] ac-mcp-remove (agy): absent {agy_cfg}",
        f"[OK] ac-mcp-remove (claude): removed {claude_cfg}",
        f"[OK] ac-mcp-remove (codex): removed {codex_cfg}",
    ]

    claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert "agent-context" not in claude_after["mcpServers"]
    assert claude_after["mcpServers"]["other"] == {"command": "/Users/example/bin/other"}

    codex_after = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert "agent-context" not in codex_after["mcp_servers"]
    assert codex_after["mcp_servers"]["other"] == {"command": "/Users/example/bin/other"}
    assert len(list(claude_cfg.parent.glob(".claude.json.bak.*"))) == 1
    assert len(list(codex_cfg.parent.glob("config.toml.bak.*"))) == 1


def test_mcp_wrapper_custom_adapter_via_ac_agents_dir(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)
    agents_dir = tmp_path / "custom-agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    custom_adapter = agents_dir / "windsurf.sh"
    custom_adapter.write_text(
        """
agent_windsurf_label() { printf 'Windsurf\\n'; }
agent_windsurf_cli_bin() { printf 'windsurf\\n'; }
agent_windsurf_mcp_config_relpath() { printf '.codeium/windsurf/mcp_config.json\\n'; }
agent_windsurf_mcp_config_format() { printf 'json\\n'; }
agent_windsurf_hooks_support() { printf 'no\\n'; }
agent_windsurf_source_kinds() { printf '\\n'; }
""",
        encoding="utf-8",
    )

    env = {"AC_AGENTS_DIR": str(agents_dir)}
    apply_proc = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "windsurf" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
ac_mcp_status_agents "windsurf" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}"
""",
        home,
        extra_env=env,
    )
    assert apply_proc.returncode == 0, apply_proc.stderr
    expected_cfg = home / ".codeium" / "windsurf" / "mcp_config.json"
    assert apply_proc.stdout.splitlines() == [
        f"[OK] ac-mcp (windsurf): created {expected_cfg}",
        f"  windsurf: ac-mcp=unchanged ({expected_cfg})",
    ]
    _assert_safe_mcp_entry(
        json.loads(expected_cfg.read_text(encoding="utf-8"))["mcpServers"]["agent-context"],
        paths,
    )


def test_mcp_wrapper_invalid_or_empty_agents_csv_returns_2(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)
    before = tree_hashes(home)

    for bad_csv in ("", "agy,,codex", "nonexistent"):
        for call in (
            f'ac_mcp_status_agents "{bad_csv}" "{home}" "{paths["ac_root"]}" "{paths["ac_python"]}" "{paths["ac_config_dir"]}" "{paths["ac_local_config"]}"',
            f'ac_mcp_preflight_agents "{bad_csv}" "{home}" "{paths["ac_root"]}" "{paths["ac_python"]}" "{paths["ac_config_dir"]}" "{paths["ac_local_config"]}" 0',
            f'ac_mcp_apply_agents "{bad_csv}" "{home}" "{paths["ac_root"]}" "{paths["ac_python"]}" "{paths["ac_config_dir"]}" "{paths["ac_local_config"]}" 0 0',
            f'ac_mcp_remove_agents "{bad_csv}" "{home}" 0 0',
        ):
            proc = _run_wrapper_fn(call, home)
            assert proc.returncode == 2, f"expected rc=2 for csv={bad_csv!r}, got {proc.returncode}: {proc.stderr}"
    assert tree_hashes(home) == before


def test_multi_agent_apply_preflights_non_directory_ancestor_zero_writes(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # Create <home>/.codex as a regular file so codex's ancestor is not a directory.
    codex_blocker = home / ".codex"
    codex_blocker.write_text("not a directory\n", encoding="utf-8")
    before_hashes = tree_hashes(home)
    before_dirs = _tree_dirs(home)

    proc_apply = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home,
    )
    assert proc_apply.returncode == 3, proc_apply.stderr
    assert str(codex_blocker) in proc_apply.stderr
    assert not (home / ".gemini" / "config" / "mcp_config.json").exists()
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs

    # Dry-run also rejects non-directory ancestor in preflight with rc 3 and zero writes/dirs.
    proc_dry = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 1 0
""",
        home,
    )
    assert proc_dry.returncode == 3, proc_dry.stderr
    assert tree_hashes(home) == before_hashes
    assert _tree_dirs(home) == before_dirs

    # Remove preflight also rejects non-directory ancestor before modifying earlier writable agent.
    home_rm = make_isolated_home(tmp_path, "home-rm-blocker")
    agy_cfg = home_rm / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-context": {
                        "command": paths["ac_python"],
                        "args": [
                            "-B",
                            "-m",
                            "agent_context.cli",
                            "mcp",
                            "--config-dir",
                            paths["ac_config_dir"],
                            "--local-config",
                            paths["ac_local_config"],
                        ],
                        "env": {"PYTHONPATH": paths["pythonpath"]},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (home_rm / ".codex").write_text("blocker\n", encoding="utf-8")
    before_rm_hashes = tree_hashes(home_rm)
    before_rm_dirs = _tree_dirs(home_rm)

    proc_rm = _run_wrapper_fn(f'ac_mcp_remove_agents "agy,codex" "{home_rm}" 0 0', home_rm)
    assert proc_rm.returncode == 3, proc_rm.stderr
    assert tree_hashes(home_rm) == before_rm_hashes
    assert _tree_dirs(home_rm) == before_rm_dirs

    # Non-writable parent directory fails closed during apply (dry_run=0) with zero writes,
    # while dry_run=1 still succeeds without creating files or directories.
    home_ro = make_isolated_home(tmp_path, "home-readonly")
    ro_parent = home_ro / ".codex"
    ro_parent.mkdir(parents=True, exist_ok=True)
    before_ro_hashes = tree_hashes(home_ro)
    before_ro_dirs = _tree_dirs(home_ro)
    ro_parent.chmod(0o555)
    try:
        proc_ro_apply = _run_wrapper_fn(
            f"""
ac_mcp_apply_agents "agy,codex" "{home_ro}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
            home_ro,
        )
        assert proc_ro_apply.returncode == 3, proc_ro_apply.stderr
        assert not (home_ro / ".gemini" / "config" / "mcp_config.json").exists()
        assert tree_hashes(home_ro) == before_ro_hashes
        assert _tree_dirs(home_ro) == before_ro_dirs

        proc_ro_dry = _run_wrapper_fn(
            f"""
ac_mcp_apply_agents "agy,codex" "{home_ro}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 1 0
""",
            home_ro,
        )
        assert proc_ro_dry.returncode == 0, proc_ro_dry.stderr
        assert tree_hashes(home_ro) == before_ro_hashes
        assert _tree_dirs(home_ro) == before_ro_dirs
    finally:
        ro_parent.chmod(0o755)


def test_multi_agent_apply_preflights_dangling_symlink_into_readonly_dir_zero_writes(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    ro_dir = tmp_path / "ro_dir"
    ro_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "config.toml").symlink_to(ro_dir / "config.toml")

    before_hashes = tree_hashes(home)
    before_dirs = _tree_dirs(home)

    ro_dir.chmod(0o555)
    try:
        proc = _run_wrapper_fn(
            f"""
ac_mcp_apply_agents "agy,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
            home,
        )
        assert proc.returncode == 3, proc.stderr
        assert not (home / ".gemini" / "config" / "mcp_config.json").exists()
        assert tree_hashes(home) == before_hashes
        assert _tree_dirs(home) == before_dirs

        # Dry-run still succeeds without touching files or directories.
        proc_dry = _run_wrapper_fn(
            f"""
ac_mcp_apply_agents "agy,codex" "{home}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 1 0
""",
            home,
        )
        assert proc_dry.returncode == 0, proc_dry.stderr
        assert tree_hashes(home) == before_hashes
        assert _tree_dirs(home) == before_dirs
    finally:
        ro_dir.chmod(0o755)

    # Dangling symlink pointing under a non-directory ancestor also fails preflight with rc 3.
    home_file_target = make_isolated_home(tmp_path, "home-symlink-nondir")
    (home_file_target / ".codex").mkdir(parents=True, exist_ok=True)
    blocker_file = tmp_path / "regular-blocker"
    blocker_file.write_text("not a dir\n", encoding="utf-8")
    (home_file_target / ".codex" / "config.toml").symlink_to(blocker_file / "sub" / "config.toml")
    before_nondir_hashes = tree_hashes(home_file_target)
    before_nondir_dirs = _tree_dirs(home_file_target)

    proc_nondir = _run_wrapper_fn(
        f"""
ac_mcp_apply_agents "agy,codex" "{home_file_target}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_file_target,
    )
    assert proc_nondir.returncode == 3, proc_nondir.stderr
    assert not (home_file_target / ".gemini" / "config" / "mcp_config.json").exists()
    assert tree_hashes(home_file_target) == before_nondir_hashes
    assert _tree_dirs(home_file_target) == before_nondir_dirs

    # Remove also checks resolved target writability when the symlinked target exists.
    home_rm_ro = make_isolated_home(tmp_path, "home-rm-symlink-ro")
    (home_rm_ro / ".codex").mkdir(parents=True, exist_ok=True)
    ro_rm_dir = tmp_path / "ro_rm_dir"
    ro_rm_dir.mkdir(parents=True, exist_ok=True)
    ro_rm_target = ro_rm_dir / "config.toml"
    ro_rm_target.write_text('[mcp_servers.agent-context]\ncommand = "/Users/example/old"\n', encoding="utf-8")
    (home_rm_ro / ".codex" / "config.toml").symlink_to(ro_rm_target)
    agy_rm_cfg = home_rm_ro / ".gemini" / "config" / "mcp_config.json"
    agy_rm_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_rm_cfg.write_text(
        json.dumps({"mcpServers": {"agent-context": {"command": "/Users/example/old"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before_rm_ro_hashes = tree_hashes(home_rm_ro)
    before_rm_ro_dirs = _tree_dirs(home_rm_ro)

    ro_rm_dir.chmod(0o555)
    try:
        proc_rm_ro = _run_wrapper_fn(f'ac_mcp_remove_agents "agy,codex" "{home_rm_ro}" 0 0', home_rm_ro)
        assert proc_rm_ro.returncode == 3, proc_rm_ro.stderr
        assert tree_hashes(home_rm_ro) == before_rm_ro_hashes
        assert _tree_dirs(home_rm_ro) == before_rm_ro_dirs
    finally:
        ro_rm_dir.chmod(0o755)


def _codex_midloop_failure_hook(counter_file: Path) -> str:
    return f"""
ac_agent_mcp_config_format() {{
    if [ "${{1:-}}" = "codex" ]; then
        local c=0
        if [ -f "{counter_file}" ]; then
            c=$(cat "{counter_file}")
        fi
        c=$((c + 1))
        printf '%s\\n' "$c" > "{counter_file}"
        if [ "$c" -ge 2 ]; then
            printf 'invalid-format\\n'
            return 0
        fi
    fi
    _ac_agent_call "${{1:-}}" "mcp_config_format"
}}
"""


def test_multi_agent_apply_rolls_back_earlier_agent_if_later_write_fails(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)
    isolated_tmp = tmp_path / "wrapper-tmpdir"
    isolated_tmp.mkdir(parents=True, exist_ok=True)

    # 1. Newly created files & parent directories for agy are rolled back when codex fails mid-loop.
    home_create = make_isolated_home(tmp_path, "home-rb-create")
    before_create_hashes = tree_hashes(home_create)
    before_create_dirs = _tree_dirs(home_create)

    proc_create = _run_wrapper_fn(
        _codex_midloop_failure_hook(tmp_path / "codex_apply_calls_1")
        + f"""
ac_mcp_apply_agents "agy,codex" "{home_create}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 0
""",
        home_create,
        extra_env={"TMPDIR": str(isolated_tmp)},
    )
    assert proc_create.returncode == 2, proc_create.stderr
    assert not (home_create / ".gemini").exists()
    assert tree_hashes(home_create) == before_create_hashes
    assert _tree_dirs(home_create) == before_create_dirs
    assert list(isolated_tmp.iterdir()) == []

    # 2. Existing agy file updated with backup=1 is restored and newly created .bak.* is removed,
    # while pre-existing .bak.keep is preserved.
    home_update = make_isolated_home(tmp_path, "home-rb-update")
    agy_cfg = home_update / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_old = json.dumps({"mcpServers": {"agent-context": {"command": "/Users/example/old-py"}}}, indent=2) + "\n"
    agy_cfg.write_text(agy_old, encoding="utf-8")
    agy_cfg.chmod(0o640)
    keep_bak = agy_cfg.parent / "mcp_config.json.bak.keep"
    keep_bak.write_text("keep-me\n", encoding="utf-8")

    before_update_hashes = tree_hashes(home_update)
    before_update_dirs = _tree_dirs(home_update)

    proc_update = _run_wrapper_fn(
        _codex_midloop_failure_hook(tmp_path / "codex_apply_calls_2")
        + f"""
ac_mcp_apply_agents "agy,codex" "{home_update}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 1
""",
        home_update,
        extra_env={"TMPDIR": str(isolated_tmp)},
    )
    assert proc_update.returncode == 2, proc_update.stderr
    assert agy_cfg.read_text(encoding="utf-8") == agy_old
    assert (agy_cfg.stat().st_mode & 0o777) == 0o640
    assert list(agy_cfg.parent.glob("mcp_config.json.bak.*")) == [keep_bak]
    assert tree_hashes(home_update) == before_update_hashes
    assert _tree_dirs(home_update) == before_update_dirs
    assert list(isolated_tmp.iterdir()) == []

    # 3. ac_mcp_remove_agents with backup=1 also rolls back agy and its new backup if codex fails mid-loop.
    proc_remove = _run_wrapper_fn(
        _codex_midloop_failure_hook(tmp_path / "codex_remove_calls_3")
        + f"""
ac_mcp_remove_agents "agy,codex" "{home_update}" 0 1
""",
        home_update,
        extra_env={"TMPDIR": str(isolated_tmp)},
    )
    assert proc_remove.returncode == 2, proc_remove.stderr
    assert agy_cfg.read_text(encoding="utf-8") == agy_old
    assert list(agy_cfg.parent.glob("mcp_config.json.bak.*")) == [keep_bak]
    assert tree_hashes(home_update) == before_update_hashes
    assert _tree_dirs(home_update) == before_update_dirs
    assert list(isolated_tmp.iterdir()) == []


def test_rollback_failure_preserves_snapshot_and_backup(tmp_path: Path) -> None:
    paths = _fake_runtime_paths(tmp_path)

    # (a) Direct _ac_mcp_restore_snapshot & _ac_mcp_finish_rollback failure when target dir is 0555.
    home_a = make_isolated_home(tmp_path, "home-rb-fail-direct")
    agy_cfg = home_a / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_old = json.dumps({"mcpServers": {"agent-context": {"command": "/Users/example/old-agy"}}}, indent=2) + "\n"
    agy_cfg.write_text(agy_old, encoding="utf-8")
    keep_bak = agy_cfg.parent / "mcp_config.json.bak.keep"
    keep_bak.write_text("keep-me\n", encoding="utf-8")

    codex_cfg = home_a / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_old = '[mcp_servers.other]\ncommand = "/Users/example/other"\n'
    codex_cfg.write_text(codex_old, encoding="utf-8")

    isolated_tmp_a = tmp_path / "rb-tmp-a"
    isolated_tmp_a.mkdir(parents=True, exist_ok=True)
    prep_proc = _run_wrapper_fn(
        f'_ac_mcp_prepare_snapshots "$(ac_python_bin)" "{home_a}" agy codex',
        home_a,
        extra_env={"TMPDIR": str(isolated_tmp_a)},
    )
    assert prep_proc.returncode == 0, prep_proc.stderr
    rb_dir = Path(prep_proc.stdout.strip())
    assert rb_dir.is_dir()

    # Simulate partial mutation + newly created backup before rollback runs.
    agy_new = json.dumps({"mcpServers": {"agent-context": {"command": "/Users/example/new-agy"}}}, indent=2) + "\n"
    agy_cfg.write_text(agy_new, encoding="utf-8")
    new_bak = agy_cfg.parent / "mcp_config.json.bak.20261213-000000"
    new_bak.write_text(agy_old, encoding="utf-8")
    codex_cfg.write_text(codex_old + '[mcp_servers.agent-context]\ncommand = "/Users/example/new-codex"\n', encoding="utf-8")

    agy_cfg.parent.chmod(0o555)
    try:
        snap_proc = _run_wrapper_fn(
            f'_ac_mcp_restore_snapshot "{rb_dir}/0"',
            home_a,
            extra_env={"TMPDIR": str(isolated_tmp_a)},
        )
        assert snap_proc.returncode != 0
        assert str(agy_cfg.resolve()) in snap_proc.stderr
        assert new_bak.exists()
        assert new_bak.read_text(encoding="utf-8") == agy_old
        assert keep_bak.exists()

        finish_proc = _run_wrapper_fn(
            f'_ac_mcp_finish_rollback "{rb_dir}" 1',
            home_a,
            extra_env={"TMPDIR": str(isolated_tmp_a)},
        )
        assert finish_proc.returncode != 0
        assert "preserved rescue snapshots" in finish_proc.stderr
        assert str(rb_dir) in finish_proc.stderr
        assert rb_dir.is_dir()
        assert (rb_dir / "0" / "file").read_text(encoding="utf-8") == agy_old
        assert new_bak.exists()
        assert new_bak.read_text(encoding="utf-8") == agy_old
        assert keep_bak.exists()
        # Remaining writable agent snapshot (codex) must still be rolled back.
        assert codex_cfg.read_text(encoding="utf-8") == codex_old
    finally:
        agy_cfg.parent.chmod(0o755)
        shutil.rmtree(isolated_tmp_a, ignore_errors=True)

    # (b) End-to-end ac_mcp_apply_agents rollback failure preserves snapshot dir and newly created .bak.*.
    home_b = make_isolated_home(tmp_path, "home-rb-fail-e2e")
    agy_cfg_b = home_b / ".gemini" / "config" / "mcp_config.json"
    agy_cfg_b.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg_b.write_text(agy_old, encoding="utf-8")

    isolated_tmp_b = tmp_path / "rb-tmp-b"
    isolated_tmp_b.mkdir(parents=True, exist_ok=True)
    counter_file = tmp_path / "codex_rb_fail_calls"
    hook = f"""
ac_agent_mcp_config_format() {{
    if [ "${{1:-}}" = "codex" ]; then
        local c=0
        if [ -f "{counter_file}" ]; then
            c=$(cat "{counter_file}")
        fi
        c=$((c + 1))
        printf '%s\\n' "$c" > "{counter_file}"
        if [ "$c" -ge 2 ]; then
            chmod 0555 "{agy_cfg_b.parent}"
            printf 'invalid-format\\n'
            return 0
        fi
    fi
    _ac_agent_call "${{1:-}}" "mcp_config_format"
}}
"""
    try:
        proc_e2e = _run_wrapper_fn(
            hook
            + f"""
ac_mcp_apply_agents "agy,codex" "{home_b}" "{paths['ac_root']}" "{paths['ac_python']}" "{paths['ac_config_dir']}" "{paths['ac_local_config']}" 0 1
""",
            home_b,
            extra_env={"TMPDIR": str(isolated_tmp_b)},
        )
        assert proc_e2e.returncode == 2, proc_e2e.stderr
        assert "preserved rescue snapshots" in proc_e2e.stderr
        assert "rollback failed" in proc_e2e.stderr

        baks = list(agy_cfg_b.parent.glob("mcp_config.json.bak.*"))
        assert len(baks) == 1
        assert baks[0].read_text(encoding="utf-8") == agy_old

        preserved_dirs = list(isolated_tmp_b.glob("ac-mcp-rollback.*"))
        assert len(preserved_dirs) == 1
        assert str(preserved_dirs[0]) in proc_e2e.stderr
        assert (preserved_dirs[0] / "0" / "file").read_text(encoding="utf-8") == agy_old
    finally:
        agy_cfg_b.parent.chmod(0o755)
        shutil.rmtree(isolated_tmp_b, ignore_errors=True)
