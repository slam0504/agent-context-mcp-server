# Agent adapter for Claude Code.
# Bash 3.2 compatible; no side effects when sourced.

agent_claude_label() {
    printf '%s\n' "Claude Code"
}

agent_claude_cli_bin() {
    printf '%s\n' "claude"
}

agent_claude_mcp_config_relpath() {
    printf '%s\n' ".claude.json"
}

agent_claude_mcp_config_format() {
    printf '%s\n' "json"
}

agent_claude_hooks_support() {
    printf '%s\n' "yes"
}

agent_claude_source_kinds() {
    printf '%s\n' "claude_auto_memory"
}
