"""CLI tests for scripts/shadow_report.py (Plan 5 M3 / C4)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from agent_context.evalkit.shadow import analyze_shadow_dir, export_negative_candidates

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "shadow_report.py"


def record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    src = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
    env["PYTHONDONTWRITEBYTECODE"] = "1"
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


def test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats(
    tmp_path: Path,
) -> None:
    record_data_source(
        "ACP35_S04_2",
        "tests.evalkit.test_shadow_report_cli::test_ACP35_S04_2_export_negatives_includes_truncated_and_shadow_report_restores_pre_truncation_and_notify_state_stats",
        "fake",
        "於 tmp_path 構造混合新格式未截斷、尾端截斷、不同 observed_state 之 would_notify 與舊格式 shadow JSONL，驗證 export_negative_candidates 與 shadow_report.py CLI",
    )

    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir(parents=True, exist_ok=True)

    def _begin_rec(inv_id: str) -> dict:
        return {
            "ts": "2026-11-20T10:00:00+00:00",
            "record_type": "begin",
            "invocation_id": inv_id,
            "session_hash": "sess-1",
            "mode": "shadow",
        }

    records = [
        # (a) New-format un-truncated record
        _begin_rec("inv-new-full"),
        {
            "ts": "2026-11-20T10:00:01+00:00",
            "record_type": "decision",
            "invocation_id": "inv-new-full",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-full",
            "prompt_chars": 40,
            "mode": "shadow",
            "observed_state": "clean",
            "would_notify": False,
            "would_inject": True,
            "candidates": [
                {"source_root_id": "approved", "relative_path": "guide.md", "accepted": True, "reject_reason": None},
                {"source_root_id": "approved", "relative_path": "old.md", "accepted": False, "reject_reason": "coverage"},
            ],
            "candidate_total": 2,
            "accepted_sources": ["approved/guide.md"],
            "rejection_reasons": {"coverage": 1},
            "skip_reason": None,
            "elapsed_ms": 11.0,
            "truncated": False,
        },
        # (b) New-format Stage-1 tail-truncated record (3 tail rejected items trimmed from candidates)
        _begin_rec("inv-new-trunc1"),
        {
            "ts": "2026-11-20T10:00:02+00:00",
            "record_type": "decision",
            "invocation_id": "inv-new-trunc1",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-trunc1",
            "prompt_chars": 80,
            "mode": "shadow",
            "observed_state": "clean",
            "would_notify": False,
            "would_inject": True,
            "candidates": [
                {"source_root_id": "approved", "relative_path": "guide.md", "accepted": True, "reject_reason": None},
                {"source_root_id": "approved", "relative_path": "note.md", "accepted": False, "reject_reason": "coverage"},
            ],
            "candidate_total": 5,
            "accepted_sources": ["approved/guide.md"],
            "rejection_reasons": {"coverage": 1, "max_hints": 2, "too_long": 1},
            "skip_reason": None,
            "elapsed_ms": 14.0,
            "truncated": True,
        },
        # (c) New-format Stage-3 extreme-truncated record (1 accepted + 2 rejected trimmed from candidates)
        _begin_rec("inv-new-trunc3"),
        {
            "ts": "2026-11-20T10:00:03+00:00",
            "record_type": "decision",
            "invocation_id": "inv-new-trunc3",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-trunc3",
            "prompt_chars": 120,
            "mode": "shadow",
            "observed_state": "clean",
            "would_notify": False,
            "would_inject": True,
            "candidates": [
                {"source_root_id": "approved", "relative_path": "guide.md", "accepted": True, "reject_reason": None},
            ],
            "candidate_total": 4,
            "accepted_sources": ["approved/guide.md", "approved/extra.md"],
            "rejection_reasons": {"low_score": 2},
            "skip_reason": None,
            "elapsed_ms": 18.0,
            "truncated": True,
        },
        # (d) Legacy-format record (no truncated key, no top-level pre-truncation stats)
        _begin_rec("inv-legacy"),
        {
            "ts": "2026-11-20T10:00:04+00:00",
            "record_type": "decision",
            "invocation_id": "inv-legacy",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-legacy",
            "prompt_chars": 25,
            "mode": "shadow",
            "would_notify": False,
            "would_inject": False,
            "candidates": [
                {"source_root_id": "approved", "relative_path": "legacy.md", "accepted": False, "reject_reason": "superseded"},
            ],
            "skip_reason": None,
            "elapsed_ms": 9.0,
        },
        # (e) Non-clean would_notify=True records across observed_state
        _begin_rec("inv-notify-run-1"),
        {
            "ts": "2026-11-20T10:00:05+00:00",
            "record_type": "decision",
            "invocation_id": "inv-notify-run-1",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-run-1",
            "prompt_chars": 20,
            "mode": "shadow",
            "observed_state": "running",
            "would_notify": True,
            "would_inject": False,
            "candidates": [],
            "candidate_total": 0,
            "accepted_sources": [],
            "rejection_reasons": {},
            "skip_reason": None,
            "elapsed_ms": 2.0,
            "truncated": False,
        },
        _begin_rec("inv-notify-run-2"),
        {
            "ts": "2026-11-20T10:00:06+00:00",
            "record_type": "decision",
            "invocation_id": "inv-notify-run-2",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-run-2",
            "prompt_chars": 20,
            "mode": "shadow",
            "observed_state": "running",
            "would_notify": True,
            "would_inject": False,
            "candidates": [],
            "candidate_total": 0,
            "accepted_sources": [],
            "rejection_reasons": {},
            "skip_reason": None,
            "elapsed_ms": 2.5,
            "truncated": False,
        },
        _begin_rec("inv-notify-req-1"),
        {
            "ts": "2026-11-20T10:00:07+00:00",
            "record_type": "decision",
            "invocation_id": "inv-notify-req-1",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-req-1",
            "prompt_chars": 20,
            "mode": "shadow",
            "observed_state": "requested",
            "would_notify": True,
            "would_inject": False,
            "candidates": [],
            "candidate_total": 0,
            "accepted_sources": [],
            "rejection_reasons": {},
            "skip_reason": None,
            "elapsed_ms": 3.0,
            "truncated": False,
        },
        _begin_rec("inv-notify-unavail-1"),
        {
            "ts": "2026-11-20T10:00:08+00:00",
            "record_type": "decision",
            "invocation_id": "inv-notify-unavail-1",
            "session_hash": "sess-1",
            "prompt_sha256": "sha-unavail-1",
            "prompt_chars": 20,
            "mode": "shadow",
            "observed_state": "unavailable",
            "would_notify": True,
            "would_inject": False,
            "candidates": [],
            "candidate_total": 0,
            "accepted_sources": [],
            "rejection_reasons": {},
            "skip_reason": None,
            "elapsed_ms": 3.5,
            "truncated": False,
        },
    ]
    (shadow_dir / "shadow-20261120.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )

    direct_neg_out = tmp_path / "direct" / "negatives.json"
    cli_neg_out = tmp_path / "cli" / "negatives.json"
    cli_md_out = tmp_path / "cli" / "report.md"

    direct_count = export_negative_candidates(shadow_dir, direct_neg_out)
    cli_json_res = _run_cli(
        "--shadow-dir",
        str(shadow_dir),
        "--format",
        "json",
        "--export-negatives",
        str(cli_neg_out),
    )
    cli_md_res = _run_cli(
        "--shadow-dir",
        str(shadow_dir),
        "--format",
        "md",
        "--out",
        str(cli_md_out),
    )

    # AC-ASSERT: ACP35_S04_2 負例匯出權限 0600、預設不含 prompt_text、每筆含布林 truncated（舊格式回退 False）
    assert direct_count == 4
    for neg_path in (direct_neg_out, cli_neg_out):
        assert stat.S_IMODE(neg_path.stat().st_mode) == 0o600
        exported = json.loads(neg_path.read_text(encoding="utf-8"))
        assert exported["exported_count"] == 4
        assert all("prompt_text" not in item for item in exported["records"])
        assert all("truncated" in item and isinstance(item["truncated"], bool) for item in exported["records"])
        truncated_by_id = {item["invocation_id"]: item["truncated"] for item in exported["records"]}
        assert truncated_by_id == {
            "inv-new-full": False,
            "inv-new-trunc1": True,
            "inv-new-trunc3": True,
            "inv-legacy": False,
        }

    # AC-ASSERT: ACP35_S04_2 analyze_shadow_dir 與 CLI JSON 精確還原截斷前候選總數、入選來源與拒絕原因
    assert cli_json_res.returncode == 0, cli_json_res.stderr
    cli_payload = json.loads(cli_json_res.stdout)
    direct_payload = analyze_shadow_dir(shadow_dir).to_dict()
    assert cli_payload == direct_payload

    cands = cli_payload["candidates"]
    assert cands["total"] == 12
    assert cands["accepted"] == 4
    assert cands["rejected"] == 8
    assert cands["accepted_sources"] == {"approved/guide.md": 3, "approved/extra.md": 1}
    assert cands["rejection_reasons"] == {
        "coverage": 2,
        "low_score": 2,
        "max_hints": 2,
        "superseded": 1,
        "too_long": 1,
    }
    top_by_doc = {item["document"]: item for item in cands["top_candidates"]}
    assert top_by_doc["approved/guide.md"]["accepted"] == 3
    assert top_by_doc["approved/extra.md"]["accepted"] == 1

    # AC-ASSERT: ACP35_S04_2 would_notify 按 observed_state 統計分佈正確
    assert cli_payload["decisions"]["would_notify"] == 4
    assert cli_payload["decisions"]["would_notify_by_state"] == {
        "running": 2,
        "requested": 1,
        "unavailable": 1,
    }

    # AC-ASSERT: ACP35_S04_2 Markdown 報表包含 Accepted Sources 與 Would-Notify 狀態分佈，且維持 D14 邊界於最末段
    assert cli_md_res.returncode == 0, cli_md_res.stderr
    assert stat.S_IMODE(cli_md_out.stat().st_mode) == 0o600
    md_text = cli_md_out.read_text(encoding="utf-8")
    assert "Accepted Sources" in md_text
    assert "Would-Notify" in md_text
    assert "running" in md_text
    assert "requested" in md_text
    assert "unavailable" in md_text
    h2_headings = [line for line in md_text.splitlines() if line.startswith("## ")]
    assert h2_headings[-1] == "## 無法偵測之遺失邊界（D14）"
