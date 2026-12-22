"""Tests for M4: interactive cross-tool linking, roles.conf sync, and strict MCP conflict checks."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.installer_support import BASH_BIN, REPO_ROOT, run_bash, tree_hashes

INSTALL_SH = REPO_ROOT / "install.sh"
CLI_LIB = REPO_ROOT / "lib" / "installer-cli.sh"
MCP_PY = REPO_ROOT / "lib" / "ac_mcp_config.py"
SCRATCH_BASE = REPO_ROOT / ".scratch" / "test-installer-link"

FORBIDDEN_BASH_SYNTAX_RE = re.compile(r"declare\s+-A|\bmapfile\b|\breadarray\b|\$\{[A-Za-z_][A-Za-z0-9_]*,,\}")


def _load_mcp_mod():
    spec = importlib.util.spec_from_file_location("ac_mcp_config_m4", MCP_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def isolated_env(request: pytest.FixtureRequest):
    """Create an isolated HOME under ./.scratch/test-installer-link/<test_name>/ (never /tmp)."""
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.name)
    root = SCRATCH_BASE / safe_name
    if root.exists():
        shutil.rmtree(root)
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    try:
        yield root, home
    finally:
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
        if SCRATCH_BASE.exists() and not any(SCRATCH_BASE.iterdir()):
            SCRATCH_BASE.rmdir()
        scratch_parent = REPO_ROOT / ".scratch"
        if scratch_parent.exists() and not any(scratch_parent.iterdir()):
            scratch_parent.rmdir()


def _make_fake_venv_python(venv_dir: Path) -> Path:
    """Create a symlink in <venv_dir>/bin/python pointing to the current Python 3.13+ interpreter."""
    bin_dir = venv_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    py_link = bin_dir / "python"
    if py_link.exists() or py_link.is_symlink():
        py_link.unlink()
    py_link.symlink_to(sys.executable)
    return py_link


def _run_with_pty(cmd: list[str], env: dict[str, str], inputs: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    """Run a command inside a real PTY using macOS `script` so `[ -t 0 ]` is true."""
    joined_cmd = " ".join(shlex.quote(c) for c in cmd)
    script_bin = shutil.which("script") or "/usr/bin/script"
    # macOS script syntax: script -q /dev/null <command> [args...]
    full_cmd = [script_bin, "-q", "/dev/null", BASH_BIN, "-c", joined_cmd]
    proc = subprocess.Popen(
        full_cmd,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None
    # Wait briefly for script to allocate PTY and launch bash before sending lines,
    # keeping stdin open until all answers are fed so macOS `script` does not send premature ^D.
    time.sleep(0.35)
    for line in inputs:
        if proc.poll() is not None:
            break
        try:
            proc.stdin.write(f"{line}\n")
            proc.stdin.flush()
        except BrokenPipeError:
            break
        time.sleep(0.2)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        raise
    return subprocess.CompletedProcess(full_cmd, proc.returncode, stdout, stderr)


def _clean_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("BASH_ENV", None)
    env.pop("ENV", None)
    env.pop("WORKFLOW_CONFIG", None)
    env.pop("AC_INSTALL_PYTHON", None)
    env["HOME"] = str(home)
    if extra:
        env.update(extra)
    return env


def test_bash32_compatibility_for_modified_scripts() -> None:
    for script in (INSTALL_SH, CLI_LIB):
        proc = run_bash(f"bash -n {shlex.quote(str(script))}")
        assert proc.returncode == 0, f"syntax error in {script}: {proc.stderr}"
        text = script.read_text(encoding="utf-8")
        assert not FORBIDDEN_BASH_SYNTAX_RE.search(text), f"Bash 4+ syntax in {script}"
    assert "<<<" not in CLI_LIB.read_text(encoding="utf-8")


def test_cli_link_flags_and_mutual_exclusion() -> None:
    ok_link = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args --link --agents claude; printf '%s\\n' \"$AC_OPT_LINK\""
    )
    assert ok_link.returncode == 0
    assert ok_link.stdout.strip() == "yes"

    ok_no_link = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args --no-link --agents claude; printf '%s\\n' \"$AC_OPT_LINK\""
    )
    assert ok_no_link.returncode == 0
    assert ok_no_link.stdout.strip() == "no"

    conflict = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args --link --no-link --agents claude"
    )
    assert conflict.returncode == 2
    assert "cannot be used together" in conflict.stderr

    bad_val = run_bash(
        f"source {shlex.quote(str(CLI_LIB))}; ac_cli_parse_args --link=yes --agents claude"
    )
    assert bad_val.returncode == 2


def test_interactive_pty_select_yes_links_and_preserves_roles_conf(isolated_env) -> None:
    root, home = isolated_env
    custom_py = _make_fake_venv_python(root / "custom-venv")
    roles_conf = home / ".config" / "workflow" / "roles.conf"
    roles_conf.parent.mkdir(parents=True, exist_ok=True)
    roles_conf.write_text(
        "# workflow roles configuration\n"
        "version=1\n"
        "role.host=codex\n"
        "rag_db_path=/Users/example/rag.sqlite\n"
        f"ac_python={custom_py}\n",
        encoding="utf-8",
    )

    cmd = [
        BASH_BIN,
        str(INSTALL_SH),
        "--home",
        str(home),
        "--skip-venv",
        "--skip-rebuild",
    ]
    # Interactive answers:
    # 1) Select agents: claude
    # 2) Enable hooks for claude: n
    # 3) 是否串接其他工具（是／否）: 是
    # 4) workflow roles.conf [default]: Enter
    # 5) ac_python [default from roles.conf]: Enter
    # 6) ac_config_dir [default]: Enter
    # 7) ac_local_config [default]: Enter
    proc = _run_with_pty(
        cmd,
        env=_clean_env(home),
        inputs=["claude", "n", "是", "", "", "", ""],
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "是否串接其他工具（是／否）" in proc.stdout

    roles_text = roles_conf.read_text(encoding="utf-8")
    assert "role.host=codex\n" in roles_text
    assert "rag_db_path=/Users/example/rag.sqlite\n" in roles_text
    assert f"ac_root={REPO_ROOT}\n" in roles_text
    assert f"ac_python={custom_py}\n" in roles_text
    assert f"ac_config_dir={REPO_ROOT / 'config'}\n" in roles_text
    assert f"ac_local_config={home / '.config' / 'agent-context' / 'sources.local.yaml'}\n" in roles_text

    claude_cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert claude_cfg["mcpServers"]["agent-context"]["command"] == str(custom_py)


def test_interactive_pty_select_no_standalone_does_not_touch_roles_conf(isolated_env) -> None:
    root, home = isolated_env
    venv_py = _make_fake_venv_python(root / "standalone-venv")
    roles_conf = home / ".config" / "workflow" / "roles.conf"

    cmd = [
        BASH_BIN,
        str(INSTALL_SH),
        "--home",
        str(home),
        "--python",
        str(venv_py),
        "--skip-venv",
        "--skip-rebuild",
    ]
    # Interactive answers:
    # 1) Select agents: claude
    # 2) Enable hooks: n
    # 3) 是否串接其他工具（是／否）: 否 (or Enter)
    proc = _run_with_pty(
        cmd,
        env=_clean_env(home),
        inputs=["claude", "n", "否"],
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "是否串接其他工具（是／否）" in proc.stdout
    assert not roles_conf.exists(), "standalone mode must not create roles.conf"
    assert (home / ".claude.json").is_file()


def test_non_interactive_and_no_tty_never_block_and_default_standalone(isolated_env) -> None:
    root, home = isolated_env
    venv_py = _make_fake_venv_python(root / "ni-venv")
    roles_conf = home / ".config" / "workflow" / "roles.conf"

    # Case 1: --non-interactive without --link
    proc1 = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--non-interactive",
            "--agents",
            "claude",
            "--no-hooks",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc1.returncode == 0, proc1.stderr
    assert not roles_conf.exists()

    # Case 2: No TTY (</dev/null) without --non-interactive and without --link
    proc2 = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--agents",
            "claude",
            "--no-hooks",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert not roles_conf.exists()

    # Case 3: No TTY with open idle pipe (subprocess.PIPE, no data/EOF) must not block
    p_open = subprocess.Popen(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--dry-run",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        p_open.wait(timeout=5.0)
        rc_open = p_open.returncode
    except subprocess.TimeoutExpired:
        p_open.kill()
        raise AssertionError("install.sh blocked on open idle stdin pipe (no TTY)")
    finally:
        if p_open.stdin:
            p_open.stdin.close()
        if p_open.stdout:
            p_open.stdout.close()
        if p_open.stderr:
            p_open.stderr.close()
    assert rc_open == 2, f"expected exit 2 (missing --agents in non-interactive), got {rc_open}"

    # Case 4: No TTY with open idle pipe + --agents claude exits 0 in standalone mode without blocking
    p_open_ok = subprocess.Popen(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--agents",
            "claude",
            "--dry-run",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        p_open_ok.wait(timeout=5.0)
        rc_open_ok = p_open_ok.returncode
    except subprocess.TimeoutExpired:
        p_open_ok.kill()
        raise AssertionError("install.sh --agents claude blocked on open idle stdin pipe (no TTY)")
    finally:
        if p_open_ok.stdin:
            p_open_ok.stdin.close()
        if p_open_ok.stdout:
            p_open_ok.stdout.close()
        if p_open_ok.stderr:
            p_open_ok.stderr.close()
    assert rc_open_ok == 0, f"expected exit 0 on open idle pipe with --agents, got {rc_open_ok}"
    assert not roles_conf.exists()


def test_bidirectional_link_idempotent_sha256_and_status_zero_conflict(isolated_env) -> None:
    root, home = isolated_env
    custom_py = _make_fake_venv_python(root / "shared-venv")
    custom_local = home / ".config" / "agent-context" / "custom.local.yaml"
    roles_conf = home / ".config" / "workflow" / "roles.conf"
    roles_conf.parent.mkdir(parents=True, exist_ok=True)
    roles_conf.write_text(
        "# workflow roles configuration\n"
        "version=1\n"
        "role.host=codex\n"
        f"ac_root={REPO_ROOT}\n"
        f"ac_python={custom_py}\n"
        f"ac_config_dir={REPO_ROOT / 'config'}\n"
        f"ac_local_config={custom_local}\n",
        encoding="utf-8",
    )

    install_cmd = [
        BASH_BIN,
        str(INSTALL_SH),
        "--non-interactive",
        "--link",
        "--agents",
        "claude,codex",
        "--no-hooks",
        "--home",
        str(home),
        "--skip-venv",
        "--skip-rebuild",
    ]
    run1 = subprocess.run(
        install_cmd,
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert run1.returncode == 0, f"run1 failed:\n{run1.stdout}\n{run1.stderr}"

    claude_cfg = home / ".claude.json"
    codex_cfg = home / ".codex" / "config.toml"
    targets = [roles_conf, claude_cfg, codex_cfg, custom_local]
    hashes_before = {p: _sha256(p) for p in targets}

    # Rerun with identical flags: SHA-256 of every target file must be identical
    run2 = subprocess.run(
        install_cmd,
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert run2.returncode == 0, f"run2 failed:\n{run2.stdout}\n{run2.stderr}"
    hashes_after = {p: _sha256(p) for p in targets}
    assert hashes_after == hashes_before
    assert not list(home.rglob("*.bak.*"))

    # --status (without --python / --local-config) must read roles.conf and report zero conflict
    before_status_tree = tree_hashes(home)
    status_proc = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--status",
            "--home",
            str(home),
            "--agents",
            "claude,codex",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert status_proc.returncode == 0, status_proc.stderr
    assert "claude: ac-mcp=unchanged" in status_proc.stdout
    assert "codex: ac-mcp=unchanged" in status_proc.stdout
    assert "=conflict" not in status_proc.stdout
    assert tree_hashes(home) == before_status_tree


def test_mcp_strict_equivalence_and_conflict_rules(isolated_env) -> None:
    root, home = isolated_env
    mod = _load_mcp_mod()

    # Two distinct venv symlinks pointing to the SAME underlying real python binary
    venv_a_py = _make_fake_venv_python(root / "venv-a")
    venv_b_py = _make_fake_venv_python(root / "venv-b")
    assert os.path.realpath(venv_a_py) == os.path.realpath(venv_b_py)
    assert str(venv_a_py) != str(venv_b_py)

    ac_root = str(REPO_ROOT)
    config_dir = str(REPO_ROOT / "config")
    local_cfg = str(home / ".config" / "agent-context" / "sources.local.yaml")

    # Write JSON and TOML configs with venv_a_py
    json_cfg = home / ".claude.json"
    toml_cfg = home / ".codex" / "config.toml"
    expected_a = mod.build_expected_entry(str(venv_a_py), ac_root, config_dir, local_cfg)
    assert mod.handle_json(str(json_cfg), "agent-context", expected_a, check=False, dry_run=False, backup=False) == "created"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_a, check=False, dry_run=False, backup=False) == "created"

    # 1) Lexical normpath equivalence on ac_python -> unchanged
    dotted_a_py = f"{venv_a_py.parent}/./python"
    expected_a_dotted = mod.build_expected_entry(dotted_a_py, f"{ac_root}/./", f"{config_dir}/", local_cfg)
    assert expected_a_dotted["command"] == str(venv_a_py)
    assert mod.handle_json(str(json_cfg), "agent-context", expected_a_dotted, check=True, dry_run=False, backup=False) == "unchanged"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_a_dotted, check=True, dry_run=False, backup=False) == "unchanged"

    # 2) Different venv symlink pointing to same real python binary -> MUST be conflict!
    expected_b = mod.build_expected_entry(str(venv_b_py), ac_root, config_dir, local_cfg)
    assert mod.handle_json(str(json_cfg), "agent-context", expected_b, check=True, dry_run=False, backup=False) == "conflict"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_b, check=True, dry_run=False, backup=False) == "conflict"

    # 3) Different --config-dir -> MUST be conflict!
    expected_diff_cfg = mod.build_expected_entry(str(venv_a_py), ac_root, str(root / "other-config"), local_cfg)
    assert mod.handle_json(str(json_cfg), "agent-context", expected_diff_cfg, check=True, dry_run=False, backup=False) == "conflict"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_diff_cfg, check=True, dry_run=False, backup=False) == "conflict"

    # 4) Different --local-config -> MUST be conflict!
    expected_diff_local = mod.build_expected_entry(str(venv_a_py), ac_root, config_dir, str(home / "other.local.yaml"))
    assert mod.handle_json(str(json_cfg), "agent-context", expected_diff_local, check=True, dry_run=False, backup=False) == "conflict"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_diff_local, check=True, dry_run=False, backup=False) == "conflict"

    # 5) Different PYTHONPATH (via different ac_root) -> MUST be conflict!
    expected_diff_root = mod.build_expected_entry(str(venv_a_py), str(root / "other-repo"), config_dir, local_cfg)
    assert mod.handle_json(str(json_cfg), "agent-context", expected_diff_root, check=True, dry_run=False, backup=False) == "conflict"
    assert mod.handle_toml(str(toml_cfg), "agent-context", expected_diff_root, check=True, dry_run=False, backup=False) == "conflict"


def test_link_preserves_existing_ac_root_from_roles_conf_and_mcp_without_pypath_conflict(isolated_env) -> None:
    root, home = isolated_env
    mod = _load_mcp_mod()

    # Subcase A: existing roles.conf + existing MCP point to another checkout (other_checkout != REPO_ROOT)
    other_checkout = root / "other-checkout"
    other_config_dir = other_checkout / "config"
    other_config_dir.mkdir(parents=True, exist_ok=True)
    other_py = _make_fake_venv_python(other_checkout / ".venv")
    other_local = home / ".config" / "agent-context" / "sources.local.yaml"

    roles_conf = home / ".config" / "workflow" / "roles.conf"
    roles_conf.parent.mkdir(parents=True, exist_ok=True)
    roles_conf.write_text(
        "# workflow roles configuration\n"
        "version=1\n"
        f"ac_root={other_checkout}\n"
        f"ac_python={other_py}\n"
        f"ac_config_dir={other_config_dir}\n"
        f"ac_local_config={other_local}\n",
        encoding="utf-8",
    )

    claude_cfg = home / ".claude.json"
    expected_other = mod.build_expected_entry(str(other_py), str(other_checkout), str(other_config_dir), str(other_local))
    assert mod.handle_json(str(claude_cfg), "agent-context", expected_other, check=False, dry_run=False, backup=False) == "created"

    run_a = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--non-interactive",
            "--link",
            "--agents",
            "claude,codex",
            "--no-hooks",
            "--home",
            str(home),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert run_a.returncode == 0, f"subcase A failed:\n{run_a.stdout}\n{run_a.stderr}"

    roles_text = roles_conf.read_text(encoding="utf-8")
    assert f"ac_root={other_checkout}\n" in roles_text
    assert f"ac_root={REPO_ROOT}\n" not in roles_text

    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert claude_data["mcpServers"]["agent-context"]["env"]["PYTHONPATH"] == str(other_checkout / "src")
    codex_text = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert str(other_checkout / "src") in codex_text

    status_a = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--status",
            "--home",
            str(home),
            "--agents",
            "claude,codex",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert status_a.returncode == 0, status_a.stderr
    assert "claude: ac-mcp=unchanged" in status_a.stdout
    assert "codex: ac-mcp=unchanged" in status_a.stdout
    assert "=conflict" not in status_a.stdout

    # Subcase B: no roles.conf yet, only existing MCP points to another checkout (m_root priority)
    home_b = root / "home-b"
    home_b.mkdir(parents=True, exist_ok=True)
    mcp_checkout = root / "mcp-checkout"
    mcp_config_dir = mcp_checkout / "config"
    mcp_config_dir.mkdir(parents=True, exist_ok=True)
    mcp_py = _make_fake_venv_python(mcp_checkout / ".venv")
    mcp_local = home_b / ".config" / "agent-context" / "sources.local.yaml"

    claude_cfg_b = home_b / ".claude.json"
    expected_mcp = mod.build_expected_entry(str(mcp_py), str(mcp_checkout), str(mcp_config_dir), str(mcp_local))
    assert mod.handle_json(str(claude_cfg_b), "agent-context", expected_mcp, check=False, dry_run=False, backup=False) == "created"

    run_b = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--non-interactive",
            "--link",
            "--agents",
            "claude",
            "--no-hooks",
            "--home",
            str(home_b),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home_b),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert run_b.returncode == 0, f"subcase B failed:\n{run_b.stdout}\n{run_b.stderr}"

    roles_conf_b = home_b / ".config" / "workflow" / "roles.conf"
    assert roles_conf_b.is_file()
    assert f"ac_root={mcp_checkout}\n" in roles_conf_b.read_text(encoding="utf-8")
    claude_data_b = json.loads(claude_cfg_b.read_text(encoding="utf-8"))
    assert claude_data_b["mcpServers"]["agent-context"]["env"]["PYTHONPATH"] == str(mcp_checkout / "src")


def test_preflight_rejects_roles_conf_overlapping_mcp_or_sources_without_corruption(isolated_env) -> None:
    root, home = isolated_env
    venv_py = _make_fake_venv_python(root / "overlap-venv")

    # Case 1: WORKFLOW_CONFIG points directly to ~/.claude.json (MCP target)
    claude_cfg = home / ".claude.json"
    orig_claude_text = json.dumps({"mcpServers": {"other": {"command": "/bin/echo"}}}, indent=2) + "\n"
    claude_cfg.write_text(orig_claude_text, encoding="utf-8")
    before_mcp_tree = tree_hashes(home)

    proc_mcp = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--non-interactive",
            "--link",
            "--agents",
            "claude",
            "--no-hooks",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home, {"WORKFLOW_CONFIG": str(claude_cfg)}),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc_mcp.returncode != 0, f"expected failure on MCP overlap, got stdout:\n{proc_mcp.stdout}"
    assert "overlapping output target paths" in proc_mcp.stderr
    assert claude_cfg.read_text(encoding="utf-8") == orig_claude_text
    assert tree_hashes(home) == before_mcp_tree

    # Case 2: WORKFLOW_CONFIG is a symlink resolving to sources.local.yaml
    sources_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    sources_cfg.parent.mkdir(parents=True, exist_ok=True)
    orig_sources_text = "version: 1\nsources: []\n"
    sources_cfg.write_text(orig_sources_text, encoding="utf-8")
    roles_symlink = home / ".config" / "workflow" / "roles.conf"
    roles_symlink.parent.mkdir(parents=True, exist_ok=True)
    roles_symlink.symlink_to(sources_cfg)
    before_sources_tree = tree_hashes(home)

    proc_sources = subprocess.run(
        [
            BASH_BIN,
            str(INSTALL_SH),
            "--non-interactive",
            "--link",
            "--agents",
            "claude",
            "--no-hooks",
            "--home",
            str(home),
            "--python",
            str(venv_py),
            "--local-config",
            str(sources_cfg),
            "--skip-venv",
            "--skip-rebuild",
        ],
        cwd=REPO_ROOT,
        env=_clean_env(home, {"WORKFLOW_CONFIG": str(roles_symlink)}),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert proc_sources.returncode != 0, f"expected failure on sources overlap, got stdout:\n{proc_sources.stdout}"
    assert "overlapping output target paths" in proc_sources.stderr
    assert sources_cfg.read_text(encoding="utf-8") == orig_sources_text
    assert tree_hashes(home) == before_sources_tree
