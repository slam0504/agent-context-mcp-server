# Agent adapter for Antigravity (AGY).
# Bash 3.2 compatible; no side effects when sourced.

agent_agy_label() {
    printf '%s\n' "Antigravity (AGY)"
}

agent_agy_cli_bin() {
    printf '%s\n' "agy"
}

agent_agy_mcp_config_relpath() {
    printf '%s\n' ".gemini/config/mcp_config.json"
}

agent_agy_mcp_config_format() {
    printf '%s\n' "json"
}

agent_agy_hooks_support() {
    printf '%s\n' "no"
}

agent_agy_source_kinds() {
    :
}
