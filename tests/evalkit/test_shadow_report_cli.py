"""CLI tests for scripts/shadow_report.py (Plan 5 M3 / C4)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "shadow_report.py"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    src = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=30,
    )


def _write_clean_day(shadow_dir: Path) -> None:
    shadow_dir.mkdir(parents=True, exist_ok=True)
    records = [
        {"ts": "2026-11-20T10:00:00+00:00", "record_type": "begin", "invocation_id": "i1", "mode": "shadow"},
        {
            "ts": "2026-11-20T10:00:00+00:00",
            "record_type": "decision",
            "invocation_id": "i1",
            "prompt_sha256": "abc",
            "prompt_chars": 20,
            "mode": "shadow",
            "would_notify": False,
            "would_inject": True,
            "candidates": [
                {"source_root_id": "approved", "relative_path": "doc.md", "accepted": True, "reject_reason": None},
            ],
            "skip_reason": None,
            "elapsed_ms": 15.0,
            "truncated": False,
        },
    ]
    (shadow_dir / "shadow-20261120.jsonl").write_text(
        "\n" + "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )


def test_cli_json_and_md_output_and_out_file(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    _write_clean_day(shadow_dir)

    res_json = _run_cli("--shadow-dir", str(shadow_dir), "--format", "json")
    assert res_json.returncode == 0, res_json.stderr
    payload = json.loads(res_json.stdout)
    assert payload["files_scanned"] == 1
    assert payload["loss_detected"] is False
    assert payload["decisions"]["would_inject"] == 1

    md_out = tmp_path / "out" / "report.md"
    res_md = _run_cli("--shadow-dir", str(shadow_dir), "--format", "md", "--out", str(md_out))
    assert res_md.returncode == 0, res_md.stderr
    assert stat.S_IMODE(md_out.stat().st_mode) == 0o600
    md_text = md_out.read_text(encoding="utf-8")
    assert "Shadow Log" in md_text
    assert "無法偵測" in md_text


def test_cli_export_negatives_creates_0600_file(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    _write_clean_day(shadow_dir)
    neg_out = tmp_path / "neg" / "negatives.json"

    res = _run_cli(
        "--shadow-dir",
        str(shadow_dir),
        "--format",
        "json",
        "--export-negatives",
        str(neg_out),
    )

    assert res.returncode == 0, res.stderr
    assert stat.S_IMODE(neg_out.stat().st_mode) == 0o600
    exported = json.loads(neg_out.read_text(encoding="utf-8"))
    assert exported["exported_count"] == 1
    assert "prompt_text" not in exported["records"][0]


def test_cli_fail_on_loss_exit_codes(tmp_path: Path) -> None:
    for loss_kind in ("overflow", "corrupt", "unmatched"):
        shadow_dir = tmp_path / f"shadow-{loss_kind}"
        _write_clean_day(shadow_dir)

        clean_res = _run_cli("--shadow-dir", str(shadow_dir), "--format", "json", "--fail-on-loss")
        assert clean_res.returncode == 0

        if loss_kind == "overflow":
            (shadow_dir / "shadow-20261120.overflow").write_bytes(b"")
        elif loss_kind == "corrupt":
            with (shadow_dir / "shadow-20261120.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("{corrupt\n")
        else:
            with (shadow_dir / "shadow-20261120.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"record_type": "begin", "invocation_id": "lost"}) + "\n")

        no_flag_res = _run_cli("--shadow-dir", str(shadow_dir), "--format", "json")
        assert no_flag_res.returncode == 0
        assert json.loads(no_flag_res.stdout)["loss_detected"] is True

        fail_res = _run_cli("--shadow-dir", str(shadow_dir), "--format", "json", "--fail-on-loss")
        assert fail_res.returncode == 2
        assert json.loads(fail_res.stdout)["loss_detected"] is True


def test_cli_missing_shadow_dir_returns_exit_1(tmp_path: Path) -> None:
    res = _run_cli("--shadow-dir", str(tmp_path / "missing"), "--format", "json")
    assert res.returncode == 1
    assert res.stderr.strip() != ""
