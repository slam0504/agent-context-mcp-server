"""Documentation contract tests for Plan 5 delivery docs and host guide (M7)."""
from __future__ import annotations

import getpass
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parent.parent
PLAN5_DOC = REPO_ROOT / "docs" / "superpowers" / "plans" / "2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md"
HOST_DOC = REPO_ROOT / "docs" / "hosts" / "claude-code-and-codex.md"
THIS_TEST = Path(__file__).resolve()

USERS_PREFIX = "/" + "Users/"
PLACEHOLDER_USERS_RE = re.compile(
    re.escape(USERS_PREFIX)
    + r"(?:example(?![A-Za-z0-9_-])|me(?![A-Za-z0-9_-])|someone(?![A-Za-z0-9_-])|x/)"
)

ALL_FIVE_SCRIPTS = (
    "scripts/eval.py",
    "scripts/shadow_report.py",
    "scripts/bench_latency.py",
    "scripts/bench_sync.py",
    "scripts/verify_mvp.py",
)


def _extract_section(markdown: str, heading: str) -> str:
    pattern = re.compile(rf"^##\s+{re.escape(heading)}\s*$", re.MULTILINE)
    match = pattern.search(markdown)
    assert match is not None, f"缺少章節: ## {heading}"
    start = match.end()
    next_heading = re.search(r"^##\s+", markdown[start:], re.MULTILINE)
    if next_heading is None:
        return markdown[start:]
    return markdown[start : start + next_heading.start()]


def _assert_no_sensitive_paths(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    home_str = str(Path.home())
    username = getpass.getuser()

    home_pat = re.compile(re.escape(home_str) + r"""(?=$|[/\\:\s'"`)\],;])""")
    user_pat = (
        re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(username) + r"(?![A-Za-z0-9_-])")
        if username
        else None
    )

    for lineno, line in enumerate(text.splitlines(), 1):
        assert not home_pat.search(line), f"{path.name}:{lineno} 不得包含真實家目錄"
        if user_pat is not None:
            assert not user_pat.search(line), f"{path.name}:{lineno} 不得包含目前使用者名稱"
        if USERS_PREFIX in line:
            for match in re.finditer(re.escape(USERS_PREFIX), line):
                assert PLACEHOLDER_USERS_RE.match(line, match.start()), (
                    f"{path.name}:{lineno} 出現非佔位符系統家目錄前綴路徑"
                )


def test_plan5_doc_exists_and_lists_all_scripts_and_flags() -> None:
    assert PLAN5_DOC.is_file(), f"找不到 Plan 5 交付文件: {PLAN5_DOC}"
    text = PLAN5_DOC.read_text(encoding="utf-8")

    for script in ALL_FIVE_SCRIPTS:
        assert script in text, f"Plan 5 文件缺少腳本名稱: {script}"

    expected_flags = (
        "freeze",
        "--modes",
        "--baseline",
        "--gates",
        "--shadow-dir",
        "--format",
        "--export-negatives",
        "--fail-on-loss",
        "--suite",
        "--runs",
        "--enforce",
        "--mode",
        "--strict-latency",
        "--pytest-target",
        "--bench-runs",
        "--sync-iterations",
        "--json-out",
    )
    for flag in expected_flags:
        assert flag in text, f"Plan 5 文件缺少 CLI 旗標說明: {flag}"

    assert 'auto_hint.mode: "off"' in text
    assert "h0-uncalibrated" in text
    assert "config/auto-hint.yaml" in text


def test_plan5_doc_records_honest_observed_latency_numbers() -> None:
    text = PLAN5_DOC.read_text(encoding="utf-8")
    verification = _extract_section(text, "自動化驗證方式與實測紀錄")
    limits = _extract_section(text, "限制")

    # M4 r3 smoke run observed hook_no_deadline p95=295.632 ms > 250 ms -> fail
    assert "hook_no_deadline" in verification
    assert "295.632" in verification
    assert "250" in verification
    assert "fail" in verification
    assert "295.632" in limits

    # M4 r3 100-run deadline stress test & M6 r3 verify_mvp observation
    assert "227.002" in verification
    assert "technical_skips=0" in verification or "technical_skips` 為 `0`" in verification or "0/100" in verification
    assert "222.44" in verification or "222.438" in verification

    # Must explicitly state in both verification and limitations sections that latency target is not permanently guaranteed
    latency_negation_re = re.compile(r"不宣稱[^。\n]*(?:已永久達標|效能已達標)")
    assert latency_negation_re.search(verification), "驗證結果章節須明確否定延遲效能已永久達標"
    assert latency_negation_re.search(limits), "限制章節須明確否定延遲效能已永久達標"


def test_plan5_doc_verify_mvp_scratch_scope_does_not_overclaim_pytest_tmpdir() -> None:
    text = PLAN5_DOC.read_text(encoding="utf-8")
    cli_section = _extract_section(text, "各工具 CLI 用法、實際旗標與 Exit Code")
    marker = "### 5. `scripts/verify_mvp.py`"
    assert marker in cli_section
    verify_section = cli_section.split(marker, 1)[1]

    assert ".scratch/verify-mvp/run-*" in verify_section
    assert "tmp_path" in verify_section
    assert "TMPDIR" in verify_section
    assert "未覆寫 `TMPDIR`" in verify_section
    assert "全部暫存" not in verify_section
    assert "不污染系統" not in verify_section


def test_plan5_doc_limitations_section_covers_all_seven_boundaries() -> None:
    text = PLAN5_DOC.read_text(encoding="utf-8")
    limits = _extract_section(text, "限制")

    # 1. Synthetic corpus != real corpus readiness
    assert "合成語料" in limits
    assert "不代表" in limits
    assert "auto_hint" in limits

    # 2. Shipped default remains off / h0-uncalibrated unchanged
    assert 'auto_hint.mode: "off"' in limits
    assert "config/auto-hint.yaml" in limits
    assert "h0-uncalibrated" in limits

    # 3. 60 confirmed shadow negatives & real holdout baseline not yet established
    assert "60" in limits
    assert "shadow" in limits
    assert "baseline" in limits

    # 4. spec 8.4 unexecuted items and G4 r7 unexecuted ("未驗證")
    assert "8.4" in limits
    assert "G4 r7" in limits
    assert "未驗證" in limits

    # 5. D14 undetectable loss boundaries
    assert "D14" in limits
    assert "begin" in limits
    assert "14 天" in limits
    assert "不得把紀錄數當作實際 hook 呼叫數" in limits or "不得將紀錄數當成" in limits

    # 6. reader_under_writer measurement boundary
    assert "reader_under_writer" in limits
    assert "query.engine.search" in limits
    assert "mcp_server.py" in limits
    assert "JSON-RPC" in limits

    # 7. verify_mvp default 5 runs report-only vs 100 runs production stress test
    assert "scripts/verify_mvp.py" in limits
    assert "report-only" in limits
    assert "hook_deadline_technical_skip_rate" in limits
    assert "n/a" in limits
    assert "--runs 100" in limits
    assert "--strict-latency" in limits


def test_host_doc_preserves_restrictions_and_links_plan5_tools() -> None:
    assert HOST_DOC.is_file()
    text = HOST_DOC.read_text(encoding="utf-8")

    # Existing critical restrictions preserved
    assert "auto_hint.mode` 必須維持 `off`" in text
    assert 'mode: "off"' in text
    assert "D14" in text
    assert "連 `begin` 都沒寫成的呼叫" in text
    assert "超過保留天數被刪除的檔案" in text
    assert "不得把紀錄數當成 hook 呼叫數" in text

    # Plan 5 tools section and link added
    assert "2026-12-08-agent-context-plan-5-evaluation-and-benchmarks.md" in text
    for script in ALL_FIVE_SCRIPTS:
        assert script in text, f"host 文件應提及 {script}"
    assert "8.6" in text
    assert "使用者核定" in text


def test_plan5_docs_and_tests_contain_no_sensitive_paths_or_username() -> None:
    _assert_no_sensitive_paths(PLAN5_DOC)
    _assert_no_sensitive_paths(HOST_DOC)
    _assert_no_sensitive_paths(THIS_TEST)
