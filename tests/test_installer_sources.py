"""BDD & unit tests for M4: stdlib sources.local.yaml generator."""
from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from agent_context.config.loader import load_config
from tests.installer_support import REPO_ROOT, make_isolated_home, record_data_source

SCRIPT_PATH: Path = REPO_ROOT / "lib" / "ac_sources_config.py"
CONFIG_DIR: Path = REPO_ROOT / "config"
SYSTEM_PYTHON: Path = Path("/usr/bin/python3")


def _load_generator_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ac_sources_config", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_generator(
    *args: str,
    python_bin: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    exe = str(python_bin or sys.executable)
    return subprocess.run(
        [exe, "-B", "-I", str(SCRIPT_PATH), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ACINS_S03_1_generates_and_validates_sources_local_yaml(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S03_1",
        "tests.test_installer_sources::test_ACINS_S03_1_generates_and_validates_sources_local_yaml",
        "fake",
        "isolated homes (agy-only, codex-only, all-agents) in tmp_path validated against repo config/ via load_config",
    )
    scenarios = [
        (
            "agy-only",
            "",
            {
                "approved_memory": True,
                "review_memory": False,
                "claude_auto_memory": False,
                "codex_rollout_summaries": False,
                "codex_raw_memories": False,
            },
        ),
        (
            "codex-only",
            "codex_rollout_summaries,codex_raw_memories",
            {
                "approved_memory": True,
                "review_memory": False,
                "claude_auto_memory": False,
                "codex_rollout_summaries": True,
                "codex_raw_memories": True,
            },
        ),
        (
            "all-agents",
            "claude_auto_memory,codex_rollout_summaries,codex_raw_memories",
            {
                "approved_memory": True,
                "review_memory": False,
                "claude_auto_memory": True,
                "codex_rollout_summaries": True,
                "codex_raw_memories": True,
            },
        ),
    ]

    for label, source_kinds_arg, expected_required in scenarios:
        home = make_isolated_home(tmp_path, name=f"home-{label}")
        out_path = home / ".config" / "agent-context" / "sources.local.yaml"

        proc = _run_generator(
            "--output",
            str(out_path),
            "--home",
            str(home),
            "--source-kinds",
            source_kinds_arg,
        )

        # AC-ASSERT: ACINS_S03_1 generator exits 0 and prints created for new file
        assert proc.returncode == 0, f"{label}: stderr={proc.stderr!r}"
        assert proc.stdout.strip() == "created", label
        assert out_path.is_file(), label

        # AC-ASSERT: ACINS_S03_1 generated YAML passes strict load_config validation
        cfg = load_config(CONFIG_DIR, out_path)
        roots_by_kind = {root.kind: root for root in cfg.local.roots}
        assert set(roots_by_kind.keys()) == set(expected_required.keys()), label

        # AC-ASSERT: ACINS_S03_1 approved_memory has exactly one canonical: true root
        canonical_roots = [root for root in cfg.local.roots if root.canonical]
        assert len(canonical_roots) == 1, label
        assert canonical_roots[0].kind == "approved_memory", label
        assert canonical_roots[0].required is True, label

        # AC-ASSERT: ACINS_S03_1 only selected agent source kinds are required: true; unselected are required: false
        for kind, should_be_required in expected_required.items():
            assert roots_by_kind[kind].required is should_be_required, f"{label}: {kind}"

        # AC-ASSERT: ACINS_S03_1 auto_hint.mode is quoted "off" and log_prompt_text is false
        assert cfg.local.auto_hint.mode == "off", label
        assert cfg.local.auto_hint.log_prompt_text is False, label
        raw_text = out_path.read_text(encoding="utf-8")
        assert 'mode: "off"' in raw_text, label
        assert "log_prompt_text: false" in raw_text, label

        assert cfg.local.state_dir == home / ".local" / "state" / "agent-context", label
        assert cfg.local.db_path == home / ".local" / "state" / "agent-context" / "index.db", label
        assert len(cfg.local.scan_roots) == 1, label
        assert cfg.local.scan_roots[0].path == home / "playground", label
        assert {ds.kind for ds in cfg.local.discovered_sources} == {"superpowers_docs", "remember_notes"}, label


def test_ACINS_S03_2_conflict_fail_closed_and_backup_overwrite(tmp_path: Path) -> None:
    record_data_source(
        "ACINS_S03_2",
        "tests.test_installer_sources::test_ACINS_S03_2_conflict_fail_closed_and_backup_overwrite",
        "fake",
        "pre-existing conflicting sources.local.yaml in tmp_path",
    )
    home = make_isolated_home(tmp_path)
    out_path = home / ".config" / "agent-context" / "sources.local.yaml"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    original_bytes = b"roots: []\n# custom conflicting file\n"
    out_path.write_bytes(original_bytes)

    # AC-ASSERT: ACINS_S03_2 conflict without --backup fails closed with exit 4 and zero modification
    no_backup = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "claude_auto_memory",
    )
    assert no_backup.returncode == 4
    assert out_path.read_bytes() == original_bytes
    assert list(out_path.parent.glob("sources.local.yaml.bak.*")) == []

    # AC-ASSERT: ACINS_S03_2 conflict with --backup creates backup with original bytes and atomically updates
    with_backup = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "claude_auto_memory",
        "--backup",
    )
    assert with_backup.returncode == 0, f"stderr={with_backup.stderr!r}"
    assert with_backup.stdout.strip() == "updated"

    backups = list(out_path.parent.glob("sources.local.yaml.bak.*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original_bytes

    cfg = load_config(CONFIG_DIR, out_path)
    roots_by_kind = {root.kind: root for root in cfg.local.roots}
    assert roots_by_kind["claude_auto_memory"].required is True
    assert roots_by_kind["codex_raw_memories"].required is False


def test_sources_config_idempotent_unchanged_and_permissions(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    out_path = home / ".config" / "agent-context" / "sources.local.yaml"

    first = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "claude_auto_memory",
    )
    assert first.returncode == 0
    assert first.stdout.strip() == "created"
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600
    first_bytes = out_path.read_bytes()

    second = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "claude_auto_memory",
        "--backup",
    )
    assert second.returncode == 0
    assert second.stdout.strip() == "unchanged"
    assert out_path.read_bytes() == first_bytes
    assert list(out_path.parent.glob("sources.local.yaml.bak.*")) == []


def test_sources_config_check_and_dry_run_modes(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path)
    out_path = home / ".config" / "agent-context" / "sources.local.yaml"

    check_absent = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--check",
    )
    assert check_absent.returncode == 0
    assert check_absent.stdout.strip() == "config-absent"
    assert not out_path.exists()

    dry_create = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--dry-run",
    )
    assert dry_create.returncode == 0
    assert dry_create.stdout.strip() == "created"
    assert not out_path.exists()

    apply_create = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
    )
    assert apply_create.returncode == 0
    assert apply_create.stdout.strip() == "created"

    check_unchanged = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--check",
    )
    assert check_unchanged.returncode == 0
    assert check_unchanged.stdout.strip() == "unchanged"

    out_path.write_text("roots: []\n", encoding="utf-8")

    check_conflict = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--check",
    )
    assert check_conflict.returncode == 0
    assert check_conflict.stdout.strip() == "conflict"
    assert out_path.read_text(encoding="utf-8") == "roots: []\n"

    dry_conflict_no_backup = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--dry-run",
    )
    assert dry_conflict_no_backup.returncode == 4
    assert out_path.read_text(encoding="utf-8") == "roots: []\n"

    dry_conflict_backup = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--dry-run",
        "--backup",
    )
    assert dry_conflict_backup.returncode == 0
    assert dry_conflict_backup.stdout.strip() == "updated"
    assert out_path.read_text(encoding="utf-8") == "roots: []\n"
    assert list(out_path.parent.glob("sources.local.yaml.bak.*")) == []


def test_sources_config_stdlib_isolated_python_and_custom_paths_with_spaces(tmp_path: Path) -> None:
    python_bin = SYSTEM_PYTHON if SYSTEM_PYTHON.exists() and os.access(SYSTEM_PYTHON, os.X_OK) else sys.executable
    home = make_isolated_home(tmp_path, name="home with spaces")
    out_path = home / "cfg dir" / "sources.local.yaml"
    scan_root = tmp_path / "custom scan:root"
    approved_dir = tmp_path / "custom approved"
    review_dir = tmp_path / "custom review"
    state_dir = tmp_path / "custom state"
    db_path = state_dir / "custom.db"

    proc = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "codex_rollout_summaries codex_raw_memories",
        "--scan-root",
        str(scan_root),
        "--approved-memory-dir",
        str(approved_dir),
        "--review-memory-dir",
        str(review_dir),
        "--state-dir",
        str(state_dir),
        "--db-path",
        str(db_path),
        python_bin=python_bin,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    assert proc.stdout.strip() == "created"

    cfg = load_config(CONFIG_DIR, out_path)
    roots_by_kind = {root.kind: root for root in cfg.local.roots}
    assert roots_by_kind["approved_memory"].path == approved_dir
    assert roots_by_kind["review_memory"].path == review_dir
    assert roots_by_kind["codex_rollout_summaries"].required is True
    assert roots_by_kind["codex_raw_memories"].required is True
    assert roots_by_kind["claude_auto_memory"].required is False
    assert cfg.local.scan_roots[0].path == scan_root
    assert cfg.local.state_dir == state_dir
    assert cfg.local.db_path == db_path


@pytest.mark.parametrize(
    "bad_args",
    [
        ("--output", "relative/sources.local.yaml", "--home", "/tmp/ac-test-home"),
        ("--output", "/tmp/ac-test-out/sources.local.yaml", "--home", "relative/home"),
        ("--output", "/", "--home", "/tmp/ac-test-home"),
        ("--output", "/tmp/ac-test-out/sources.local.yaml", "--home", "/"),
        ("--output", "/tmp/ac-test-out/sources.local.yaml", "--home", "/tmp/ac-test-home", "--scan-root", "/"),
        ("--output", "/tmp/ac-test-out/sources.local.yaml", "--home", "/tmp/ac-test-home", "--source-kinds", "unknown_kind"),
    ],
)
def test_sources_config_rejects_invalid_paths_and_kinds(tmp_path: Path, bad_args: tuple[str, ...]) -> None:
    target = tmp_path / "should-not-exist.yaml"
    resolved_args = tuple(str(target) if arg == "/tmp/ac-test-out/sources.local.yaml" else arg for arg in bad_args)
    proc = _run_generator(*resolved_args)
    assert proc.returncode == 3
    assert proc.stderr.strip() != ""
    assert not target.exists()


@pytest.mark.parametrize(
    ("flag", "bad_char"),
    [
        ("--home", "\u0085"),
        ("--scan-root", "\ufffe"),
        ("--approved-memory-dir", "\uffff"),
        ("--review-memory-dir", "\u2028"),
        ("--state-dir", "\u2029"),
        ("--db-path", "\u009f"),
        ("--scan-root", "\x7f"),
        ("--home", "\n"),
    ],
)
def test_sources_config_rejects_yaml_unsafe_unicode_paths(
    tmp_path: Path,
    flag: str,
    bad_char: str,
) -> None:
    home = make_isolated_home(tmp_path)
    out_path = home / ".config" / "agent-context" / "sources.local.yaml"
    bad_path = f"/tmp/ac-test-path/a{bad_char}b"

    args = ["--output", str(out_path)]
    if flag != "--home":
        args.extend(["--home", str(home)])
    args.extend([flag, bad_path])

    proc = _run_generator(*args)
    assert proc.returncode == 3
    assert proc.stderr.strip() != ""
    assert not out_path.exists()


def test_sources_config_rejects_surrogate_paths_in_preflight(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mod = _load_generator_module()
    out_path = tmp_path / "should-not-exist.yaml"
    rc = mod.main(
        [
            "--output",
            str(out_path),
            "--home",
            str(tmp_path / "home"),
            "--scan-root",
            "/tmp/bad\ud800path",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 3
    assert "U+D800" in captured.err
    assert not out_path.exists()


def test_sources_config_round_trips_special_and_unicode_paths(tmp_path: Path) -> None:
    home = make_isolated_home(tmp_path, name='home "quoted" 中文')
    out_path = home / ".config" / "agent-context" / "sources.local.yaml"
    scan_root = tmp_path / 'scan "root"\\slash 中文'
    approved_dir = tmp_path / "approved 記憶\\dir"
    review_dir = tmp_path / "review:記憶 dir"
    state_dir = tmp_path / 'state\\dir "😀"'
    db_path = state_dir / 'index "中文".db'

    proc = _run_generator(
        "--output",
        str(out_path),
        "--home",
        str(home),
        "--source-kinds",
        "claude_auto_memory",
        "--scan-root",
        str(scan_root),
        "--approved-memory-dir",
        str(approved_dir),
        "--review-memory-dir",
        str(review_dir),
        "--state-dir",
        str(state_dir),
        "--db-path",
        str(db_path),
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    assert proc.stdout.strip() == "created"

    cfg = load_config(CONFIG_DIR, out_path)
    roots_by_kind = {root.kind: root for root in cfg.local.roots}
    assert roots_by_kind["approved_memory"].path == approved_dir
    assert roots_by_kind["review_memory"].path == review_dir
    assert roots_by_kind["claude_auto_memory"].path == home / ".claude" / "projects"
    assert roots_by_kind["codex_rollout_summaries"].path == home / ".codex" / "memories" / "rollout_summaries"
    assert roots_by_kind["codex_raw_memories"].path == home / ".codex" / "memories" / "raw_memories.md"
    assert cfg.local.scan_roots[0].path == scan_root
    assert cfg.local.state_dir == state_dir
    assert cfg.local.db_path == db_path


def test_sources_config_default_memory_paths_and_ai_agent_config_override(tmp_path: Path) -> None:
    mod = _load_generator_module()
    assert mod.DEFAULT_APPROVED_MEMORY_RELPATH == ".config/agent-context/memories/approved"
    assert mod.DEFAULT_REVIEW_MEMORY_RELPATH == ".config/agent-context/memories/review"

    home = make_isolated_home(tmp_path, name="home-defaults")
    default_out = home / ".config" / "agent-context" / "sources.local.yaml"
    default_proc = _run_generator("--output", str(default_out), "--home", str(home))
    assert default_proc.returncode == 0, f"stderr={default_proc.stderr!r}"

    default_cfg = load_config(CONFIG_DIR, default_out)
    default_roots = {root.kind: root for root in default_cfg.local.roots}
    assert default_roots["approved_memory"].path == home / ".config" / "agent-context" / "memories" / "approved"
    assert default_roots["approved_memory"].canonical is True
    assert default_roots["approved_memory"].required is True
    assert default_roots["review_memory"].path == home / ".config" / "agent-context" / "memories" / "review"
    assert default_roots["review_memory"].canonical is False
    assert default_roots["review_memory"].required is False

    legacy_repo = tmp_path / "ai-agent-config"
    legacy_approved = legacy_repo / "memories" / "approved"
    legacy_review = legacy_repo / "memories" / "review"
    override_out = home / ".config" / "agent-context" / "sources.override.yaml"
    override_proc = _run_generator(
        "--output",
        str(override_out),
        "--home",
        str(home),
        "--approved-memory-dir",
        str(legacy_approved),
        "--review-memory-dir",
        str(legacy_review),
    )
    assert override_proc.returncode == 0, f"stderr={override_proc.stderr!r}"

    override_cfg = load_config(CONFIG_DIR, override_out)
    override_roots = {root.kind: root for root in override_cfg.local.roots}
    assert override_roots["approved_memory"].path == legacy_approved
    assert override_roots["approved_memory"].canonical is True
    assert override_roots["approved_memory"].required is True
    assert override_roots["review_memory"].path == legacy_review
    assert override_roots["review_memory"].canonical is False
    assert override_roots["review_memory"].required is False
