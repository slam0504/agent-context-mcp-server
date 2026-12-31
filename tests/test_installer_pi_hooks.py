"""BDD tests for M6: Pi extension hooks lifecycle, transactional rollback, and Node offline execution."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.installer_support import (
    REPO_ROOT,
    make_isolated_home,
    run_bash,
    tree_hashes,
)

INSTALL_SH: Path = REPO_ROOT / "install.sh"
UNINSTALL_SH: Path = REPO_ROOT / "uninstall.sh"
STEPS_LIB: Path = REPO_ROOT / "lib" / "installer-steps.sh"
PI_ADAPTER: Path = REPO_ROOT / "agents.d" / "pi.sh"
APPLY_PI_HOOKS: Path = REPO_ROOT / "scripts" / "apply_pi_hooks.py"

FORBIDDEN_BASH_SYNTAX_RE = re.compile(
    r"declare\s+-A|\bmapfile\b|\breadarray\b|\$\{[A-Za-z_][A-Za-z0-9_]*,,\}|&>>|\[\[\s+-v\b"
)


def _make_fake_python(tmp_path: Path) -> Path:
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    ac_python = venv_bin / "python"
    if not ac_python.exists():
        ac_python.symlink_to(sys.executable)
    return ac_python


def _find_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _base_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if extra:
        env.update(extra)
    return env


# @bdd-scenario: --with-hooks 安裝 Pi extension、--no-hooks 跳過、冪等重裝與 --status 唯讀狀態顯示
def test_pi_hooks_install_idempotent_no_hooks_and_status(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    # Bash 3.2 syntax check for modified shell files
    for sh_file in (INSTALL_SH, UNINSTALL_SH, STEPS_LIB, PI_ADAPTER):
        chk = run_bash(f"/bin/bash -n {shlex.quote(str(sh_file))}", env=_base_env(home))
        assert chk.returncode == 0, f"bash -n failed for {sh_file}: {chk.stderr}"
        assert not FORBIDDEN_BASH_SYNTAX_RE.search(sh_file.read_text(encoding="utf-8")), str(sh_file)

    # 1. --status before install: hooks=absent and zero writes
    before_status = tree_hashes(home)
    st_absent = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --status --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert st_absent.returncode == 0, st_absent.stderr
    assert f"pi: hooks=absent ({pi_ext})" in st_absent.stdout
    assert tree_hashes(home) == before_status

    # 2. --no-hooks skips creating extension
    no_hooks = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --no-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild",
        env=_base_env(home),
    )
    assert no_hooks.returncode == 0, no_hooks.stderr
    assert not pi_ext.exists()

    # 3. --with-hooks installs managed extension with 0600 permissions
    install_cmd = (
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild"
    )
    first = run_bash(install_cmd, env=_base_env(home))
    assert first.returncode == 0, f"stdout={first.stdout}\nstderr={first.stderr}"
    assert pi_ext.is_file()
    content = pi_ext.read_text(encoding="utf-8")
    assert content.splitlines()[0].strip() == "// managed-by: agent-context"
    assert stat.S_IMODE(pi_ext.stat().st_mode) == 0o600

    # 4. --status reports hooks=unchanged (read-only)
    hashes_after_install = tree_hashes(home)
    st_ok = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --status --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert st_ok.returncode == 0, st_ok.stderr
    assert f"pi: hooks=unchanged ({pi_ext})" in st_ok.stdout
    assert tree_hashes(home) == hashes_after_install

    # 5. Re-running --with-hooks is idempotent
    second = run_bash(install_cmd, env=_base_env(home))
    assert second.returncode == 0, second.stderr
    assert f"apply_pi_hooks: unchanged {pi_ext}" in second.stdout
    assert tree_hashes(home) == hashes_after_install
    assert list(pi_ext.parent.glob("*.bak-*")) == []

    # 6. Managed drift -> --status reports hooks=outdated
    pi_ext.write_text("// managed-by: agent-context\n// stale\n", encoding="utf-8")
    st_outdated = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --status --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert st_outdated.returncode == 0, st_outdated.stderr
    assert f"pi: hooks=outdated ({pi_ext})" in st_outdated.stdout


def _make_failing_rebuild_stub(
    tmp_path: Path,
    pi_ext: Path,
    observed_ext: Path,
    message: str,
    exit_code: int,
) -> Path:
    """Create a Step 5 rebuild stub that snapshots pi_ext before failing with exit_code."""
    fail_rebuild = tmp_path / "fail_rebuild.sh"
    fail_rebuild.write_text(
        f"#!/bin/sh\n"
        f"if [ ! -f {shlex.quote(str(pi_ext))} ]; then\n"
        f"  echo 'missing pi extension at step5 injection point' >&2\n"
        f"  exit 99\n"
        f"fi\n"
        f"cp {shlex.quote(str(pi_ext))} {shlex.quote(str(observed_ext))}\n"
        f"printf '%s\\n' {shlex.quote(message)} >&2\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    fail_rebuild.chmod(0o755)
    return fail_rebuild


def _read_observed_managed_extension(observed_ext: Path) -> str:
    """Assert the Step 5 snapshot captured a valid managed Pi extension and return its text."""
    assert observed_ext.is_file(), "step5 failure hook must observe Pi extension on disk"
    content = observed_ext.read_text(encoding="utf-8")
    assert content.splitlines()[0].strip() == "// managed-by: agent-context"
    assert "export default function agentContextSync" in content
    return content


# @bdd-scenario: (R3-B1 a) 新建 Pi extension 後於後續步驟失敗時事務性 rollback 移除新建檔
def test_pi_hooks_rollback_removes_newly_created_extension_on_failure(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    # Keep a pre-existing unrelated file in home so we verify only new files are rolled back
    sentinel = home / "keep-me.txt"
    sentinel.write_text("untouched\n", encoding="utf-8")
    before_hashes = tree_hashes(home)

    # Fail Step 5 (rebuild) after Step 4 (hooks) has created the new Pi extension
    observed_ext = tmp_path / "observed_created_ext.ts"
    fail_msg = "injected step5 failure"
    fail_rebuild = _make_failing_rebuild_stub(tmp_path, pi_ext, observed_ext, fail_msg, 42)

    proc = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv",
        env=_base_env(home, {"AC_INSTALL_REBUILD_CMD": str(fail_rebuild)}),
    )
    assert proc.returncode == 42, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert fail_msg in proc.stderr
    _read_observed_managed_extension(observed_ext)
    assert not pi_ext.exists(), "rollback must remove newly created Pi extension"
    assert not (home / ".pi" / "agent" / "extensions").exists()
    assert tree_hashes(home) == before_hashes


# @bdd-scenario: (R3-B1 b) 更新既有 managed Pi extension 後失敗時事務性 rollback 還原原內容
def test_pi_hooks_rollback_restores_existing_managed_extension_on_failure(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    pi_ext.parent.mkdir(parents=True, exist_ok=True)
    original_content = "// managed-by: agent-context\n// previous managed version\nexport default function() {}\n"
    pi_ext.write_text(original_content, encoding="utf-8")
    pi_ext.chmod(0o600)
    before_hashes = tree_hashes(home)

    observed_ext = tmp_path / "observed_updated_ext.ts"
    fail_msg = "injected step5 failure after update"
    fail_rebuild = _make_failing_rebuild_stub(tmp_path, pi_ext, observed_ext, fail_msg, 43)

    proc = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks --backup "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv",
        env=_base_env(home, {"AC_INSTALL_REBUILD_CMD": str(fail_rebuild)}),
    )
    assert proc.returncode == 43, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert fail_msg in proc.stderr
    assert _read_observed_managed_extension(observed_ext) != original_content
    assert pi_ext.is_file()
    assert pi_ext.read_text(encoding="utf-8") == original_content
    assert list(pi_ext.parent.glob("*.bak-*")) == [], "rollback must remove newly created backup files"
    assert tree_hashes(home) == before_hashes


# @bdd-scenario: (R3-B1 c) 使用者自有（無 managed-by 標記）同名檔時安裝與卸載皆拒絕覆寫或刪除且原檔完整無損
def test_pi_hooks_refuses_overwrite_and_removal_of_user_owned_file(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    pi_ext.parent.mkdir(parents=True, exist_ok=True)
    user_content = "// my custom pi extension\nexport default function(pi: any) { console.log('user'); }\n"
    pi_ext.write_text(user_content, encoding="utf-8")
    before_hashes = tree_hashes(home)

    # 1. --status reports conflict (read-only)
    st_conflict = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --status --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert st_conflict.returncode == 0, st_conflict.stderr
    assert f"pi: hooks=conflict ({pi_ext})" in st_conflict.stdout
    assert tree_hashes(home) == before_hashes

    # 2. install.sh --with-hooks refuses to overwrite and leaves home untouched
    inst = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild",
        env=_base_env(home),
    )
    assert inst.returncode != 0
    assert "managed-by: agent-context" in inst.stderr
    assert pi_ext.read_text(encoding="utf-8") == user_content
    assert tree_hashes(home) == before_hashes

    # 3. uninstall.sh (preview and --yes) refuses to delete user-owned file
    un_preview = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert un_preview.returncode != 0
    assert "managed-by: agent-context" in un_preview.stderr
    assert pi_ext.read_text(encoding="utf-8") == user_content
    assert tree_hashes(home) == before_hashes

    un_yes = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --yes --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert un_yes.returncode != 0
    assert "managed-by: agent-context" in un_yes.stderr
    assert pi_ext.read_text(encoding="utf-8") == user_content
    assert tree_hashes(home) == before_hashes


# @bdd-scenario: uninstall.sh 僅移除 managed Pi extension 並保留其他使用者 extension
def test_pi_hooks_uninstall_removes_only_managed_extension(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"
    other_ext = home / ".pi" / "agent" / "extensions" / "user-other.ts"

    inst = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild",
        env=_base_env(home),
    )
    assert inst.returncode == 0, inst.stderr
    assert pi_ext.is_file()

    other_content = "// another user extension\nexport default function() {}\n"
    other_ext.write_text(other_content, encoding="utf-8")

    # Preview makes zero writes
    before_preview = tree_hashes(home)
    preview = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert preview.returncode == 0, preview.stderr
    assert f"hooks (pi): would remove ({pi_ext})" in preview.stdout
    assert tree_hashes(home) == before_preview

    # Real uninstall removes managed file only
    removed = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --yes --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert removed.returncode == 0, removed.stderr
    assert f"[OK] hooks (pi): removed ({pi_ext})" in removed.stdout
    assert not pi_ext.exists()
    assert other_ext.is_file()
    assert other_ext.read_text(encoding="utf-8") == other_content

    # Idempotent second uninstall
    after_rm_hashes = tree_hashes(home)
    second_rm = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --yes --agents pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert second_rm.returncode == 0, second_rm.stderr
    assert f"[OK] hooks (pi): absent ({pi_ext})" in second_rm.stdout
    assert tree_hashes(home) == after_rm_hashes


# @bdd-scenario: Claude 與 Pi 同時啟用 hooks 時互不干擾且 Claude 行為零退化
def test_claude_and_pi_hooks_coexist_install_and_uninstall(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    claude_settings = home / ".claude" / "settings.json"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    inst = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents claude,pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild",
        env=_base_env(home),
    )
    assert inst.returncode == 0, f"stdout={inst.stdout}\nstderr={inst.stderr}"
    assert claude_settings.is_file()
    assert pi_ext.is_file()

    claude_data = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert "PostToolUse" in claude_data["hooks"]
    assert "SessionStart" in claude_data["hooks"]

    un = run_bash(
        f"{shlex.quote(str(UNINSTALL_SH))} --yes --agents claude,pi "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))}",
        env=_base_env(home),
    )
    assert un.returncode == 0, f"stdout={un.stdout}\nstderr={un.stderr}"
    assert "[OK] hooks (claude): removed" in un.stdout
    assert "[OK] hooks (pi): removed" in un.stdout
    assert not pi_ext.exists()


# @bdd-scenario: (R2-D1) Node 離線載入安裝產出的 Pi extension 驗證非阻塞背景啟動與唯讀邊界
def test_pi_extension_node_offline_nonblocking_and_readonly(tmp_path: Path) -> None:
    node_bin = _find_node()
    if not node_bin:
        pytest.skip("Node runtime not found; background spawn, non-blocking, and read-only skip unverified")

    home = make_isolated_home(tmp_path)
    ac_python = _make_fake_python(tmp_path)
    local_cfg = home / ".config" / "agent-context" / "sources.local.yaml"
    pi_ext = home / ".pi" / "agent" / "extensions" / "agent-context-sync.ts"

    # Install the real generated extension via install.sh
    inst = run_bash(
        f"{shlex.quote(str(INSTALL_SH))} --non-interactive --agents pi --with-hooks "
        f"--home {shlex.quote(str(home))} --python {shlex.quote(str(ac_python))} "
        f"--local-config {shlex.quote(str(local_cfg))} --skip-venv --skip-rebuild",
        env=_base_env(home),
    )
    assert inst.returncode == 0, inst.stderr
    assert pi_ext.is_file()

    # Fake agent-context script: sleeps 0.6s then writes invocation args to MARKER_FILE
    fake_ac_bin = tmp_path / "fake-agent-context"
    fake_ac_bin.write_text(
        """#!/bin/sh
sleep 0.6
printf '%s\\n' "$*" >> "$FAKE_AC_MARKER"
""",
        encoding="utf-8",
    )
    fake_ac_bin.chmod(0o755)

    harness = tmp_path / "harness.mjs"
    harness.write_text(
        """import { pathToFileURL } from "node:url";
import { performance } from "node:perf_hooks";

const extPath = process.env.EXT_PATH;
const mod = await import(pathToFileURL(extPath).href);
const handlers = new Map();
const pi = {
  on(event, fn) {
    handlers.set(event, fn);
  },
};
mod.default(pi);

const eventName = process.env.FIRE_EVENT || "session_start";
const payload = process.env.FIRE_PAYLOAD ? JSON.parse(process.env.FIRE_PAYLOAD) : undefined;
const fn = handlers.get(eventName);
if (typeof fn !== "function") {
  console.error(`missing handler for ${eventName}`);
  process.exit(2);
}

const t0 = performance.now();
fn(payload);
const elapsedMs = performance.now() - t0;
console.log(JSON.stringify({ elapsedMs, events: [...handlers.keys()] }));
""",
        encoding="utf-8",
    )

    # 1. Normal mode: non-blocking return (< 350ms vs 600ms sleep) AND detached child writes marker
    marker_normal = tmp_path / "marker_normal.txt"
    t_start = time.monotonic()
    res_normal = subprocess.run(
        [node_bin, str(harness)],
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "EXT_PATH": str(pi_ext),
            "AGENT_CONTEXT_BIN": str(fake_ac_bin),
            "FAKE_AC_MARKER": str(marker_normal),
            "FIRE_EVENT": "session_start",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    wall_elapsed = time.monotonic() - t_start
    assert res_normal.returncode == 0, f"stdout={res_normal.stdout}\nstderr={res_normal.stderr}"
    info = json.loads(res_normal.stdout.strip())
    assert set(info["events"]) >= {"session_start", "turn_end", "tool_result"}
    # Handler itself AND parent Node process exit without waiting for the 0.6s child sleep
    assert info["elapsedMs"] < 250.0, f"handler blocked too long: {info['elapsedMs']}ms"
    assert wall_elapsed < 0.55, f"Node parent waited on detached child: {wall_elapsed:.3f}s"

    # Wait for detached background child to finish its 0.6s sleep and write marker
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not marker_normal.exists():
        time.sleep(0.05)
    assert marker_normal.is_file(), "detached fake agent-context script did not run in background"
    marker_text = marker_normal.read_text(encoding="utf-8")
    assert "reconcile" in marker_text
    assert str(local_cfg) in marker_text

    # 2. WORKFLOW_READONLY=1: zero spawn
    marker_ro = tmp_path / "marker_readonly.txt"
    for ev in ("session_start", "turn_end", "tool_result"):
        res_ro = subprocess.run(
            [node_bin, str(harness)],
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(home),
                "EXT_PATH": str(pi_ext),
                "AGENT_CONTEXT_BIN": str(fake_ac_bin),
                "FAKE_AC_MARKER": str(marker_ro),
                "WORKFLOW_READONLY": "1",
                "FIRE_EVENT": ev,
                "FIRE_PAYLOAD": json.dumps({"toolName": "write"}),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert res_ro.returncode == 0, res_ro.stderr
    time.sleep(0.8)
    assert not marker_ro.exists(), "WORKFLOW_READONLY=1 must never spawn reconcile"

    # 3. --no-session in process.argv: zero spawn
    marker_nosess = tmp_path / "marker_nosession.txt"
    for ev in ("session_start", "turn_end", "tool_result"):
        res_ns = subprocess.run(
            [node_bin, str(harness), "--no-session"],
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(home),
                "EXT_PATH": str(pi_ext),
                "AGENT_CONTEXT_BIN": str(fake_ac_bin),
                "FAKE_AC_MARKER": str(marker_nosess),
                "FIRE_EVENT": ev,
                "FIRE_PAYLOAD": json.dumps({"toolName": "edit"}),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert res_ns.returncode == 0, res_ns.stderr
    time.sleep(0.8)
    assert not marker_nosess.exists(), "--no-session must never spawn reconcile"
