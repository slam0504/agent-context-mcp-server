# Agent adapter for Pi.
# Bash 3.2 compatible; no side effects when sourced.

agent_pi_label() {
    printf '%s\n' "Pi"
}

agent_pi_cli_bin() {
    printf '%s\n' "pi"
}

agent_pi_mcp_config_relpath() {
    printf '%s\n' ".pi/agent/mcp.json"
}

agent_pi_mcp_config_format() {
    printf '%s\n' "json"
}

agent_pi_hooks_support() {
    printf '%s\n' "yes"
}

agent_pi_source_kinds() {
    :
}
