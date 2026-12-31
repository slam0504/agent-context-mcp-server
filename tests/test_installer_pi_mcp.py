"""BDD tests for M5: pi adapter and ~/.pi/agent/mcp.json registration/detection/removal/status."""
from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    run_bash,
    tree_hashes,
)

INSTALLER_LIB: Path = REPO_ROOT / "lib" / "installer-lib.sh"
MCP_WRAPPER_LIB: Path = REPO_ROOT / "lib" / "ac-mcp-config.sh"
CLI_LIB: Path = REPO_ROOT / "lib" / "installer-cli.sh"
INSTALL_SH: Path = REPO_ROOT / "install.sh"
UNINSTALL_SH: Path = REPO_ROOT / "uninstall.sh"
PI_ADAPTER: Path = REPO_ROOT / "agents.d" / "pi.sh"

FORBIDDEN_BASH_SYNTAX_RE = re.compile(
    r"declare\s+-A|\bmapfile\b|\breadarray\b|\$\{[A-Za-z_][A-Za-z0-9_]*,,\}|&>>|\[\[\s+-v\b"
)
FORBIDDEN_MCP_TOKENS: tuple[str, ...] = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


def _fake_runtime_paths(tmp_path: Path) -> dict[str, str]:
    ac_root = tmp_path / "ac-repo"
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    ac_python = venv_bin / "python"
    if not ac_python.exists():
        ac_python.symlink_to(sys.executable)
    ac_config_dir = ac_root / "config"
    ac_local_config = tmp_path / "xdg" / "agent-context" / "sources.local.yaml"
    return {
        "ac_root": str(ac_root),
        "ac_python": str(ac_python),
        "ac_config_dir": str(ac_config_dir),
        "ac_local_config": str(ac_local_config),
        "pythonpath": f"{ac_root}/src",
    }


def _assert_safe_pi_mcp_entry(entry: dict[str, object], paths: dict[str, str]) -> None:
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


# @bdd-scenario: 載入 pi adapter 並驗證其契約欄位、MCP 路徑與 Bash 3.2 相容性
def test_pi_adapter_contract_and_bash32_compat(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    assert PI_ADAPTER.is_file(), f"missing {PI_ADAPTER}"

    syntax = run_bash(f'bash -n {shlex.quote(str(PI_ADAPTER))}', env={"HOME": str(home)})
    assert syntax.returncode == 0, syntax.stderr
    assert not FORBIDDEN_BASH_SYNTAX_RE.search(PI_ADAPTER.read_text(encoding="utf-8"))

    side_effects = run_bash(
        f'set -euo pipefail; source {shlex.quote(str(PI_ADAPTER))}',
        env={"HOME": str(home)},
    )
    assert side_effects.returncode == 0, side_effects.stderr
    assert side_effects.stdout == ""
    assert side_effects.stderr == ""

    proc = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(INSTALLER_LIB))}
source {shlex.quote(str(MCP_WRAPPER_LIB))}
ac_load_agent pi
printf 'LABEL:%s\\n' "$(ac_agent_label pi)"
printf 'BIN:%s\\n' "$(ac_agent_cli_bin pi)"
printf 'REL:%s\\n' "$(ac_agent_mcp_config_relpath pi)"
printf 'FMT:%s\\n' "$(ac_agent_mcp_config_format pi)"
printf 'HOOKS:%s\\n' "$(ac_agent_hooks_support pi)"
printf 'SOURCES:%s\\n' "$(ac_agent_source_kinds pi)"
printf 'NORM:%s\\n' "$(ac_normalize_agents_csv ' pi , agy , pi ')"
printf 'CFG:%s\\n' "$(ac_mcp_config_path pi {shlex.quote(str(home))})"
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    assert proc.stdout.splitlines() == [
        "LABEL:Pi",
        "BIN:pi",
        "REL:.pi/agent/mcp.json",
        "FMT:json",
        "HOOKS:yes",
        "SOURCES:",
        "NORM:pi,agy",
        f"CFG:{home}/.pi/agent/mcp.json",
    ]


# @bdd-scenario: 在假 HOME 註冊 ~/.pi/agent/mcp.json 並保留使用者既有 server
def test_pi_mcp_register_preserves_existing_servers(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    pi_cfg = home / ".pi" / "agent" / "mcp.json"
    pi_cfg.parent.mkdir(parents=True, exist_ok=True)
    pi_cfg.write_text(
        json.dumps(
            {
                "otherTopLevel": {"enabled": True},
                "mcpServers": {
                    "user-custom-server": {
                        "command": "/usr/local/bin/custom-mcp",
                        "args": ["--stdio"],
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    proc = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(MCP_WRAPPER_LIB))}
ac_mcp_apply_agents "pi" \\
  {shlex.quote(str(home))} \\
  {shlex.quote(paths["ac_root"])} \\
  {shlex.quote(paths["ac_python"])} \\
  {shlex.quote(paths["ac_config_dir"])} \\
  {shlex.quote(paths["ac_local_config"])} \\
  0 0
""",
        env={"HOME": str(home)},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [f"[OK] ac-mcp (pi): updated {pi_cfg}"]

    data = json.loads(pi_cfg.read_text(encoding="utf-8"))
    assert data["otherTopLevel"] == {"enabled": True}
    assert data["mcpServers"]["user-custom-server"] == {
        "command": "/usr/local/bin/custom-mcp",
        "args": ["--stdio"],
    }
    _assert_safe_pi_mcp_entry(data["mcpServers"]["agent-context"], paths)


# @bdd-scenario: 重覆執行 pi MCP 註冊具備冪等性且不會改寫檔案
def test_pi_mcp_register_is_idempotent(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"

    install_cmd = (
        f'{shlex.quote(str(INSTALL_SH))} '
        f'--non-interactive --agents pi --with-hooks '
        f'--home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} '
        f'--local-config {shlex.quote(str(local_cfg))} '
        f'--skip-venv --skip-rebuild'
    )
    first = run_bash(install_cmd, env={"HOME": str(home)})
    assert first.returncode == 0, f"stdout={first.stdout}\nstderr={first.stderr}"

    pi_cfg = home / ".pi" / "agent" / "mcp.json"
    assert pi_cfg.is_file()
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"
    assert pi_ext.is_file()
    assert pi_ext.read_text(encoding="utf-8").startswith("// managed-by: agent-context\n")

    pi_data = json.loads(pi_cfg.read_text(encoding="utf-8"))
    expected_paths = {
        "ac_root": str(REPO_ROOT),
        "ac_python": paths["ac_python"],
        "ac_config_dir": str(REPO_ROOT / "config"),
        "ac_local_config": str(local_cfg),
        "pythonpath": f"{REPO_ROOT}/src",
    }
    _assert_safe_pi_mcp_entry(pi_data["mcpServers"]["agent-context"], expected_paths)

    hashes_after_first = tree_hashes(home)

    second = run_bash(install_cmd, env={"HOME": str(home)})
    assert second.returncode == 0, f"stdout={second.stdout}\nstderr={second.stderr}"
    assert f"[OK] ac-mcp (pi): unchanged {pi_cfg}" in second.stdout
    assert tree_hashes(home) == hashes_after_first
    assert list(home.rglob("*.bak.*")) == []


# @bdd-scenario: 從 ~/.pi/agent/mcp.json 探測既有 agent-context 設定
def test_pi_mcp_detection_from_installer_cli(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    # Seed ONLY ~/.pi/agent/mcp.json (no claude/codex/agy configs, no roles.conf)
    setup = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(MCP_WRAPPER_LIB))}
ac_mcp_apply_agents "pi" \\
  {shlex.quote(str(home))} \\
  {shlex.quote(paths["ac_root"])} \\
  {shlex.quote(paths["ac_python"])} \\
  {shlex.quote(paths["ac_config_dir"])} \\
  {shlex.quote(paths["ac_local_config"])} \\
  0 0
""",
        env={"HOME": str(home)},
    )
    assert setup.returncode == 0, setup.stderr

    before_hashes = tree_hashes(home)
    detect = run_bash(
        f"""
set -euo pipefail
source {shlex.quote(str(CLI_LIB))}
ac_cli_detect_from_mcp {shlex.quote(str(home))}
""",
        env={"HOME": str(home)},
    )
    assert detect.returncode == 0, detect.stderr
    assert detect.stdout.splitlines() == [
        f"ac_root={paths['ac_root']}",
        f"ac_python={paths['ac_python']}",
        f"ac_config_dir={paths['ac_config_dir']}",
        f"ac_local_config={paths['ac_local_config']}",
    ]
    assert tree_hashes(home) == before_hashes


# @bdd-scenario: 移除 pi MCP 設定時只刪除 agent-context 條目並保留既有 server
def test_pi_mcp_remove_deletes_only_agent_context_entry(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)

    pi_cfg = home / ".pi" / "agent" / "mcp.json"
    pi_cfg.parent.mkdir(parents=True, exist_ok=True)
    pi_cfg.write_text(
        json.dumps(
            {
                "keepMeta": "yes",
                "mcpServers": {
                    "user-keep": {"command": "/usr/local/bin/keep", "args": []},
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    install_proc = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --no-hooks '
        f'--home {shlex.quote(str(home))} --python {shlex.quote(paths["ac_python"])} '
        f'--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild',
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert install_proc.returncode == 0, install_proc.stderr

    # Dry-run uninstall makes zero writes
    before_dry = tree_hashes(home)
    dry_rm = run_bash(
        f'{shlex.quote(str(UNINSTALL_SH))} --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert dry_rm.returncode == 0, dry_rm.stderr
    assert tree_hashes(home) == before_dry

    # Real uninstall removes only agent-context
    real_rm = run_bash(
        f'{shlex.quote(str(UNINSTALL_SH))} --yes --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert real_rm.returncode == 0, real_rm.stderr
    assert f"[OK] mcp (pi): removed ({pi_cfg})" in real_rm.stdout

    after_data = json.loads(pi_cfg.read_text(encoding="utf-8"))
    assert after_data["keepMeta"] == "yes"
    assert "agent-context" not in after_data["mcpServers"]
    assert after_data["mcpServers"]["user-keep"] == {"command": "/usr/local/bin/keep", "args": []}

    # Re-running remove is idempotent
    after_rm_hashes = tree_hashes(home)
    second_rm = run_bash(
        f'{shlex.quote(str(UNINSTALL_SH))} --yes --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert second_rm.returncode == 0, second_rm.stderr
    assert tree_hashes(home) == after_rm_hashes


# @bdd-scenario: --status 唯讀顯示 pi 在 absent、unchanged、conflict、invalid 的狀態
def test_pi_status_readonly_reports_all_states(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    paths = _fake_runtime_paths(tmp_path)
    pi_cfg = home / ".pi" / "agent" / "mcp.json"
    clean_env = {"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}

    # 1. Absent state (also via default --status without --agents)
    before_absent = tree_hashes(home)
    status_absent = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --status --home {shlex.quote(str(home))} --python {shlex.quote(paths["ac_python"])}',
        env=clean_env,
    )
    assert status_absent.returncode == 0, status_absent.stderr
    assert f"pi: ac-mcp=config-absent ({pi_cfg})" in status_absent.stdout
    assert tree_hashes(home) == before_absent

    # 2. Installed -> unchanged
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    install_proc = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --no-hooks '
        f'--home {shlex.quote(str(home))} --python {shlex.quote(paths["ac_python"])} '
        f'--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild',
        env=clean_env,
    )
    assert install_proc.returncode == 0, install_proc.stderr

    before_unchanged = tree_hashes(home)
    status_unchanged = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --status --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env=clean_env,
    )
    assert status_unchanged.returncode == 0, status_unchanged.stderr
    assert f"pi: ac-mcp=unchanged ({pi_cfg})" in status_unchanged.stdout
    assert tree_hashes(home) == before_unchanged

    # 3. Conflict
    pi_cfg.write_text(
        json.dumps({"mcpServers": {"agent-context": {"command": "/usr/local/bin/other-py"}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before_conflict = tree_hashes(home)
    status_conflict = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --status --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env=clean_env,
    )
    assert status_conflict.returncode == 0, status_conflict.stderr
    assert f"pi: ac-mcp=conflict ({pi_cfg})" in status_conflict.stdout
    assert tree_hashes(home) == before_conflict

    # 4. Corrupt JSON -> invalid + exit 3 + zero writes
    pi_cfg.write_text("{corrupt pi json", encoding="utf-8")
    before_invalid = tree_hashes(home)
    status_invalid = run_bash(
        f'{shlex.quote(str(INSTALL_SH))} --status --agents pi --home {shlex.quote(str(home))} '
        f'--python {shlex.quote(paths["ac_python"])} --local-config {shlex.quote(str(local_cfg))}',
        env=clean_env,
    )
    assert status_invalid.returncode == 3
    assert f"pi: ac-mcp=invalid ({pi_cfg})" in status_invalid.stdout
    assert tree_hashes(home) == before_invalid
