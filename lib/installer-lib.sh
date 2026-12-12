# Shared shell library for agent-neutral installer and uninstaller.
# Bash 3.2 compatible (no Bash 4+ associative arrays or array readers); no side effects when sourced.

ac_strip_trailing_slash() {
    local p="${1:-}"
    while [ "${#p}" -gt 1 ] && [ "${p%/}" != "$p" ]; do
        p="${p%/}"
    done
    printf '%s\n' "$p"
}

ac_trim_ws() {
    local val="${1:-}"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    printf '%s\n' "$val"
}

ac_repo_root() {
    local script_dir
    script_dir=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || return 1
    cd -P -- "${script_dir}/.." && pwd -P
}

ac_agents_dir() {
    if [ -n "${AC_AGENTS_DIR:-}" ]; then
        ac_strip_trailing_slash "$AC_AGENTS_DIR"
        return 0
    fi
    local root
    root=$(ac_repo_root) || return 1
    printf '%s/agents.d\n' "$root"
}

ac_valid_agent_id() {
    local id="${1:-}"
    [ -n "$id" ] || return 1
    case "$id" in
        *[!abcdefghijklmnopqrstuvwxyz0123456789_]*) return 1 ;;
        *) return 0 ;;
    esac
}

ac_agent_list() {
    local dir path base id
    dir=$(ac_agents_dir) || return 1
    [ -d "$dir" ] || return 0
    for path in "$dir"/*.sh; do
        [ -f "$path" ] || continue
        base=${path##*/}
        id=${base%.sh}
        if ac_valid_agent_id "$id"; then
            printf '%s\n' "$id"
        fi
    done | LC_ALL=C sort
}

ac_agent_exists() {
    local id="${1:-}"
    ac_valid_agent_id "$id" || return 1
    local dir
    dir=$(ac_agents_dir) || return 1
    [ -f "$dir/${id}.sh" ]
}

_ac_unset_agent_funcs() {
    local id="${1:-}"
    local suffix
    for suffix in label cli_bin mcp_config_relpath mcp_config_format hooks_support source_kinds; do
        unset -f "agent_${id}_${suffix}" 2>/dev/null || true
    done
}

ac_load_agent() {
    local id="${1:-}"
    if ! ac_valid_agent_id "$id"; then
        printf 'Invalid agent id: %s\n' "$id" >&2
        return 1
    fi
    _ac_unset_agent_funcs "$id"

    local dir adapter_file
    dir=$(ac_agents_dir) || {
        _ac_unset_agent_funcs "$id"
        return 1
    }
    adapter_file="$dir/${id}.sh"
    if [ ! -f "$adapter_file" ]; then
        printf 'Unknown agent adapter: %s (expected %s)\n' "$id" "$adapter_file" >&2
        _ac_unset_agent_funcs "$id"
        return 1
    fi

    # shellcheck disable=SC1090
    source "$adapter_file" || {
        printf 'Failed to source agent adapter: %s\n' "$adapter_file" >&2
        _ac_unset_agent_funcs "$id"
        return 1
    }

    local suffix fn_name
    for suffix in label cli_bin mcp_config_relpath mcp_config_format hooks_support source_kinds; do
        fn_name="agent_${id}_${suffix}"
        if [ "$(type -t "$fn_name" 2>/dev/null || true)" != "function" ]; then
            printf 'Agent adapter %s is missing required function: %s\n' "$id" "$fn_name" >&2
            _ac_unset_agent_funcs "$id"
            return 1
        fi
    done

    local label cli_bin relpath fmt hooks
    label=$("agent_${id}_label") || { _ac_unset_agent_funcs "$id"; return 1; }
    cli_bin=$("agent_${id}_cli_bin") || { _ac_unset_agent_funcs "$id"; return 1; }
    relpath=$("agent_${id}_mcp_config_relpath") || { _ac_unset_agent_funcs "$id"; return 1; }
    fmt=$("agent_${id}_mcp_config_format") || { _ac_unset_agent_funcs "$id"; return 1; }
    hooks=$("agent_${id}_hooks_support") || { _ac_unset_agent_funcs "$id"; return 1; }

    if [ -z "$label" ] || [ -z "$cli_bin" ] || [ -z "$relpath" ]; then
        printf 'Agent adapter %s returned empty required metadata\n' "$id" >&2
        _ac_unset_agent_funcs "$id"
        return 1
    fi

    case "$fmt" in
        json|toml) ;;
        *)
            printf 'Agent adapter %s has invalid mcp_config_format: %s (expected json or toml)\n' "$id" "$fmt" >&2
            _ac_unset_agent_funcs "$id"
            return 1
            ;;
    esac

    case "$hooks" in
        yes|no) ;;
        *)
            printf 'Agent adapter %s has invalid hooks_support: %s (expected yes or no)\n' "$id" "$hooks" >&2
            _ac_unset_agent_funcs "$id"
            return 1
            ;;
    esac
}

_ac_agent_call() {
    local id="${1:-}"
    local field="${2:-}"
    ac_valid_agent_id "$id" || {
        printf 'Invalid agent id: %s\n' "$id" >&2
        return 1
    }
    ac_load_agent "$id" || return 1
    "agent_${id}_${field}"
}

ac_agent_label() {
    _ac_agent_call "${1:-}" "label"
}

ac_agent_cli_bin() {
    _ac_agent_call "${1:-}" "cli_bin"
}

ac_agent_mcp_config_relpath() {
    _ac_agent_call "${1:-}" "mcp_config_relpath"
}

ac_agent_mcp_config_format() {
    _ac_agent_call "${1:-}" "mcp_config_format"
}

ac_agent_hooks_support() {
    _ac_agent_call "${1:-}" "hooks_support"
}

ac_agent_source_kinds() {
    _ac_agent_call "${1:-}" "source_kinds"
}

ac_csv_has() {
    local needle
    needle=$(ac_trim_ws "${1:-}")
    local csv="${2:-}"
    [ -n "$needle" ] || return 1
    [ -n "$csv" ] || return 1

    local old_ifs="$IFS"
    local item trimmed
    local -a parts
    IFS=',' read -r -a parts <<< "$csv"
    IFS="$old_ifs"

    for item in "${parts[@]+"${parts[@]}"}"; do
        trimmed=$(ac_trim_ws "$item")
        if [ "$trimmed" = "$needle" ]; then
            return 0
        fi
    done
    return 1
}

ac_python_bin() {
    local cand resolved
    for cand in python3 python; do
        if resolved=$(command -v "$cand" 2>/dev/null); then
            if "$resolved" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
                printf '%s\n' "$resolved"
                return 0
            fi
        fi
    done
    printf 'Python >= 3.9 is required for installer helpers\n' >&2
    return 1
}

ac_resolve_cli_bin() {
    local bin_name="${1:-}"
    [ -n "$bin_name" ] || return 1
    command -v "$bin_name" 2>/dev/null
}

ac_normalize_agents_csv() {
    local csv="${1:-}"
    if [ -z "$csv" ]; then
        printf 'Agent list must not be empty\n' >&2
        return 2
    fi
    case "$csv" in
        ,*|*,|*,,*)
            printf 'Invalid empty entry in agent list: %s\n' "$csv" >&2
            return 2
            ;;
    esac

    local old_ifs="$IFS"
    local -a parts
    IFS=',' read -r -a parts <<< "$csv"
    IFS="$old_ifs"

    local raw item seen="" out=""
    for raw in "${parts[@]+"${parts[@]}"}"; do
        item=$(ac_trim_ws "$raw")
        if [ -z "$item" ]; then
            printf 'Invalid empty entry in agent list: %s\n' "$csv" >&2
            return 2
        fi
        if ! ac_valid_agent_id "$item"; then
            printf 'Invalid agent id: %s\n' "$item" >&2
            return 2
        fi
        if ! ac_agent_exists "$item"; then
            printf 'Unknown agent: %s\n' "$item" >&2
            return 2
        fi
        case ",${seen}," in
            *",${item},"*) ;;
            *)
                if [ -z "$seen" ]; then
                    seen="$item"
                    out="$item"
                else
                    seen="${seen},${item}"
                    out="${out},${item}"
                fi
                ;;
        esac
    done

    if [ -z "$out" ]; then
        printf 'Agent list must not be empty\n' >&2
        return 2
    fi
    printf '%s\n' "$out"
}
