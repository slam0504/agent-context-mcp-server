"""Documentation, example config, and CLI flag parity tests for M9 (ACINS_S07_1)."""
from __future__ import annotations

import getpass
import re
import subprocess
from pathlib import Path

from agent_context.config.loader import load_config
from tests.installer_support import BASH_BIN, REPO_ROOT, record_data_source

README_PATH = REPO_ROOT / "README.md"
HOSTS_README_PATH = REPO_ROOT / "docs" / "hosts" / "README.md"
HOSTS_LEGACY_PATH = REPO_ROOT / "docs" / "hosts" / "claude-code-and-codex.md"
EXAMPLE_CONFIG_PATH = REPO_ROOT / "config" / "sources.local.example.yaml"
CONFIG_DIR = REPO_ROOT / "config"
INSTALL_SH = REPO_ROOT / "install.sh"
UNINSTALL_SH = REPO_ROOT / "uninstall.sh"

USERS_PREFIX = "/" + "Users/"
STRICT_EXAMPLE_USERS_RE = re.compile(re.escape(USERS_PREFIX) + r"example(?:/|(?![A-Za-z0-9_-]))")
COMPAT_PLACEHOLDER_USERS_RE = re.compile(
    re.escape(USERS_PREFIX)
    + r"(?:example(?![A-Za-z0-9_-])|me(?![A-Za-z0-9_-])|someone(?![A-Za-z0-9_-])|x/)"
)
LONG_FLAG_RE = re.compile(r"(?<![A-Za-z0-9-])(--[a-z][a-z0-9-]*)")
FENCED_BLOCK_RE = re.compile(r"```([^\n]*)\n(.*?)```", re.DOTALL)

ADAPTER_CONTRACT_FUNCTIONS: tuple[str, ...] = (
    "agent_<id>_label",
    "agent_<id>_cli_bin",
    "agent_<id>_mcp_config_relpath",
    "agent_<id>_mcp_config_format",
    "agent_<id>_hooks_support",
    "agent_<id>_source_kinds",
)

FORBIDDEN_MCP_SNIPPET_TOKENS: tuple[str, ...] = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


def _run_help(script: Path) -> set[str]:
    proc = subprocess.run(
        [BASH_BIN, str(script), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"{script.name} --help failed ({proc.returncode}): {proc.stderr}"
    flags = set(LONG_FLAG_RE.findall(proc.stdout))
    assert flags, f"no long flags parsed from {script.name} --help"
    return flags


def _extract_fenced_blocks(markdown: str) -> list[tuple[str, str]]:
    return [(lang.strip(), body) for lang, body in FENCED_BLOCK_RE.findall(markdown)]


def _join_shell_continuations(block: str) -> list[str]:
    joined: list[str] = []
    current = ""
    for raw_line in block.splitlines():
        stripped = raw_line.rstrip()
        if stripped.endswith("\\"):
            current += stripped[:-1] + " "
        else:
            current += stripped
            joined.append(current)
            current = ""
    if current:
        joined.append(current)
    return joined


def _extract_script_command_flags(markdown: str, script_name: str) -> set[str]:
    found: set[str] = set()
    script_pat = re.compile(rf"(?:^|[\s/]){re.escape(script_name)}(?:\s|$)")
    for _lang, body in _extract_fenced_blocks(markdown):
        for cmd_line in _join_shell_continuations(body):
            stripped = cmd_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if script_pat.search(stripped):
                found.update(LONG_FLAG_RE.findall(stripped))
    return found


def _extract_section_by_heading_markers(markdown: str, markers: tuple[str, ...]) -> str:
    lines = markdown.splitlines()
    start_idx: int | None = None
    heading_level = 0
    in_fence = False
    for idx, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if not m:
            continue
        title = m.group(2)
        if any(marker in title for marker in markers):
            start_idx = idx
            heading_level = len(m.group(1))
            break
    assert start_idx is not None, f"missing markdown section matching any of {markers}"
    end_idx = len(lines)
    in_fence = False
    for idx in range(start_idx + 1, len(lines)):
        if lines[idx].lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+", lines[idx])
        if m and len(m.group(1)) <= heading_level:
            end_idx = idx
            break
    return "\n".join(lines[start_idx:end_idx])


def _assert_no_sensitive_paths(path: Path, *, strict_example_only: bool) -> None:
    text = path.read_text(encoding="utf-8")
    home_str = str(Path.home())
    username = getpass.getuser()

    home_pat = re.compile(re.escape(home_str) + r"""(?=$|[/\\:\s'"`)\],;])""")
    user_pat = (
        re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(username) + r"(?![A-Za-z0-9_-])")
        if username
        else None
    )
    users_re = STRICT_EXAMPLE_USERS_RE if strict_example_only else COMPAT_PLACEHOLDER_USERS_RE

    for lineno, line in enumerate(text.splitlines(), 1):
        assert not home_pat.search(line), f"{path.name}:{lineno} must not contain real home directory"
        if user_pat is not None:
            assert not user_pat.search(line), f"{path.name}:{lineno} must not contain current username"
        if USERS_PREFIX in line:
            for match in re.finditer(re.escape(USERS_PREFIX), line):
                assert users_re.match(line, match.start()), (
                    f"{path.name}:{lineno} contains non-placeholder home-prefix path: {line.strip()}"
                )


def test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity() -> None:
    record_data_source(
        "ACINS_S07_1",
        "tests.test_installer_docs::test_ACINS_S07_1_agent_neutral_docs_example_config_and_flag_parity",
        "fake",
        "repo docs, config/sources.local.example.yaml, load_config, and install.sh/uninstall.sh --help",
    )

    # 1. Verify config/sources.local.example.yaml loads cleanly and uses agent-neutral defaults.
    assert EXAMPLE_CONFIG_PATH.is_file(), f"missing {EXAMPLE_CONFIG_PATH}"
    example_text = EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
    assert "/ABSOLUTE/PATH/TO/" not in example_text, (
        "sources.local.example.yaml should use /Users/example/... placeholder paths"
    )
    loaded = load_config(CONFIG_DIR, EXAMPLE_CONFIG_PATH)

    # AC-ASSERT: ACINS_S07_1 sources.local.example.yaml loads via load_config with auto_hint off and agent roots optional
    assert loaded.local.auto_hint.mode == "off"
    assert loaded.local.auto_hint.log_prompt_text is False

    roots_by_kind = {root.kind: root for root in loaded.local.roots}
    assert roots_by_kind["approved_memory"].canonical is True
    assert roots_by_kind["approved_memory"].required is True
    assert str(roots_by_kind["approved_memory"].path) == "/Users/example/.config/agent-context/memories/approved"

    assert roots_by_kind["review_memory"].canonical is False
    assert roots_by_kind["review_memory"].required is False
    assert str(roots_by_kind["review_memory"].path) == "/Users/example/.config/agent-context/memories/review"

    for agent_kind in ("claude_auto_memory", "codex_rollout_summaries", "codex_raw_memories"):
        assert agent_kind in roots_by_kind, f"missing {agent_kind} in sources.local.example.yaml"
        assert roots_by_kind[agent_kind].required is False, (
            f"{agent_kind} must have required: false in agent-neutral example config"
        )

    # 2. Capture exact ground-truth CLI flags from install.sh --help and uninstall.sh --help.
    install_help_flags = _run_help(INSTALL_SH)
    uninstall_help_flags = _run_help(UNINSTALL_SH)

    # 3. Verify README.md and docs/hosts/README.md exist and document agent-neutral architecture & flags.
    assert README_PATH.is_file(), f"missing {README_PATH}"
    assert HOSTS_README_PATH.is_file(), f"missing {HOSTS_README_PATH}"
    assert HOSTS_LEGACY_PATH.is_file(), f"missing {HOSTS_LEGACY_PATH}"

    readme_text = README_PATH.read_text(encoding="utf-8")
    hosts_readme_text = HOSTS_README_PATH.read_text(encoding="utf-8")
    legacy_hosts_text = HOSTS_LEGACY_PATH.read_text(encoding="utf-8")

    # AC-ASSERT: ACINS_S07_1 README.md and docs/hosts/README.md document all agents, registry, overrides, and safety defaults
    for doc_name, doc_text in (("README.md", readme_text), ("docs/hosts/README.md", hosts_readme_text)):
        for required_token in (
            "agy",
            "claude",
            "codex",
            "agents.d/",
            "AC_AGENTS_DIR",
            "--approved-memory-dir",
            "--review-memory-dir",
            "auto_hint.mode",
            "log_prompt_text",
            "claude-code-and-codex.md",
            "--config-dir",
            "--local-config",
            "--trust-process-cwd-for",
        ):
            assert required_token in doc_text, f"{doc_name} missing required topic/token: {required_token}"

    assert "docs/hosts/README.md" in readme_text
    assert "docs/hosts/claude-code-and-codex.md" in readme_text

    for fn_sig in ADAPTER_CONTRACT_FUNCTIONS:
        assert fn_sig in hosts_readme_text, f"docs/hosts/README.md missing adapter contract function: {fn_sig}"

    # 4. Flag parity: zero invented flags in install.sh/uninstall.sh commands & option sections,
    #    and every primary --help flag documented in README.md.
    # AC-ASSERT: ACINS_S07_1 documented install.sh and uninstall.sh flags match --help ground truth with zero stale flags
    readme_install_section = _extract_section_by_heading_markers(readme_text, ("install.sh",))
    readme_uninstall_section = _extract_section_by_heading_markers(readme_text, ("uninstall.sh",))
    hosts_install_section = _extract_section_by_heading_markers(hosts_readme_text, ("install.sh",))
    hosts_uninstall_section = _extract_section_by_heading_markers(hosts_readme_text, ("uninstall.sh",))

    for label, section, allowed in (
        ("README.md install.sh section", readme_install_section, install_help_flags),
        ("docs/hosts/README.md install.sh section", hosts_install_section, install_help_flags),
        ("README.md uninstall.sh section", readme_uninstall_section, uninstall_help_flags),
        ("docs/hosts/README.md uninstall.sh section", hosts_uninstall_section, uninstall_help_flags),
    ):
        mentioned = set(LONG_FLAG_RE.findall(section))
        invented = mentioned - allowed
        assert not invented, f"{label} contains unknown/stale flags: {sorted(invented)}"

    for doc_name, doc_text in (("README.md", readme_text), ("docs/hosts/README.md", hosts_readme_text)):
        cmd_install_flags = _extract_script_command_flags(doc_text, "install.sh")
        assert cmd_install_flags <= install_help_flags, (
            f"{doc_name} install.sh command uses unknown flags: {sorted(cmd_install_flags - install_help_flags)}"
        )
        cmd_uninstall_flags = _extract_script_command_flags(doc_text, "uninstall.sh")
        assert cmd_uninstall_flags <= uninstall_help_flags, (
            f"{doc_name} uninstall.sh command uses unknown flags: {sorted(cmd_uninstall_flags - uninstall_help_flags)}"
        )

    readme_install_flags = set(LONG_FLAG_RE.findall(readme_install_section))
    missing_install = install_help_flags - readme_install_flags
    assert not missing_install, f"README.md install.sh section missing --help flags: {sorted(missing_install)}"

    readme_uninstall_flags = set(LONG_FLAG_RE.findall(readme_uninstall_section))
    missing_uninstall = uninstall_help_flags - readme_uninstall_flags
    assert not missing_uninstall, f"README.md uninstall.sh section missing --help flags: {sorted(missing_uninstall)}"

    # 5. Safe MCP snippet check: no MCP config snippet recommends --trust-process-cwd-for or writable subcommands.
    # AC-ASSERT: ACINS_S07_1 MCP config snippets never include --trust-process-cwd-for or writable subcommands
    for doc_name, doc_text in (("README.md", readme_text), ("docs/hosts/README.md", hosts_readme_text)):
        for lang, body in _extract_fenced_blocks(doc_text):
            is_mcp_snippet = (
                "mcpServers" in body
                or "mcp_servers" in body
                or ('"mcp"' in body and "--config-dir" in body)
            )
            if is_mcp_snippet:
                for forbidden in FORBIDDEN_MCP_SNIPPET_TOKENS:
                    assert forbidden not in body, (
                        f"{doc_name} ({lang or 'text'}) MCP snippet must not contain {forbidden!r}"
                    )

    # 6. Path-leak check across README.md, docs/hosts/**, and config/sources.local.example.yaml.
    # AC-ASSERT: ACINS_S07_1 docs and example config contain no real home path, username, or non-example Users-prefixed path
    _assert_no_sensitive_paths(README_PATH, strict_example_only=True)
    _assert_no_sensitive_paths(HOSTS_README_PATH, strict_example_only=True)
    _assert_no_sensitive_paths(EXAMPLE_CONFIG_PATH, strict_example_only=True)
    _assert_no_sensitive_paths(HOSTS_LEGACY_PATH, strict_example_only=False)

    # 7. Legacy host guide remains intact.
    assert "# Claude Code 與 Codex 的 host 設定" in legacy_hosts_text
    assert "## 移除與回退" in legacy_hosts_text
