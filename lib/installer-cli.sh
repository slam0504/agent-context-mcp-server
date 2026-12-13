# CLI argument parser, interactive selection menus, and read-only status for agent-neutral installer.
# Bash 3.2 compatible (no Bash 4+ associative arrays, array-reader builtins, or here-strings); no side effects on source.

if [ "$(type -t ac_agent_list 2>/dev/null || true)" != "function" ] || \
   [ "$(type -t ac_normalize_agents_csv 2>/dev/null || true)" != "function" ]; then
    _ac_cli_lib_dir=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    # shellcheck source=lib/installer-lib.sh
    source "${_ac_cli_lib_dir}/installer-lib.sh"
    unset _ac_cli_lib_dir
fi

if [ "$(type -t ac_mcp_status_agents 2>/dev/null || true)" != "function" ]; then
    _ac_cli_lib_dir=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    # shellcheck source=lib/ac-mcp-config.sh
    source "${_ac_cli_lib_dir}/ac-mcp-config.sh"
    unset _ac_cli_lib_dir
fi

ac_cli_usage() {
    local prog_name="${1:-install.sh}"
    printf '%s\n' \
        "Usage: ${prog_name} [OPTIONS]" \
        "" \
        "Agent-neutral installer for agent-context-mcp-server." \
        "" \
        "Options:" \
        '  --agents <csv>                 Comma-separated agent IDs (e.g., agy,claude,codex)' \
        '  --home <dir>                   Target home directory (default: $HOME)' \
        '  --config-dir <dir>             Shared config directory (default: <repo>/config)' \
        '  --local-config <file>          Local sources config path (default: <home>/.config/agent-context/sources.local.yaml)' \
        '  --venv <dir>                   Virtual environment directory' \
        '  --python <path>                Python 3.13+ executable path' \
        '  --approved-memory-dir <dir>    Approved memory directory override' \
        '  --review-memory-dir <dir>      Review memory directory override' \
        '  --scan-root <dir>              Workspace scan root directory override' \
        '  --state-dir <dir>              Runtime state directory override' \
        '  --db-path <file>               SQLite index database path override' \
        '  --with-hooks                   Install hooks for supported agents (e.g., claude)' \
        '  --no-hooks                     Skip installing agent hooks' \
        '  --skip-venv                    Skip virtual environment creation and pip install' \
        '  --skip-rebuild                 Skip initial index rebuild' \
        '  --non-interactive              Run without prompts (requires --agents unless --status or --help)' \
        '  --dry-run                      Preview planned changes without modifying files' \
        '  --backup                       Back up existing conflicting config files before overwriting' \
        '  --status                       Read-only check of agent MCP registration status' \
        '  -h, --help                     Show this help message and exit'
}

ac_cli_reset_options() {
    AC_OPT_AGENTS=""
    AC_OPT_HOME=""
    AC_OPT_CONFIG_DIR=""
    AC_OPT_LOCAL_CONFIG=""
    AC_OPT_VENV=""
    AC_OPT_PYTHON=""
    AC_OPT_APPROVED_MEMORY_DIR=""
    AC_OPT_REVIEW_MEMORY_DIR=""
    AC_OPT_SCAN_ROOT=""
    AC_OPT_STATE_DIR=""
    AC_OPT_DB_PATH=""
    AC_OPT_HOOKS=""
    AC_OPT_SKIP_VENV=0
    AC_OPT_SKIP_REBUILD=0
    AC_OPT_NON_INTERACTIVE=0
    AC_OPT_DRY_RUN=0
    AC_OPT_BACKUP=0
    AC_OPT_STATUS=0
    AC_OPT_HELP=0
    AC_SELECTED_AGENTS=""
    AC_SELECTED_HOOKS=""
}

_ac_cli_set_value_option() {
    local opt_name="${1:-}"
    local opt_val="${2:-}"
    local trimmed
    trimmed=$(ac_trim_ws "$opt_val")
    if [ -z "$trimmed" ]; then
        printf 'Error: option %s requires a non-empty value\n' "$opt_name" >&2
        return 2
    fi

    case "$opt_name" in
        --agents) AC_OPT_AGENTS="$opt_val" ;;
        --home) AC_OPT_HOME="$opt_val" ;;
        --config-dir) AC_OPT_CONFIG_DIR="$opt_val" ;;
        --local-config) AC_OPT_LOCAL_CONFIG="$opt_val" ;;
        --venv) AC_OPT_VENV="$opt_val" ;;
        --python) AC_OPT_PYTHON="$opt_val" ;;
        --approved-memory-dir) AC_OPT_APPROVED_MEMORY_DIR="$opt_val" ;;
        --review-memory-dir) AC_OPT_REVIEW_MEMORY_DIR="$opt_val" ;;
        --scan-root) AC_OPT_SCAN_ROOT="$opt_val" ;;
        --state-dir) AC_OPT_STATE_DIR="$opt_val" ;;
        --db-path) AC_OPT_DB_PATH="$opt_val" ;;
        *)
            printf 'Error: unknown option: %s\n' "$opt_name" >&2
            return 2
            ;;
    esac
    return 0
}

ac_cli_parse_args() {
    ac_cli_reset_options

    local saw_with_hooks=0
    local saw_no_hooks=0
    local arg opt_name opt_val

    while [ "$#" -gt 0 ]; do
        arg="$1"
        case "$arg" in
            --agents=*|--home=*|--config-dir=*|--local-config=*|--venv=*|--python=*|\
            --approved-memory-dir=*|--review-memory-dir=*|--scan-root=*|--state-dir=*|--db-path=*)
                opt_name="${arg%%=*}"
                opt_val="${arg#*=}"
                _ac_cli_set_value_option "$opt_name" "$opt_val" || return $?
                shift
                ;;
            --agents|--home|--config-dir|--local-config|--venv|--python|\
            --approved-memory-dir|--review-memory-dir|--scan-root|--state-dir|--db-path)
                if [ "$#" -lt 2 ]; then
                    printf 'Error: option %s requires a value\n' "$arg" >&2
                    return 2
                fi
                opt_val="$2"
                case "$opt_val" in
                    -*)
                        printf 'Error: option %s requires a value (got %s)\n' "$arg" "$opt_val" >&2
                        return 2
                        ;;
                esac
                _ac_cli_set_value_option "$arg" "$opt_val" || return $?
                shift 2
                ;;
            --with-hooks)
                saw_with_hooks=1
                AC_OPT_HOOKS="yes"
                shift
                ;;
            --no-hooks)
                saw_no_hooks=1
                AC_OPT_HOOKS="no"
                shift
                ;;
            --skip-venv)
                AC_OPT_SKIP_VENV=1
                shift
                ;;
            --skip-rebuild)
                AC_OPT_SKIP_REBUILD=1
                shift
                ;;
            --non-interactive)
                AC_OPT_NON_INTERACTIVE=1
                shift
                ;;
            --dry-run)
                AC_OPT_DRY_RUN=1
                shift
                ;;
            --backup)
                AC_OPT_BACKUP=1
                shift
                ;;
            --status)
                AC_OPT_STATUS=1
                shift
                ;;
            -h|--help)
                AC_OPT_HELP=1
                shift
                ;;
            --with-hooks=*|--no-hooks=*|--skip-venv=*|--skip-rebuild=*|--non-interactive=*|\
            --dry-run=*|--backup=*|--status=*|--help=*)
                opt_name="${arg%%=*}"
                printf 'Error: option %s does not accept a value\n' "$opt_name" >&2
                return 2
                ;;
            -*)
                printf 'Error: unknown option: %s\n' "$arg" >&2
                return 2
                ;;
            *)
                printf 'Error: unexpected argument: %s\n' "$arg" >&2
                return 2
                ;;
        esac
    done

    if [ "$saw_with_hooks" -eq 1 ] && [ "$saw_no_hooks" -eq 1 ]; then
        printf 'Error: --with-hooks and --no-hooks cannot be used together\n' >&2
        return 2
    fi

    if [ "$AC_OPT_NON_INTERACTIVE" -eq 1 ] && [ "$AC_OPT_HELP" -eq 0 ] && [ "$AC_OPT_STATUS" -eq 0 ] && [ -z "$AC_OPT_AGENTS" ]; then
        printf 'Error: --non-interactive requires --agents <csv> (unless --status or --help is specified)\n' >&2
        return 2
    fi

    return 0
}

ac_cli_resolve_effective_home() {
    local raw_home=""
    if [ -n "${AC_OPT_HOME:-}" ]; then
        raw_home="$AC_OPT_HOME"
    elif [ -n "${HOME:-}" ]; then
        raw_home="$HOME"
    fi

    local trimmed
    trimmed=$(ac_trim_ws "$raw_home")
    if [ -z "$trimmed" ]; then
        printf 'Error: home directory is empty (set HOME or pass --home <absolute-path>)\n' >&2
        return 2
    fi

    case "$raw_home" in
        /*) ;;
        *)
            printf 'Error: home directory must be an absolute path: %s\n' "$raw_home" >&2
            return 2
            ;;
    esac

    ac_strip_trailing_slash "$raw_home"
}

_ac_cli_collect_agent_list() {
    local list_out
    list_out=$(ac_agent_list) || return $?
    local nl=$'\n'
    local rest="$list_out"
    local id
    _AC_CLI_AVAIL_AGENTS=()
    while [ -n "$rest" ]; do
        case "$rest" in
            *"$nl"*)
                id="${rest%%"$nl"*}"
                rest="${rest#*"$nl"}"
                ;;
            *)
                id="$rest"
                rest=""
                ;;
        esac
        [ -n "$id" ] || continue
        _AC_CLI_AVAIL_AGENTS[${#_AC_CLI_AVAIL_AGENTS[@]}]="$id"
    done
}

ac_cli_prompt_agents() {
    AC_SELECTED_AGENTS=""

    if [ -n "${AC_OPT_AGENTS:-}" ]; then
        local normalized
        normalized=$(ac_normalize_agents_csv "$AC_OPT_AGENTS") || return $?
        AC_SELECTED_AGENTS="$normalized"
        return 0
    fi

    if [ "${AC_OPT_NON_INTERACTIVE:-0}" -eq 1 ]; then
        printf 'Error: --non-interactive requires --agents <csv>\n' >&2
        return 2
    fi

    _ac_cli_collect_agent_list || return $?
    local count="${#_AC_CLI_AVAIL_AGENTS[@]}"
    if [ "$count" -eq 0 ]; then
        printf 'Error: no registered agents found\n' >&2
        return 2
    fi

    printf 'Available agents:\n'
    local idx=1 id label cli_bin cli_status
    for id in "${_AC_CLI_AVAIL_AGENTS[@]}"; do
        label=$(ac_agent_label "$id") || return 3
        cli_bin=$(ac_agent_cli_bin "$id") || return 3
        if ac_resolve_cli_bin "$cli_bin" >/dev/null 2>&1; then
            cli_status="found"
        else
            cli_status="not found"
        fi
        printf '  %d) %s - %s (cli: %s: %s)\n' "$idx" "$id" "$label" "$cli_bin" "$cli_status"
        idx=$((idx + 1))
    done

    printf 'Select agents (comma-separated numbers or IDs): '
    local raw_agents="" read_rc=0
    IFS= read -r raw_agents || read_rc=$?
    if [ "$read_rc" -ne 0 ] && [ -z "$raw_agents" ]; then
        printf '\nError: no agent selection provided\n' >&2
        return 2
    fi

    raw_agents=$(ac_trim_ws "$raw_agents")
    if [ -z "$raw_agents" ]; then
        printf 'Error: agent selection must not be empty\n' >&2
        return 2
    fi

    case "$raw_agents" in
        ,*|*,|*,,*)
            printf 'Error: invalid empty entry in agent selection: %s\n' "$raw_agents" >&2
            return 2
            ;;
    esac

    local rest="$raw_agents" token_raw token idx_num resolved_id mapped_csv="" stripped max_digits
    while [ -n "$rest" ]; do
        case "$rest" in
            *,*)
                token_raw="${rest%%,*}"
                rest="${rest#*,}"
                ;;
            *)
                token_raw="$rest"
                rest=""
                ;;
        esac
        token=$(ac_trim_ws "$token_raw")
        if [ -z "$token" ]; then
            printf 'Error: invalid empty entry in agent selection: %s\n' "$raw_agents" >&2
            return 2
        fi
        case "$token" in
            *[!0-9]*)
                resolved_id="$token"
                ;;
            *)
                stripped="${token#"${token%%[!0]*}"}"
                if [ -z "$stripped" ]; then
                    printf 'Error: agent selection index out of range: %s (expected 1..%d)\n' "$token" "$count" >&2
                    return 2
                fi
                max_digits="${#count}"
                if [ "${#stripped}" -gt "$max_digits" ]; then
                    printf 'Error: agent selection index out of range: %s (expected 1..%d)\n' "$token" "$count" >&2
                    return 2
                fi
                if [ "$stripped" -lt 1 ] || [ "$stripped" -gt "$count" ]; then
                    printf 'Error: agent selection index out of range: %s (expected 1..%d)\n' "$token" "$count" >&2
                    return 2
                fi
                idx_num=$((stripped - 1))
                resolved_id="${_AC_CLI_AVAIL_AGENTS[$idx_num]}"
                ;;
        esac
        if [ -z "$mapped_csv" ]; then
            mapped_csv="$resolved_id"
        else
            mapped_csv="${mapped_csv},${resolved_id}"
        fi
    done

    local normalized
    normalized=$(ac_normalize_agents_csv "$mapped_csv") || return $?
    AC_SELECTED_AGENTS="$normalized"
    return 0
}

ac_cli_prompt_hooks() {
    AC_SELECTED_HOOKS=""

    local agents_csv="${1:-}"
    local normalized
    normalized=$(ac_normalize_agents_csv "$agents_csv") || return $?

    local rest="$normalized" agent hooks_sup hooks_agents=""
    while [ -n "$rest" ]; do
        case "$rest" in
            *,*)
                agent="${rest%%,*}"
                rest="${rest#*,}"
                ;;
            *)
                agent="$rest"
                rest=""
                ;;
        esac
        hooks_sup=$(ac_agent_hooks_support "$agent") || return 3
        if [ "$hooks_sup" = "yes" ]; then
            if [ -z "$hooks_agents" ]; then
                hooks_agents="$agent"
            else
                hooks_agents="${hooks_agents},${agent}"
            fi
        fi
    done

    if [ -z "$hooks_agents" ]; then
        AC_SELECTED_HOOKS="no"
        return 0
    fi

    case "${AC_OPT_HOOKS:-}" in
        yes|no)
            AC_SELECTED_HOOKS="$AC_OPT_HOOKS"
            return 0
            ;;
        "")
            ;;
        *)
            printf 'Error: invalid hooks option value: %s\n' "$AC_OPT_HOOKS" >&2
            return 2
            ;;
    esac

    if [ "${AC_OPT_NON_INTERACTIVE:-0}" -eq 1 ]; then
        AC_SELECTED_HOOKS="no"
        return 0
    fi

    printf 'Enable hooks for supported agents (%s)? [y/N]: ' "$hooks_agents"
    local answer=""
    IFS= read -r answer || true
    answer=$(ac_trim_ws "$answer")
    case "$answer" in
        [Yy]|[Yy][Ee][Ss])
            AC_SELECTED_HOOKS="yes"
            ;;
        ""|[Nn]|[Nn][Oo])
            AC_SELECTED_HOOKS="no"
            ;;
        *)
            printf '\nError: invalid hooks answer: %s (expected y or n)\n' "$answer" >&2
            return 2
            ;;
    esac
    return 0
}

ac_cli_run_status() {
    local repo_root="${1:-}"
    local home_dir="${2:-}"
    local ac_python="${3:-}"
    local config_dir="${4:-}"
    local local_config="${5:-}"
    local agents_csv="${6:-}"

    if [ -z "$repo_root" ] || [ -z "$home_dir" ] || [ -z "$ac_python" ] || [ -z "$config_dir" ] || [ -z "$local_config" ]; then
        printf 'Usage: ac_cli_run_status <repo_root> <home_dir> <ac_python> <config_dir> <local_config> [agents_csv]\n' >&2
        return 2
    fi
    case "$home_dir" in
        /*) ;;
        *)
            printf 'Error: home_dir must be an absolute path: %s\n' "$home_dir" >&2
            return 2
            ;;
    esac

    local target_agents=""
    if [ -n "$agents_csv" ]; then
        target_agents=$(ac_normalize_agents_csv "$agents_csv") || return $?
    else
        _ac_cli_collect_agent_list || return $?
        local id
        for id in "${_AC_CLI_AVAIL_AGENTS[@]}"; do
            if [ -z "$target_agents" ]; then
                target_agents="$id"
            else
                target_agents="${target_agents},${id}"
            fi
        done
        if [ -z "$target_agents" ]; then
            printf 'Error: no registered agents found\n' >&2
            return 2
        fi
        target_agents=$(ac_normalize_agents_csv "$target_agents") || return $?
    fi

    local local_config_state="missing"
    if [ -f "$local_config" ]; then
        local_config_state="present"
    elif [ -e "$local_config" ]; then
        local_config_state="not-a-file"
    fi

    printf 'Status summary:\n'
    printf '  repo_root: %s\n' "$repo_root"
    printf '  config_dir: %s\n' "$config_dir"
    printf '  local_config: %s (%s)\n' "$local_config" "$local_config_state"
    printf '  agents: %s\n' "$target_agents"

    ac_mcp_status_agents "$target_agents" "$home_dir" "$repo_root" "$ac_python" "$config_dir" "$local_config"
}
