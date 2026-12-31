# Shared installation step helpers for agent-neutral installer.
# Bash 3.2 compatible (no Bash 4+ associative arrays or array readers); no side effects when sourced.

if [ "$(type -t ac_agent_hooks_support 2>/dev/null || true)" != "function" ] || \
   [ "$(type -t ac_python_bin 2>/dev/null || true)" != "function" ]; then
    _ac_steps_dir=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    # shellcheck source=lib/installer-lib.sh
    source "${_ac_steps_dir}/installer-lib.sh"
    unset _ac_steps_dir
fi

_ac_resolve_exec() {
    local cand="${1:-}"
    [ -n "$cand" ] || return 1
    case "$cand" in
        */*)
            if [ -f "$cand" ] && [ -x "$cand" ]; then
                printf '%s\n' "$cand"
                return 0
            fi
            return 1
            ;;
        *)
            local resolved
            resolved=$(command -v "$cand" 2>/dev/null || true)
            if [ -n "$resolved" ] && [ -f "$resolved" ] && [ -x "$resolved" ]; then
                printf '%s\n' "$resolved"
                return 0
            fi
            return 1
            ;;
    esac
}

_ac_python_is_313_plus() {
    local bin="${1:-}"
    [ -n "$bin" ] || return 1
    PYTHONDONTWRITEBYTECODE=1 "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)' >/dev/null 2>&1
}

_ac_python_version_str() {
    local bin="${1:-}"
    PYTHONDONTWRITEBYTECODE=1 "$bin" -c 'import sys; print(".".join(str(x) for x in sys.version_info[:3]))' 2>/dev/null || true
}

ac_step_check_python() {
    local explicit="${1:-}"
    local cand="" resolved="" ver=""

    if [ -n "$explicit" ]; then
        cand="$explicit"
    elif [ -n "${AC_INSTALL_PYTHON:-}" ]; then
        cand="$AC_INSTALL_PYTHON"
    fi

    if [ -n "$cand" ]; then
        if ! resolved=$(_ac_resolve_exec "$cand"); then
            printf 'Error: Python 3.13+ executable not found: %s. Install Python 3.13+ or pass --python /path/to/python3.13+.\n' "$cand" >&2
            return 3
        fi
        if ! _ac_python_is_313_plus "$resolved"; then
            ver=$(_ac_python_version_str "$resolved")
            printf 'Error: Python 3.13+ is required (found %s at %s). Install Python 3.13+ (e.g., brew install python@3.13) or pass --python /path/to/python3.13+.\n' "${ver:-unknown}" "$resolved" >&2
            return 3
        fi
        printf '%s\n' "$resolved"
        return 0
    fi

    for cand in python3.14 python3.13 python3; do
        if resolved=$(_ac_resolve_exec "$cand") && _ac_python_is_313_plus "$resolved"; then
            printf '%s\n' "$resolved"
            return 0
        fi
    done

    printf 'Error: Python 3.13+ is required, but no python3.14, python3.13, or python3 (>= 3.13) was found in PATH. Install Python 3.13+ (e.g., brew install python@3.13), set AC_INSTALL_PYTHON, or pass --python /path/to/python3.13+.\n' >&2
    return 3
}

ac_step_venv_python() {
    local venv_dir base_python
    venv_dir=$(ac_strip_trailing_slash "${1:-}")
    base_python="${2:-}"
    if [ -n "$venv_dir" ] && [ -x "${venv_dir}/bin/python" ]; then
        ac_step_check_python "${venv_dir}/bin/python" >/dev/null || return $?
        printf '%s\n' "${venv_dir}/bin/python"
        return 0
    fi
    printf '%s\n' "$base_python"
}

ac_step_setup_venv() {
    local repo_root venv_dir base_python dry_run
    repo_root=$(ac_strip_trailing_slash "${1:-}")
    venv_dir=$(ac_strip_trailing_slash "${2:-}")
    base_python="${3:-}"
    dry_run="${4:-0}"

    if [ -z "$repo_root" ] || [ -z "$venv_dir" ] || [ -z "$base_python" ]; then
        printf 'Usage: ac_step_setup_venv <repo_root> <venv_dir> <base_python> [dry_run]\n' >&2
        return 2
    fi

    if [ "${AC_INSTALL_SKIP_VENV:-0}" = "1" ]; then
        printf '[SKIP] venv setup\n'
        return 0
    fi

    if [ -x "${venv_dir}/bin/python" ]; then
        ac_step_check_python "${venv_dir}/bin/python" >/dev/null || return $?
    fi

    if [ "$dry_run" = "1" ]; then
        if [ -x "${venv_dir}/bin/python" ]; then
            printf '[DRY-RUN] reuse existing venv: %s\n' "$venv_dir"
        else
            printf '[DRY-RUN] create venv: %s -m venv %s\n' "$base_python" "$venv_dir"
        fi
    elif [ -n "${AC_INSTALL_VENV_CMD:-}" ]; then
        "$AC_INSTALL_VENV_CMD" "$venv_dir" "$base_python" "$dry_run" || return $?
    else
        if [ ! -x "${venv_dir}/bin/python" ]; then
            "$base_python" -m venv "$venv_dir" || return $?
        fi
    fi

    if [ "${AC_INSTALL_SKIP_PIP:-0}" = "1" ]; then
        printf '[SKIP] pip install\n'
        return 0
    fi

    if [ "$dry_run" = "1" ]; then
        printf '[DRY-RUN] install package: %s/bin/pip install -e %s[mcp]\n' "$venv_dir" "$repo_root"
        return 0
    fi

    if [ -n "${AC_INSTALL_PIP_CMD:-}" ]; then
        "$AC_INSTALL_PIP_CMD" install -e "${repo_root}[mcp]" || return $?
    else
        "${venv_dir}/bin/pip" install -e "${repo_root}[mcp]" || return $?
    fi
}

ac_step_rebuild_index() {
    local ac_python repo_root config_dir local_config dry_run
    ac_python="${1:-}"
    repo_root=$(ac_strip_trailing_slash "${2:-}")
    config_dir=$(ac_strip_trailing_slash "${3:-}")
    local_config="${4:-}"
    dry_run="${5:-0}"

    if [ -z "$ac_python" ] || [ -z "$repo_root" ] || [ -z "$config_dir" ] || [ -z "$local_config" ]; then
        printf 'Usage: ac_step_rebuild_index <ac_python> <repo_root> <config_dir> <local_config> [dry_run]\n' >&2
        return 2
    fi

    if [ "${AC_INSTALL_SKIP_REBUILD:-0}" = "1" ]; then
        printf '[SKIP] index rebuild\n'
        return 0
    fi

    if [ "$dry_run" = "1" ]; then
        printf '[DRY-RUN] rebuild index: PYTHONPATH=%s/src %s -B -m agent_context.cli rebuild --config-dir %s --local-config %s\n' \
            "$repo_root" "$ac_python" "$config_dir" "$local_config"
        return 0
    fi

    if [ -n "${AC_INSTALL_REBUILD_CMD:-}" ]; then
        "$AC_INSTALL_REBUILD_CMD" "$ac_python" "$repo_root" "$config_dir" "$local_config" || return $?
        return 0
    fi

    PYTHONPATH="${repo_root}/src" "$ac_python" -B -m agent_context.cli rebuild \
        --config-dir "$config_dir" \
        --local-config "$local_config"
}

ac_hooks_target_path() {
    local agent="${1:-}"
    local home_dir
    home_dir=$(ac_strip_trailing_slash "${2:-}")
    [ -n "$agent" ] && [ -n "$home_dir" ] || return 1
    case "$agent" in
        claude)
            printf '%s/.claude/settings.json\n' "$home_dir"
            return 0
            ;;
        pi)
            printf '%s/.pi/agent/extensions/agent-context-sync.ts\n' "$home_dir"
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

ac_hooks_has_runner() {
    local agent="${1:-}"
    case "$agent" in
        claude|pi) return 0 ;;
        *) return 1 ;;
    esac
}

_ac_step_apply_hooks_for_agent() {
    local agent="${1:-}"
    local home_dir="${2:-}"
    local ac_python="${3:-}"
    local repo_root="${4:-}"
    local config_dir="${5:-}"
    local local_config="${6:-}"
    local dry_run="${7:-0}"
    local backup="${8:-0}"
    local helper_py="${9:-}"

    local target_path script_path
    case "$agent" in
        claude)
            target_path=$(ac_hooks_target_path "claude" "$home_dir") || return 1
            script_path="${repo_root}/scripts/apply_claude_hooks.py"
            local -a cmd=(
                "$helper_py" -B "$script_path"
                --settings "$target_path"
                --ac-python "$ac_python"
                --ac-root "$repo_root"
                --config-dir "$config_dir"
                --local-config "$local_config"
            )
            if [ "$dry_run" = "1" ]; then
                cmd+=(--dry-run)
            fi
            if [ "$backup" = "1" ]; then
                cmd+=(--backup)
            fi
            "${cmd[@]}" || return $?
            ;;
        pi)
            target_path=$(ac_hooks_target_path "pi" "$home_dir") || return 1
            script_path="${repo_root}/scripts/apply_pi_hooks.py"
            local -a cmd=(
                "$helper_py" -B -I "$script_path"
                --extension-path "$target_path"
                --ac-python "$ac_python"
                --ac-root "$repo_root"
                --config-dir "$config_dir"
                --local-config "$local_config"
            )
            if [ "$dry_run" = "1" ]; then
                cmd+=(--dry-run)
            fi
            if [ "$backup" = "1" ]; then
                cmd+=(--backup)
            fi
            "${cmd[@]}" || return $?
            ;;
        *)
            printf '[SKIP] hooks for %s (no hook runner configured)\n' "$agent"
            ;;
    esac
}

ac_step_apply_hooks() {
    local agents_csv home_dir ac_python repo_root config_dir local_config enable_hooks dry_run backup
    agents_csv="${1:-}"
    home_dir=$(ac_strip_trailing_slash "${2:-}")
    ac_python="${3:-}"
    repo_root=$(ac_strip_trailing_slash "${4:-}")
    config_dir=$(ac_strip_trailing_slash "${5:-}")
    local_config="${6:-}"
    enable_hooks="${7:-0}"
    dry_run="${8:-0}"
    backup="${9:-0}"

    case "$enable_hooks" in
        0|no|false|'')
            printf '[SKIP] hooks disabled\n'
            return 0
            ;;
        1|yes|true)
            ;;
        *)
            printf 'Invalid enable_hooks value: %s (expected 0/1 or yes/no)\n' "$enable_hooks" >&2
            return 2
            ;;
    esac

    if [ -z "$home_dir" ] || [ -z "$ac_python" ] || [ -z "$repo_root" ] || [ -z "$config_dir" ] || [ -z "$local_config" ]; then
        printf 'Usage: ac_step_apply_hooks <agents_csv> <home_dir> <ac_python> <repo_root> <config_dir> <local_config> <enable_hooks> [dry_run] [backup]\n' >&2
        return 2
    fi

    [ -n "$agents_csv" ] || return 0

    local old_ifs="$IFS"
    local -a agents
    IFS=',' read -r -a agents <<< "$agents_csv"
    IFS="$old_ifs"

    local raw agent hooks_sup helper_py=""
    for raw in "${agents[@]+"${agents[@]}"}"; do
        agent=$(ac_trim_ws "$raw")
        [ -n "$agent" ] || continue

        hooks_sup=$(ac_agent_hooks_support "$agent") || return $?
        if [ "$hooks_sup" != "yes" ]; then
            printf '[SKIP] hooks for %s (not supported)\n' "$agent"
            continue
        fi

        if ac_hooks_has_runner "$agent"; then
            if [ -z "$helper_py" ]; then
                helper_py=$(PYTHONDONTWRITEBYTECODE=1 ac_python_bin 2>/dev/null || true)
                if [ -z "$helper_py" ] && [ -x "$ac_python" ]; then
                    helper_py="$ac_python"
                fi
                if [ -z "$helper_py" ]; then
                    (PYTHONDONTWRITEBYTECODE=1 ac_python_bin >/dev/null) || return 1
                fi
            fi

            _ac_step_apply_hooks_for_agent \
                "$agent" \
                "$home_dir" \
                "$ac_python" \
                "$repo_root" \
                "$config_dir" \
                "$local_config" \
                "$dry_run" \
                "$backup" \
                "$helper_py" || return $?
        else
            printf '[SKIP] hooks for %s (no hook runner configured)\n' "$agent"
        fi
    done
}
