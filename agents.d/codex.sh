# Agent adapter for Codex.
# Bash 3.2 compatible; no side effects when sourced.

agent_codex_label() {
    printf '%s\n' "Codex"
}

agent_codex_cli_bin() {
    printf '%s\n' "codex"
}

agent_codex_mcp_config_relpath() {
    printf '%s\n' ".codex/config.toml"
}

agent_codex_mcp_config_format() {
    printf '%s\n' "toml"
}

agent_codex_hooks_support() {
    printf '%s\n' "no"
}

agent_codex_source_kinds() {
    printf '%s\n' "codex_rollout_summaries codex_raw_memories"
}
