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
    AC_OPT_LINK=""
    AC_OPT_SKIP_VENV=0
    AC_OPT_SKIP_REBUILD=0
    AC_OPT_NON_INTERACTIVE=0
    AC_OPT_DRY_RUN=0
    AC_OPT_BACKUP=0
    AC_OPT_STATUS=0
    AC_OPT_HELP=0
    AC_SELECTED_AGENTS=""
    AC_SELECTED_HOOKS=""
    AC_SELECTED_LINK=""
    AC_LINK_ROLES_CONF=""
    AC_LINK_ROOT=""
    AC_LINK_PYTHON=""
    AC_LINK_CONFIG_DIR=""
    AC_LINK_LOCAL_CONFIG=""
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
    local saw_link=0
    local saw_no_link=0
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
            --link)
                saw_link=1
                AC_OPT_LINK="yes"
                shift
                ;;
            --no-link)
                saw_no_link=1
                AC_OPT_LINK="no"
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
            --with-hooks=*|--no-hooks=*|--link=*|--no-link=*|--skip-venv=*|--skip-rebuild=*|--non-interactive=*|\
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

    if [ "$saw_link" -eq 1 ] && [ "$saw_no_link" -eq 1 ]; then
        printf 'Error: --link and --no-link cannot be used together\n' >&2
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

# Non-TTY open-pipe guard helper (Bash 3.2 safe, avoids SC2229)
AC_CLI_STDIN_TIMED_OUT=0
_ac_cli_read_line() {
    local _var="$1"
    local _val=""
    if [ -t 0 ]; then
        if IFS= read -r _val; then
            printf -v "$_var" '%s' "$_val"
            return 0
        fi
        printf -v "$_var" '%s' ""
        return 1
    fi
    if [ "${AC_CLI_STDIN_TIMED_OUT:-0}" -eq 1 ]; then
        printf -v "$_var" '%s' ""
        return 1
    fi
    if command -v python3 >/dev/null 2>&1; then
        if ! python3 -c 'import select, sys; r, _, _ = select.select([0], [], [], 0.05); sys.exit(0 if r else 1)' 2>/dev/null; then
            AC_CLI_STDIN_TIMED_OUT=1
            printf -v "$_var" '%s' ""
            return 1
        fi
    fi
    local _rc=0
    IFS= read -r -t 1 _val || _rc=$?
    if [ "$_rc" -ne 0 ] && [ -z "$_val" ]; then
        AC_CLI_STDIN_TIMED_OUT=1
        printf -v "$_var" '%s' ""
        return 1
    fi
    printf -v "$_var" '%s' "$_val"
    return "$_rc"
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
    _ac_cli_read_line raw_agents || read_rc=$?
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
    _ac_cli_read_line answer || true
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

ac_cli_roles_conf_path() {
    local home_dir="${1:-}"
    if [ -n "${WORKFLOW_CONFIG:-}" ]; then
        ac_strip_trailing_slash "$WORKFLOW_CONFIG"
        return 0
    fi
    local clean_home
    clean_home=$(ac_strip_trailing_slash "$home_dir")
    printf '%s/.config/workflow/roles.conf\n' "$clean_home"
}

ac_cli_roles_conf_get() {
    local file="${1:-}"
    local key="${2:-}"
    if [ -z "$file" ] || [ -z "$key" ] || [ ! -f "$file" ] || [ ! -r "$file" ]; then
        return 1
    fi

    local line k v found=0 result="" trimmed
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        trimmed=$(ac_trim_ws "$line")
        case "$trimmed" in
            ""|\#*) continue ;;
        esac
        case "$line" in
            *=*)
                k="${line%%=*}"
                v="${line#*=}"
                if [ "$k" = "$key" ]; then
                    found=1
                    result="$v"
                fi
                ;;
        esac
    done < "$file"

    if [ "$found" -eq 1 ] && [ -n "$result" ]; then
        printf '%s\n' "$result"
        return 0
    fi
    return 1
}

_ac_cli_is_system_python() {
    local py_path="${1:-}"
    [ -n "$py_path" ] || return 1
    local stripped
    stripped=$(ac_strip_trailing_slash "$py_path")
    case "$stripped" in
        /usr/bin/python|/usr/bin/python[0-9]*|/bin/python|/bin/python[0-9]*)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

ac_cli_detect_from_mcp() {
    local home_dir="${1:-}"
    [ -n "$home_dir" ] || return 0

    local py_bin
    py_bin=$(ac_python_bin 2>/dev/null) || return 0

    local clean_home
    clean_home=$(ac_strip_trailing_slash "$home_dir")

    local -a candidate_args=()
    local agent_list_out nl=$'\n' rest id fmt cfg_path
    agent_list_out=$(ac_agent_list 2>/dev/null || true)
    rest="$agent_list_out"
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
        fmt=$(ac_agent_mcp_config_format "$id" 2>/dev/null || true)
        cfg_path=$(ac_mcp_config_path "$id" "$clean_home" 2>/dev/null || true)
        if [ -n "$fmt" ] && [ -n "$cfg_path" ]; then
            candidate_args[${#candidate_args[@]}]="${fmt}:${cfg_path}"
        fi
    done

    PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I - "$clean_home" "${candidate_args[@]+"${candidate_args[@]}"}" <<'PY'
import json
import os
import re
import sys

try:
    import tomllib
except ImportError:
    tomllib = None

home = sys.argv[1].rstrip("/") or "/"
sys_py_re = re.compile(r"^/(?:usr/)?bin/python[^/]*$", re.ASCII)

candidates = []
seen_paths = set()
for spec in sys.argv[2:]:
    if ":" not in spec:
        continue
    fmt, path = spec.split(":", 1)
    if fmt in ("json", "toml") and path and path not in seen_paths:
        candidates.append((fmt, path))
        seen_paths.add(path)

legacy_agy = os.path.join(home, ".gemini", "antigravity", "mcp_config.json")
if legacy_agy not in seen_paths:
    candidates.append(("json", legacy_agy))

found = {}

def _is_safe(val):
    if not isinstance(val, str) or not val.strip():
        return False
    return not any(ch in val for ch in ("\n", "\r", "\x00"))

def _extract_entry(entry):
    if not isinstance(entry, dict):
        return
    cmd = entry.get("command")
    if "ac_python" not in found and _is_safe(cmd) and not sys_py_re.fullmatch(cmd.rstrip("/")):
        found["ac_python"] = cmd
    args = entry.get("args")
    if isinstance(args, list):
        for i, tok in enumerate(args):
            if tok == "--config-dir" and i + 1 < len(args) and "ac_config_dir" not in found:
                if _is_safe(args[i + 1]):
                    found["ac_config_dir"] = args[i + 1]
            elif tok == "--local-config" and i + 1 < len(args) and "ac_local_config" not in found:
                if _is_safe(args[i + 1]):
                    found["ac_local_config"] = args[i + 1]
    env = entry.get("env")
    if isinstance(env, dict):
        pypath = env.get("PYTHONPATH")
        if "ac_root" not in found and _is_safe(pypath):
            cleaned = pypath.rstrip("/")
            if cleaned.endswith("/src"):
                found["ac_root"] = cleaned[:-4] or "/"

for fmt, path in candidates:
    if not os.path.isfile(path):
        continue
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError:
        continue
    if fmt == "json":
        try:
            data = json.loads(raw)
        except Exception:
            continue
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if isinstance(servers, dict) and "agent-context" in servers:
            _extract_entry(servers["agent-context"])
    elif fmt == "toml" and tomllib is not None:
        try:
            data = tomllib.loads(raw)
        except Exception:
            continue
        servers = data.get("mcp_servers") if isinstance(data, dict) else None
        if isinstance(servers, dict) and "agent-context" in servers:
            _extract_entry(servers["agent-context"])

for key in ("ac_root", "ac_python", "ac_config_dir", "ac_local_config"):
    if key in found:
        sys.stdout.write(f"{key}={found[key]}\n")
PY
}

ac_cli_resolve_link_defaults() {
    local repo_root="${1:-}"
    local home_dir="${2:-}"

    local clean_root clean_home
    clean_root=$(ac_strip_trailing_slash "$repo_root")
    clean_home=$(ac_strip_trailing_slash "$home_dir")

    local roles_conf
    roles_conf=$(ac_cli_roles_conf_path "$clean_home")
    AC_LINK_ROLES_CONF="$roles_conf"

    local r_root="" r_python="" r_config_dir="" r_local_config=""
    if [ -f "$roles_conf" ] && [ -r "$roles_conf" ]; then
        r_root=$(ac_cli_roles_conf_get "$roles_conf" ac_root 2>/dev/null || true)
        r_python=$(ac_cli_roles_conf_get "$roles_conf" ac_python 2>/dev/null || true)
        r_config_dir=$(ac_cli_roles_conf_get "$roles_conf" ac_config_dir 2>/dev/null || true)
        r_local_config=$(ac_cli_roles_conf_get "$roles_conf" ac_local_config 2>/dev/null || true)
    fi
    if _ac_cli_is_system_python "$r_python"; then
        r_python=""
    fi

    local m_root="" m_python="" m_config_dir="" m_local_config=""
    local mcp_out line k v nl=$'\n'
    mcp_out=$(ac_cli_detect_from_mcp "$clean_home" 2>/dev/null || true)
    local rest="$mcp_out"
    while [ -n "$rest" ]; do
        case "$rest" in
            *"$nl"*)
                line="${rest%%"$nl"*}"
                rest="${rest#*"$nl"}"
                ;;
            *)
                line="$rest"
                rest=""
                ;;
        esac
        case "$line" in
            *=*)
                k="${line%%=*}"
                v="${line#*=}"
                case "$k" in
                    ac_root) m_root="$v" ;;
                    ac_python) m_python="$v" ;;
                    ac_config_dir) m_config_dir="$v" ;;
                    ac_local_config) m_local_config="$v" ;;
                esac
                ;;
        esac
    done
    if _ac_cli_is_system_python "$m_python"; then
        m_python=""
    fi

    # Priority 1 (explicit flags) > 2 (roles.conf) > 3 (existing MCP) > 4 (candidate probe)
    if [ -n "$r_root" ]; then
        AC_LINK_ROOT=$(ac_strip_trailing_slash "$r_root")
    elif [ -n "$m_root" ]; then
        AC_LINK_ROOT=$(ac_strip_trailing_slash "$m_root")
    else
        AC_LINK_ROOT="$clean_root"
    fi

    local default_venv
    default_venv=$(ac_strip_trailing_slash "${AC_OPT_VENV:-${AC_LINK_ROOT}/.venv}")

    if [ -n "${AC_OPT_PYTHON:-}" ]; then
        AC_LINK_PYTHON="$AC_OPT_PYTHON"
    elif [ -n "${AC_OPT_VENV:-}" ]; then
        AC_LINK_PYTHON="${default_venv}/bin/python"
    elif [ -n "$r_python" ]; then
        AC_LINK_PYTHON="$r_python"
    elif [ -n "$m_python" ]; then
        AC_LINK_PYTHON="$m_python"
    else
        AC_LINK_PYTHON="${default_venv}/bin/python"
    fi

    if [ -n "${AC_OPT_CONFIG_DIR:-}" ]; then
        AC_LINK_CONFIG_DIR=$(ac_strip_trailing_slash "$AC_OPT_CONFIG_DIR")
    elif [ -n "$r_config_dir" ]; then
        AC_LINK_CONFIG_DIR=$(ac_strip_trailing_slash "$r_config_dir")
    elif [ -n "$m_config_dir" ]; then
        AC_LINK_CONFIG_DIR=$(ac_strip_trailing_slash "$m_config_dir")
    else
        AC_LINK_CONFIG_DIR="${AC_LINK_ROOT}/config"
    fi

    if [ -n "${AC_OPT_LOCAL_CONFIG:-}" ]; then
        AC_LINK_LOCAL_CONFIG="$AC_OPT_LOCAL_CONFIG"
    elif [ -n "$r_local_config" ]; then
        AC_LINK_LOCAL_CONFIG="$r_local_config"
    elif [ -n "$m_local_config" ]; then
        AC_LINK_LOCAL_CONFIG="$m_local_config"
    else
        AC_LINK_LOCAL_CONFIG="${clean_home}/.config/agent-context/sources.local.yaml"
    fi

    return 0
}

ac_cli_prompt_link() {
    local repo_root="${1:-}"
    local home_dir="${2:-}"

    AC_SELECTED_LINK="no"
    AC_LINK_ROLES_CONF=""
    AC_LINK_ROOT=""
    AC_LINK_PYTHON=""
    AC_LINK_CONFIG_DIR=""
    AC_LINK_LOCAL_CONFIG=""

    if [ "${AC_OPT_LINK:-}" = "no" ]; then
        AC_SELECTED_LINK="no"
        return 0
    fi

    local is_interactive=0
    if [ "${AC_OPT_NON_INTERACTIVE:-0}" -eq 0 ] && [ -t 0 ]; then
        is_interactive=1
    fi

    if [ "${AC_OPT_LINK:-}" = "yes" ]; then
        AC_SELECTED_LINK="yes"
    elif [ "$is_interactive" -eq 0 ]; then
        AC_SELECTED_LINK="no"
        return 0
    else
        printf '是否串接其他工具（是／否） [否]: '
        local answer=""
        IFS= read -r answer || answer=""
        answer=$(ac_trim_ws "$answer")
        case "$answer" in
            ""|"否"|[Nn]|[Nn][Oo])
                AC_SELECTED_LINK="no"
                return 0
                ;;
            "是"|[Yy]|[Yy][Ee][Ss])
                AC_SELECTED_LINK="yes"
                ;;
            *)
                printf '\nError: invalid link answer: %s (expected 是/否 or y/n)\n' "$answer" >&2
                return 2
                ;;
        esac
    fi

    ac_cli_resolve_link_defaults "$repo_root" "$home_dir" || return $?

    if [ "$is_interactive" -eq 1 ]; then
        local input_val=""
        printf 'workflow roles.conf [%s]: ' "$AC_LINK_ROLES_CONF"
        IFS= read -r input_val || input_val=""
        input_val=$(ac_trim_ws "$input_val")
        if [ -n "$input_val" ]; then
            AC_LINK_ROLES_CONF=$(ac_strip_trailing_slash "$input_val")
        fi

        if [ -z "${AC_OPT_PYTHON:-}" ]; then
            printf 'ac_python [%s]: ' "$AC_LINK_PYTHON"
            IFS= read -r input_val || input_val=""
            input_val=$(ac_trim_ws "$input_val")
            if [ -n "$input_val" ]; then
                AC_LINK_PYTHON="$input_val"
            fi
        fi

        if [ -z "${AC_OPT_CONFIG_DIR:-}" ]; then
            printf 'ac_config_dir [%s]: ' "$AC_LINK_CONFIG_DIR"
            IFS= read -r input_val || input_val=""
            input_val=$(ac_trim_ws "$input_val")
            if [ -n "$input_val" ]; then
                AC_LINK_CONFIG_DIR=$(ac_strip_trailing_slash "$input_val")
            fi
        fi

        if [ -z "${AC_OPT_LOCAL_CONFIG:-}" ]; then
            printf 'ac_local_config [%s]: ' "$AC_LINK_LOCAL_CONFIG"
            IFS= read -r input_val || input_val=""
            input_val=$(ac_trim_ws "$input_val")
            if [ -n "$input_val" ]; then
                AC_LINK_LOCAL_CONFIG="$input_val"
            fi
        fi
    fi

    return 0
}

ac_cli_sync_roles_conf() {
    local roles_conf="${1:-}"
    local ac_root="${2:-}"
    local ac_python="${3:-}"
    local ac_config_dir="${4:-}"
    local ac_local_config="${5:-}"
    local dry_run="${6:-0}"

    if [ -z "$roles_conf" ] || [ -z "$ac_root" ] || [ -z "$ac_python" ] || [ -z "$ac_config_dir" ] || [ -z "$ac_local_config" ]; then
        printf 'Error: ac_cli_sync_roles_conf requires non-empty arguments\n' >&2
        return 2
    fi

    local py_bin
    py_bin=$(ac_python_bin) || return $?

    local status
    status=$(PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I - \
        "$roles_conf" "$ac_root" "$ac_python" "$ac_config_dir" "$ac_local_config" "$dry_run" <<'PY'
import os
import stat
import sys
import tempfile

roles_conf, ac_root, ac_python, ac_config_dir, ac_local_config, dry_run_s = sys.argv[1:7]
dry_run = dry_run_s == "1"

updates = [
    ("ac_root", ac_root),
    ("ac_python", ac_python),
    ("ac_config_dir", ac_config_dir),
    ("ac_local_config", ac_local_config),
]
update_map = dict(updates)

for k, v in updates:
    if any(ch in v for ch in ("\n", "\r", "\x00", "$", chr(96))):
        sys.stderr.write(f"Error: unsafe character in {k}\n")
        raise SystemExit(2)

existed = os.path.exists(roles_conf)
existing_text = ""
if existed:
    if os.path.isdir(roles_conf):
        sys.stderr.write(f"Error: roles.conf path is a directory: {roles_conf}\n")
        raise SystemExit(3)
    with open(roles_conf, "r", encoding="utf-8", newline="") as fh:
        existing_text = fh.read()

    seen = set()
    new_lines = []
    for raw_line in existing_text.splitlines(keepends=True):
        stripped = raw_line.rstrip("\r\n")
        eol = raw_line[len(stripped):] or "\n"
        lstripped = stripped.lstrip()
        if not lstripped or lstripped.startswith("#") or "=" not in stripped:
            new_lines.append(raw_line)
            continue
        k, _v = stripped.split("=", 1)
        if k in update_map:
            if k not in seen:
                new_lines.append(f"{k}={update_map[k]}{eol}")
                seen.add(k)
        else:
            new_lines.append(raw_line)

    if new_lines and not new_lines[-1].endswith(("\n", "\r")):
        new_lines[-1] = new_lines[-1] + "\n"
    for k, v in updates:
        if k not in seen:
            new_lines.append(f"{k}={v}\n")
    new_text = "".join(new_lines)
else:
    lines = ["# workflow roles configuration\n"]
    for k, v in updates:
        lines.append(f"{k}={v}\n")
    new_text = "".join(lines)

if existed and new_text == existing_text:
    sys.stdout.write("unchanged\n")
    raise SystemExit(0)

if dry_run:
    sys.stdout.write("would-update\n" if existed else "would-create\n")
    raise SystemExit(0)

parent = os.path.dirname(roles_conf) or "."
os.makedirs(parent, exist_ok=True)
existing_mode = None
if existed:
    try:
        existing_mode = stat.S_IMODE(os.stat(roles_conf).st_mode)
    except OSError:
        existing_mode = None

fd, tmp_path = tempfile.mkstemp(prefix=".roles.conf.", suffix=".tmp", dir=parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        fh.write(new_text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp_path, existing_mode if existing_mode is not None else 0o644)
    os.replace(tmp_path, roles_conf)
except BaseException:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
    raise

sys.stdout.write("updated\n" if existed else "created\n")
PY
    ) || return $?

    if [ "$dry_run" = "1" ]; then
        printf '[DRY-RUN] roles.conf: %s %s\n' "$status" "$roles_conf"
    else
        printf '[OK] roles.conf: %s %s\n' "$status" "$roles_conf"
    fi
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
