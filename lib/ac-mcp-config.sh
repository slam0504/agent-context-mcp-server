# Multi-agent MCP configuration shell wrapper over lib/ac_mcp_config.py.
# Bash 3.2 compatible (no Bash 4+ associative arrays or array-reader builtins); no side effects when sourced.

if [ "$(type -t ac_repo_root 2>/dev/null || true)" != "function" ]; then
    _ac_mcp_lib_dir=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    # shellcheck disable=SC1091
    source "${_ac_mcp_lib_dir}/installer-lib.sh"
    unset _ac_mcp_lib_dir
fi

_ac_mcp_validate_flag01() {
    local name="${1:-}"
    local val="${2:-}"
    case "$val" in
        0|1) return 0 ;;
        *)
            printf 'Invalid %s flag: %s (expected 0 or 1)\n' "$name" "$val" >&2
            return 2
            ;;
    esac
}

# Populates the caller's `agents` array from a validated CSV without here-strings.
_ac_mcp_split_csv() {
    local rest="${1:-}"
    local item
    agents=()
    while [ -n "$rest" ]; do
        case "$rest" in
            *,*)
                item="${rest%%,*}"
                rest="${rest#*,}"
                ;;
            *)
                item="$rest"
                rest=""
                ;;
        esac
        agents[${#agents[@]}]="$item"
    done
}

_ac_mcp_realpath() {
    local py_bin="${1:-}"
    local target="${2:-}"
    PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$target"
}

_ac_mcp_check_single_path() {
    local target_path="${1:-}"
    local check_writable="${2:-0}"

    if [ -d "$target_path" ]; then
        printf 'Error: target config path is a directory: %s\n' "$target_path" >&2
        return 3
    fi

    local anc next_anc
    anc=$(dirname -- "$target_path")
    while :; do
        if [ -e "$anc" ] || [ -L "$anc" ]; then
            if [ ! -d "$anc" ]; then
                printf 'Error: parent path is not a directory: %s (for %s)\n' "$anc" "$target_path" >&2
                return 3
            fi
            if [ "$check_writable" = "1" ] && [ ! -w "$anc" ]; then
                printf 'Error: parent directory is not writable: %s (for %s)\n' "$anc" "$target_path" >&2
                return 3
            fi
            break
        fi
        if [ "$anc" = "/" ] || [ "$anc" = "." ]; then
            break
        fi
        next_anc=$(dirname -- "$anc")
        if [ "$next_anc" = "$anc" ]; then
            break
        fi
        anc="$next_anc"
    done
}

_ac_mcp_preflight_target_path() {
    local cfg_path="${1:-}"
    local check_writable="${2:-0}"

    if [ -z "$cfg_path" ]; then
        printf 'Target config path must not be empty\n' >&2
        return 2
    fi
    _ac_mcp_validate_flag01 "check_writable" "$check_writable" || return $?

    _ac_mcp_check_single_path "$cfg_path" "$check_writable" || return $?

    local py_bin real_path
    py_bin=$(ac_python_bin) || return $?
    real_path=$(_ac_mcp_realpath "$py_bin" "$cfg_path") || return $?
    if [ -n "$real_path" ] && [ "$real_path" != "$cfg_path" ]; then
        _ac_mcp_check_single_path "$real_path" "$check_writable" || return $?
    fi
}

_ac_mcp_nul_list_contains() {
    local list_file="${1:-}"
    local needle="${2:-}"
    [ -f "$list_file" ] || return 1
    local item
    while IFS= read -r -d "" item; do
        if [ "$item" = "$needle" ]; then
            return 0
        fi
    done < "$list_file"
    return 1
}

_ac_mcp_record_snapshot() {
    local snap_dir="${1:-}"
    local real_path="${2:-}"

    mkdir -p -- "$snap_dir" || return 1
    printf '%s\0' "$real_path" > "${snap_dir}/real_path" || return 1

    if [ -e "$real_path" ]; then
        printf '1\n' > "${snap_dir}/existed" || return 1
        cp -p -- "$real_path" "${snap_dir}/file" || return 1
    else
        printf '0\n' > "${snap_dir}/existed" || return 1
        : > "${snap_dir}/missing_dirs" || return 1
        local d next_d
        d=$(dirname -- "$real_path")
        while :; do
            if [ -e "$d" ] || [ -L "$d" ]; then
                break
            fi
            printf '%s\0' "$d" >> "${snap_dir}/missing_dirs" || return 1
            if [ "$d" = "/" ] || [ "$d" = "." ]; then
                break
            fi
            next_d=$(dirname -- "$d")
            if [ "$next_d" = "$d" ]; then
                break
            fi
            d="$next_d"
        done
    fi

    : > "${snap_dir}/existing_baks" || return 1
    local bak
    for bak in "${real_path}.bak."*; do
        [ -e "$bak" ] || [ -L "$bak" ] || continue
        printf '%s\0' "$bak" >> "${snap_dir}/existing_baks" || return 1
    done
}

_ac_mcp_prepare_snapshots() {
    local py_bin="${1:-}"
    local home_dir="${2:-}"
    shift 2

    local tmp_base rollback_dir
    tmp_base=$(ac_strip_trailing_slash "${TMPDIR:-/tmp}")
    rollback_dir=$(mktemp -d "${tmp_base}/ac-mcp-rollback.XXXXXX") || return 1

    local idx=0 agent cfg_path real_path
    for agent in "$@"; do
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || {
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            return 1
        }
        real_path=$(_ac_mcp_realpath "$py_bin" "$cfg_path") || {
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            return 1
        }
        _ac_mcp_record_snapshot "${rollback_dir}/${idx}" "$real_path" || {
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            return 1
        }
        idx=$((idx + 1))
    done

    printf '%s\n' "$rollback_dir"
}

_ac_mcp_restore_snapshot() {
    local snap_dir="${1:-}"
    [ -d "$snap_dir" ] || return 0

    local real_path="" existed=""
    IFS= read -r -d "" real_path < "${snap_dir}/real_path" || [ -n "$real_path" ] || return 0
    if [ -f "${snap_dir}/existed" ]; then
        IFS= read -r existed < "${snap_dir}/existed" || true
    fi

    if [ "$existed" = "1" ]; then
        if [ ! -f "${snap_dir}/file" ]; then
            printf 'Error: missing snapshot file for %s\n' "$real_path" >&2
            return 1
        fi
        if ! cmp -s -- "${snap_dir}/file" "$real_path" 2>/dev/null; then
            local restore_parent restore_tmp
            restore_parent=$(dirname -- "$real_path")
            restore_tmp=$(mktemp "${restore_parent}/.ac-mcp-restore.XXXXXX") || {
                printf 'Error: failed to restore snapshot for %s\n' "$real_path" >&2
                return 1
            }
            if cp -p -- "${snap_dir}/file" "$restore_tmp" && mv -f -- "$restore_tmp" "$real_path"; then
                :
            else
                rm -f -- "$restore_tmp" 2>/dev/null || true
                printf 'Error: failed to restore snapshot for %s\n' "$real_path" >&2
                return 1
            fi
        fi
    else
        if [ -f "$real_path" ] && [ ! -L "$real_path" ]; then
            if ! rm -f -- "$real_path"; then
                printf 'Error: failed to remove newly created file during rollback: %s\n' "$real_path" >&2
                return 1
            fi
        fi
        if [ -f "${snap_dir}/missing_dirs" ]; then
            local mdir
            while IFS= read -r -d "" mdir; do
                [ -d "$mdir" ] && rmdir -- "$mdir" 2>/dev/null || true
            done < "${snap_dir}/missing_dirs"
        fi
    fi

    local bak
    for bak in "${real_path}.bak."*; do
        [ -e "$bak" ] || [ -L "$bak" ] || continue
        if ! _ac_mcp_nul_list_contains "${snap_dir}/existing_baks" "$bak"; then
            if ! rm -f -- "$bak"; then
                printf 'Error: failed to remove rollback backup %s (for %s)\n' "$bak" "$real_path" >&2
                return 1
            fi
        fi
    done
}

_ac_mcp_finish_rollback() {
    local rollback_dir="${1:-}"
    local last_idx="${2:--1}"
    local rollback_failed=0
    if [ -n "$rollback_dir" ]; then
        local idx="$last_idx"
        while [ "$idx" -ge 0 ]; do
            if ! _ac_mcp_restore_snapshot "${rollback_dir}/${idx}"; then
                rollback_failed=1
            fi
            idx=$((idx - 1))
        done
        if [ "$rollback_failed" -ne 0 ]; then
            printf 'Error: rollback incomplete; preserved rescue snapshots in %s\n' "$rollback_dir" >&2
            return 1
        fi
        rm -rf -- "$rollback_dir" 2>/dev/null || true
    fi
    return 0
}

_ac_mcp_rollback_on_error() {
    local rollback_dir="${1:-}"
    local last_idx="${2:--1}"
    local rc="${3:-1}"
    local agent="${4:-}"
    if ! _ac_mcp_finish_rollback "$rollback_dir" "$last_idx"; then
        printf 'Error: rollback failed while recovering from failure (exit %s) on agent %s\n' "$rc" "$agent" >&2
    fi
}

ac_mcp_config_path() {
    local agent_id="${1:-}"
    local home_dir="${2:-}"
    if ! ac_valid_agent_id "$agent_id"; then
        printf 'Invalid agent id: %s\n' "$agent_id" >&2
        return 2
    fi
    if [ -z "$home_dir" ]; then
        printf 'Home directory must not be empty\n' >&2
        return 2
    fi

    local relpath
    relpath=$(ac_agent_mcp_config_relpath "$agent_id") || return $?
    home_dir=$(ac_strip_trailing_slash "$home_dir")
    while [ "${relpath#/}" != "$relpath" ]; do
        relpath="${relpath#/}"
    done
    if [ -z "$relpath" ]; then
        printf 'Agent adapter %s returned empty mcp_config_relpath\n' "$agent_id" >&2
        return 1
    fi

    if [ "$home_dir" = "/" ]; then
        printf '/%s\n' "$relpath"
    else
        printf '%s/%s\n' "$home_dir" "$relpath"
    fi
}

ac_mcp_check_agent() {
    local agent_id="${1:-}"
    local home_dir="${2:-}"
    local ac_root="${3:-}"
    local ac_python="${4:-}"
    local ac_config_dir="${5:-}"
    local ac_local_config="${6:-}"

    local cfg_path fmt py_bin repo_root
    cfg_path=$(ac_mcp_config_path "$agent_id" "$home_dir") || return $?
    fmt=$(ac_agent_mcp_config_format "$agent_id") || return $?
    py_bin=$(ac_python_bin) || return $?
    repo_root=$(ac_repo_root) || return $?

    local rc=0
    PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I "${repo_root}/lib/ac_mcp_config.py" \
        --format "$fmt" \
        --config-path "$cfg_path" \
        --server-name "agent-context" \
        --ac-python "$ac_python" \
        --ac-root "$ac_root" \
        --ac-config-dir "$ac_config_dir" \
        --ac-local-config "$ac_local_config" \
        --check || rc=$?
    return "$rc"
}

ac_mcp_status_agents() {
    local agents_csv="${1:-}"
    local home_dir="${2:-}"
    local ac_root="${3:-}"
    local ac_python="${4:-}"
    local ac_config_dir="${5:-}"
    local ac_local_config="${6:-}"

    if [ -z "$home_dir" ]; then
        printf 'Home directory must not be empty\n' >&2
        return 2
    fi
    local normalized
    normalized=$(ac_normalize_agents_csv "$agents_csv") || return $?

    local -a agents=()
    _ac_mcp_split_csv "$normalized"

    local agent cfg_path state rc overall_rc=0
    for agent in "${agents[@]}"; do
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || return $?
        rc=0
        state=$(ac_mcp_check_agent "$agent" "$home_dir" "$ac_root" "$ac_python" "$ac_config_dir" "$ac_local_config") || rc=$?
        if [ "$rc" -eq 0 ]; then
            printf '  %s: ac-mcp=%s (%s)\n' "$agent" "$state" "$cfg_path"
        else
            printf '  %s: ac-mcp=invalid (%s)\n' "$agent" "$cfg_path"
            if [ "$overall_rc" -eq 0 ]; then
                overall_rc="$rc"
            fi
        fi
    done
    return "$overall_rc"
}

ac_mcp_preflight_agents() {
    local agents_csv="${1:-}"
    local home_dir="${2:-}"
    local ac_root="${3:-}"
    local ac_python="${4:-}"
    local ac_config_dir="${5:-}"
    local ac_local_config="${6:-}"
    local backup="${7:-0}"
    local check_writable="${8:-1}"

    if [ -z "$home_dir" ]; then
        printf 'Home directory must not be empty\n' >&2
        return 2
    fi
    _ac_mcp_validate_flag01 "backup" "$backup" || return $?
    _ac_mcp_validate_flag01 "check_writable" "$check_writable" || return $?
    local normalized
    normalized=$(ac_normalize_agents_csv "$agents_csv") || return $?

    local -a agents=()
    _ac_mcp_split_csv "$normalized"

    local agent cfg_path state rc conflict_rc=0
    for agent in "${agents[@]}"; do
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || return $?
        _ac_mcp_preflight_target_path "$cfg_path" "$check_writable" || return $?
        rc=0
        state=$(ac_mcp_check_agent "$agent" "$home_dir" "$ac_root" "$ac_python" "$ac_config_dir" "$ac_local_config") || rc=$?
        if [ "$rc" -ne 0 ]; then
            return "$rc"
        fi
        if [ "$state" = "conflict" ] && [ "$backup" != "1" ]; then
            printf 'Error: MCP config conflict for agent %s at %s (re-run with --backup to overwrite)\n' "$agent" "$cfg_path" >&2
            conflict_rc=4
        fi
    done
    return "$conflict_rc"
}

ac_mcp_apply_agents() {
    local agents_csv="${1:-}"
    local home_dir="${2:-}"
    local ac_root="${3:-}"
    local ac_python="${4:-}"
    local ac_config_dir="${5:-}"
    local ac_local_config="${6:-}"
    local dry_run="${7:-0}"
    local backup="${8:-0}"

    if [ -z "$home_dir" ]; then
        printf 'Home directory must not be empty\n' >&2
        return 2
    fi
    _ac_mcp_validate_flag01 "dry_run" "$dry_run" || return $?
    _ac_mcp_validate_flag01 "backup" "$backup" || return $?
    local normalized
    normalized=$(ac_normalize_agents_csv "$agents_csv") || return $?

    local check_writable=1
    if [ "$dry_run" = "1" ]; then
        check_writable=0
    fi
    ac_mcp_preflight_agents "$normalized" "$home_dir" "$ac_root" "$ac_python" "$ac_config_dir" "$ac_local_config" "$backup" "$check_writable" || return $?

    local py_bin repo_root
    py_bin=$(ac_python_bin) || return $?
    repo_root=$(ac_repo_root) || return $?

    local -a agents=()
    _ac_mcp_split_csv "$normalized"

    local rollback_dir=""
    if [ "$dry_run" = "0" ]; then
        rollback_dir=$(_ac_mcp_prepare_snapshots "$py_bin" "$home_dir" "${agents[@]}") || return $?
    fi

    local agent cfg_path fmt state rc idx=0
    for agent in "${agents[@]}"; do
        rc=0
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        fmt=$(ac_agent_mcp_config_format "$agent") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        local -a cmd_args=(
            --format "$fmt"
            --config-path "$cfg_path"
            --server-name "agent-context"
            --ac-python "$ac_python"
            --ac-root "$ac_root"
            --ac-config-dir "$ac_config_dir"
            --ac-local-config "$ac_local_config"
            --apply
        )
        if [ "$dry_run" = "1" ]; then
            cmd_args+=(--dry-run)
        fi
        if [ "$backup" = "1" ]; then
            cmd_args+=(--backup)
        fi
        rc=0
        state=$(PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I "${repo_root}/lib/ac_mcp_config.py" "${cmd_args[@]}") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        if [ "$dry_run" = "1" ]; then
            printf '[DRY-RUN] ac-mcp (%s): %s %s\n' "$agent" "$state" "$cfg_path"
        else
            printf '[OK] ac-mcp (%s): %s %s\n' "$agent" "$state" "$cfg_path"
        fi
        idx=$((idx + 1))
    done

    _ac_mcp_finish_rollback "$rollback_dir" -1 || return $?
}

ac_mcp_remove_agents() {
    local agents_csv="${1:-}"
    local home_dir="${2:-}"
    local dry_run="${3:-0}"
    local backup="${4:-0}"

    if [ -z "$home_dir" ]; then
        printf 'Home directory must not be empty\n' >&2
        return 2
    fi
    _ac_mcp_validate_flag01 "dry_run" "$dry_run" || return $?
    _ac_mcp_validate_flag01 "backup" "$backup" || return $?
    local normalized
    normalized=$(ac_normalize_agents_csv "$agents_csv") || return $?

    local py_bin repo_root
    py_bin=$(ac_python_bin) || return $?
    repo_root=$(ac_repo_root) || return $?

    local -a agents=()
    _ac_mcp_split_csv "$normalized"

    local agent cfg_path fmt state rc rm_check_writable
    for agent in "${agents[@]}"; do
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || return $?
        fmt=$(ac_agent_mcp_config_format "$agent") || return $?
        rm_check_writable=0
        if [ "$dry_run" != "1" ] && [ -e "$cfg_path" ]; then
            rm_check_writable=1
        fi
        _ac_mcp_preflight_target_path "$cfg_path" "$rm_check_writable" || return $?
        rc=0
        state=$(PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I "${repo_root}/lib/ac_mcp_config.py" \
            --format "$fmt" \
            --config-path "$cfg_path" \
            --server-name "agent-context" \
            --remove \
            --dry-run) || rc=$?
        [ "$rc" -eq 0 ] || return "$rc"
    done

    local rollback_dir=""
    if [ "$dry_run" = "0" ]; then
        rollback_dir=$(_ac_mcp_prepare_snapshots "$py_bin" "$home_dir" "${agents[@]}") || return $?
    fi

    local idx=0
    for agent in "${agents[@]}"; do
        rc=0
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        fmt=$(ac_agent_mcp_config_format "$agent") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        local -a cmd_args=(
            --format "$fmt"
            --config-path "$cfg_path"
            --server-name "agent-context"
            --remove
        )
        if [ "$dry_run" = "1" ]; then
            cmd_args+=(--dry-run)
        fi
        if [ "$backup" = "1" ]; then
            cmd_args+=(--backup)
        fi
        rc=0
        state=$(PYTHONDONTWRITEBYTECODE=1 "$py_bin" -B -I "${repo_root}/lib/ac_mcp_config.py" "${cmd_args[@]}") || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_mcp_rollback_on_error "$rollback_dir" "$idx" "$rc" "$agent"
            return "$rc"
        fi
        if [ "$dry_run" = "1" ]; then
            printf '[DRY-RUN] ac-mcp-remove (%s): %s %s\n' "$agent" "$state" "$cfg_path"
        else
            printf '[OK] ac-mcp-remove (%s): %s %s\n' "$agent" "$state" "$cfg_path"
        fi
        idx=$((idx + 1))
    done

    _ac_mcp_finish_rollback "$rollback_dir" -1 || return $?
}
