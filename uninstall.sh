#!/usr/bin/env bash
# Agent-neutral safe uninstaller for agent-context-mcp-server.
# Bash 3.2 compatible; preview-only by default (requires --yes to modify files).

set -euo pipefail

_ac_uninstall_resolve_repo_root() {
    local source_path="${BASH_SOURCE[0]}"
    local dir_path link_target
    while [ -L "$source_path" ]; do
        dir_path=$(cd -P -- "$(dirname -- "$source_path")" && pwd -P) || return 1
        link_target=$(readlink "$source_path") || return 1
        case "$link_target" in
            /*) source_path="$link_target" ;;
            *) source_path="${dir_path}/${link_target}" ;;
        esac
    done
    cd -P -- "$(dirname -- "$source_path")" && pwd -P
}

_ac_uninstall_usage() {
    local prog_name="${1:-uninstall.sh}"
    printf '%s\n' \
        "Usage: ${prog_name} [OPTIONS]" \
        "" \
        "Safe uninstaller for agent-context-mcp-server." \
        "Preview-only by default; pass --yes to remove MCP entries and installer hooks." \
        "" \
        "Options:" \
        '  --yes                          Apply removals (default without --yes is preview-only)' \
        '  --purge-config                 Also remove local sources.local.yaml (requires --yes)' \
        '  --agents <csv>                 Comma-separated agent IDs (default: all registered agents)' \
        '  --home <dir>                   Target home directory (default: $HOME)' \
        '  --config-dir <dir>             Expected shared config directory (default: <repo>/config)' \
        '  --local-config <path>          Local sources.local.yaml path override' \
        '  --venv-dir <dir>               Expected venv directory (alias: --venv; default: <repo>/.venv)' \
        '  --python <path>                Expected installed Python executable (mutually exclusive with --venv-dir)' \
        '  --backup                       Back up modified MCP/hooks files before changing them' \
        '  --dry-run                      Explicit preview-only mode (zero writes even with --yes)' \
        '  -h, --help                     Show this help message and exit'
}

_ac_uninstall_realpath() {
    local helper_py="${1:-}"
    local raw_path="${2:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$raw_path"
}

_ac_uninstall_validate_abs_nonroot() {
    local label="${1:-}"
    local raw_val="${2:-}"
    local helper_py="${3:-}"
    local trimmed
    trimmed=$(ac_trim_ws "$raw_val")
    if [ -z "$trimmed" ]; then
        printf 'Error: %s must not be empty\n' "$label" >&2
        return 2
    fi
    case "$raw_val" in
        *$'\n'*|*$'\r'*)
            printf 'Error: %s must not contain control characters\n' "$label" >&2
            return 2
            ;;
        /*) ;;
        *)
            printf 'Error: %s must be an absolute path: %s\n' "$label" "$raw_val" >&2
            return 2
            ;;
    esac
    local cleaned rc=0
    cleaned=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, sys
p = sys.argv[1]
stripped = p.rstrip("/")
if not stripped or os.path.realpath(p) == "/":
    raise SystemExit(2)
print(stripped)
' "$raw_val") || rc=$?
    if [ "$rc" -eq 2 ]; then
        printf 'Error: %s must not be root directory (/)\n' "$label" >&2
        return 2
    elif [ "$rc" -ne 0 ]; then
        return 3
    fi
    printf '%s\n' "$cleaned"
}

_ac_uninstall_parse_agents_strict() {
    local csv="${1:-}"
    _AC_UN_AGENTS=()
    if [ -z "$csv" ]; then
        printf 'Error: --agents must not be empty\n' >&2
        return 2
    fi
    case "$csv" in
        ,*|*,|*,,*)
            printf 'Error: invalid empty entry in --agents: %s\n' "$csv" >&2
            return 2
            ;;
    esac

    local rest="$csv" raw item seen=""
    while [ -n "$rest" ]; do
        case "$rest" in
            *,*)
                raw="${rest%%,*}"
                rest="${rest#*,}"
                ;;
            *)
                raw="$rest"
                rest=""
                ;;
        esac
        item=$(ac_trim_ws "$raw")
        if [ -z "$item" ]; then
            printf 'Error: invalid empty entry in --agents: %s\n' "$csv" >&2
            return 2
        fi
        if ! ac_valid_agent_id "$item"; then
            printf 'Error: invalid agent id: %s\n' "$item" >&2
            return 2
        fi
        if ! ac_agent_exists "$item"; then
            printf 'Error: unknown agent: %s\n' "$item" >&2
            return 2
        fi
        case ",${seen}," in
            *",${item},"*)
                printf 'Error: duplicate agent id in --agents: %s\n' "$item" >&2
                return 2
                ;;
            *)
                if [ -z "$seen" ]; then
                    seen="$item"
                else
                    seen="${seen},${item}"
                fi
                ;;
        esac
        _AC_UN_AGENTS[${#_AC_UN_AGENTS[@]}]="$item"
    done

    if [ "${#_AC_UN_AGENTS[@]}" -eq 0 ]; then
        printf 'Error: --agents must not be empty\n' >&2
        return 2
    fi
    return 0
}

_ac_uninstall_discover_all_agents() {
    local list_out
    list_out=$(ac_agent_list) || return $?
    local nl=$'\n'
    local rest="$list_out"
    local id
    _AC_UN_AGENTS=()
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
        _AC_UN_AGENTS[${#_AC_UN_AGENTS[@]}]="$id"
    done
    if [ "${#_AC_UN_AGENTS[@]}" -eq 0 ]; then
        printf 'Error: no registered agents found\n' >&2
        return 2
    fi
    return 0
}

_ac_uninstall_check_writable_parent() {
    local target_path="${1:-}"
    local parent_dir
    parent_dir=$(dirname -- "$target_path")
    if [ ! -d "$parent_dir" ]; then
        printf 'Error: parent directory does not exist: %s (for %s)\n' "$parent_dir" "$target_path" >&2
        return 3
    fi
    if [ ! -w "$parent_dir" ]; then
        printf 'Error: parent directory is not writable: %s (for %s)\n' "$parent_dir" "$target_path" >&2
        return 3
    fi
    return 0
}

_ac_uninstall_preflight_overlaps() {
    local helper_py="${1:-}"
    shift
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, sys

args = sys.argv[1:]
seen = {}
for i in range(0, len(args), 2):
    label = args[i]
    raw = args[i + 1]
    try:
        canon = os.path.realpath(raw)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot resolve target path for {label} ({raw}): {exc}\n")
        raise SystemExit(3)
    if canon in seen:
        prev_label, prev_raw = seen[canon]
        sys.stderr.write(
            f"Error: overlapping target paths: {prev_label} ({prev_raw}) "
            f"and {label} ({raw}) both resolve to {canon}\n"
        )
        raise SystemExit(3)
    seen[canon] = (label, raw)
' "$@"
}

_ac_uninstall_inspect_mcp_ownership() {
    local helper_py="${1:-}"
    local mcp_mod_path="${2:-}"
    local fmt="${3:-}"
    local cfg_path="${4:-}"
    local server_name="${5:-}"
    local repo_root="${6:-}"
    local config_dir="${7:-}"
    local local_config="${8:-}"
    local expected_ac_python="${9:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import importlib.util
import os
import sys

(
    mcp_mod_path,
    fmt,
    cfg_path,
    server_name,
    repo_root,
    config_dir,
    local_config,
    expected_ac_python,
) = sys.argv[1:9]

def _paths_match(actual: str, expected: str) -> bool:
    if (
        not isinstance(actual, str)
        or not actual
        or not isinstance(expected, str)
        or not expected
    ):
        return False
    if "\x00" in actual or "\r" in actual or "\n" in actual:
        return False
    if "\x00" in expected or "\r" in expected or "\n" in expected:
        return False
    if not actual.startswith("/") or not expected.startswith("/"):
        return False
    try:
        return os.path.realpath(actual) == os.path.realpath(expected)
    except OSError:
        return False

def _exec_paths_match(actual: str, expected: str) -> bool:
    if (
        not isinstance(actual, str)
        or not actual
        or not isinstance(expected, str)
        or not expected
    ):
        return False
    if "\x00" in actual or "\r" in actual or "\n" in actual:
        return False
    if "\x00" in expected or "\r" in expected or "\n" in expected:
        return False
    if not actual.startswith("/") or not expected.startswith("/"):
        return False
    if actual.endswith("/") or expected.endswith("/"):
        return False
    act_parent, act_base = os.path.split(actual)
    exp_parent, exp_base = os.path.split(expected)
    if (
        not act_parent
        or not exp_parent
        or act_base in ("", ".", "..")
        or exp_base in ("", ".", "..")
    ):
        return False
    if act_base != exp_base:
        return False
    try:
        return os.path.realpath(act_parent) == os.path.realpath(exp_parent)
    except OSError:
        return False

def _is_owned_entry(
    entry,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_src_dir: str,
    mod,
) -> bool:
    if not isinstance(entry, dict):
        return False
    if set(entry.keys()) != {"command", "args", "env"}:
        return False

    command = entry.get("command")
    if not isinstance(command, str) or not command.strip():
        return False
    if "\x00" in command or command.startswith("-") or not os.path.isabs(command):
        return False
    if mod._has_disallowed_chars(command) or mod._is_disallowed_system_python(command):
        return False
    for kw in mod.FORBIDDEN_KEYWORDS:
        if kw in command:
            return False
    if not _exec_paths_match(command, expected_ac_python):
        return False

    args = entry.get("args")
    if not isinstance(args, list) or len(args) != 8:
        return False
    if not all(isinstance(tok, str) and "\x00" not in tok for tok in args):
        return False
    if args[:4] != ["-B", "-m", "agent_context.cli", "mcp"]:
        return False
    if args[4] != "--config-dir" or args[6] != "--local-config":
        return False
    for tok in args:
        for kw in mod.FORBIDDEN_KEYWORDS:
            if kw in tok:
                return False
    if not _paths_match(args[5], expected_config_dir):
        return False
    if not _paths_match(args[7], expected_local_config):
        return False

    env = entry.get("env")
    if not isinstance(env, dict) or set(env.keys()) != {"PYTHONPATH"}:
        return False
    pypath = env.get("PYTHONPATH")
    if not isinstance(pypath, str) or "\x00" in pypath:
        return False
    for kw in mod.FORBIDDEN_KEYWORDS:
        if kw in pypath:
            return False
    if not _paths_match(pypath, expected_src_dir):
        return False

    return True

spec = importlib.util.spec_from_file_location("_ac_mcp_config_mod", mcp_mod_path)
if spec is None or spec.loader is None:
    sys.stderr.write(f"Error: cannot load MCP config helper: {mcp_mod_path}\n")
    raise SystemExit(3)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

if fmt not in ("json", "toml"):
    sys.stderr.write(f"Error: unsupported MCP format: {fmt}\n")
    raise SystemExit(2)

expected_config_dir = config_dir
expected_src_dir = os.path.join(repo_root, "src")
expected_local_config = local_config

try:
    real_path = mod.resolve_target_path(cfg_path)
    raw = mod.read_target_text(real_path)
except mod.ConfigParseError as exc:
    sys.stderr.write(f"Error: {exc}\n")
    raise SystemExit(3)
except OSError as exc:
    sys.stderr.write(f"Error: cannot read MCP config {cfg_path}: {exc}\n")
    raise SystemExit(3)

if raw is None:
    print("absent")
    raise SystemExit(0)

try:
    if fmt == "json":
        if raw.strip(" \t\r\n") == "":
            print("unchanged")
            raise SystemExit(0)
        data = mod._parse_strict_json(raw, real_path)
        mcp_servers = data.get("mcpServers")
        if not isinstance(mcp_servers, dict) or server_name not in mcp_servers:
            print("unchanged")
            raise SystemExit(0)
        entry = mcp_servers[server_name]
        if _is_owned_entry(
            entry,
            expected_ac_python,
            expected_config_dir,
            expected_local_config,
            expected_src_dir,
            mod,
        ):
            print("would-remove")
        else:
            print("foreign")
        raise SystemExit(0)

    if mod._is_blank_toml(raw):
        print("unchanged")
        raise SystemExit(0)
    mod._validate_toml_with_tomllib(raw, f"{real_path}")
    parser = mod._TomlParser(raw)
    parser.parse()
    if "mcp_servers" in parser.root and not isinstance(parser.root["mcp_servers"], dict):
        raise mod.ConfigParseError(f"mcp_servers in {real_path} must be a table")
    target_path = ("mcp_servers", server_name)
    env_path = ("mcp_servers", server_name, "env")
    mcp_servers = parser.root.get("mcp_servers")
    has_entry = isinstance(mcp_servers, dict) and server_name in mcp_servers
    has_target_section = any(sec.path[:2] == target_path for sec in parser.sections)
    has_target_kv = any(kv.path[:2] == target_path for kv in parser.kv_statements)
    if not has_entry and not has_target_section and not has_target_kv:
        print("unchanged")
        raise SystemExit(0)
    unexpected_subtables = any(
        len(sec.path) > 2 and sec.path[:2] == target_path and sec.path != env_path
        for sec in parser.sections
    )
    if unexpected_subtables or not has_entry:
        print("foreign")
        raise SystemExit(0)
    entry = mcp_servers[server_name]
    if _is_owned_entry(
        entry,
        expected_ac_python,
        expected_config_dir,
        expected_local_config,
        expected_src_dir,
        mod,
    ):
        print("would-remove")
    else:
        print("foreign")
    raise SystemExit(0)
except mod.ConfigParseError as exc:
    sys.stderr.write(f"Error: {exc}\n")
    raise SystemExit(3)
' "$mcp_mod_path" "$fmt" "$cfg_path" "$server_name" "$repo_root" "$config_dir" "$local_config" "$expected_ac_python"
}

_ac_uninstall_nul_list_contains() {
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

_ac_uninstall_record_existing_baks() {
    local target_path="${1:-}"
    local bak_style="${2:-none}"
    local out_file="${3:-}"
    : > "$out_file" || return 1
    local bak
    if [ "$bak_style" = "dot" ]; then
        for bak in "${target_path}.bak."*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            printf '%s\0' "$bak" >> "$out_file" || return 1
        done
    fi
}

_ac_uninstall_remove_new_baks() {
    local target_path="${1:-}"
    local bak_style="${2:-none}"
    local existing_file="${3:-}"
    local bak
    if [ "$bak_style" = "dot" ]; then
        for bak in "${target_path}.bak."*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            if ! _ac_uninstall_nul_list_contains "$existing_file" "$bak"; then
                if ! rm -f -- "$bak"; then
                    printf 'Error: failed to remove rollback backup %s (for %s)\n' "$bak" "$target_path" >&2
                    return 1
                fi
            fi
        done
    fi
    return 0
}

_ac_uninstall_rb_push_file() {
    local rollback_dir="${1:-}"
    local target_path="${2:-}"
    local bak_style="${3:-none}"

    local snap_dir="${rollback_dir}/snap_${_AC_RB_COUNT}"
    mkdir -p -- "$snap_dir" || return 1
    printf '%s\0' "$target_path" > "${snap_dir}/path" || return 1
    printf '%s\n' "$bak_style" > "${snap_dir}/bak_style" || return 1

    if [ -L "$target_path" ]; then
        local link_target
        link_target=$(readlink "$target_path") || return 1
        printf 'symlink\n' > "${snap_dir}/kind" || return 1
        printf '%s\0' "$link_target" > "${snap_dir}/link_target" || return 1
    elif [ -f "$target_path" ]; then
        printf 'file\n' > "${snap_dir}/kind" || return 1
        cp -p -- "$target_path" "${snap_dir}/file" || return 1
    else
        printf 'absent\n' > "${snap_dir}/kind" || return 1
    fi

    _ac_uninstall_record_existing_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
    _AC_RB_COUNT=$((_AC_RB_COUNT + 1))
}

_ac_uninstall_rb_push_target_pair() {
    local rollback_dir="${1:-}"
    local helper_py="${2:-}"
    local target_path="${3:-}"
    local bak_style="${4:-none}"

    local real_path
    real_path=$(_ac_uninstall_realpath "$helper_py" "$target_path") || return 1
    if [ -L "$target_path" ]; then
        if [ -n "$real_path" ] && [ "$real_path" != "$target_path" ]; then
            _ac_uninstall_rb_push_file "$rollback_dir" "$real_path" "$bak_style" || return 1
        fi
        _ac_uninstall_rb_push_file "$rollback_dir" "$target_path" "$bak_style" || return 1
    else
        if [ -n "$real_path" ]; then
            _ac_uninstall_rb_push_file "$rollback_dir" "$real_path" "$bak_style" || return 1
        else
            _ac_uninstall_rb_push_file "$rollback_dir" "$target_path" "$bak_style" || return 1
        fi
    fi
}

_ac_uninstall_file_matches_snapshot() {
    local helper_py="${1:-}"
    local snap_file="${2:-}"
    local target_path="${3:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, stat, sys
snap_file, target_path = sys.argv[1], sys.argv[2]
try:
    sa = os.lstat(snap_file)
    sb = os.lstat(target_path)
except OSError:
    raise SystemExit(1)
if not stat.S_ISREG(sb.st_mode):
    raise SystemExit(1)
if stat.S_IMODE(sa.st_mode) != stat.S_IMODE(sb.st_mode):
    raise SystemExit(1)
if sa.st_size != sb.st_size:
    raise SystemExit(1)
with open(snap_file, "rb") as fa, open(target_path, "rb") as fb:
    while True:
        ca = fa.read(65536)
        cb = fb.read(65536)
        if ca != cb:
            raise SystemExit(1)
        if not ca:
            break
raise SystemExit(0)
' "$snap_file" "$target_path"
}

_ac_uninstall_restore_one_snapshot() {
    local snap_dir="${1:-}"
    local helper_py="${2:-}"
    [ -d "$snap_dir" ] || return 0

    local target_path="" kind="" bak_style="none"
    IFS= read -r -d "" target_path < "${snap_dir}/path" || [ -n "$target_path" ] || return 1
    IFS= read -r kind < "${snap_dir}/kind" || return 1
    IFS= read -r bak_style < "${snap_dir}/bak_style" || true

    if [ "$kind" = "file" ]; then
        if [ ! -f "${snap_dir}/file" ]; then
            printf 'Error: missing snapshot file for %s\n' "$target_path" >&2
            return 1
        fi
        if ! _ac_uninstall_file_matches_snapshot "$helper_py" "${snap_dir}/file" "$target_path"; then
            local restore_parent restore_tmp
            restore_parent=$(dirname -- "$target_path")
            restore_tmp=$(mktemp "${restore_parent}/.ac-uninstall-restore.XXXXXX") || {
                printf 'Error: failed to create temp file while restoring %s\n' "$target_path" >&2
                return 1
            }
            if cp -p -- "${snap_dir}/file" "$restore_tmp" && mv -f -- "$restore_tmp" "$target_path"; then
                :
            else
                rm -f -- "$restore_tmp" 2>/dev/null || true
                printf 'Error: failed to restore snapshot for %s\n' "$target_path" >&2
                return 1
            fi
        fi
        _ac_uninstall_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
        return 0
    fi

    if [ "$kind" = "symlink" ]; then
        local link_target="" cur_target=""
        IFS= read -r -d "" link_target < "${snap_dir}/link_target" || [ -n "$link_target" ] || return 1
        if [ -L "$target_path" ]; then
            cur_target=$(readlink "$target_path" 2>/dev/null || true)
        fi
        if [ ! -L "$target_path" ] || [ "$cur_target" != "$link_target" ]; then
            local restore_parent link_tmp_dir
            restore_parent=$(dirname -- "$target_path")
            link_tmp_dir=$(mktemp -d "${restore_parent}/.ac-uninstall-link.XXXXXX") || {
                printf 'Error: failed to create temp dir while restoring symlink %s\n' "$target_path" >&2
                return 1
            }
            if ln -s -- "$link_target" "${link_tmp_dir}/link" && mv -f -- "${link_tmp_dir}/link" "$target_path"; then
                rmdir -- "$link_tmp_dir" 2>/dev/null || true
            else
                rm -rf -- "$link_tmp_dir" 2>/dev/null || true
                printf 'Error: failed to restore symlink %s\n' "$target_path" >&2
                return 1
            fi
        fi
        _ac_uninstall_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
        return 0
    fi

    _ac_uninstall_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
    return 0
}

_ac_uninstall_cleanup_rb() {
    local exit_rc=$?
    local rollback_dir="${1:-${_AC_RB_DIR:-}}"
    [ -n "$rollback_dir" ] || return 0
    if [ "${_AC_RB_PRESERVE:-0}" = "1" ]; then
        return 0
    fi
    if [ "$exit_rc" -ne 0 ] && [ "$#" -eq 0 ]; then
        return 0
    fi
    rm -rf -- "$rollback_dir" 2>/dev/null || true
    if [ "$rollback_dir" = "${_AC_RB_DIR:-}" ]; then
        _AC_RB_DIR=""
    fi
    return 0
}

_ac_uninstall_rollback_all() {
    local rollback_dir="${1:-}"
    local count="${2:-0}"
    local helper_py="${3:-}"
    local orig_rc="${4:-1}"
    local step_name="${5:-unknown}"

    [ -n "$rollback_dir" ] || return 0
    local idx=$((count - 1))
    local rollback_failed=0
    while [ "$idx" -ge 0 ]; do
        if ! _ac_uninstall_restore_one_snapshot "${rollback_dir}/snap_${idx}" "$helper_py"; then
            rollback_failed=1
        fi
        idx=$((idx - 1))
    done

    if [ "$rollback_failed" -ne 0 ]; then
        _AC_RB_PRESERVE=1
        printf 'Error: rollback incomplete after %s failed (exit %s); preserved rescue snapshots in %s\n' \
            "$step_name" "$orig_rc" "$rollback_dir" >&2
        return 1
    fi
    _ac_uninstall_cleanup_rb "$rollback_dir"
    return 0
}

main() {
    local repo_root
    repo_root=$(_ac_uninstall_resolve_repo_root) || exit 1

    # shellcheck source=lib/installer-lib.sh
    source "${repo_root}/lib/installer-lib.sh"
    # shellcheck source=lib/ac-mcp-config.sh
    source "${repo_root}/lib/ac-mcp-config.sh"

    local opt_yes=0
    local opt_purge_config=0
    local opt_agents=""
    local opt_agents_set=0
    local opt_home=""
    local opt_home_set=0
    local opt_config_dir=""
    local opt_config_dir_set=0
    local opt_local_config=""
    local opt_local_config_set=0
    local opt_venv_dir=""
    local opt_venv_dir_set=0
    local opt_python=""
    local opt_python_set=0
    local opt_backup=0
    local opt_dry_run=0
    local opt_help=0

    local arg opt_name opt_val
    while [ "$#" -gt 0 ]; do
        arg="$1"
        case "$arg" in
            --yes)
                opt_yes=1
                shift
                ;;
            --purge-config)
                opt_purge_config=1
                shift
                ;;
            --backup)
                opt_backup=1
                shift
                ;;
            --dry-run)
                opt_dry_run=1
                shift
                ;;
            -h|--help)
                opt_help=1
                shift
                ;;
            --agents=*)
                opt_agents="${arg#*=}"
                opt_agents_set=1
                shift
                ;;
            --home=*)
                opt_home="${arg#*=}"
                opt_home_set=1
                shift
                ;;
            --config-dir=*)
                opt_config_dir="${arg#*=}"
                opt_config_dir_set=1
                shift
                ;;
            --local-config=*)
                opt_local_config="${arg#*=}"
                opt_local_config_set=1
                shift
                ;;
            --venv-dir=*|--venv=*)
                opt_venv_dir="${arg#*=}"
                opt_venv_dir_set=1
                shift
                ;;
            --python=*)
                opt_python="${arg#*=}"
                opt_python_set=1
                shift
                ;;
            --agents|--home|--config-dir|--local-config|--venv-dir|--venv|--python)
                if [ "$#" -lt 2 ]; then
                    printf 'Error: option %s requires a value\n' "$arg" >&2
                    exit 2
                fi
                opt_val="$2"
                case "$opt_val" in
                    -*)
                        printf 'Error: option %s requires a value (got %s)\n' "$arg" "$opt_val" >&2
                        exit 2
                        ;;
                esac
                case "$arg" in
                    --agents)
                        opt_agents="$opt_val"
                        opt_agents_set=1
                        ;;
                    --home)
                        opt_home="$opt_val"
                        opt_home_set=1
                        ;;
                    --config-dir)
                        opt_config_dir="$opt_val"
                        opt_config_dir_set=1
                        ;;
                    --local-config)
                        opt_local_config="$opt_val"
                        opt_local_config_set=1
                        ;;
                    --venv-dir|--venv)
                        opt_venv_dir="$opt_val"
                        opt_venv_dir_set=1
                        ;;
                    --python)
                        opt_python="$opt_val"
                        opt_python_set=1
                        ;;
                esac
                shift 2
                ;;
            --yes=*|--purge-config=*|--backup=*|--dry-run=*|--help=*)
                opt_name="${arg%%=*}"
                printf 'Error: option %s does not accept a value\n' "$opt_name" >&2
                exit 2
                ;;
            -*)
                printf 'Error: unknown option: %s\n' "$arg" >&2
                exit 2
                ;;
            *)
                printf 'Error: unexpected argument: %s\n' "$arg" >&2
                exit 2
                ;;
        esac
    done

    if [ "$opt_help" -eq 1 ]; then
        _ac_uninstall_usage "$(basename -- "$0")"
        exit 0
    fi

    if [ "$opt_purge_config" -eq 1 ] && [ "$opt_yes" -ne 1 ]; then
        printf 'Error: --purge-config requires --yes (refusing to delete local config without explicit confirmation)\n' >&2
        exit 2
    fi

    if [ "$opt_venv_dir_set" -eq 1 ] && [ "$opt_python_set" -eq 1 ]; then
        printf 'Error: --venv-dir/--venv and --python are mutually exclusive\n' >&2
        exit 2
    fi

    local helper_py rc=0
    helper_py=$(ac_python_bin) || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit 3
    fi

    # Validate --home (or $HOME)
    local raw_home=""
    if [ "$opt_home_set" -eq 1 ]; then
        raw_home="$opt_home"
    elif [ -n "${HOME:-}" ]; then
        raw_home="$HOME"
    fi
    local effective_home
    rc=0
    effective_home=$(_ac_uninstall_validate_abs_nonroot "home directory" "$raw_home" "$helper_py") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi
    if { [ -e "$effective_home" ] || [ -L "$effective_home" ]; } && [ ! -d "$effective_home" ]; then
        printf 'Error: home path exists and is not a directory: %s\n' "$effective_home" >&2
        exit 3
    fi

    # Validate --config-dir (or default under repo_root)
    local config_dir
    if [ "$opt_config_dir_set" -eq 1 ]; then
        rc=0
        config_dir=$(_ac_uninstall_validate_abs_nonroot "--config-dir" "$opt_config_dir" "$helper_py") || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    else
        config_dir="${repo_root}/config"
    fi

    # Validate --local-config (or default under effective_home)
    local local_config
    if [ "$opt_local_config_set" -eq 1 ]; then
        rc=0
        local_config=$(_ac_uninstall_validate_abs_nonroot "--local-config" "$opt_local_config" "$helper_py") || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    else
        local_config="${effective_home}/.config/agent-context/sources.local.yaml"
    fi

    # Validate --venv-dir/--venv or --python and determine expected installed Python executable
    local expected_ac_python venv_dir
    if [ "$opt_python_set" -eq 1 ]; then
        if [ "$opt_python" != "/" ]; then
            case "$opt_python" in
                */)
                    printf 'Error: --python must not end with a directory separator: %s\n' "$opt_python" >&2
                    exit 2
                    ;;
            esac
        fi
        rc=0
        expected_ac_python=$(_ac_uninstall_validate_abs_nonroot "--python" "$opt_python" "$helper_py") || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        case "$expected_ac_python" in
            */.|*/..)
                printf 'Error: --python must reference an executable file path: %s\n' "$opt_python" >&2
                exit 2
                ;;
        esac
    elif [ "$opt_venv_dir_set" -eq 1 ]; then
        rc=0
        venv_dir=$(_ac_uninstall_validate_abs_nonroot "--venv-dir" "$opt_venv_dir" "$helper_py") || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        expected_ac_python="${venv_dir}/bin/python"
    else
        expected_ac_python="${repo_root}/.venv/bin/python"
    fi

    # Discover and validate target agents
    _AC_UN_AGENTS=()
    if [ "$opt_agents_set" -eq 1 ]; then
        rc=0
        _ac_uninstall_parse_agents_strict "$opt_agents" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    else
        rc=0
        _ac_uninstall_discover_all_agents || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    fi

    local will_write=0
    if [ "$opt_yes" -eq 1 ] && [ "$opt_dry_run" -eq 0 ]; then
        will_write=1
    fi

    # Load all target adapters and collect metadata
    local -a target_mcp_paths=()
    local -a target_mcp_formats=()
    local -a target_mcp_states=()
    local -a target_hooks_support=()
    local -a target_hooks_paths=()
    local -a target_hooks_states=()
    local -a overlap_pairs=()
    local agents_csv=""

    local idx=0 agent cfg_path fmt hooks_sup hook_path
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        rc=0
        ac_load_agent "$agent" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit 3
        fi
        cfg_path=$(ac_mcp_config_path "$agent" "$effective_home") || exit 3
        fmt=$(ac_agent_mcp_config_format "$agent") || exit 3
        hooks_sup=$(ac_agent_hooks_support "$agent") || exit 3

        target_mcp_paths[$idx]="$cfg_path"
        target_mcp_formats[$idx]="$fmt"
        target_mcp_states[$idx]="absent"
        target_hooks_support[$idx]="$hooks_sup"
        target_hooks_paths[$idx]=""
        target_hooks_states[$idx]="skipped"
        overlap_pairs+=("mcp:${agent}" "$cfg_path")

        if [ "$hooks_sup" = "yes" ]; then
            case "$agent" in
                claude)
                    hook_path="${effective_home}/.claude/settings.json"
                    target_hooks_paths[$idx]="$hook_path"
                    overlap_pairs+=("hooks:claude" "$hook_path")
                    ;;
                pi)
                    hook_path="${effective_home}/.pi/agent/extensions/agent-context-sync.ts"
                    target_hooks_paths[$idx]="$hook_path"
                    overlap_pairs+=("hooks:pi" "$hook_path")
                    ;;
            esac
        fi
        if [ -z "$agents_csv" ]; then
            agents_csv="$agent"
        else
            agents_csv="${agents_csv},${agent}"
        fi
        idx=$((idx + 1))
    done

    if [ "$opt_purge_config" -eq 1 ]; then
        overlap_pairs+=("local_config" "$local_config")
    fi

    # Preflight 1: Canonical path overlap check
    rc=0
    _ac_uninstall_preflight_overlaps "$helper_py" "${overlap_pairs[@]}" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    # Preflight 2: MCP config validation & ownership inspection
    local mcp_state mcp_dry_state real_cfg
    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        cfg_path="${target_mcp_paths[$idx]}"
        fmt="${target_mcp_formats[$idx]}"

        if [ -d "$cfg_path" ]; then
            printf 'Error: MCP config path is a directory for agent %s: %s\n' "$agent" "$cfg_path" >&2
            exit 3
        fi

        rc=0
        mcp_state=$(_ac_uninstall_inspect_mcp_ownership \
            "$helper_py" \
            "${repo_root}/lib/ac_mcp_config.py" \
            "$fmt" \
            "$cfg_path" \
            "agent-context" \
            "$repo_root" \
            "$config_dir" \
            "$local_config" \
            "$expected_ac_python") || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi

        if [ "$mcp_state" = "would-remove" ]; then
            rc=0
            mcp_dry_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_mcp_config.py" \
                --format "$fmt" \
                --config-path "$cfg_path" \
                --server-name "agent-context" \
                --remove \
                --dry-run) || rc=$?
            if [ "$rc" -ne 0 ]; then
                exit "$rc"
            fi
            if [ "$mcp_dry_state" != "removed" ]; then
                printf 'Error: unexpected MCP removal dry-run state (%s) for %s: %s\n' "$mcp_dry_state" "$agent" "$cfg_path" >&2
                exit 3
            fi
            target_mcp_states[$idx]="would-remove"
            if [ "$will_write" -eq 1 ]; then
                real_cfg=$(_ac_uninstall_realpath "$helper_py" "$cfg_path") || exit 3
                _ac_uninstall_check_writable_parent "$real_cfg" || exit $?
                if [ ! -r "$real_cfg" ]; then
                    printf 'Error: MCP config file is not readable: %s\n' "$real_cfg" >&2
                    exit 3
                fi
            fi
        elif [ "$mcp_state" = "foreign" ]; then
            target_mcp_states[$idx]="foreign"
        elif [ "$mcp_state" = "unchanged" ]; then
            target_mcp_states[$idx]="unchanged"
        else
            target_mcp_states[$idx]="absent"
        fi
        idx=$((idx + 1))
    done

    # Preflight 3: Per-agent hooks validation & state inspection
    local hook_state real_hook_target
    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        hooks_sup="${target_hooks_support[$idx]}"
        hook_path="${target_hooks_paths[$idx]}"
        if [ "$hooks_sup" = "yes" ] && [ -n "$hook_path" ]; then
            rc=0
            case "$agent" in
                claude)
                    hook_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_hooks_remove.py" \
                        --settings "$hook_path" \
                        --ac-python "$expected_ac_python" \
                        --ac-root "$repo_root" \
                        --config-dir "$config_dir" \
                        --local-config "$local_config" \
                        --check) || rc=$?
                    ;;
                pi)
                    hook_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/scripts/apply_pi_hooks.py" \
                        --extension-path "$hook_path" \
                        --check) || rc=$?
                    ;;
                *)
                    hook_state="skipped"
                    ;;
            esac
            if [ "$rc" -ne 0 ]; then
                exit "$rc"
            fi
            target_hooks_states[$idx]="$hook_state"
            if [ "$hook_state" = "would-remove" ] && [ "$will_write" -eq 1 ]; then
                real_hook_target=$(_ac_uninstall_realpath "$helper_py" "$hook_path") || exit 3
                _ac_uninstall_check_writable_parent "$real_hook_target" || exit $?
            fi
        fi
        idx=$((idx + 1))
    done

    # Preflight 4: Local config inspection
    local local_config_state="absent"
    if [ "$opt_purge_config" -eq 1 ]; then
        if [ -d "$local_config" ]; then
            printf 'Error: local config path is a directory: %s\n' "$local_config" >&2
            exit 3
        fi
        if [ -e "$local_config" ] || [ -L "$local_config" ]; then
            local_config_state="would-remove"
            if [ "$will_write" -eq 1 ]; then
                _ac_uninstall_check_writable_parent "$local_config" || exit $?
            fi
        else
            local_config_state="absent"
        fi
    else
        if [ -e "$local_config" ] || [ -L "$local_config" ]; then
            local_config_state="kept"
        else
            local_config_state="absent"
        fi
    fi

    # Preview mode (default without --yes, or --dry-run)
    if [ "$will_write" -eq 0 ]; then
        if [ "$opt_dry_run" -eq 1 ]; then
            printf '[DRY-RUN] agent-context uninstall preview (no files will be modified):\n'
        else
            printf '[PREVIEW] agent-context uninstall preview (no files will be modified):\n'
        fi
        printf '  home: %s\n' "$effective_home"
        printf '  agents: %s\n' "$agents_csv"
        printf '  python: %s\n' "$expected_ac_python"
        printf '  config_dir: %s\n' "$config_dir"

        idx=0
        local display_state
        while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
            agent="${_AC_UN_AGENTS[$idx]}"
            cfg_path="${target_mcp_paths[$idx]}"
            case "${target_mcp_states[$idx]}" in
                would-remove)
                    printf '  mcp (%s): would remove (%s)\n' "$agent" "$cfg_path"
                    ;;
                foreign)
                    printf '  [KEEP] %s MCP (%s): agent-context entry is not managed by this installation; preserved\n' "$agent" "$cfg_path"
                    ;;
                *)
                    printf '  mcp (%s): %s (%s)\n' "$agent" "${target_mcp_states[$idx]}" "$cfg_path"
                    ;;
            esac
            idx=$((idx + 1))
        done

        idx=0
        while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
            agent="${_AC_UN_AGENTS[$idx]}"
            hooks_sup="${target_hooks_support[$idx]}"
            hook_path="${target_hooks_paths[$idx]}"
            if [ "$hooks_sup" = "yes" ] && [ -n "$hook_path" ]; then
                case "${target_hooks_states[$idx]}" in
                    would-remove) display_state="would remove" ;;
                    *) display_state="${target_hooks_states[$idx]}" ;;
                esac
                printf '  hooks (%s): %s (%s)\n' "$agent" "$display_state" "$hook_path"
            elif [ "$hooks_sup" = "yes" ]; then
                printf '  hooks (%s): skipped (no hook runner configured)\n' "$agent"
            else
                printf '  hooks (%s): skipped (not supported)\n' "$agent"
            fi
            idx=$((idx + 1))
        done

        case "$local_config_state" in
            would-remove)
                printf '  local_config: would remove (%s)\n' "$local_config"
                ;;
            kept)
                printf '  local_config: kept (pass --yes --purge-config to remove) (%s)\n' "$local_config"
                ;;
            *)
                printf '  local_config: absent (%s)\n' "$local_config"
                ;;
        esac

        if [ "$opt_dry_run" -eq 1 ]; then
            printf 'Dry-run complete. Re-run with --yes (without --dry-run) to apply.\n'
        else
            printf 'Preview complete. Re-run with --yes to apply.\n'
        fi
        exit 0
    fi

    # Apply mode (--yes without --dry-run): prepare transactional rollback snapshots first
    _AC_RB_DIR=""
    _AC_RB_COUNT=0
    _AC_RB_PRESERVE=0
    trap '_ac_uninstall_cleanup_rb' EXIT

    local tmp_base
    tmp_base=$(ac_strip_trailing_slash "${TMPDIR:-/tmp}")
    _AC_RB_DIR=$(mktemp -d "${tmp_base}/ac-uninstall-rollback.XXXXXX") || {
        printf 'Error: failed to create rollback snapshot directory\n' >&2
        exit 1
    }

    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        if [ "${target_mcp_states[$idx]}" = "would-remove" ]; then
            _ac_uninstall_rb_push_target_pair "$_AC_RB_DIR" "$helper_py" "${target_mcp_paths[$idx]}" "dot" || {
                printf 'Error: failed to snapshot MCP config for rollback: %s\n' "${target_mcp_paths[$idx]}" >&2
                exit 1
            }
        fi
        idx=$((idx + 1))
    done

    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        hooks_sup="${target_hooks_support[$idx]}"
        hook_path="${target_hooks_paths[$idx]}"
        if [ "$hooks_sup" = "yes" ] && [ -n "$hook_path" ] && [ "${target_hooks_states[$idx]}" = "would-remove" ]; then
            _ac_uninstall_rb_push_target_pair "$_AC_RB_DIR" "$helper_py" "$hook_path" "dot" || {
                printf 'Error: failed to snapshot hooks target for rollback (%s): %s\n' "$agent" "$hook_path" >&2
                exit 1
            }
        fi
        idx=$((idx + 1))
    done

    if [ "$opt_purge_config" -eq 1 ] && [ "$local_config_state" = "would-remove" ]; then
        _ac_uninstall_rb_push_file "$_AC_RB_DIR" "$local_config" "none" || {
            printf 'Error: failed to snapshot local config for rollback: %s\n' "$local_config" >&2
            exit 1
        }
    fi

    # Step 1: MCP removals
    local out_state
    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        cfg_path="${target_mcp_paths[$idx]}"
        fmt="${target_mcp_formats[$idx]}"
        if [ "${target_mcp_states[$idx]}" = "would-remove" ]; then
            local -a mcp_cmd=(
                --format "$fmt"
                --config-path "$cfg_path"
                --server-name "agent-context"
                --remove
            )
            if [ "$opt_backup" -eq 1 ]; then
                mcp_cmd+=(--backup)
            fi
            rc=0
            out_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_mcp_config.py" "${mcp_cmd[@]}") || rc=$?
            if [ "$rc" -ne 0 ]; then
                _ac_uninstall_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "mcp:${agent}" || true
                exit "$rc"
            fi
            printf '[OK] mcp (%s): %s (%s)\n' "$agent" "$out_state" "$cfg_path"
        elif [ "${target_mcp_states[$idx]}" = "foreign" ]; then
            printf '[KEEP] %s MCP (%s): agent-context entry is not managed by this installation; preserved\n' "$agent" "$cfg_path"
        else
            printf '[OK] mcp (%s): %s (%s)\n' "$agent" "${target_mcp_states[$idx]}" "$cfg_path"
        fi
        idx=$((idx + 1))
    done

    # Step 2: Hooks removal
    idx=0
    while [ "$idx" -lt "${#_AC_UN_AGENTS[@]}" ]; do
        agent="${_AC_UN_AGENTS[$idx]}"
        hooks_sup="${target_hooks_support[$idx]}"
        hook_path="${target_hooks_paths[$idx]}"
        hook_state="${target_hooks_states[$idx]}"
        if [ "$hooks_sup" = "yes" ] && [ -n "$hook_path" ]; then
            if [ "$hook_state" = "would-remove" ]; then
                local -a hooks_cmd=()
                rc=0
                case "$agent" in
                    claude)
                        hooks_cmd=(
                            --settings "$hook_path"
                            --ac-python "$expected_ac_python"
                            --ac-root "$repo_root"
                            --config-dir "$config_dir"
                            --local-config "$local_config"
                            --apply
                        )
                        if [ "$opt_backup" -eq 1 ]; then
                            hooks_cmd+=(--backup)
                        fi
                        out_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_hooks_remove.py" "${hooks_cmd[@]}") || rc=$?
                        ;;
                    pi)
                        hooks_cmd=(
                            --extension-path "$hook_path"
                            --remove
                        )
                        if [ "$opt_backup" -eq 1 ]; then
                            hooks_cmd+=(--backup)
                        fi
                        out_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/scripts/apply_pi_hooks.py" "${hooks_cmd[@]}") || rc=$?
                        ;;
                esac
                if [ "$rc" -ne 0 ]; then
                    _ac_uninstall_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "hooks:${agent}" || true
                    exit "$rc"
                fi
                printf '[OK] hooks (%s): %s (%s)\n' "$agent" "$out_state" "$hook_path"
            else
                printf '[OK] hooks (%s): %s (%s)\n' "$agent" "$hook_state" "$hook_path"
            fi
        elif [ "$hooks_sup" = "yes" ]; then
            printf '[SKIP] hooks (%s): no hook runner configured\n' "$agent"
        else
            printf '[SKIP] hooks (%s): not supported\n' "$agent"
        fi
        idx=$((idx + 1))
    done

    # Step 3: Local config purge
    if [ "$opt_purge_config" -eq 1 ]; then
        if [ "$local_config_state" = "would-remove" ]; then
            rc=0
            rm -- "$local_config" || rc=$?
            if [ "$rc" -ne 0 ]; then
                _ac_uninstall_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "purge-config" || true
                exit "$rc"
            fi
            printf '[OK] local_config: removed (%s)\n' "$local_config"
        else
            printf '[OK] local_config: absent (%s)\n' "$local_config"
        fi
    else
        printf '[OK] local_config: %s (%s)\n' "$local_config_state" "$local_config"
    fi

    _ac_uninstall_cleanup_rb "$_AC_RB_DIR"
}

main "$@"
