"""Tests for shadow log analysis and negative-review export (Plan 5 M3 / C4)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agent_context.evalkit.shadow import (
    ShadowReport,
    _summarize_decisions,
    analyze_shadow_dir,
    export_negative_candidates,
    percentile,
    render_shadow_markdown,
    write_private_text,
)

# Independent copy of D14 undetectable loss boundaries from docs/hosts/claude-code-and-codex.md.
# Never import UNDETECTABLE_BOUNDARIES from the implementation under test.
EXPECTED_D14_UNDETECTABLE_BOUNDARIES: list[str] = [
    "連 begin 都未寫成的呼叫無法偵測（例如開檔失敗、磁碟已滿、權限錯誤或寫入失敗，僅 best-effort 寫入 log_event）。",
    "超過保留天數（14 天 retention）而被刪除的 shadow log 檔案無法偵測。",
    "分析時不得將 shadow log 紀錄數（begin 或 decision 數）當成實際 hook 呼叫總數。",
]


def _write_jsonl(path: Path, lines: list[dict | str]) -> None:
    chunks: list[str] = []
    for item in lines:
        if isinstance(item, str):
            chunks.append(item)
        else:
            chunks.append(json.dumps(item, ensure_ascii=False))
    path.write_text("\n" + "\n".join(chunks) + "\n", encoding="utf-8")


def _begin(inv_id: str, ts: str = "2026-11-20T23:59:59+00:00") -> dict:
    return {
        "ts": ts,
        "record_type": "begin",
        "invocation_id": inv_id,
        "session_hash": "sess-1",
        "mode": "shadow",
    }


def _decision(
    inv_id: str,
    *,
    ts: str = "2026-11-20T23:59:59+00:00",
    would_inject: bool = False,
    would_notify: bool = False,
    skip_reason: str | None = None,
    candidates: list[dict] | None = None,
    elapsed_ms: float = 12.5,
    truncated: bool = False,
    prompt_text: str | None = None,
) -> dict:
    rec: dict = {
        "ts": ts,
        "record_type": "decision",
        "invocation_id": inv_id,
        "session_hash": "sess-1",
        "prompt_sha256": f"sha-{inv_id}",
        "prompt_chars": 24,
        "mode": "shadow",
        "observed_state": "clean" if not would_notify else "requested",
        "reason": None,
        "would_notify": would_notify,
        "would_inject": would_inject,
        "candidates": candidates or [],
        "dedup_applied": False,
        "skip_reason": skip_reason,
        "elapsed_ms": elapsed_ms,
        "ranker_version": "r1",
        "hint_version": "h0-uncalibrated",
        "index_generation": 1,
        "truncated": truncated,
    }
    if prompt_text is not None:
        rec["prompt_text"] = prompt_text
    return rec


def test_empty_directory_returns_zero_report_with_undetectable_boundaries(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()

    report = analyze_shadow_dir(shadow_dir)

    assert isinstance(report, ShadowReport)
    assert report.files_scanned == 0
    assert report.records_total == 0
    assert report.begin_count == 0
    assert report.decision_count == 0
    assert report.truncated_count == 0
    assert report.overflow_days == []
    assert report.overflow_count == 0
    assert report.corrupt_lines == 0
    assert report.unmatched_begins == 0
    assert report.loss_detected is False
    assert report.latency_ms == {"count": 0, "min": None, "p50": None, "p95": None, "max": None}
    assert report.decisions["would_notify_by_state"] == {}
    assert report.candidates == {
        "total": 0,
        "accepted": 0,
        "rejected": 0,
        "accepted_sources": {},
        "rejection_reasons": {},
        "top_candidates": [],
    }
    assert report.undetectable_boundaries == EXPECTED_D14_UNDETECTABLE_BOUNDARIES
    assert report.to_dict()["undetectable_boundaries"] == EXPECTED_D14_UNDETECTABLE_BOUNDARIES
    assert all(g["status"] == "pass" for g in report.gates)


def test_missing_or_file_shadow_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        analyze_shadow_dir(tmp_path / "missing")
    file_path = tmp_path / "not_a_dir"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        analyze_shadow_dir(file_path)


def test_cross_utc_midnight_pairing_across_files_is_matched(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(shadow_dir / "shadow-20261120.jsonl", [_begin("cross-1", "2026-11-20T23:59:59+00:00")])
    _write_jsonl(
        shadow_dir / "shadow-20261121.jsonl",
        [_decision("cross-1", ts="2026-11-21T00:00:01+00:00", would_inject=True)],
    )

    report = analyze_shadow_dir(shadow_dir)

    assert report.files_scanned == 2
    assert report.begin_count == 1
    assert report.decision_count == 1
    assert report.unmatched_begins == 0
    assert report.loss_detected is False


def test_missing_decision_counts_unmatched_begin_and_triggers_gate(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(
        shadow_dir / "shadow-20261120.jsonl",
        [
            _begin("matched-1"),
            _decision("matched-1"),
            _begin("orphan-1"),
            {"ts": "2026-11-20T12:00:00+00:00", "record_type": "begin"},  # missing invocation_id
            {"ts": "2026-11-20T12:00:01+00:00", "record_type": "decision"},  # None must not match None
        ],
    )

    report = analyze_shadow_dir(shadow_dir)

    assert report.begin_count == 3
    assert report.decision_count == 2
    assert report.unmatched_begins == 2
    assert report.loss_detected is True
    gate = next(g for g in report.gates if g["name"] == "shadow_unmatched_begins")
    assert gate["status"] == "fail"
    assert gate["observed"] == 2
    assert gate["threshold"] == "== 0"
    assert set(gate) == {"name", "threshold", "observed", "status", "detail"}


def test_corrupt_lines_and_unrelated_files(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(
        shadow_dir / "shadow-20261120.jsonl",
        [
            "",
            "   ",
            "{broken json",
            "[1, 2, 3]",
            '"just a string"',
            _begin("ok-1"),
            _decision("ok-1", truncated=True),
        ],
    )
    # Must ignore unrelated or invalid-date filenames
    (shadow_dir / "notes.txt").write_text("corrupt\n", encoding="utf-8")
    (shadow_dir / "shadow-20261399.jsonl").write_text("bad date\n", encoding="utf-8")
    (shadow_dir / "shadow-2026112.jsonl").write_text("bad shape\n", encoding="utf-8")
    (shadow_dir / "shadow-20261120.jsonl.bak").write_text("bak\n", encoding="utf-8")

    report = analyze_shadow_dir(shadow_dir)

    assert report.files_scanned == 1
    assert report.records_total == 2
    assert report.truncated_count == 1
    assert report.corrupt_lines == 3
    assert report.unmatched_begins == 0
    assert report.loss_detected is True
    gate = next(g for g in report.gates if g["name"] == "shadow_corrupt_lines")
    assert gate["status"] == "fail"
    assert gate["observed"] == 3


def test_overflow_markers_including_orphan_overflow_only_day(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(shadow_dir / "shadow-20261120.jsonl", [_begin("a"), _decision("a")])
    (shadow_dir / "shadow-20261120.overflow").write_bytes(b"")
    (shadow_dir / "shadow-20261122.overflow").write_bytes(b"")  # orphan .overflow without .jsonl
    (shadow_dir / "shadow-20261399.overflow").write_bytes(b"")  # invalid date ignored

    report = analyze_shadow_dir(shadow_dir)

    assert report.files_scanned == 1
    assert report.overflow_days == ["2026-11-20", "2026-11-22"]
    assert report.overflow_count == 2
    assert report.loss_detected is True
    gate = next(g for g in report.gates if g["name"] == "shadow_overflow_days")
    assert gate["status"] == "fail"
    assert gate["observed"] == 2


def test_decisions_candidates_and_latency_statistics(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    cands_1 = [
        {"source_root_id": "approved", "relative_path": "guide.md", "accepted": True, "reject_reason": None},
        {"source_root_id": "approved", "relative_path": "old.md", "accepted": False, "reject_reason": "superseded"},
    ]
    cands_2 = [
        {"source_root_id": "approved", "relative_path": "guide.md", "accepted": False, "reject_reason": "low_score"},
    ]
    _write_jsonl(
        shadow_dir / "shadow-20261120.jsonl",
        [
            _begin("1"),
            _decision("1", would_inject=True, candidates=cands_1, elapsed_ms=10.0),
            _begin("2"),
            _decision("2", would_inject=False, candidates=cands_2, elapsed_ms=20.0),
            _begin("3"),
            _decision("3", would_notify=True, elapsed_ms=30.0),
            _begin("4"),
            _decision("4", skip_reason="skip:short_prompt", elapsed_ms=40.0),
            _begin("5"),
            _decision("5", skip_reason="skip:slash_command", elapsed_ms=100.0),
        ],
    )

    report = analyze_shadow_dir(shadow_dir)
    data = report.to_dict()

    assert data["decisions"]["would_inject"] == 1
    assert data["decisions"]["would_notify"] == 1
    assert data["decisions"]["no_hint"] == 1
    assert data["decisions"]["skipped"] == 2
    assert data["decisions"]["skip_reasons"] == {"skip:short_prompt": 1, "skip:slash_command": 1}
    assert data["candidates"]["total"] == 3
    assert data["candidates"]["accepted"] == 1
    assert data["candidates"]["rejected"] == 2
    assert data["candidates"]["rejection_reasons"] == {"superseded": 1, "low_score": 1}
    assert data["candidates"]["top_candidates"][0] == {
        "document": "approved/guide.md",
        "total": 2,
        "accepted": 1,
        "rejected": 1,
    }
    assert data["latency_ms"] == {
        "count": 5,
        "min": 10.0,
        "p50": 30.0,
        "p95": 100.0,
        "max": 100.0,
    }
    assert percentile([10.0, 20.0, 30.0, 40.0], 0.5) == 20.0


def test_undetectable_boundaries_locked_in_report_and_markdown(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()

    report = analyze_shadow_dir(shadow_dir)
    report_dict = report.to_dict()
    serialized = json.loads(json.dumps(report_dict, ensure_ascii=False))
    md = render_shadow_markdown(report)

    # Independently lock all three D14 boundary statements in JSON and Markdown.
    assert report.undetectable_boundaries == EXPECTED_D14_UNDETECTABLE_BOUNDARIES
    assert report_dict["undetectable_boundaries"] == EXPECTED_D14_UNDETECTABLE_BOUNDARIES
    assert serialized["undetectable_boundaries"] == EXPECTED_D14_UNDETECTABLE_BOUNDARIES

    md_lines = md.splitlines()
    heading = "## 無法偵測之遺失邊界（D14）"
    assert heading in md_lines
    section_lines = [line for line in md_lines[md_lines.index(heading) + 1 :] if line.strip()]
    assert section_lines == [f"- {item}" for item in EXPECTED_D14_UNDETECTABLE_BOUNDARIES]


def test_non_string_and_empty_invocation_id_handled_safely(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(
        shadow_dir / "shadow-20261120.jsonl",
        [
            {"record_type": "decision", "invocation_id": {}},
            {"record_type": "begin", "invocation_id": []},
            {"record_type": "decision", "invocation_id": 123},
            {"record_type": "begin", "invocation_id": ""},
            {"record_type": "decision", "invocation_id": ""},
            _begin("ok-1"),
            _decision("ok-1"),
        ],
    )

    report = analyze_shadow_dir(shadow_dir)

    assert report.corrupt_lines == 3
    assert report.begin_count == 2
    assert report.decision_count == 2
    assert report.records_total == 4
    assert report.unmatched_begins == 1
    assert report.loss_detected is True
    corrupt_gate = next(g for g in report.gates if g["name"] == "shadow_corrupt_lines")
    assert corrupt_gate["status"] == "fail"
    assert corrupt_gate["observed"] == 3

    out_path = tmp_path / "neg.json"
    exported_count = export_negative_candidates(shadow_dir, out_path)
    assert exported_count == 2
    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert [item["invocation_id"] for item in exported["records"]] == ["", "ok-1"]


def test_export_negative_candidates_permissions_and_prompt_privacy(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    _write_jsonl(
        shadow_dir / "shadow-20261120.jsonl",
        [
            _begin("inj"),
            _decision(
                "inj",
                would_inject=True,
                candidates=[
                    {"source_root_id": "approved", "relative_path": "a.md", "accepted": True, "reject_reason": None},
                ],
            ),
            _begin("with-text"),
            _decision(
                "with-text",
                would_inject=False,
                candidates=[
                    {
                        "source_root_id": "approved",
                        "relative_path": "b.md",
                        "accepted": False,
                        "reject_reason": "low_score",
                    },
                ],
                prompt_text="explicitly logged prompt",
            ),
            _begin("skipped"),
            _decision("skipped", skip_reason="skip:short_prompt"),
            _begin("notify"),
            _decision("notify", would_notify=True),
        ],
    )

    out_path = tmp_path / "exports" / "negatives.json"
    old_umask = os.umask(0o022)
    try:
        count = export_negative_candidates(shadow_dir, out_path)
    finally:
        os.umask(old_umask)

    assert count == 2
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600
    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["exported_count"] == 2
    by_id = {item["invocation_id"]: item for item in exported["records"]}
    assert set(by_id) == {"inj", "with-text"}
    assert "prompt_text" not in by_id["inj"]
    assert by_id["with-text"]["prompt_text"] == "explicitly logged prompt"


def test_write_private_text_overwrites_0644_to_0600_atomically_without_tmp_leftovers(tmp_path: Path) -> None:
    target = tmp_path / "existing.txt"
    target.write_text("stale", encoding="utf-8")
    os.chmod(target, 0o644)
    peer = tmp_path / "hardlinked_peer.txt"
    os.link(target, peer)

    old_umask = os.umask(0o022)
    try:
        write_private_text(target, "fresh secret\n")
    finally:
        os.umask(old_umask)

    assert target.read_text(encoding="utf-8") == "fresh secret\n"
    assert peer.read_text(encoding="utf-8") == "stale"
    assert target.stat().st_ino != peer.stat().st_ino
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["existing.txt", "hardlinked_peer.txt"]


def test_summarize_decisions_buckets_missing_or_none_observed_state_under_unknown() -> None:
    summary = _summarize_decisions(
        [
            {"record_type": "decision", "would_notify": True},
            {"record_type": "decision", "would_notify": True, "observed_state": None},
            {"record_type": "decision", "would_notify": True, "observed_state": ""},
            {"record_type": "decision", "would_notify": True, "observed_state": "running"},
        ]
    )

    assert summary["would_notify"] == 4
    assert summary["would_notify_by_state"] == {"unknown": 3, "running": 1}
