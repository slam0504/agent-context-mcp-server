"""Tests for scripts/apply_claude_hooks.py (Stage D M4 / D3)."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "apply_claude_hooks.py"
FIXTURES_DIR = REPO_ROOT / "tests" / "hooks" / "fixtures" / "claude_code"

POST_TOOL_USE_MATCHER = "Write|Edit|NotebookEdit"


def _run_apply(
    *,
    settings_path: Path,
    config_dir: Path,
    local_config: Path,
    ac_python: Path | None = None,
    ac_root: Path | None = None,
    command_prefix: str | None = None,
    dry_run: bool = False,
    backup: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd: list[str] = [
        sys.executable,
        str(SCRIPT_PATH),
        "--settings",
        str(settings_path),
        "--config-dir",
        str(config_dir),
        "--local-config",
        str(local_config),
    ]
    if ac_python is not None:
        cmd.extend(["--ac-python", str(ac_python)])
    if ac_root is not None:
        cmd.extend(["--ac-root", str(ac_root)])
    if command_prefix is not None:
        cmd.extend(["--command-prefix", command_prefix])
    if dry_run:
        cmd.append("--dry-run")
    if backup:
        cmd.append("--backup")
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _expected_command(
    *,
    event: str,
    ac_python: Path,
    ac_root: Path,
    config_dir: Path,
    local_config: Path,
) -> str:
    return (
        f"PYTHONPATH={shlex.quote(str(ac_root / 'src'))} "
        f"{shlex.quote(str(ac_python))} -B -m agent_context.cli "
        f"hook {event} "
        f"--config-dir {shlex.quote(str(config_dir))} "
        f"--local-config {shlex.quote(str(local_config))}"
    )


def _paths(tmp_path: Path) -> dict[str, Path]:
    return {
        "settings": tmp_path / "claude" / "settings.json",
        "ac_python": tmp_path / "venv" / "bin" / "python",
        "ac_root": tmp_path / "repo",
        "config_dir": tmp_path / "config",
        "local_config": tmp_path / "local" / "sources.local.yaml",
    }


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_merges_post_tool_use_and_session_start_into_empty_object(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    p["settings"].write_text("{}\n", encoding="utf-8")

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert proc.returncode == 0, proc.stderr

    data = _read_json(p["settings"])
    expected_post = _expected_command(
        event="post-tool-use",
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    expected_session = _expected_command(
        event="session-start",
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )

    assert data["hooks"]["PostToolUse"] == [
        {
            "matcher": POST_TOOL_USE_MATCHER,
            "hooks": [{"type": "command", "command": expected_post}],
        }
    ]
    assert data["hooks"]["SessionStart"] == [
        {
            "hooks": [{"type": "command", "command": expected_session}],
        }
    ]
    assert "matcher" not in data["hooks"]["SessionStart"][0]


def test_preserves_user_prompt_submit_and_custom_hooks_without_overwrite_or_reorder(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)

    user_prompt_entry = {
        "hooks": [
            {
                "type": "command",
                "command": "/Users/example/venv/bin/python -B -m agent_context.cli hook user-prompt-submit",
            }
        ]
    }
    pre_compact_entry = {
        "matcher": "auto",
        "hooks": [{"type": "command", "command": "/Users/example/bin/pre-compact.sh"}],
    }
    existing_session_entries = [
        {"matcher": "startup", "hooks": [{"type": "command", "command": "echo existing-startup"}]},
        {"hooks": [{"type": "command", "command": "echo existing-session"}]},
    ]
    existing_post_entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo bash-hook"}]},
        {"matcher": POST_TOOL_USE_MATCHER, "hooks": [{"type": "command", "command": "echo custom-write"}]},
    ]
    initial = {
        "permissions": {"allow": ["Read"]},
        "model": "claude-example",
        "hooks": {
            "PreCompact": [pre_compact_entry],
            "UserPromptSubmit": [user_prompt_entry],
            "SessionStart": existing_session_entries,
            "PostToolUse": existing_post_entries,
        },
    }
    p["settings"].write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert proc.returncode == 0, proc.stderr

    updated = _read_json(p["settings"])
    assert list(updated.keys()) == ["permissions", "model", "hooks"]
    assert updated["permissions"] == {"allow": ["Read"]}
    assert updated["model"] == "claude-example"
    assert list(updated["hooks"].keys()) == ["PreCompact", "UserPromptSubmit", "SessionStart", "PostToolUse"]
    assert updated["hooks"]["PreCompact"] == [pre_compact_entry]
    assert updated["hooks"]["UserPromptSubmit"] == [user_prompt_entry]

    assert updated["hooks"]["SessionStart"][:2] == existing_session_entries
    assert len(updated["hooks"]["SessionStart"]) == 3
    assert "matcher" not in updated["hooks"]["SessionStart"][2]

    assert updated["hooks"]["PostToolUse"][:2] == existing_post_entries
    assert len(updated["hooks"]["PostToolUse"]) == 3
    assert updated["hooks"]["PostToolUse"][2]["matcher"] == POST_TOOL_USE_MATCHER


def test_idempotent_rerun_does_not_duplicate_commands(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    initial = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo shadow"}]}],
            "SessionStart": [{"hooks": [{"type": "command", "command": "echo custom"}]}],
        }
    }
    p["settings"].write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

    first = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert first.returncode == 0, first.stderr
    after_first = p["settings"].read_bytes()

    second = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert second.returncode == 0, second.stderr
    after_second = p["settings"].read_bytes()

    assert after_second == after_first
    data = _read_json(p["settings"])
    assert len(data["hooks"]["PostToolUse"]) == 1
    assert len(data["hooks"]["SessionStart"]) == 2


def test_dry_run_does_not_write_file_or_backup(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    original_bytes = b'{"hooks": {"UserPromptSubmit": []}}\n'
    p["settings"].write_bytes(original_bytes)

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
        dry_run=True,
        backup=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert p["settings"].read_bytes() == original_bytes
    assert [f.name for f in p["settings"].parent.iterdir()] == ["settings.json"]

    # Also test dry-run when target and parent directory do not exist
    missing_settings = tmp_path / "nonexistent_dir" / "settings.json"
    proc_missing = _run_apply(
        settings_path=missing_settings,
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
        dry_run=True,
        backup=True,
    )
    assert proc_missing.returncode == 0, proc_missing.stderr
    assert not missing_settings.parent.exists()


def test_backup_creates_byte_identical_bak_before_writing(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    # Non-canonical spacing/newline to verify byte-for-byte backup
    original_bytes = b'{  "theme" : "dark" , "hooks": { "UserPromptSubmit": [] }  }'
    p["settings"].write_bytes(original_bytes)

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
        backup=True,
    )
    assert proc.returncode == 0, proc.stderr

    backups = [
        f
        for f in p["settings"].parent.iterdir()
        if f.name.startswith("settings.json.bak-")
    ]
    assert len(backups) == 1
    bak_file = backups[0]
    assert re.match(r"^settings\.json\.bak-[A-Za-z0-9_.-]+$", bak_file.name)
    assert bak_file.read_bytes() == original_bytes
    assert stat.S_IMODE(bak_file.stat().st_mode) == 0o600

    updated = _read_json(p["settings"])
    assert updated["theme"] == "dark"
    assert "PostToolUse" in updated["hooks"]
    assert "SessionStart" in updated["hooks"]


def test_output_file_permissions_are_0600_and_no_temp_files_remain(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    p["settings"].write_text('{"existing": true}\n', encoding="utf-8")
    os.chmod(p["settings"], 0o644)

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert proc.returncode == 0, proc.stderr
    assert stat.S_IMODE(p["settings"].stat().st_mode) == 0o600
    assert [f.name for f in p["settings"].parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize(
    "bad_bytes",
    [
        b"{not valid json\n",
        b"",
        b"[]\n",
        b'{"hooks": []}\n',
        b'{"hooks": null}\n',
        b'{"hooks": {"PostToolUse": {}}}\n',
        b'{"hooks": {"PostToolUse": null}}\n',
        b'{"hooks": {"SessionStart": "bad"}}\n',
    ],
)
def test_invalid_json_or_schema_returns_nonzero_and_preserves_original(tmp_path: Path, bad_bytes: bytes) -> None:
    p = _paths(tmp_path)
    p["settings"].parent.mkdir(parents=True, exist_ok=True)
    p["settings"].write_bytes(bad_bytes)

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
        backup=True,
    )
    assert proc.returncode != 0
    assert proc.stderr.strip() != ""
    assert p["settings"].read_bytes() == bad_bytes
    assert [f.name for f in p["settings"].parent.iterdir()] == ["settings.json"]


def test_missing_target_creates_new_file_with_0600(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    assert not p["settings"].exists()

    proc = _run_apply(
        settings_path=p["settings"],
        ac_python=p["ac_python"],
        ac_root=p["ac_root"],
        config_dir=p["config_dir"],
        local_config=p["local_config"],
        backup=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert p["settings"].is_file()
    assert stat.S_IMODE(p["settings"].stat().st_mode) == 0o600
    assert [f.name for f in p["settings"].parent.iterdir()] == ["settings.json"]

    data = _read_json(p["settings"])
    assert set(data["hooks"].keys()) == {"PostToolUse", "SessionStart"}


def test_command_prefix_override(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    prefix = "/opt/example/bin/agent-context"

    proc = _run_apply(
        settings_path=p["settings"],
        command_prefix=prefix,
        config_dir=p["config_dir"],
        local_config=p["local_config"],
    )
    assert proc.returncode == 0, proc.stderr

    data = _read_json(p["settings"])
    post_cmd = data["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    session_cmd = data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert post_cmd == (
        f"{prefix} hook post-tool-use --config-dir {p['config_dir']} --local-config {p['local_config']}"
    )
    assert session_cmd == (
        f"{prefix} hook session-start --config-dir {p['config_dir']} --local-config {p['local_config']}"
    )


def test_generated_and_shadow_hook_commands_execute_with_exit_zero_in_isolated_config(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    for name in ("source-policies.yaml", "metadata-overrides.yaml", "auto-hint.yaml"):
        src_file = REPO_ROOT / "config" / name
        if src_file.is_file():
            shutil.copy2(src_file, config_dir / name)

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "index.db"
    # Unrecognized index avoids spawning detached background workers while exercising real hook dispatch.
    db_path.write_bytes(b"not a sqlite database" * 20)

    local_config = tmp_path / "sources.local.yaml"
    local_config.write_text(
        yaml.safe_dump(
            {
                "roots": [],
                "scan_roots": [],
                "discovered_sources": [],
                "auto_hint": {"mode": "off", "log_prompt_text": False},
                "state_dir": str(state_dir),
                "db_path": str(db_path),
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    ac_python = Path(sys.executable)
    ac_root = REPO_ROOT
    settings_path = tmp_path / "claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    shadow_cmd = _expected_command(
        event="user-prompt-submit",
        ac_python=ac_python,
        ac_root=ac_root,
        config_dir=config_dir,
        local_config=local_config,
    )
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": shadow_cmd}]}
                    ]
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    apply_proc = _run_apply(
        settings_path=settings_path,
        ac_python=ac_python,
        ac_root=ac_root,
        config_dir=config_dir,
        local_config=local_config,
    )
    assert apply_proc.returncode == 0, apply_proc.stderr

    merged = _read_json(settings_path)
    commands_and_fixtures = [
        (
            merged["hooks"]["PostToolUse"][0]["hooks"][0]["command"],
            "post_tool_use_write.json",
            {"cwd": str(tmp_path), "tool_input": {"file_path": str(tmp_path / "note.md")}},
        ),
        (
            merged["hooks"]["SessionStart"][0]["hooks"][0]["command"],
            "session_start_startup.json",
            {"cwd": str(tmp_path)},
        ),
        (
            merged["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"],
            "user_prompt_submit_plain.json",
            {"cwd": str(tmp_path)},
        ),
    ]

    for cmd, fixture_name, overrides in commands_and_fixtures:
        payload_data = json.loads((FIXTURES_DIR / fixture_name).read_text(encoding="utf-8"))
        payload_data.update(overrides)
        proc = subprocess.run(
            ["/bin/sh", "-c", cmd],
            input=json.dumps(payload_data).encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert proc.returncode == 0, (
            f"{fixture_name} failed rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}"
        )
        assert proc.stdout == b""
