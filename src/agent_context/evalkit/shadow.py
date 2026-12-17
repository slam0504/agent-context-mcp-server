"""Shadow log analysis and negative-review export (Plan 5 M3 / C4).

Parses UTC-day shadow logs (`shadow-YYYYMMDD.jsonl`) and `.overflow` markers without modifying or
coupling into `agent_context.hooks`. Reports D14 detectable losses across files, summarizes
decisions, candidates, and latencies, and always states D14 undetectable loss boundaries.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

_SHADOW_FILE_RE = re.compile(r"shadow-(\d{8})\.(jsonl|overflow)")
_MAX_TOP_CANDIDATES = 10

UNDETECTABLE_BOUNDARIES: tuple[str, ...] = (
    "連 begin 都未寫成的呼叫無法偵測（例如開檔失敗、磁碟已滿、權限錯誤或寫入失敗，僅 best-effort 寫入 log_event）。",
    "超過保留天數（14 天 retention）而被刪除的 shadow log 檔案無法偵測。",
    "分析時不得將 shadow log 紀錄數（begin 或 decision 數）當成實際 hook 呼叫總數。",
)


@dataclass(frozen=True)
class ShadowReport:
    """Aggregated shadow log analysis report."""

    shadow_dir: str
    files_scanned: int
    records_total: int
    begin_count: int
    decision_count: int
    truncated_count: int
    decisions: dict[str, Any]
    candidates: dict[str, Any]
    latency_ms: dict[str, float | int | None]
    overflow_days: list[str]
    overflow_count: int
    corrupt_lines: int
    unmatched_begins: int
    loss_detected: bool
    undetectable_boundaries: list[str]
    gates: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def percentile(sorted_samples: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of an ascending sequence of samples."""
    if not sorted_samples:
        raise ValueError("percentile requires at least one sample")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"quantile must be in [0.0, 1.0], got {q!r}")
    index = max(0, math.ceil(q * len(sorted_samples)) - 1)
    return float(sorted_samples[index])


def write_private_text(out_path: Path, text: str) -> None:
    """Write text to `out_path` atomically with strict 0o600 permissions (parent dir 0o700)."""
    out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=out_path.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, out_path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise


def _parse_shadow_day(day_str: str) -> date | None:
    try:
        return datetime.strptime(day_str, "%Y%m%d").date()
    except ValueError:
        return None


def _scan_shadow_files(shadow_dir: Path) -> tuple[list[Path], list[str]]:
    if not shadow_dir.exists():
        raise FileNotFoundError(f"shadow directory does not exist: {shadow_dir}")
    if not shadow_dir.is_dir():
        raise NotADirectoryError(f"shadow path is not a directory: {shadow_dir}")

    jsonl_entries: list[tuple[str, Path]] = []
    overflow_dates: set[date] = set()
    for entry in shadow_dir.iterdir():
        if not entry.is_file():
            continue
        match = _SHADOW_FILE_RE.fullmatch(entry.name)
        if match is None:
            continue
        day = _parse_shadow_day(match.group(1))
        if day is None:
            continue
        if match.group(2) == "jsonl":
            jsonl_entries.append((entry.name, entry))
        else:
            overflow_dates.add(day)

    jsonl_entries.sort(key=lambda item: item[0])
    return [path for _, path in jsonl_entries], sorted(d.isoformat() for d in overflow_dates)


def _read_records(jsonl_paths: Sequence[Path]) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    corrupt_lines = 0
    for path in jsonl_paths:
        raw = path.read_bytes()
        for line in raw.decode("utf-8", errors="replace").split("\n"):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                corrupt_lines += 1
                continue
            if not isinstance(parsed, dict):
                corrupt_lines += 1
                continue
            inv_id = parsed.get("invocation_id")
            if inv_id is not None and not isinstance(inv_id, str):
                corrupt_lines += 1
                continue
            records.append(parsed)
    return records, corrupt_lines


def _candidate_label(cand: Mapping[str, Any]) -> str:
    root = cand.get("source_root_id")
    rel = cand.get("relative_path")
    if isinstance(root, str) and root and isinstance(rel, str) and rel:
        return f"{root}/{rel}"
    for fallback in (cand.get("path"), rel, root):
        if isinstance(fallback, str) and fallback:
            return fallback
    return "<unknown>"


def _summarize_decisions(decision_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    would_inject = 0
    would_notify = 0
    no_hint = 0
    skipped = 0
    skip_reasons: Counter[str] = Counter()
    would_notify_by_state: Counter[str] = Counter()

    for rec in decision_records:
        is_inject = bool(rec.get("would_inject"))
        is_notify = bool(rec.get("would_notify"))
        if is_inject:
            would_inject += 1
        if is_notify:
            would_notify += 1
            obs = rec.get("observed_state")
            state_key = obs if isinstance(obs, str) and obs else "unknown"
            would_notify_by_state[state_key] += 1

        skip_reason = rec.get("skip_reason")
        if isinstance(skip_reason, str) and skip_reason:
            skipped += 1
            skip_reasons[skip_reason] += 1
        elif is_notify:
            pass
        elif not is_inject:
            no_hint += 1

    sorted_skips = dict(sorted(skip_reasons.items(), key=lambda item: (-item[1], item[0])))
    sorted_notify_states = dict(sorted(would_notify_by_state.items(), key=lambda item: (-item[1], item[0])))
    outcomes = {
        "would_inject": would_inject,
        "would_notify": would_notify,
        "no_hint": no_hint,
        "skipped": skipped,
    }
    return {
        "would_inject": would_inject,
        "would_notify": would_notify,
        "would_notify_by_state": sorted_notify_states,
        "no_hint": no_hint,
        "skipped": skipped,
        "outcomes": outcomes,
        "skip_reasons": sorted_skips,
    }


def _has_pre_truncation_summary(rec: Mapping[str, Any]) -> bool:
    cand_total = rec.get("candidate_total")
    if not isinstance(cand_total, int) or isinstance(cand_total, bool) or cand_total < 0:
        return False
    acc_sources = rec.get("accepted_sources")
    if not isinstance(acc_sources, list) or not all(isinstance(s, str) and s for s in acc_sources):
        return False
    rej_reasons = rec.get("rejection_reasons")
    if not isinstance(rej_reasons, Mapping):
        return False
    return all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
        for k, v in rej_reasons.items()
    )


def _summarize_candidates(decision_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = 0
    accepted = 0
    rejected = 0
    accepted_sources: Counter[str] = Counter()
    rejection_reasons: Counter[str] = Counter()
    by_doc: dict[str, list[int]] = {}

    for rec in decision_records:
        if _has_pre_truncation_summary(rec):
            cand_total: int = rec["candidate_total"]
            acc_sources: list[str] = rec["accepted_sources"]
            rej_reasons: Mapping[str, int] = rec["rejection_reasons"]

            rec_accepted = len(acc_sources)
            rec_rejected_from_reasons = sum(rej_reasons.values())
            rec_rejected = max(cand_total - rec_accepted, rec_rejected_from_reasons)
            rec_total = rec_accepted + rec_rejected
            if cand_total - rec_accepted > rec_rejected_from_reasons:
                rejection_reasons["unknown"] += cand_total - rec_accepted - rec_rejected_from_reasons

            total += rec_total
            accepted += rec_accepted
            rejected += rec_rejected

            for src in acc_sources:
                accepted_sources[src] += 1
                counts = by_doc.setdefault(src, [0, 0, 0])
                counts[0] += 1
                counts[1] += 1

            for reason, cnt in rej_reasons.items():
                if cnt > 0:
                    rejection_reasons[reason if reason else "unknown"] += cnt

            if isinstance(raw_cands := rec.get("candidates"), list):
                for cand in raw_cands:
                    if isinstance(cand, Mapping) and not bool(cand.get("accepted")):
                        counts = by_doc.setdefault(_candidate_label(cand), [0, 0, 0])
                        counts[0] += 1
                        counts[2] += 1
            continue

        raw_cands = rec.get("candidates")
        if not isinstance(raw_cands, list):
            continue
        for cand in raw_cands:
            if not isinstance(cand, Mapping):
                continue
            total += 1
            label = _candidate_label(cand)
            counts = by_doc.setdefault(label, [0, 0, 0])
            counts[0] += 1
            if bool(cand.get("accepted")):
                accepted += 1
                accepted_sources[label] += 1
                counts[1] += 1
            else:
                rejected += 1
                counts[2] += 1
                reason = cand.get("reject_reason")
                key = reason if isinstance(reason, str) and reason else "unknown"
                rejection_reasons[key] += 1

    top_candidates = [
        {"document": doc, "total": counts[0], "accepted": counts[1], "rejected": counts[2]}
        for doc, counts in sorted(
            by_doc.items(),
            key=lambda item: (-item[1][0], -item[1][1], item[0]),
        )[:_MAX_TOP_CANDIDATES]
    ]
    sorted_accepted = dict(sorted(accepted_sources.items(), key=lambda item: (-item[1], item[0])))
    sorted_reasons = dict(sorted(rejection_reasons.items(), key=lambda item: (-item[1], item[0])))
    return {
        "total": total,
        "accepted": accepted,
        "rejected": rejected,
        "accepted_sources": sorted_accepted,
        "rejection_reasons": sorted_reasons,
        "top_candidates": top_candidates,
    }


def _summarize_latency(decision_records: Sequence[Mapping[str, Any]]) -> dict[str, float | int | None]:
    samples: list[float] = []
    for rec in decision_records:
        val = rec.get("elapsed_ms")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
            samples.append(float(val))
    samples.sort()
    if not samples:
        return {"count": 0, "min": None, "p50": None, "p95": None, "max": None}
    return {
        "count": len(samples),
        "min": samples[0],
        "p50": percentile(samples, 0.50),
        "p95": percentile(samples, 0.95),
        "max": samples[-1],
    }


def _build_loss_gates(
    *, overflow_days: Sequence[str], corrupt_lines: int, unmatched_begins: int,
) -> list[dict[str, Any]]:
    overflow_count = len(overflow_days)
    overflow_detail = (
        f"發現 {overflow_count} 日達每日容量上限：{', '.join(overflow_days)}"
        if overflow_count
        else "無每日容量溢位（.overflow）標記"
    )
    corrupt_detail = (
        f"發現 {corrupt_lines} 筆無法解析、非 JSON 物件或欄位無效的壞行"
        if corrupt_lines
        else "無壞行"
    )
    unmatched_detail = (
        f"跨檔配對後仍有 {unmatched_begins} 筆 begin 缺少對應 decision"
        if unmatched_begins
        else "所有 begin 皆已跨檔配對到 decision"
    )
    return [
        {
            "name": "shadow_overflow_days",
            "threshold": "== 0",
            "observed": overflow_count,
            "status": "pass" if overflow_count == 0 else "fail",
            "detail": overflow_detail,
        },
        {
            "name": "shadow_corrupt_lines",
            "threshold": "== 0",
            "observed": corrupt_lines,
            "status": "pass" if corrupt_lines == 0 else "fail",
            "detail": corrupt_detail,
        },
        {
            "name": "shadow_unmatched_begins",
            "threshold": "== 0",
            "observed": unmatched_begins,
            "status": "pass" if unmatched_begins == 0 else "fail",
            "detail": unmatched_detail,
        },
    ]


def _valid_invocation_id(record: Mapping[str, Any]) -> str | None:
    inv_id = record.get("invocation_id")
    if isinstance(inv_id, str) and inv_id:
        return inv_id
    return None


def analyze_shadow_dir(shadow_dir: Path) -> ShadowReport:
    """Analyze all `shadow-YYYYMMDD.jsonl` and `.overflow` files inside `shadow_dir`."""
    jsonl_paths, overflow_days = _scan_shadow_files(shadow_dir)
    records, corrupt_lines = _read_records(jsonl_paths)

    begin_records = [r for r in records if r.get("record_type") == "begin"]
    decision_records = [r for r in records if r.get("record_type") == "decision"]
    decided_ids = {
        inv_id
        for r in decision_records
        if (inv_id := _valid_invocation_id(r)) is not None
    }
    unmatched_begins = sum(
        1
        for r in begin_records
        if (inv_id := _valid_invocation_id(r)) is None or inv_id not in decided_ids
    )
    truncated_count = sum(1 for r in records if bool(r.get("truncated")))
    overflow_count = len(overflow_days)
    loss_detected = bool(overflow_count > 0 or corrupt_lines > 0 or unmatched_begins > 0)

    return ShadowReport(
        shadow_dir=str(shadow_dir),
        files_scanned=len(jsonl_paths),
        records_total=len(records),
        begin_count=len(begin_records),
        decision_count=len(decision_records),
        truncated_count=truncated_count,
        decisions=_summarize_decisions(decision_records),
        candidates=_summarize_candidates(decision_records),
        latency_ms=_summarize_latency(decision_records),
        overflow_days=overflow_days,
        overflow_count=overflow_count,
        corrupt_lines=corrupt_lines,
        unmatched_begins=unmatched_begins,
        loss_detected=loss_detected,
        undetectable_boundaries=list(UNDETECTABLE_BOUNDARIES),
        gates=_build_loss_gates(
            overflow_days=overflow_days,
            corrupt_lines=corrupt_lines,
            unmatched_begins=unmatched_begins,
        ),
    )


def render_shadow_markdown(report: ShadowReport) -> str:
    """Render a `ShadowReport` as a Markdown report."""
    lat = report.latency_ms
    dec = report.decisions
    cand = report.candidates

    def _fmt_ms(value: float | int | None) -> str:
        return "n/a" if value is None else f"{value:.1f} ms"

    lines = [
        "# Shadow Log 分析報告",
        "",
        f"- 目錄：`{report.shadow_dir}`",
        f"- 掃描檔案數（`.jsonl`）：{report.files_scanned}",
        f"- 有效紀錄總數：{report.records_total}（`begin`: {report.begin_count}、`decision`: {report.decision_count}、`truncated`: {report.truncated_count}）",
        f"- 可偵測遺失：{'是' if report.loss_detected else '否'}",
        "",
        "## D14 可偵測遺失檢查",
        "",
        "| 項目 | 門檻 | 觀測值 | 狀態 | 說明 |",
        "|---|---|---|---|---|",
    ]
    for gate in report.gates:
        lines.append(
            f"| {gate['name']} | {gate['threshold']} | {gate['observed']} | {gate['status']} | {gate['detail']} |"
        )

    lines += [
        "",
        "## 決策分布",
        "",
        "| 類型 | 次數 |",
        "|---|---|",
        f"| would_inject | {dec['would_inject']} |",
        f"| would_notify | {dec['would_notify']} |",
        f"| no_hint | {dec['no_hint']} |",
        f"| skipped | {dec['skipped']} |",
    ]
    if dec["skip_reasons"]:
        lines += ["", "### Skip Reasons", "", "| 原因 | 次數 |", "|---|---|"]
        for reason, count in dec["skip_reasons"].items():
            lines.append(f"| `{reason}` | {count} |")
    if dec.get("would_notify_by_state"):
        lines += ["", "### Would-Notify Observed States", "", "| 狀態 | 次數 |", "|---|---|"]
        for state, count in dec["would_notify_by_state"].items():
            lines.append(f"| `{state}` | {count} |")

    lines += [
        "",
        "## 候選統計",
        "",
        f"- 總候選數：{cand['total']}（accepted: {cand['accepted']}、rejected: {cand['rejected']}）",
    ]
    if cand["top_candidates"]:
        lines += ["", "### 高頻候選文件", "", "| 文件 | 總出現 | accepted | rejected |", "|---|---|---|---|"]
        for item in cand["top_candidates"]:
            lines.append(f"| `{item['document']}` | {item['total']} | {item['accepted']} | {item['rejected']} |")
    if cand.get("accepted_sources"):
        lines += ["", "### Accepted Sources", "", "| 來源 | 次數 |", "|---|---|"]
        for source, count in cand["accepted_sources"].items():
            lines.append(f"| `{source}` | {count} |")
    if cand["rejection_reasons"]:
        lines += ["", "### Rejection Reasons", "", "| 原因 | 次數 |", "|---|---|"]
        for reason, count in cand["rejection_reasons"].items():
            lines.append(f"| `{reason}` | {count} |")

    lines += [
        "",
        "## 延遲摘要",
        "",
        "| 樣本數 | min | p50 | p95 | max |",
        "|---|---|---|---|---|",
        f"| {lat['count']} | {_fmt_ms(lat['min'])} | {_fmt_ms(lat['p50'])} | {_fmt_ms(lat['p95'])} | {_fmt_ms(lat['max'])} |",
        "",
        "## 無法偵測之遺失邊界（D14）",
        "",
        *(f"- {boundary}" for boundary in report.undetectable_boundaries),
    ]
    return "\n".join(lines) + "\n"


def export_negative_candidates(shadow_dir: Path, out_path: Path) -> int:
    """Export evaluated shadow decision records for negative-example review with 0o600 permissions.

    Excludes skipped records and dirty-index notices; preserves `prompt_text` only when the
    source shadow record already contains it.
    """
    jsonl_paths, _ = _scan_shadow_files(shadow_dir)
    records, _ = _read_records(jsonl_paths)
    exported: list[dict[str, Any]] = []
    for rec in records:
        if rec.get("record_type") != "decision":
            continue
        skip_reason = rec.get("skip_reason")
        if (isinstance(skip_reason, str) and skip_reason) or bool(rec.get("would_notify")):
            continue
        item: dict[str, Any] = {
            "ts": rec.get("ts"),
            "invocation_id": rec.get("invocation_id"),
            "session_hash": rec.get("session_hash"),
            "prompt_sha256": rec.get("prompt_sha256"),
            "prompt_chars": rec.get("prompt_chars"),
            "would_inject": bool(rec.get("would_inject")),
            "truncated": bool(rec.get("truncated", False)),
            "candidates": rec.get("candidates") if isinstance(rec.get("candidates"), list) else [],
        }
        if "prompt_text" in rec:
            item["prompt_text"] = rec["prompt_text"]
        exported.append(item)

    payload = {
        "shadow_dir": str(shadow_dir),
        "exported_count": len(exported),
        "records": exported,
    }
    write_private_text(out_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return len(exported)
