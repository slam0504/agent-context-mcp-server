#!/usr/bin/env bash
# Agent-neutral installer entrypoint for agent-context-mcp-server.
# Bash 3.2 compatible; performs full preflight checks before writing any files.

set -euo pipefail

_ac_install_resolve_repo_root() {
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

_ac_install_check_single_path() {
    local target_path="${1:-}"
    local check_writable="${2:-0}"

    if [ -d "$target_path" ]; then
        printf 'Error: target path is a directory: %s\n' "$target_path" >&2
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

_ac_install_realpath() {
    local helper_py="${1:-}"
    local target_path="${2:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$target_path"
}

_ac_install_normpath() {
    local helper_py="${1:-}"
    local raw_path="${2:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, sys
p = os.path.normpath(sys.argv[1])
if p.startswith("//"):
    p = "/" + p.lstrip("/")
print(p)
' "$raw_path"
}

_ac_install_rmtree_dir() {
    local helper_py="${1:-}"
    local target_dir="${2:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, shutil, sys
path = sys.argv[1]
if not os.path.lexists(path):
    raise SystemExit(0)
if os.path.islink(path) or not os.path.isdir(path):
    os.unlink(path)
    raise SystemExit(0)
for cur_root, dirs, _files in os.walk(path, topdown=True, followlinks=False):
    try:
        os.chmod(cur_root, os.stat(cur_root).st_mode | 0o700)
    except OSError:
        pass
    for d in dirs:
        dp = os.path.join(cur_root, d)
        if not os.path.islink(dp):
            try:
                os.chmod(dp, os.stat(dp).st_mode | 0o700)
            except OSError:
                pass
shutil.rmtree(path)
' "$target_dir"
}

_ac_install_snapshot_dir_tree() {
    local helper_py="${1:-}"
    local src_dir="${2:-}"
    local archive_path="${3:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, stat, sys, tarfile
src_dir, archive_path = sys.argv[1], sys.argv[2]
try:
    st = os.lstat(src_dir)
except OSError as exc:
    sys.stderr.write(f"Error: cannot stat directory {src_dir}: {exc}\n")
    raise SystemExit(1)
if not stat.S_ISDIR(st.st_mode):
    sys.stderr.write(f"Error: expected directory to snapshot: {src_dir}\n")
    raise SystemExit(1)
try:
    with tarfile.open(archive_path, "w", format=tarfile.PAX_FORMAT, dereference=False) as tf:
        tf.add(src_dir, arcname=".", recursive=True)
except Exception as exc:
    sys.stderr.write(f"Error: failed to snapshot directory {src_dir}: {exc}\n")
    raise SystemExit(1)
' "$src_dir" "$archive_path"
}

_ac_install_restore_dir_tree() {
    local helper_py="${1:-}"
    local archive_path="${2:-}"
    local target_dir="${3:-}"
    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, shutil, sys, tarfile, tempfile

archive_path, target_dir = sys.argv[1], sys.argv[2]

def _chmod_rmtree(path: str) -> None:
    if not os.path.lexists(path):
        return
    if os.path.islink(path) or not os.path.isdir(path):
        parent = os.path.dirname(path) or "."
        try:
            os.chmod(parent, os.stat(parent).st_mode | 0o700)
        except OSError:
            pass
        os.unlink(path)
        return
    for cur_root, dirs, _files in os.walk(path, topdown=True, followlinks=False):
        try:
            os.chmod(cur_root, os.stat(cur_root).st_mode | 0o700)
        except OSError:
            pass
        for d in dirs:
            dp = os.path.join(cur_root, d)
            if not os.path.islink(dp):
                try:
                    os.chmod(dp, os.stat(dp).st_mode | 0o700)
                except OSError:
                    pass
    shutil.rmtree(path)

def _extract_into(dest: str) -> None:
    extract_kwargs = {"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}
    with tarfile.open(archive_path, "r") as tf:
        tf.extractall(dest, **extract_kwargs)

parent = os.path.dirname(target_dir) or "/"
try:
    os.makedirs(parent, exist_ok=True)
except OSError:
    pass

parent_writable = os.path.isdir(parent) and os.access(parent, os.W_OK | os.X_OK)

if parent_writable:
    stage_dir = None
    trash_holder = None
    trash_path = None
    swapped_out = False
    try:
        stage_dir = tempfile.mkdtemp(prefix=".ac-install-restore-stage.", dir=parent)
        _extract_into(stage_dir)
        if os.path.lexists(target_dir):
            trash_holder = tempfile.mkdtemp(prefix=".ac-install-restore-trash.", dir=parent)
            trash_path = os.path.join(trash_holder, "old")
            os.rename(target_dir, trash_path)
            swapped_out = True
        os.rename(stage_dir, target_dir)
        stage_dir = None
    except Exception as exc:
        if swapped_out and trash_path and os.path.lexists(trash_path) and not os.path.lexists(target_dir):
            try:
                os.rename(trash_path, target_dir)
            except OSError:
                pass
        if stage_dir and os.path.lexists(stage_dir):
            try:
                _chmod_rmtree(stage_dir)
            except OSError:
                pass
        if trash_holder and os.path.lexists(trash_holder):
            try:
                if not os.listdir(trash_holder):
                    os.rmdir(trash_holder)
            except OSError:
                pass
        sys.stderr.write(f"Error: failed to restore directory snapshot for {target_dir}: {exc}\n")
        raise SystemExit(1)

    if trash_holder and os.path.lexists(trash_holder):
        try:
            _chmod_rmtree(trash_holder)
        except Exception as exc:
            sys.stderr.write(f"Error: restored {target_dir} but failed to clean temp trash {trash_holder}: {exc}\n")
            raise SystemExit(1)
else:
    if not os.path.isdir(target_dir) or os.path.islink(target_dir):
        sys.stderr.write(f"Error: parent directory not writable and cannot restore {target_dir} in place\n")
        raise SystemExit(1)
    try:
        for name in os.listdir(target_dir):
            _chmod_rmtree(os.path.join(target_dir, name))
        _extract_into(target_dir)
    except Exception as exc:
        sys.stderr.write(f"Error: failed to restore directory {target_dir} in place: {exc}\n")
        raise SystemExit(1)
' "$archive_path" "$target_dir"
}

_ac_install_preflight_file_path() {
    local target_path="${1:-}"
    local check_writable="${2:-0}"
    local helper_py="${3:-}"

    if [ -z "$target_path" ]; then
        printf 'Error: target path must not be empty\n' >&2
        return 3
    fi

    _ac_install_check_single_path "$target_path" "$check_writable" || return $?

    local real_path
    real_path=$(_ac_install_realpath "$helper_py" "$target_path") || return 3
    if [ -n "$real_path" ] && [ "$real_path" != "$target_path" ]; then
        _ac_install_check_single_path "$real_path" "$check_writable" || return $?
    fi
}

_ac_install_preflight_state_symlinks() {
    local helper_py="${1:-}"
    local state_dir="${2:-}"

    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, stat, sys

state_dir = sys.argv[1]
if os.path.islink(state_dir):
    sys.stderr.write(f"Error: state_dir must not be a symlink: {state_dir}\n")
    raise SystemExit(3)

if not os.path.lexists(state_dir):
    raise SystemExit(0)

try:
    st = os.lstat(state_dir)
except OSError as exc:
    sys.stderr.write(f"Error: cannot stat state_dir {state_dir}: {exc}\n")
    raise SystemExit(3)

if not stat.S_ISDIR(st.st_mode):
    sys.stderr.write(f"Error: state_dir is not a directory: {state_dir}\n")
    raise SystemExit(3)

real_state = os.path.realpath(state_dir)

runtime_relpaths = (
    "dirty",
    "requests",
    os.path.join("requests", "pending"),
    "processing",
    "logs",
    "writer.lock",
    "status.json",
    "wake.lock",
    "wake.token",
)

for rel in runtime_relpaths:
    candidate = os.path.join(state_dir, rel)
    if os.path.islink(candidate):
        sys.stderr.write(f"Error: state_dir runtime path must not be a symlink: {candidate}\n")
        raise SystemExit(3)

def _check_symlink(entry_path: str) -> None:
    if not os.path.islink(entry_path):
        return
    if os.path.isdir(entry_path):
        sys.stderr.write(f"Error: state_dir must not contain symlinked directory: {entry_path}\n")
        raise SystemExit(3)
    try:
        real_target = os.path.realpath(entry_path)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot resolve symlink inside state_dir {entry_path}: {exc}\n")
        raise SystemExit(3)
    try:
        common = os.path.commonpath([real_state, real_target])
    except ValueError:
        common = ""
    if common != real_state:
        sys.stderr.write(f"Error: state_dir symlink escapes state_dir: {entry_path} -> {real_target}\n")
        raise SystemExit(3)

def _on_walk_error(exc: OSError) -> None:
    sys.stderr.write(f"Error: cannot inspect state_dir {state_dir}: {exc}\n")
    raise SystemExit(3)

for cur_root, dirnames, filenames in os.walk(state_dir, topdown=True, onerror=_on_walk_error, followlinks=False):
    for d in list(dirnames):
        _check_symlink(os.path.join(cur_root, d))
    for f in filenames:
        _check_symlink(os.path.join(cur_root, f))
' "$state_dir"
}

_ac_install_preflight_writer_lock() {
    local helper_py="${1:-}"
    local state_dir="${2:-}"

    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import errno, fcntl, os, stat, sys

state_dir = sys.argv[1]
lock_path = os.path.join(state_dir, "writer.lock")
if not os.path.lexists(lock_path):
    raise SystemExit(0)
if os.path.islink(lock_path):
    sys.stderr.write(f"Error: writer.lock must not be a symlink: {lock_path}\n")
    raise SystemExit(3)

flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
try:
    fd = os.open(lock_path, flags)
except OSError as exc:
    sys.stderr.write(f"Error: cannot open writer.lock {lock_path}: {exc}\n")
    raise SystemExit(3)

try:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        sys.stderr.write(f"Error: writer.lock is not a regular file: {lock_path}\n")
        raise SystemExit(3)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)):
            sys.stderr.write(
                f"Error: active agent-context writer holds writer.lock ({lock_path}); "
                "stop the running writer or re-run with --skip-rebuild\n"
            )
            raise SystemExit(3)
        sys.stderr.write(f"Error: failed to probe writer.lock {lock_path}: {exc}\n")
        raise SystemExit(3)
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
finally:
    os.close(fd)
' "$state_dir"
}

_ac_install_preflight_db_readable() {
    local helper_py="${1:-}"
    local db_path="${2:-}"

    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, stat, sys

db_path = sys.argv[1]
candidates = [
    db_path,
    f"{db_path}-wal",
    f"{db_path}-shm",
    f"{db_path}-journal",
]
try:
    real_db = os.path.realpath(db_path)
except OSError as exc:
    sys.stderr.write(f"Error: cannot resolve db_path {db_path}: {exc}\n")
    raise SystemExit(3)

if real_db and real_db != db_path:
    for p in (real_db, f"{real_db}-wal", f"{real_db}-shm", f"{real_db}-journal"):
        if p not in candidates:
            candidates.append(p)

for path in candidates:
    if not os.path.exists(path):
        continue
    if os.path.isdir(path):
        sys.stderr.write(f"Error: database path is a directory: {path}\n")
        raise SystemExit(3)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot read existing database file {path}: {exc}\n")
        raise SystemExit(3)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            sys.stderr.write(f"Error: database path is not a regular file: {path}\n")
            raise SystemExit(3)
    finally:
        os.close(fd)
' "$db_path"
}

_ac_install_preflight_dir_path() {
    local dir_path="${1:-}"
    local check_writable="${2:-0}"

    if [ -z "$dir_path" ]; then
        printf 'Error: directory path must not be empty\n' >&2
        return 3
    fi

    if [ -e "$dir_path" ] || [ -L "$dir_path" ]; then
        if [ ! -d "$dir_path" ]; then
            printf 'Error: path exists and is not a directory: %s\n' "$dir_path" >&2
            return 3
        fi
        if [ "$check_writable" = "1" ] && [ ! -w "$dir_path" ]; then
            printf 'Error: directory is not writable: %s\n' "$dir_path" >&2
            return 3
        fi
        return 0
    fi

    _ac_install_check_single_path "$dir_path" "$check_writable"
}

_ac_install_aggregate_source_kinds() {
    set -f
    local rest="${1:-}"
    local agent raw_kinds kind seen="" out=""
    local old_ifs="$IFS"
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
        [ -n "$agent" ] || continue
        raw_kinds=$(ac_agent_source_kinds "$agent") || return $?
        IFS=$' \t\n'
        for kind in $raw_kinds; do
            [ -n "$kind" ] || continue
            case ",${seen}," in
                *",${kind},"*) ;;
                *)
                    if [ -z "$seen" ]; then
                        seen="$kind"
                        out="$kind"
                    else
                        seen="${seen},${kind}"
                        out="${out},${kind}"
                    fi
                    ;;
            esac
        done
        IFS="$old_ifs"
    done
    printf '%s\n' "$out"
}

_ac_install_preflight_hooks() {
    local agents_csv="${1:-}"
    local home_dir="${2:-}"
    local ac_python="${3:-}"
    local repo_root="${4:-}"
    local config_dir="${5:-}"
    local local_config="${6:-}"
    local backup="${7:-0}"
    local check_writable="${8:-1}"
    local helper_py="${9:-}"

    local rest="$agents_csv"
    local agent hooks_sup hook_path has_supported=0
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
        [ -n "$agent" ] || continue
        hooks_sup=$(ac_agent_hooks_support "$agent") || return 3
        if [ "$hooks_sup" = "yes" ]; then
            has_supported=1
            hook_path=$(ac_hooks_target_path "$agent" "$home_dir" 2>/dev/null || true)
            if [ -n "$hook_path" ]; then
                _ac_install_preflight_file_path "$hook_path" "$check_writable" "$helper_py" || return 3
            fi
        fi
    done

    if [ "$has_supported" -eq 1 ]; then
        if ! ac_step_apply_hooks \
            "$agents_csv" \
            "$home_dir" \
            "$ac_python" \
            "$repo_root" \
            "$config_dir" \
            "$local_config" \
            1 \
            1 \
            "$backup" >/dev/null; then
            return 3
        fi
    fi
    return 0
}

_ac_install_has_agent_hooks() {
    local agents_csv="${1:-}"
    local selected_hooks="${2:-no}"
    local target_agent="${3:-}"
    [ "$selected_hooks" = "yes" ] || return 1
    [ -n "$target_agent" ] || return 1

    local rest="$agents_csv" agent hooks_sup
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
        [ -n "$agent" ] || continue
        if [ "$agent" = "$target_agent" ]; then
            hooks_sup=$(ac_agent_hooks_support "$agent") || return 1
            if [ "$hooks_sup" = "yes" ] && ac_hooks_has_runner "$agent"; then
                return 0
            fi
        fi
    done
    return 1
}

_ac_install_status_hooks() {
    local repo_root="${1:-}"
    local home_dir="${2:-}"
    local status_python="${3:-}"
    local config_dir="${4:-}"
    local local_config="${5:-}"
    local agents_csv="${6:-}"

    local target_agents=""
    if [ -n "$agents_csv" ]; then
        target_agents=$(ac_normalize_agents_csv "$agents_csv") || return $?
    else
        local id
        while IFS= read -r id; do
            [ -n "$id" ] || continue
            if [ -z "$target_agents" ]; then
                target_agents="$id"
            else
                target_agents="${target_agents},${id}"
            fi
        done < <(ac_agent_list)
        [ -n "$target_agents" ] || return 0
        target_agents=$(ac_normalize_agents_csv "$target_agents") || return $?
    fi

    local helper_py=""
    local overall_rc=0
    local rest="$target_agents" agent hooks_sup hook_path hook_state hook_rc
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
        [ -n "$agent" ] || continue
        hooks_sup=$(ac_agent_hooks_support "$agent" 2>/dev/null || true)
        [ "$hooks_sup" = "yes" ] || continue
        if [ "$agent" = "pi" ]; then
            if [ -z "$helper_py" ]; then
                helper_py=$(PYTHONDONTWRITEBYTECODE=1 ac_python_bin 2>/dev/null || true)
                if [ -z "$helper_py" ] && [ -x "$status_python" ]; then
                    helper_py="$status_python"
                fi
                [ -n "$helper_py" ] || return 1
            fi
            hook_path=$(ac_hooks_target_path "pi" "$home_dir") || continue
            hook_rc=0
            hook_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/scripts/apply_pi_hooks.py" \
                --status \
                --extension-path "$hook_path" \
                --ac-python "$status_python" \
                --ac-root "$repo_root" \
                --config-dir "$config_dir" \
                --local-config "$local_config" 2>/dev/null) || hook_rc=$?
            if [ -z "$hook_state" ]; then
                hook_state="invalid"
                hook_rc=3
            fi
            printf '  %s: hooks=%s (%s)\n' "$agent" "$hook_state" "$hook_path"
            if [ "$hook_rc" -ne 0 ] && [ "$overall_rc" -eq 0 ]; then
                overall_rc="$hook_rc"
            fi
        fi
    done
    return "$overall_rc"
}

_ac_install_preflight_path_overlaps() {
    local helper_py="${1:-}"
    local agents_csv="${2:-}"
    local home_dir="${3:-}"
    local local_config="${4:-}"
    local selected_hooks="${5:-no}"
    local db_path="${6:-}"
    local roles_conf="${7:-}"

    local -a target_pairs=("sources" "$local_config")
    local rest="$agents_csv" agent cfg_path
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
        [ -n "$agent" ] || continue
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || return $?
        target_pairs+=("mcp:${agent}" "$cfg_path")
    done

    local hook_path
    if [ "$selected_hooks" = "yes" ]; then
        rest="$agents_csv"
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
            [ -n "$agent" ] || continue
            if _ac_install_has_agent_hooks "$agents_csv" "$selected_hooks" "$agent"; then
                hook_path=$(ac_hooks_target_path "$agent" "$home_dir" 2>/dev/null || true)
                if [ -n "$hook_path" ]; then
                    target_pairs+=("hooks:${agent}" "$hook_path")
                fi
            fi
        done
    fi

    target_pairs+=("db" "$db_path")

    if [ -n "$roles_conf" ]; then
        target_pairs+=("roles_conf" "$roles_conf")
    fi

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
            f"Error: overlapping output target paths: {prev_label} ({prev_raw}) "
            f"and {label} ({raw}) both resolve to {canon}\n"
        )
        raise SystemExit(3)
    seen[canon] = (label, raw)
' "${target_pairs[@]}"
}

_ac_install_has_source_kind() {
    local source_kinds_csv="${1:-}"
    local needle="${2:-}"
    case ",${source_kinds_csv}," in
        *",${needle},"*) return 0 ;;
        *) return 1 ;;
    esac
}

_ac_install_preflight_required_sources() {
    local helper_py="${1:-}"
    local agents_csv="${2:-}"
    local home_dir="${3:-}"
    local local_config="${4:-}"
    local selected_hooks="${5:-no}"
    local state_dir="${6:-}"
    local db_path="${7:-}"
    local venv_dir="${8:-}"
    local approved_memory_dir="${9:-}"
    local scan_root="${10:-}"
    local source_kinds_csv="${11:-}"
    local check_writable="${12:-1}"

    local -a req_dirs=("$approved_memory_dir" "$scan_root")
    local -a req_files=()

    if _ac_install_has_source_kind "$source_kinds_csv" "claude_auto_memory"; then
        req_dirs+=("${home_dir}/.claude/projects")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_rollout_summaries"; then
        req_dirs+=("${home_dir}/.codex/memories/rollout_summaries")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_raw_memories"; then
        req_files+=("${home_dir}/.codex/memories/raw_memories.md")
    fi

    local d f
    for d in "${req_dirs[@]}"; do
        _ac_install_preflight_dir_path "$d" "$check_writable" || return 3
    done
    for f in "${req_files[@]+"${req_files[@]}"}"; do
        _ac_install_preflight_file_path "$f" "$check_writable" "$helper_py" || return 3
    done

    local -a file_pairs=("sources" "$local_config" "db" "$db_path")
    local rest="$agents_csv" agent cfg_path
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
        [ -n "$agent" ] || continue
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || return $?
        file_pairs+=("mcp:${agent}" "$cfg_path")
    done
    local hook_path
    if [ "$selected_hooks" = "yes" ]; then
        rest="$agents_csv"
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
            [ -n "$agent" ] || continue
            if _ac_install_has_agent_hooks "$agents_csv" "$selected_hooks" "$agent"; then
                hook_path=$(ac_hooks_target_path "$agent" "$home_dir" 2>/dev/null || true)
                if [ -n "$hook_path" ]; then
                    file_pairs+=("hooks:${agent}" "$hook_path")
                fi
            fi
        done
    fi

    local -a dir_pairs=("state_dir" "$state_dir")
    if [ "${AC_INSTALL_SKIP_VENV:-0}" != "1" ]; then
        dir_pairs+=("venv_dir" "$venv_dir")
    fi
    local -a py_args=()
    for d in "${req_dirs[@]}"; do
        py_args+=("req_dir" "$d")
    done
    for f in "${req_files[@]+"${req_files[@]}"}"; do
        py_args+=("req_file" "$f")
    done
    local idx=0
    while [ "$idx" -lt "${#file_pairs[@]}" ]; do
        py_args+=("out_file:${file_pairs[$idx]}" "${file_pairs[$((idx + 1))]}")
        idx=$((idx + 2))
    done
    idx=0
    while [ "$idx" -lt "${#dir_pairs[@]}" ]; do
        py_args+=("out_dir:${dir_pairs[$idx]}" "${dir_pairs[$((idx + 1))]}")
        idx=$((idx + 2))
    done

    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, sys

args = sys.argv[1:]
req_dirs = []
req_files = []
out_files = []
out_dirs = []
for i in range(0, len(args), 2):
    tag, raw = args[i], args[i + 1]
    try:
        canon = os.path.realpath(raw)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot resolve path for {tag} ({raw}): {exc}\n")
        raise SystemExit(3)
    if tag == "req_dir":
        req_dirs.append((raw, canon))
    elif tag == "req_file":
        req_files.append((raw, canon))
    elif tag.startswith("out_file:"):
        out_files.append((tag[len("out_file:"):], raw, canon))
    elif tag.startswith("out_dir:"):
        out_dirs.append((tag[len("out_dir:"):], raw, canon))

for raw_d, canon_d in req_dirs:
    for label_f, raw_f, canon_f in out_files:
        if canon_d == canon_f:
            sys.stderr.write(
                f"Error: required source directory ({raw_d}) collides with output file {label_f} ({raw_f})\n"
            )
            raise SystemExit(3)
    for raw_rf, canon_rf in req_files:
        if canon_d == canon_rf:
            sys.stderr.write(
                f"Error: required source directory ({raw_d}) collides with required source file ({raw_rf})\n"
            )
            raise SystemExit(3)

for raw_rf, canon_rf in req_files:
    for label_f, raw_f, canon_f in out_files:
        if canon_rf == canon_f:
            sys.stderr.write(
                f"Error: required source file ({raw_rf}) collides with output file {label_f} ({raw_f})\n"
            )
            raise SystemExit(3)
    for label_d, raw_d, canon_d in out_dirs:
        if canon_rf == canon_d:
            sys.stderr.write(
                f"Error: required source file ({raw_rf}) collides with directory target {label_d} ({raw_d})\n"
            )
            raise SystemExit(3)
' "${py_args[@]}"
}

_ac_install_init_required_sources() {
    local helper_py="${1:-}"
    local home_dir="${2:-}"
    local approved_memory_dir="${3:-}"
    local scan_root="${4:-}"
    local source_kinds_csv="${5:-}"
    local dry_run="${6:-0}"

    local -a req_dirs=("$approved_memory_dir" "$scan_root")
    local -a req_files=()

    if _ac_install_has_source_kind "$source_kinds_csv" "claude_auto_memory"; then
        req_dirs+=("${home_dir}/.claude/projects")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_rollout_summaries"; then
        req_dirs+=("${home_dir}/.codex/memories/rollout_summaries")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_raw_memories"; then
        req_files+=("${home_dir}/.codex/memories/raw_memories.md")
    fi

    local d f
    for d in "${req_dirs[@]}"; do
        if [ -e "$d" ] || [ -L "$d" ]; then
            continue
        fi
        if [ "$dry_run" = "1" ]; then
            printf '[DRY-RUN] init required source dir: %s\n' "$d"
        else
            if ! mkdir -p -- "$d"; then
                printf 'Error: failed to create required source directory: %s\n' "$d" >&2
                return 1
            fi
            printf '[OK] init required source dir: %s\n' "$d"
        fi
    done

    for f in "${req_files[@]+"${req_files[@]}"}"; do
        if [ -e "$f" ] || [ -L "$f" ]; then
            continue
        fi
        if [ "$dry_run" = "1" ]; then
            printf '[DRY-RUN] init required source file: %s\n' "$f"
        else
            if ! PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import os, sys, tempfile

target = sys.argv[1]
parent = os.path.dirname(target) or "."
os.makedirs(parent, exist_ok=True)
fd, tmp = tempfile.mkstemp(prefix=".ac-install-src.", dir=parent)
try:
    os.fsync(fd)
    os.close(fd)
    fd = -1
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    tmp = None
finally:
    if fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass
    if tmp is not None and os.path.lexists(tmp):
        try:
            os.unlink(tmp)
        except OSError:
            pass
' "$f"; then
                printf 'Error: failed to initialize required source file: %s\n' "$f" >&2
                return 1
            fi
            printf '[OK] init required source file: %s\n' "$f"
        fi
    done
    return 0
}

_ac_install_nul_list_contains() {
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

_ac_install_record_missing_dirs() {
    local start_dir="${1:-}"
    local out_file="${2:-}"
    : > "$out_file" || return 1
    local d="$start_dir" next_d
    while :; do
        if [ -e "$d" ] || [ -L "$d" ]; then
            break
        fi
        printf '%s\0' "$d" >> "$out_file" || return 1
        if [ "$d" = "/" ] || [ "$d" = "." ]; then
            break
        fi
        next_d=$(dirname -- "$d")
        if [ "$next_d" = "$d" ]; then
            break
        fi
        d="$next_d"
    done
}

_ac_install_record_existing_baks() {
    local target_path="${1:-}"
    local bak_style="${2:-none}"
    local out_file="${3:-}"
    : > "$out_file" || return 1
    local bak
    if [ "$bak_style" = "dot" ] || [ "$bak_style" = "both" ]; then
        for bak in "${target_path}.bak."*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            printf '%s\0' "$bak" >> "$out_file" || return 1
        done
    fi
    if [ "$bak_style" = "dash" ] || [ "$bak_style" = "both" ]; then
        for bak in "${target_path}.bak-"*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            printf '%s\0' "$bak" >> "$out_file" || return 1
        done
    fi
}

_ac_install_remove_new_baks() {
    local target_path="${1:-}"
    local bak_style="${2:-none}"
    local existing_file="${3:-}"
    local bak
    if [ "$bak_style" = "dot" ] || [ "$bak_style" = "both" ]; then
        for bak in "${target_path}.bak."*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            if ! _ac_install_nul_list_contains "$existing_file" "$bak"; then
                if ! rm -f -- "$bak"; then
                    printf 'Error: failed to remove rollback backup %s (for %s)\n' "$bak" "$target_path" >&2
                    return 1
                fi
            fi
        done
    fi
    if [ "$bak_style" = "dash" ] || [ "$bak_style" = "both" ]; then
        for bak in "${target_path}.bak-"*; do
            [ -e "$bak" ] || [ -L "$bak" ] || continue
            if ! _ac_install_nul_list_contains "$existing_file" "$bak"; then
                if ! rm -f -- "$bak"; then
                    printf 'Error: failed to remove rollback backup %s (for %s)\n' "$bak" "$target_path" >&2
                    return 1
                fi
            fi
        done
    fi
    return 0
}

_ac_install_rb_push_file_snapshot() {
    local rollback_dir="${1:-}"
    local target_path="${2:-}"
    local bak_style="${3:-none}"

    local snap_dir="${rollback_dir}/snap_${_AC_RB_COUNT}"
    mkdir -p -- "$snap_dir" || return 1
    printf 'file_target\n' > "${snap_dir}/type" || return 1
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
        _ac_install_record_missing_dirs "$(dirname -- "$target_path")" "${snap_dir}/missing_dirs" || return 1
    fi

    _ac_install_record_existing_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
    _AC_RB_COUNT=$((_AC_RB_COUNT + 1))
}

_ac_install_rb_push_target_pair() {
    local rollback_dir="${1:-}"
    local helper_py="${2:-}"
    local target_path="${3:-}"
    local bak_style="${4:-none}"

    local real_path
    real_path=$(_ac_install_realpath "$helper_py" "$target_path") || return 1
    if [ -L "$target_path" ]; then
        if [ -n "$real_path" ] && [ "$real_path" != "$target_path" ]; then
            _ac_install_rb_push_file_snapshot "$rollback_dir" "$real_path" "$bak_style" || return 1
        fi
        _ac_install_rb_push_file_snapshot "$rollback_dir" "$target_path" "$bak_style" || return 1
    else
        if [ -n "$real_path" ]; then
            _ac_install_rb_push_file_snapshot "$rollback_dir" "$real_path" "$bak_style" || return 1
        else
            _ac_install_rb_push_file_snapshot "$rollback_dir" "$target_path" "$bak_style" || return 1
        fi
    fi
}

_ac_install_rb_push_dir_tree() {
    local rollback_dir="${1:-}"
    local helper_py="${2:-}"
    local target_dir="${3:-}"
    local snap_type="${4:-dir_tree}"

    local snap_dir="${rollback_dir}/snap_${_AC_RB_COUNT}"
    mkdir -p -- "$snap_dir" || return 1
    printf '%s\n' "$snap_type" > "${snap_dir}/type" || return 1
    printf '%s\0' "$target_dir" > "${snap_dir}/path" || return 1

    if [ -L "$target_dir" ]; then
        local link_target real_dir
        link_target=$(readlink "$target_dir") || return 1
        real_dir=$(_ac_install_realpath "$helper_py" "$target_dir") || return 1
        if [ ! -d "$real_dir" ]; then
            printf 'Error: symlink target is not a directory: %s -> %s\n' "$target_dir" "$real_dir" >&2
            return 1
        fi
        printf '1\n' > "${snap_dir}/existed" || return 1
        printf '1\n' > "${snap_dir}/is_symlink" || return 1
        printf '%s\0' "$link_target" > "${snap_dir}/link_target" || return 1
        printf '%s\0' "$real_dir" > "${snap_dir}/real_path" || return 1
        _ac_install_snapshot_dir_tree "$helper_py" "$real_dir" "${snap_dir}/tree.tar" || return 1
    elif [ -d "$target_dir" ]; then
        printf '1\n' > "${snap_dir}/existed" || return 1
        printf '0\n' > "${snap_dir}/is_symlink" || return 1
        printf '%s\0' "$target_dir" > "${snap_dir}/real_path" || return 1
        _ac_install_snapshot_dir_tree "$helper_py" "$target_dir" "${snap_dir}/tree.tar" || return 1
    elif [ -e "$target_dir" ]; then
        printf 'Error: path exists and is not a directory: %s\n' "$target_dir" >&2
        return 1
    else
        printf '0\n' > "${snap_dir}/existed" || return 1
        _ac_install_record_missing_dirs "$(dirname -- "$target_dir")" "${snap_dir}/missing_dirs" || return 1
    fi
    _AC_RB_COUNT=$((_AC_RB_COUNT + 1))
}

_ac_install_rb_push_req_dir() {
    local rollback_dir="${1:-}"
    local target_dir="${2:-}"

    if [ -e "$target_dir" ] || [ -L "$target_dir" ]; then
        return 0
    fi

    local snap_dir="${rollback_dir}/snap_${_AC_RB_COUNT}"
    mkdir -p -- "$snap_dir" || return 1
    printf 'req_dir\n' > "${snap_dir}/type" || return 1
    printf '%s\0' "$target_dir" > "${snap_dir}/path" || return 1
    _ac_install_record_missing_dirs "$target_dir" "${snap_dir}/missing_dirs" || return 1
    _AC_RB_COUNT=$((_AC_RB_COUNT + 1))
}

_ac_install_rb_push_req_file() {
    local rollback_dir="${1:-}"
    local target_file="${2:-}"

    if [ -e "$target_file" ] || [ -L "$target_file" ]; then
        return 0
    fi

    local snap_dir="${rollback_dir}/snap_${_AC_RB_COUNT}"
    mkdir -p -- "$snap_dir" || return 1
    printf 'req_file\n' > "${snap_dir}/type" || return 1
    printf '%s\0' "$target_file" > "${snap_dir}/path" || return 1
    _ac_install_record_missing_dirs "$(dirname -- "$target_file")" "${snap_dir}/missing_dirs" || return 1
    _AC_RB_COUNT=$((_AC_RB_COUNT + 1))
}

_ac_install_run_step5_staged_rebuild() {
    local helper_py="${1:-}"
    local rb_dir="${2:-}"
    local state_dir="${3:-}"
    local db_path="${4:-}"
    local local_config="${5:-}"
    local ac_python="${6:-}"
    local repo_root="${7:-}"
    local config_dir="${8:-}"

    PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I -c '
import errno, fcntl, hashlib, json, os, shutil, sqlite3, stat, subprocess, sys, tempfile

(
    rb_dir,
    live_state_dir,
    live_db_path,
    live_local_config,
    ac_python,
    repo_root,
    config_dir,
) = sys.argv[1:8]

nofollow = getattr(os, "O_NOFOLLOW", 0)
lock_busy_errnos = (errno.EACCES, errno.EAGAIN, getattr(errno, "EWOULDBLOCK", errno.EAGAIN))


def _yaml_quote(value):
    escaped = ["\""]
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            escaped.append("\\\\")
        elif ch == "\"":
            escaped.append("\\\"")
        elif code > 0xFFFF:
            escaped.append(f"\\U{code:08x}")
        elif code >= 0x80:
            escaped.append(f"\\u{code:04x}")
        else:
            escaped.append(ch)
    escaped.append("\"")
    return "".join(escaped)


def _validate_state_symlinks(root_dir):
    if os.path.islink(root_dir):
        sys.stderr.write(f"Error: state_dir must not be a symlink: {root_dir}\n")
        raise SystemExit(3)
    if not os.path.lexists(root_dir):
        return
    try:
        st = os.lstat(root_dir)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot stat state_dir {root_dir}: {exc}\n")
        raise SystemExit(3)
    if not stat.S_ISDIR(st.st_mode):
        sys.stderr.write(f"Error: state_dir is not a directory: {root_dir}\n")
        raise SystemExit(3)
    real_state = os.path.realpath(root_dir)
    runtime_relpaths = (
        "dirty",
        "requests",
        os.path.join("requests", "pending"),
        "processing",
        "logs",
        "writer.lock",
        "status.json",
        "wake.lock",
        "wake.token",
    )
    for rel in runtime_relpaths:
        cand = os.path.join(root_dir, rel)
        if os.path.islink(cand):
            sys.stderr.write(f"Error: state_dir runtime path must not be a symlink: {cand}\n")
            raise SystemExit(3)

    def _check_link(entry_path):
        if not os.path.islink(entry_path):
            return
        if os.path.isdir(entry_path):
            sys.stderr.write(f"Error: state_dir must not contain symlinked directory: {entry_path}\n")
            raise SystemExit(3)
        try:
            real_target = os.path.realpath(entry_path)
        except OSError as exc:
            sys.stderr.write(f"Error: cannot resolve symlink inside state_dir {entry_path}: {exc}\n")
            raise SystemExit(3)
        try:
            common = os.path.commonpath([real_state, real_target])
        except ValueError:
            common = ""
        if common != real_state:
            sys.stderr.write(f"Error: state_dir symlink escapes state_dir: {entry_path} -> {real_target}\n")
            raise SystemExit(3)

    def _on_err(exc):
        sys.stderr.write(f"Error: cannot inspect state_dir {root_dir}: {exc}\n")
        raise SystemExit(3)

    for cur_root, dirnames, filenames in os.walk(root_dir, topdown=True, onerror=_on_err, followlinks=False):
        for d in list(dirnames):
            _check_link(os.path.join(cur_root, d))
        for f in filenames:
            _check_link(os.path.join(cur_root, f))


def _file_fingerprint(path):
    if not os.path.lexists(path):
        return None
    if os.path.islink(path):
        return ("symlink", os.readlink(path))
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        return ("other", stat.S_IFMT(st.st_mode))
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return ("file", st.st_size, h.hexdigest())


def _db_family_fingerprint(base_path):
    return tuple(
        _file_fingerprint(base_path + suf)
        for suf in ("", "-wal", "-shm", "-journal")
    )


def _logs_fingerprint(logs_dir):
    if not os.path.isdir(logs_dir) or os.path.islink(logs_dir):
        return {}
    out = {}
    for name in sorted(os.listdir(logs_dir)):
        fp = os.path.join(logs_dir, name)
        if os.path.isfile(fp) and not os.path.islink(fp):
            out[name] = _file_fingerprint(fp)
    return out


def _fsync_dir(directory):
    try:
        dfd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _atomic_copy_file(src_path, dest_path, mode):
    parent = os.path.dirname(dest_path) or "."
    os.makedirs(parent, exist_ok=True)
    fd_tmp, tmp_path = tempfile.mkstemp(prefix=".ac-install-commit.", dir=parent)
    try:
        try:
            with open(src_path, "rb") as src_fh:
                while True:
                    chunk = src_fh.read(65536)
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    written = 0
                    while written < len(view):
                        n = os.write(fd_tmp, view[written:])
                        if n <= 0:
                            raise OSError("short write while committing staged file")
                        written += n
            os.fsync(fd_tmp)
        finally:
            os.close(fd_tmp)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dest_path)
        tmp_path = None
        _fsync_dir(parent)
    finally:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _atomic_append_file(dst_path, delta_path, mode):
    parent = os.path.dirname(dst_path) or "."
    fd_tmp, tmp_path = tempfile.mkstemp(prefix=".ac-install-commit.", dir=parent)
    try:
        try:
            for part_path in (dst_path, delta_path):
                with open(part_path, "rb") as src_fh:
                    while True:
                        chunk = src_fh.read(65536)
                        if not chunk:
                            break
                        view = memoryview(chunk)
                        written = 0
                        while written < len(view):
                            n = os.write(fd_tmp, view[written:])
                            if n <= 0:
                                raise OSError("short write while appending staged log")
                            written += n
            os.fsync(fd_tmp)
        finally:
            os.close(fd_tmp)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dst_path)
        tmp_path = None
        _fsync_dir(parent)
    finally:
        if tmp_path is not None and os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _file_matches_backup(target_path, backup_path, expected_mode):
    try:
        st = os.lstat(target_path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if stat.S_IMODE(st.st_mode) != expected_mode:
        return False
    try:
        stb = os.lstat(backup_path)
    except OSError:
        return False
    if st.st_size != stb.st_size:
        return False
    try:
        with open(target_path, "rb") as fa, open(backup_path, "rb") as fb:
            while True:
                ca = fa.read(65536)
                cb = fb.read(65536)
                if ca != cb:
                    return False
                if not ca:
                    break
    except OSError:
        return False
    return True


def _snapshot_live_file(live_path, backup_path):
    if not os.path.lexists(live_path):
        return {"path": live_path, "existed": False, "mode": None, "backup": None, "non_regular": False}
    if os.path.islink(live_path):
        return {"path": live_path, "existed": True, "mode": None, "backup": None, "non_regular": True}
    st = os.lstat(live_path)
    if not stat.S_ISREG(st.st_mode):
        return {"path": live_path, "existed": True, "mode": None, "backup": None, "non_regular": True}
    mode = stat.S_IMODE(st.st_mode)
    os.makedirs(os.path.dirname(backup_path), mode=0o700, exist_ok=True)
    shutil.copy2(live_path, backup_path)
    return {"path": live_path, "existed": True, "mode": mode, "backup": backup_path, "non_regular": False}


def _restore_file_record(rec):
    target_path = rec["path"]
    if rec["existed"]:
        if rec.get("non_regular"):
            return
        if _file_matches_backup(target_path, rec["backup"], rec["mode"]):
            return
        _atomic_copy_file(rec["backup"], target_path, rec["mode"])
    else:
        if not os.path.lexists(target_path):
            return
        if os.path.isdir(target_path) and not os.path.islink(target_path):
            raise IsADirectoryError(errno.EISDIR, "cannot remove directory during rollback", target_path)
        os.unlink(target_path)
        _fsync_dir(os.path.dirname(target_path) or ".")


def _record_missing_dirs(start_dir):
    missing = []
    d = start_dir
    while True:
        if os.path.lexists(d):
            break
        missing.append(d)
        if d in ("/", "."):
            break
        next_d = os.path.dirname(d)
        if next_d == d:
            break
        d = next_d
    return missing


def _rewrite_stage_local_config(live_cfg, stage_cfg, stage_state, stage_db):
    with open(live_cfg, "r", encoding="utf-8") as fh:
        raw_lines = fh.read().splitlines()
    out_lines = []
    replaced_state = 0
    replaced_db = 0
    for line in raw_lines:
        if line.startswith("state_dir:"):
            out_lines.append(f"state_dir: {_yaml_quote(stage_state)}")
            replaced_state += 1
        elif line.startswith("db_path:"):
            out_lines.append(f"db_path: {_yaml_quote(stage_db)}")
            replaced_db += 1
        else:
            out_lines.append(line)
    if replaced_state != 1 or replaced_db != 1:
        sys.stderr.write(
            f"Error: failed to stage local config {live_cfg} "
            f"(state_dir lines={replaced_state}, db_path lines={replaced_db})\n"
        )
        raise SystemExit(3)
    fd_cfg = os.open(stage_cfg, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        payload = ("\n".join(out_lines) + "\n").encode("utf-8")
        view = memoryview(payload)
        written = 0
        while written < len(view):
            written += os.write(fd_cfg, view[written:])
    finally:
        os.close(fd_cfg)


def _open_existing_lock_fd(path):
    if os.path.islink(path):
        sys.stderr.write(f"Error: writer.lock must not be a symlink: {path}\n")
        raise SystemExit(3)
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | nofollow)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EROFS):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | nofollow)
            except OSError as exc2:
                sys.stderr.write(f"Error: cannot open writer.lock {path}: {exc2}\n")
                raise SystemExit(3)
        else:
            sys.stderr.write(f"Error: cannot open writer.lock {path}: {exc}\n")
            raise SystemExit(3)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        sys.stderr.write(f"Error: writer.lock is not a regular file: {path}\n")
        raise SystemExit(3)
    return fd


def _safe_unlink_created_lock(path, fd, expected_inode):
    if fd is None or expected_inode is None:
        return
    try:
        st_cur = os.lstat(path)
    except OSError:
        return
    if (st_cur.st_dev, st_cur.st_ino) == expected_inode:
        try:
            os.unlink(path)
        except OSError:
            pass


def _checkpoint_sqlite_stage_if_needed(stage_db):
    wal_path = stage_db + "-wal"
    if not os.path.isfile(stage_db) or not os.path.isfile(wal_path):
        return
    try:
        with open(stage_db, "rb") as fh:
            header = fh.read(16)
    except OSError:
        return
    if header != b"SQLite format 3\x00":
        return
    conn = None
    try:
        conn = sqlite3.connect(stage_db, isolation_level=None)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


# Step 5a: Validate and acquire continuous LOCK_EX on live writer.lock (when state_dir exists)
_validate_state_symlinks(live_state_dir)

target_live_db = os.path.realpath(live_db_path) if os.path.islink(live_db_path) else live_db_path
for suf in ("", "-wal", "-shm", "-journal"):
    cand = target_live_db + suf
    if not os.path.exists(cand):
        continue
    if os.path.isdir(cand):
        sys.stderr.write(f"Error: database path is a directory: {cand}\n")
        raise SystemExit(3)
    try:
        tfd = os.open(cand, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        sys.stderr.write(f"Error: cannot read existing database file {cand}: {exc}\n")
        raise SystemExit(3)
    try:
        if not stat.S_ISREG(os.fstat(tfd).st_mode):
            sys.stderr.write(f"Error: database path is not a regular file: {cand}\n")
            raise SystemExit(3)
    finally:
        os.close(tfd)

state_existed = os.path.lexists(live_state_dir)
lock_path = os.path.join(live_state_dir, "writer.lock")
lock_fd = None
lock_held = False
we_created_lock = False
lock_inode = None
pre_ext_db_fp = None
stage_root = None
precommit_dir = None
preserve_stage_root = False
commit_started = False
commit_journal = []
db_backup_records = {}
status_backup_record = None
log_backup_records = {}


def _rollback_step5_commit():
    global we_created_lock, preserve_stage_root
    rollback_ok = True
    for action, payload in reversed(commit_journal):
        try:
            if action == "restore_file":
                _restore_file_record(payload)
            elif action == "unlink_created_lock":
                if we_created_lock and lock_held:
                    _safe_unlink_created_lock(lock_path, lock_fd, lock_inode)
                    we_created_lock = False
            elif action == "rmdir":
                if os.path.isdir(payload) and not os.path.islink(payload):
                    try:
                        os.rmdir(payload)
                    except OSError as rerr:
                        if rerr.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                            raise
        except Exception as rerr:
            rollback_ok = False
            target_desc = payload["path"] if isinstance(payload, dict) else str(payload)
            sys.stderr.write(f"Error: Step 5 commit rollback failed for {target_desc}: {rerr}\n")

    if not rollback_ok and precommit_dir is not None and os.path.isdir(precommit_dir):
        preserve_stage_root = True
        rescue_path = precommit_dir
        try:
            manifest_path = os.path.join(precommit_dir, "manifest.json")
            manifest_entries = []
            for rec in list(db_backup_records.values()) + [status_backup_record] + list(log_backup_records.values()):
                if rec is None:
                    continue
                manifest_entries.append({
                    "path": rec["path"],
                    "existed": rec["existed"],
                    "mode": rec["mode"],
                    "backup_rel": os.path.relpath(rec["backup"], precommit_dir) if rec["backup"] else None,
                })
            with open(manifest_path, "w", encoding="utf-8") as mfh:
                json.dump({"entries": manifest_entries}, mfh, indent=2)
                mfh.write("\n")
        except OSError:
            pass

        try:
            rescue_parent = os.path.dirname(os.path.abspath(rb_dir)) if rb_dir else tempfile.gettempdir()
            rescue_dir = tempfile.mkdtemp(prefix="agent-context-install-rescue-", dir=rescue_parent)
            rescue_backup = os.path.join(rescue_dir, "precommit-backup")
            try:
                os.rename(precommit_dir, rescue_backup)
            except OSError:
                shutil.copytree(precommit_dir, rescue_backup, symlinks=True)
            rescue_path = rescue_dir
            preserve_stage_root = False
        except Exception as resc_err:
            preserve_stage_root = True
            rescue_path = precommit_dir
            if rb_dir:
                try:
                    with open(os.path.join(rb_dir, ".preserve-rescue"), "wb") as pfh:
                        pfh.write(b"1\n")
                except OSError:
                    pass
            sys.stderr.write(f"Warning: failed to relocate rescue backup ({resc_err}); keeping {precommit_dir}\n")

        sys.stderr.write(
            f"Error: Step 5 commit rollback incomplete; preserved pre-commit rescue backup in {rescue_path}\n"
        )
    return rollback_ok

try:
    if state_existed:
        if os.path.lexists(lock_path):
            lock_fd = _open_existing_lock_fd(lock_path)
            we_created_lock = False
        else:
            try:
                lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | nofollow, 0o600)
                we_created_lock = True
            except FileExistsError:
                lock_fd = _open_existing_lock_fd(lock_path)
                we_created_lock = False
            except OSError as exc:
                sys.stderr.write(f"Error: cannot create writer.lock {lock_path}: {exc}\n")
                raise SystemExit(3)

        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_held = True
        except OSError as exc:
            if exc.errno in lock_busy_errnos:
                sys.stderr.write(
                    f"Error: active agent-context writer holds writer.lock ({lock_path}); "
                    "stop the running writer or re-run with --skip-rebuild\n"
                )
                raise SystemExit(3)
            sys.stderr.write(f"Error: failed to acquire writer.lock {lock_path}: {exc}\n")
            raise SystemExit(3)

        st_fd = os.fstat(lock_fd)
        try:
            st_path = os.lstat(lock_path)
        except OSError as exc:
            sys.stderr.write(f"Error: writer.lock vanished while acquiring lock ({lock_path}): {exc}\n")
            raise SystemExit(3)
        if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
            sys.stderr.write(f"Error: writer.lock was replaced while acquiring lock ({lock_path})\n")
            raise SystemExit(3)
        lock_inode = (st_fd.st_dev, st_fd.st_ino)

        # Re-validate symlinks under LOCK_EX to close any TOCTOU window
        _validate_state_symlinks(live_state_dir)
    else:
        pre_ext_db_fp = _db_family_fingerprint(target_live_db)

    # Step 5b: Build isolated staging tree and untouched pre-commit backup snapshot
    stage_root = tempfile.mkdtemp(prefix="step5-stage.", dir=rb_dir)
    stage_state_dir = os.path.join(stage_root, "state")
    precommit_dir = os.path.join(stage_root, "precommit-backup")
    os.makedirs(precommit_dir, mode=0o700, exist_ok=True)

    real_state = os.path.realpath(live_state_dir)
    real_db = os.path.realpath(live_db_path)
    try:
        db_in_state = (os.path.commonpath([real_state, real_db]) == real_state) and (real_db != real_state)
    except ValueError:
        db_in_state = False

    if db_in_state:
        rel_db = os.path.relpath(real_db, real_state)
        stage_db_path = os.path.join(stage_state_dir, rel_db)
    else:
        stage_db_path = os.path.join(stage_root, "ext-db", os.path.basename(live_db_path))

    live_status = os.path.join(live_state_dir, "status.json")
    if state_existed:
        os.makedirs(stage_state_dir, exist_ok=True)
        status_backup_record = _snapshot_live_file(live_status, os.path.join(precommit_dir, "status.json"))
        if os.path.isfile(live_status) and not os.path.islink(live_status):
            shutil.copy2(live_status, os.path.join(stage_state_dir, "status.json"))
    else:
        status_backup_record = {"path": live_status, "existed": False, "mode": None, "backup": None, "non_regular": False}

    os.makedirs(os.path.dirname(stage_db_path), exist_ok=True)
    db_base_name = os.path.basename(target_live_db) or "index.db"
    for suf in ("", "-wal", "-shm", "-journal"):
        src_db = target_live_db + suf
        db_backup_records[suf] = _snapshot_live_file(
            src_db,
            os.path.join(precommit_dir, "db", db_base_name + suf),
        )
        if os.path.isfile(src_db):
            shutil.copy2(src_db, stage_db_path + suf)

    stage_local_config = os.path.join(stage_root, "sources.local.yaml")
    _rewrite_stage_local_config(live_local_config, stage_local_config, stage_state_dir, stage_db_path)

    pre_stage_db_fp = _db_family_fingerprint(stage_db_path)
    pre_stage_status_fp = _file_fingerprint(os.path.join(stage_state_dir, "status.json"))
    pre_stage_logs_fp = _logs_fingerprint(os.path.join(stage_state_dir, "logs"))

    # Step 5c: Run ac_step_rebuild_index against isolated stage while holding live LOCK_EX
    bash_cmd = [
        "/bin/bash",
        "-c",
        "source \"$1/lib/installer-lib.sh\" && source \"$1/lib/installer-steps.sh\" && ac_step_rebuild_index \"$2\" \"$1\" \"$3\" \"$4\" \"0\"",
        "_",
        repo_root,
        ac_python,
        config_dir,
        stage_local_config,
    ]
    proc = subprocess.run(bash_cmd, check=False)
    if proc.returncode != 0:
        if we_created_lock and lock_held:
            _safe_unlink_created_lock(lock_path, lock_fd, lock_inode)
        raise SystemExit(1 if proc.returncode == 91 else proc.returncode)

    # Step 5d: Commit staged outputs under the SAME unbroken LOCK_EX
    post_stage_db_fp = _db_family_fingerprint(stage_db_path)
    post_stage_status_fp = _file_fingerprint(os.path.join(stage_state_dir, "status.json"))
    post_stage_logs_fp = _logs_fingerprint(os.path.join(stage_state_dir, "logs"))

    db_changed = os.path.isfile(stage_db_path) and (post_stage_db_fp != pre_stage_db_fp)
    stage_status_path = os.path.join(stage_state_dir, "status.json")
    status_changed = os.path.isfile(stage_status_path) and (post_stage_status_fp != pre_stage_status_fp)
    changed_logs = [name for name, fp in post_stage_logs_fp.items() if pre_stage_logs_fp.get(name) != fp]
    runtime_dir_rels = ("dirty", os.path.join("requests", "pending"), "processing", "logs")
    stage_runtime_dirs = [rel for rel in runtime_dir_rels if os.path.isdir(os.path.join(stage_state_dir, rel))]
    has_outputs = bool(db_changed or status_changed or changed_logs or stage_runtime_dirs)

    if not has_outputs:
        if we_created_lock and lock_held:
            _safe_unlink_created_lock(lock_path, lock_fd, lock_inode)
        raise SystemExit(0)

    # Snapshot live log targets that Step 5d will create/update BEFORE mutating any live file
    if changed_logs:
        live_logs_dir_pre = os.path.join(live_state_dir, "logs")
        for name in sorted(changed_logs):
            dst_log_pre = os.path.join(live_logs_dir_pre, name)
            log_backup_records[name] = _snapshot_live_file(
                dst_log_pre,
                os.path.join(precommit_dir, "logs", name),
            )

    if not state_existed:
        if _db_family_fingerprint(target_live_db) != pre_ext_db_fp:
            sys.stderr.write(
                f"Error: concurrent modification detected at {target_live_db} during staged rebuild; refusing to overwrite\n"
            )
            raise SystemExit(3)
        if os.path.lexists(live_state_dir):
            sys.stderr.write(
                f"Error: state_dir was concurrently created during staged rebuild ({live_state_dir}); refusing to overwrite\n"
            )
            raise SystemExit(3)
        commit_started = True
        state_parent = os.path.dirname(live_state_dir) or "/"
        for mdir in reversed(_record_missing_dirs(state_parent)):
            commit_journal.append(("rmdir", mdir))
        os.makedirs(state_parent, exist_ok=True)
        try:
            os.mkdir(live_state_dir)
            commit_journal.append(("rmdir", live_state_dir))
        except FileExistsError:
            sys.stderr.write(
                f"Error: state_dir was concurrently created during staged rebuild ({live_state_dir}); refusing to overwrite\n"
            )
            raise SystemExit(3)

        lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | nofollow, 0o600)
        we_created_lock = True
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_held = True
        st_new_lock = os.fstat(lock_fd)
        lock_inode = (st_new_lock.st_dev, st_new_lock.st_ino)
        commit_journal.append(("unlink_created_lock", lock_path))

    commit_started = True
    for rel in stage_runtime_dirs:
        rt_dir = os.path.join(live_state_dir, rel)
        for mdir in reversed(_record_missing_dirs(rt_dir)):
            commit_journal.append(("rmdir", mdir))
        os.makedirs(rt_dir, exist_ok=True)

    if db_changed:
        _checkpoint_sqlite_stage_if_needed(stage_db_path)
        db_parent = os.path.dirname(target_live_db) or "/"
        for mdir in reversed(_record_missing_dirs(db_parent)):
            commit_journal.append(("rmdir", mdir))
        if os.path.isfile(target_live_db) and not os.path.islink(target_live_db):
            db_mode = stat.S_IMODE(os.lstat(target_live_db).st_mode)
        else:
            db_mode = stat.S_IMODE(os.lstat(stage_db_path).st_mode)
        commit_journal.append(("restore_file", db_backup_records[""]))
        _atomic_copy_file(stage_db_path, target_live_db, db_mode)
        for suf in ("-wal", "-shm", "-journal"):
            sc_stage = stage_db_path + suf
            sc_live = target_live_db + suf
            sc_rec = db_backup_records[suf]
            if os.path.isdir(sc_live) and not os.path.islink(sc_live):
                if sc_rec["existed"]:
                    commit_journal.append(("restore_file", sc_rec))
                raise IsADirectoryError(errno.EISDIR, "database sidecar path is a directory", sc_live)
            if os.path.islink(sc_live):
                if sc_rec["existed"]:
                    commit_journal.append(("restore_file", sc_rec))
                raise OSError(errno.ELOOP, "database sidecar path must not be a symlink", sc_live)
            if os.path.isfile(sc_stage):
                commit_journal.append(("restore_file", sc_rec))
                _atomic_copy_file(sc_stage, sc_live, stat.S_IMODE(os.lstat(sc_stage).st_mode))
            elif os.path.lexists(sc_live):
                commit_journal.append(("restore_file", sc_rec))
                os.unlink(sc_live)
                _fsync_dir(os.path.dirname(sc_live) or ".")

    if status_changed:
        live_status_path = os.path.join(live_state_dir, "status.json")
        if os.path.islink(live_status_path):
            raise OSError(errno.ELOOP, "status.json must not be a symlink", live_status_path)
        if os.path.isdir(live_status_path):
            if status_backup_record["existed"]:
                commit_journal.append(("restore_file", status_backup_record))
            raise IsADirectoryError(errno.EISDIR, "status.json path is a directory", live_status_path)
        st_mode = stat.S_IMODE(os.lstat(stage_status_path).st_mode)
        commit_journal.append(("restore_file", status_backup_record))
        _atomic_copy_file(stage_status_path, live_status_path, st_mode)

    if changed_logs:
        live_logs_dir = os.path.join(live_state_dir, "logs")
        for mdir in reversed(_record_missing_dirs(live_logs_dir)):
            commit_journal.append(("rmdir", mdir))
        os.makedirs(live_logs_dir, exist_ok=True)
        for name in sorted(changed_logs):
            src_log = os.path.join(stage_state_dir, "logs", name)
            dst_log = os.path.join(live_logs_dir, name)
            log_rec = log_backup_records[name]
            if os.path.islink(dst_log):
                raise OSError(errno.ELOOP, "log path must not be a symlink", dst_log)
            if os.path.isdir(dst_log):
                if log_rec["existed"]:
                    commit_journal.append(("restore_file", log_rec))
                raise IsADirectoryError(errno.EISDIR, "log path is a directory", dst_log)
            if os.path.isfile(dst_log):
                if os.lstat(src_log).st_size == 0:
                    continue
                dst_mode = stat.S_IMODE(os.lstat(dst_log).st_mode)
                if not (dst_mode & 0o200) or not os.access(dst_log, os.W_OK):
                    raise PermissionError(errno.EACCES, "log file is not writable", dst_log)
                commit_journal.append(("restore_file", log_rec))
                _atomic_append_file(dst_log, src_log, dst_mode)
            else:
                commit_journal.append(("restore_file", log_rec))
                _atomic_copy_file(src_log, dst_log, stat.S_IMODE(os.lstat(src_log).st_mode))
except SystemExit as exc:
    if exc.code not in (0, None):
        if commit_started:
            _rollback_step5_commit()
        if we_created_lock and lock_held:
            _safe_unlink_created_lock(lock_path, lock_fd, lock_inode)
        if preserve_stage_root:
            raise SystemExit(91)
    raise
except Exception as exc:
    if commit_started:
        _rollback_step5_commit()
    if we_created_lock and lock_held:
        _safe_unlink_created_lock(lock_path, lock_fd, lock_inode)
    sys.stderr.write(f"Error: staged rebuild failed: {exc}\n")
    raise SystemExit(91 if preserve_stage_root else 1)
finally:
    if stage_root is not None and not preserve_stage_root and os.path.lexists(stage_root):
        shutil.rmtree(stage_root, ignore_errors=True)
    if lock_fd is not None:
        if lock_held:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(lock_fd)
        except OSError:
            pass
' "$rb_dir" "$state_dir" "$db_path" "$local_config" "$ac_python" "$repo_root" "$config_dir"
}

_ac_install_prepare_rollback() {
    local helper_py="${1:-}"
    local agents_csv="${2:-}"
    local home_dir="${3:-}"
    local local_config="${4:-}"
    local venv_dir="${5:-}"
    local selected_hooks="${6:-no}"
    local approved_memory_dir="${7:-}"
    local scan_root="${8:-}"
    local source_kinds_csv="${9:-}"

    local tmp_base rollback_dir
    tmp_base=$(ac_strip_trailing_slash "${TMPDIR:-/tmp}")
    rollback_dir=$(mktemp -d "${tmp_base}/ac-install-rollback.XXXXXX") || return 1
    _AC_RB_DIR="$rollback_dir"
    _AC_RB_COUNT=0
    _AC_RB_PRESERVE=0

    # 1. sources.local.yaml
    if ! _ac_install_rb_push_target_pair "$rollback_dir" "$helper_py" "$local_config" "dot"; then
        rm -rf -- "$rollback_dir" 2>/dev/null || true
        _AC_RB_DIR=""
        return 1
    fi

    # 1b. Newly created required source directories and files (pre-existing ones are never rolled back)
    local -a req_dirs=("$approved_memory_dir" "$scan_root")
    local -a req_files=()
    if _ac_install_has_source_kind "$source_kinds_csv" "claude_auto_memory"; then
        req_dirs+=("${home_dir}/.claude/projects")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_rollout_summaries"; then
        req_dirs+=("${home_dir}/.codex/memories/rollout_summaries")
    fi
    if _ac_install_has_source_kind "$source_kinds_csv" "codex_raw_memories"; then
        req_files+=("${home_dir}/.codex/memories/raw_memories.md")
    fi
    local req_d req_f
    for req_d in "${req_dirs[@]}"; do
        if ! _ac_install_rb_push_req_dir "$rollback_dir" "$req_d"; then
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            _AC_RB_DIR=""
            return 1
        fi
    done
    for req_f in "${req_files[@]+"${req_files[@]}"}"; do
        if ! _ac_install_rb_push_req_file "$rollback_dir" "$req_f"; then
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            _AC_RB_DIR=""
            return 1
        fi
    done

    # 2. venv_dir (only when venv step is enabled)
    if [ "${AC_INSTALL_SKIP_VENV:-0}" != "1" ]; then
        if ! _ac_install_rb_push_dir_tree "$rollback_dir" "$helper_py" "$venv_dir" "venv_dir"; then
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            _AC_RB_DIR=""
            return 1
        fi
    fi

    # 3. MCP config files for all selected agents
    local rest="$agents_csv" agent cfg_path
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
        [ -n "$agent" ] || continue
        cfg_path=$(ac_mcp_config_path "$agent" "$home_dir") || {
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            _AC_RB_DIR=""
            return 1
        }
        if ! _ac_install_rb_push_target_pair "$rollback_dir" "$helper_py" "$cfg_path" "dot"; then
            rm -rf -- "$rollback_dir" 2>/dev/null || true
            _AC_RB_DIR=""
            return 1
        fi
    done

    # 4. Per-agent hooks files (when hooks enabled & agent supports hooks with a configured runner)
    if [ "$selected_hooks" = "yes" ]; then
        local hook_path
        rest="$agents_csv"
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
            [ -n "$agent" ] || continue
            if _ac_install_has_agent_hooks "$agents_csv" "$selected_hooks" "$agent"; then
                hook_path=$(ac_hooks_target_path "$agent" "$home_dir" 2>/dev/null || true)
                if [ -n "$hook_path" ]; then
                    if ! _ac_install_rb_push_target_pair "$rollback_dir" "$helper_py" "$hook_path" "dash"; then
                        rm -rf -- "$rollback_dir" 2>/dev/null || true
                        _AC_RB_DIR=""
                        return 1
                    fi
                fi
            fi
        done
    fi
    return 0
}

_ac_install_file_matches_snapshot() {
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

_ac_install_restore_one_snapshot() {
    local snap_dir="${1:-}"
    local helper_py="${2:-}"
    [ -d "$snap_dir" ] || return 0

    local snap_type="" target_path=""
    IFS= read -r snap_type < "${snap_dir}/type" || return 1
    IFS= read -r -d "" target_path < "${snap_dir}/path" || [ -n "$target_path" ] || return 1

    if [ "$snap_type" = "req_dir" ]; then
        if [ -f "${snap_dir}/missing_dirs" ]; then
            local mdir
            while IFS= read -r -d "" mdir; do
                [ -d "$mdir" ] && [ ! -L "$mdir" ] && rmdir -- "$mdir" 2>/dev/null || true
            done < "${snap_dir}/missing_dirs"
        fi
        return 0
    fi

    if [ "$snap_type" = "req_file" ]; then
        if [ -L "$target_path" ] || [ -f "$target_path" ]; then
            if ! rm -f -- "$target_path"; then
                printf 'Error: failed to remove newly created required source file during rollback: %s\n' "$target_path" >&2
                return 1
            fi
        fi
        if [ -f "${snap_dir}/missing_dirs" ]; then
            local mdir
            while IFS= read -r -d "" mdir; do
                [ -d "$mdir" ] && [ ! -L "$mdir" ] && rmdir -- "$mdir" 2>/dev/null || true
            done < "${snap_dir}/missing_dirs"
        fi
        return 0
    fi

    if [ "$snap_type" = "venv_dir" ] || [ "$snap_type" = "dir_tree" ]; then
        local existed=""
        IFS= read -r existed < "${snap_dir}/existed" || true
        if [ "$existed" = "0" ]; then
            if [ -e "$target_path" ] || [ -L "$target_path" ]; then
                if ! _ac_install_rmtree_dir "$helper_py" "$target_path"; then
                    printf 'Error: failed to remove newly created %s during rollback: %s\n' "$snap_type" "$target_path" >&2
                    return 1
                fi
            fi
            if [ -f "${snap_dir}/missing_dirs" ]; then
                local mdir
                while IFS= read -r -d "" mdir; do
                    [ -d "$mdir" ] && rmdir -- "$mdir" 2>/dev/null || true
                done < "${snap_dir}/missing_dirs"
            fi
            return 0
        fi

        local is_symlink="0" real_path=""
        IFS= read -r is_symlink < "${snap_dir}/is_symlink" || true
        IFS= read -r -d "" real_path < "${snap_dir}/real_path" || [ -n "$real_path" ] || return 1
        if [ ! -f "${snap_dir}/tree.tar" ]; then
            printf 'Error: missing directory snapshot archive for %s (%s)\n' "$snap_type" "$real_path" >&2
            return 1
        fi
        if ! _ac_install_restore_dir_tree "$helper_py" "${snap_dir}/tree.tar" "$real_path"; then
            return 1
        fi
        if [ "$is_symlink" = "1" ]; then
            local link_target="" cur_target=""
            IFS= read -r -d "" link_target < "${snap_dir}/link_target" || [ -n "$link_target" ] || return 1
            if [ -L "$target_path" ]; then
                cur_target=$(readlink "$target_path" 2>/dev/null || true)
            fi
            if [ ! -L "$target_path" ] || [ "$cur_target" != "$link_target" ]; then
                if [ -d "$target_path" ] && [ ! -L "$target_path" ]; then
                    if ! _ac_install_rmtree_dir "$helper_py" "$target_path"; then
                        printf 'Error: failed to remove stray directory at %s while restoring symlink\n' "$target_path" >&2
                        return 1
                    fi
                fi
                local restore_parent link_tmp_dir
                restore_parent=$(dirname -- "$target_path")
                mkdir -p -- "$restore_parent" || return 1
                link_tmp_dir=$(mktemp -d "${restore_parent}/.ac-install-link.XXXXXX") || {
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
        fi
        return 0
    fi

    # file_target
    local kind="" bak_style="none"
    IFS= read -r kind < "${snap_dir}/kind" || return 1
    IFS= read -r bak_style < "${snap_dir}/bak_style" || true

    if [ "$kind" = "file" ]; then
        if [ ! -f "${snap_dir}/file" ]; then
            printf 'Error: missing snapshot file for %s\n' "$target_path" >&2
            return 1
        fi
        if ! _ac_install_file_matches_snapshot "$helper_py" "${snap_dir}/file" "$target_path"; then
            if [ -d "$target_path" ] && [ ! -L "$target_path" ]; then
                if ! _ac_install_rmtree_dir "$helper_py" "$target_path"; then
                    printf 'Error: failed to remove stray directory at %s while restoring snapshot\n' "$target_path" >&2
                    return 1
                fi
            fi
            local restore_parent restore_tmp
            restore_parent=$(dirname -- "$target_path")
            mkdir -p -- "$restore_parent" || return 1
            restore_tmp=$(mktemp "${restore_parent}/.ac-install-restore.XXXXXX") || {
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
        _ac_install_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
        return 0
    fi

    if [ "$kind" = "symlink" ]; then
        local link_target="" cur_target=""
        IFS= read -r -d "" link_target < "${snap_dir}/link_target" || [ -n "$link_target" ] || return 1
        if [ -L "$target_path" ]; then
            cur_target=$(readlink "$target_path" 2>/dev/null || true)
        fi
        if [ ! -L "$target_path" ] || [ "$cur_target" != "$link_target" ]; then
            if [ -d "$target_path" ] && [ ! -L "$target_path" ]; then
                if ! _ac_install_rmtree_dir "$helper_py" "$target_path"; then
                    printf 'Error: failed to remove stray directory at %s while restoring symlink\n' "$target_path" >&2
                    return 1
                fi
            fi
            local restore_parent link_tmp_dir
            restore_parent=$(dirname -- "$target_path")
            mkdir -p -- "$restore_parent" || return 1
            link_tmp_dir=$(mktemp -d "${restore_parent}/.ac-install-link.XXXXXX") || {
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
        _ac_install_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
        return 0
    fi

    # kind == absent
    if [ -L "$target_path" ] || [ -f "$target_path" ]; then
        if ! rm -f -- "$target_path"; then
            printf 'Error: failed to remove newly created file during rollback: %s\n' "$target_path" >&2
            return 1
        fi
    elif [ -d "$target_path" ]; then
        if ! _ac_install_rmtree_dir "$helper_py" "$target_path"; then
            printf 'Error: failed to remove newly created directory during rollback: %s\n' "$target_path" >&2
            return 1
        fi
    fi
    _ac_install_remove_new_baks "$target_path" "$bak_style" "${snap_dir}/existing_baks" || return 1
    if [ -f "${snap_dir}/missing_dirs" ]; then
        local mdir
        while IFS= read -r -d "" mdir; do
            [ -d "$mdir" ] && rmdir -- "$mdir" 2>/dev/null || true
        done < "${snap_dir}/missing_dirs"
    fi
    return 0
}

_ac_install_should_preserve_rb() {
    local rollback_dir="${1:-}"
    [ -n "$rollback_dir" ] || return 1
    if [ "${_AC_RB_PRESERVE:-0}" = "1" ]; then
        return 0
    fi
    local _ac_stage
    for _ac_stage in "${rollback_dir}"/step5-stage.*; do
        if [ -e "$_ac_stage" ] || [ -L "$_ac_stage" ]; then
            _AC_RB_PRESERVE=1
            printf 'Error: preserved Step 5 stage rescue directory in %s\n' "$_ac_stage" >&2
            return 0
        fi
    done
    if [ -f "${rollback_dir}/.preserve-rescue" ] || [ -e "${rollback_dir}/.preserve-rescue" ]; then
        _AC_RB_PRESERVE=1
        return 0
    fi
    return 1
}

_ac_install_cleanup_rb() {
    local exit_rc=$?
    local rollback_dir="${1:-${_AC_RB_DIR:-}}"
    [ -n "$rollback_dir" ] || return 0
    if _ac_install_should_preserve_rb "$rollback_dir"; then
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

_ac_install_rollback_all() {
    local rollback_dir="${1:-}"
    local count="${2:-0}"
    local helper_py="${3:-}"
    local orig_rc="${4:-1}"
    local step_name="${5:-unknown}"

    [ -n "$rollback_dir" ] || return 0
    local idx=$((count - 1))
    local rollback_failed=0
    while [ "$idx" -ge 0 ]; do
        if ! _ac_install_restore_one_snapshot "${rollback_dir}/snap_${idx}" "$helper_py"; then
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
    if _ac_install_should_preserve_rb "$rollback_dir"; then
        return 0
    fi
    _ac_install_cleanup_rb "$rollback_dir"
    return 0
}

main() {
    local repo_root
    repo_root=$(_ac_install_resolve_repo_root) || exit 1

    # shellcheck source=lib/installer-lib.sh
    source "${repo_root}/lib/installer-lib.sh"
    # shellcheck source=lib/ac-mcp-config.sh
    source "${repo_root}/lib/ac-mcp-config.sh"
    # shellcheck source=lib/installer-cli.sh
    source "${repo_root}/lib/installer-cli.sh"
    # shellcheck source=lib/installer-steps.sh
    source "${repo_root}/lib/installer-steps.sh"

    local rc=0
    ac_cli_reset_options
    ac_cli_parse_args "$@" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    if [ "$AC_OPT_HELP" -eq 1 ]; then
        ac_cli_usage "$(basename -- "$0")"
        exit 0
    fi

    local effective_home
    rc=0
    effective_home=$(ac_cli_resolve_effective_home) || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    local config_dir local_config venv_dir
    config_dir=$(ac_strip_trailing_slash "${AC_OPT_CONFIG_DIR:-${repo_root}/config}")
    local_config="${AC_OPT_LOCAL_CONFIG:-${effective_home}/.config/agent-context/sources.local.yaml}"
    venv_dir=$(ac_strip_trailing_slash "${AC_OPT_VENV:-${repo_root}/.venv}")

    if [ "$AC_OPT_STATUS" -eq 1 ]; then
        local status_roles_conf status_roles_root="" status_roles_python="" status_roles_config_dir="" status_roles_local_config=""
        status_roles_conf=$(ac_cli_roles_conf_path "$effective_home")
        if [ -f "$status_roles_conf" ] && [ -r "$status_roles_conf" ]; then
            status_roles_root=$(ac_cli_roles_conf_get "$status_roles_conf" ac_root 2>/dev/null || true)
            status_roles_python=$(ac_cli_roles_conf_get "$status_roles_conf" ac_python 2>/dev/null || true)
            status_roles_config_dir=$(ac_cli_roles_conf_get "$status_roles_conf" ac_config_dir 2>/dev/null || true)
            status_roles_local_config=$(ac_cli_roles_conf_get "$status_roles_conf" ac_local_config 2>/dev/null || true)
        fi
        if _ac_cli_is_system_python "$status_roles_python"; then
            status_roles_python=""
        fi

        local status_root="$repo_root"
        if [ -n "$status_roles_root" ]; then
            status_root=$(ac_strip_trailing_slash "$status_roles_root")
        fi

        local status_python status_config_dir status_local_config
        if [ -n "$AC_OPT_PYTHON" ]; then
            status_python="$AC_OPT_PYTHON"
        elif [ -n "${AC_INSTALL_PYTHON:-}" ]; then
            status_python="$AC_INSTALL_PYTHON"
        elif [ -n "$AC_OPT_VENV" ]; then
            status_python="${venv_dir}/bin/python"
        elif [ -n "$status_roles_python" ]; then
            status_python="$status_roles_python"
        else
            status_python="${venv_dir}/bin/python"
        fi

        if [ -n "$AC_OPT_CONFIG_DIR" ]; then
            status_config_dir="$config_dir"
        elif [ -n "$status_roles_config_dir" ]; then
            status_config_dir=$(ac_strip_trailing_slash "$status_roles_config_dir")
        else
            status_config_dir="$config_dir"
        fi

        if [ -n "$AC_OPT_LOCAL_CONFIG" ]; then
            status_local_config="$local_config"
        elif [ -n "$status_roles_local_config" ]; then
            status_local_config="$status_roles_local_config"
        else
            status_local_config="$local_config"
        fi

        rc=0
        ac_cli_run_status \
            "$status_root" \
            "$effective_home" \
            "$status_python" \
            "$status_config_dir" \
            "$status_local_config" \
            "$AC_OPT_AGENTS" || rc=$?
        local hooks_status_rc=0
        _ac_install_status_hooks \
            "$status_root" \
            "$effective_home" \
            "$status_python" \
            "$status_config_dir" \
            "$status_local_config" \
            "$AC_OPT_AGENTS" || hooks_status_rc=$?
        if [ "$rc" -eq 0 ] && [ "$hooks_status_rc" -ne 0 ]; then
            rc="$hooks_status_rc"
        fi
        exit "$rc"
    fi

    # Non-TTY open idle pipe guard: avoid blocking on read when stdin is not a TTY
    # and has no immediately buffered data/EOF (preserves piped-script tests).
    if [ "${AC_OPT_NON_INTERACTIVE:-0}" -eq 0 ] && [ ! -t 0 ]; then
        if command -v python3 >/dev/null 2>&1; then
            if ! python3 -c 'import select, sys; r, _, _ = select.select([0], [], [], 0.05); sys.exit(0 if r else 1)' 2>/dev/null; then
                AC_OPT_NON_INTERACTIVE=1
            fi
        fi
    fi

    # Interactive or flag-driven agent, hooks, and cross-tool link selection
    rc=0
    ac_cli_prompt_agents || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    rc=0
    ac_cli_prompt_hooks "$AC_SELECTED_AGENTS" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    rc=0
    ac_cli_prompt_link "$repo_root" "$effective_home" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    local ac_root="$repo_root"
    if [ "$AC_SELECTED_LINK" = "yes" ]; then
        if [ -n "$AC_LINK_ROOT" ]; then
            ac_root=$(ac_strip_trailing_slash "$AC_LINK_ROOT")
        fi
        if [ -n "$AC_LINK_CONFIG_DIR" ]; then
            config_dir=$(ac_strip_trailing_slash "$AC_LINK_CONFIG_DIR")
        fi
        if [ -n "$AC_LINK_LOCAL_CONFIG" ]; then
            local_config="$AC_LINK_LOCAL_CONFIG"
        fi
        if [ -z "$AC_OPT_VENV" ] && [ -n "$AC_LINK_PYTHON" ]; then
            case "$AC_LINK_PYTHON" in
                */bin/python)
                    venv_dir=$(ac_strip_trailing_slash "${AC_LINK_PYTHON%/bin/python}")
                    ;;
            esac
        fi
    fi

    local source_kinds_csv
    rc=0
    source_kinds_csv=$(_ac_install_aggregate_source_kinds "$AC_SELECTED_AGENTS") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    # Honor skip flags before preflight and execution
    if [ "$AC_OPT_SKIP_VENV" -eq 1 ]; then
        export AC_INSTALL_SKIP_VENV=1
    fi
    if [ "$AC_OPT_SKIP_REBUILD" -eq 1 ]; then
        export AC_INSTALL_SKIP_REBUILD=1
    fi

    local check_writable=1
    if [ "$AC_OPT_DRY_RUN" -eq 1 ]; then
        check_writable=0
    fi

    # Preflight 1: Python 3.13+ and target venv/interpreter
    local base_python ac_python requested_python="$AC_OPT_PYTHON"
    if [ -z "$requested_python" ] && [ "$AC_SELECTED_LINK" = "yes" ] && [ -n "$AC_LINK_PYTHON" ] && [ -e "$AC_LINK_PYTHON" ]; then
        requested_python="$AC_LINK_PYTHON"
    fi
    rc=0
    base_python=$(ac_step_check_python "$requested_python") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    if [ "${AC_INSTALL_SKIP_VENV:-0}" = "1" ]; then
        if [ -n "$AC_OPT_PYTHON" ]; then
            ac_python="$base_python"
        elif [ "$AC_SELECTED_LINK" = "yes" ] && [ -n "$AC_LINK_PYTHON" ]; then
            ac_python="$AC_LINK_PYTHON"
        elif [ -e "${venv_dir}/bin/python" ]; then
            rc=0
            ac_step_check_python "${venv_dir}/bin/python" >/dev/null || rc=$?
            if [ "$rc" -ne 0 ]; then
                exit "$rc"
            fi
            ac_python="${venv_dir}/bin/python"
        else
            ac_python="$base_python"
        fi
    else
        rc=0
        _ac_install_preflight_dir_path "$venv_dir" "$check_writable" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        if [ -e "${venv_dir}/bin/python" ]; then
            rc=0
            ac_step_check_python "${venv_dir}/bin/python" >/dev/null || rc=$?
            if [ "$rc" -ne 0 ]; then
                exit "$rc"
            fi
        fi
        ac_python="${venv_dir}/bin/python"
    fi

    local helper_py
    rc=0
    helper_py=$(ac_python_bin) || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    local state_dir db_path
    state_dir=$(ac_strip_trailing_slash "${AC_OPT_STATE_DIR:-${effective_home}/.local/state/agent-context}")
    if [ -n "$AC_OPT_DB_PATH" ]; then
        db_path="$AC_OPT_DB_PATH"
    else
        db_path="${state_dir}/index.db"
    fi

    local link_roles_conf=""
    if [ "$AC_SELECTED_LINK" = "yes" ] && [ -n "$AC_LINK_ROLES_CONF" ]; then
        link_roles_conf="$AC_LINK_ROLES_CONF"
    fi

    # Preflight 1b: reject overlapping output target paths (both dry-run and real run)
    rc=0
    _ac_install_preflight_path_overlaps \
        "$helper_py" \
        "$AC_SELECTED_AGENTS" \
        "$effective_home" \
        "$local_config" \
        "$AC_SELECTED_HOOKS" \
        "$db_path" \
        "$link_roles_conf" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    # Preflight 2: sources.local.yaml path, schema, and conflict check
    rc=0
    _ac_install_preflight_file_path "$local_config" "$check_writable" "$helper_py" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    local -a sources_args=(
        --output "$local_config"
        --home "$effective_home"
        --source-kinds "$source_kinds_csv"
    )
    if [ -n "$AC_OPT_APPROVED_MEMORY_DIR" ]; then
        sources_args+=(--approved-memory-dir "$AC_OPT_APPROVED_MEMORY_DIR")
    fi
    if [ -n "$AC_OPT_REVIEW_MEMORY_DIR" ]; then
        sources_args+=(--review-memory-dir "$AC_OPT_REVIEW_MEMORY_DIR")
    fi
    if [ -n "$AC_OPT_SCAN_ROOT" ]; then
        sources_args+=(--scan-root "$AC_OPT_SCAN_ROOT")
    fi
    if [ -n "$AC_OPT_STATE_DIR" ]; then
        sources_args+=(--state-dir "$AC_OPT_STATE_DIR")
    fi
    if [ -n "$AC_OPT_DB_PATH" ]; then
        sources_args+=(--db-path "$AC_OPT_DB_PATH")
    fi

    local sources_state
    rc=0
    sources_state=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_sources_config.py" "${sources_args[@]}" --check) || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi
    if [ "$sources_state" = "conflict" ] && [ "$AC_OPT_BACKUP" -ne 1 ]; then
        printf 'Error: local sources config conflict at %s (re-run with --backup to overwrite)\n' "$local_config" >&2
        exit 4
    fi

    # Normalize state_dir, db_path, approved_memory_dir, and scan_root to match ac_sources_config.py
    local approved_memory_dir scan_root
    approved_memory_dir="${AC_OPT_APPROVED_MEMORY_DIR:-${effective_home}/.config/agent-context/memories/approved}"
    scan_root="${AC_OPT_SCAN_ROOT:-${effective_home}/playground}"
    rc=0
    approved_memory_dir=$(_ac_install_normpath "$helper_py" "$approved_memory_dir") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit 3
    fi
    rc=0
    scan_root=$(_ac_install_normpath "$helper_py" "$scan_root") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit 3
    fi
    rc=0
    state_dir=$(_ac_install_normpath "$helper_py" "$state_dir") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit 3
    fi
    rc=0
    db_path=$(_ac_install_normpath "$helper_py" "$db_path") || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit 3
    fi

    # Preflight 2b: required source directories/files (both dry-run and real run)
    rc=0
    _ac_install_preflight_required_sources \
        "$helper_py" \
        "$AC_SELECTED_AGENTS" \
        "$effective_home" \
        "$local_config" \
        "$AC_SELECTED_HOOKS" \
        "$state_dir" \
        "$db_path" \
        "$venv_dir" \
        "$approved_memory_dir" \
        "$scan_root" \
        "$source_kinds_csv" \
        "$check_writable" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    if [ "${AC_INSTALL_SKIP_REBUILD:-0}" != "1" ]; then
        rc=0
        _ac_install_preflight_state_symlinks "$helper_py" "$state_dir" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        rc=0
        _ac_install_preflight_dir_path "$state_dir" "$check_writable" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        rc=0
        _ac_install_preflight_writer_lock "$helper_py" "$state_dir" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        rc=0
        _ac_install_preflight_file_path "$db_path" "$check_writable" "$helper_py" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
        rc=0
        _ac_install_preflight_db_readable "$helper_py" "$db_path" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    fi

    # Preflight 3: MCP configs across all selected agents
    rc=0
    ac_mcp_preflight_agents \
        "$AC_SELECTED_AGENTS" \
        "$effective_home" \
        "$ac_root" \
        "$ac_python" \
        "$config_dir" \
        "$local_config" \
        "$AC_OPT_BACKUP" \
        "$check_writable" || rc=$?
    if [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi

    # Preflight 4: Hooks (only when enabled)
    if [ "$AC_SELECTED_HOOKS" = "yes" ]; then
        rc=0
        _ac_install_preflight_hooks \
            "$AC_SELECTED_AGENTS" \
            "$effective_home" \
            "$ac_python" \
            "$ac_root" \
            "$config_dir" \
            "$local_config" \
            "$AC_OPT_BACKUP" \
            "$check_writable" \
            "$helper_py" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    fi

    # Preflight 5: workflow roles.conf target path (only when cross-tool linking is enabled)
    if [ "$AC_SELECTED_LINK" = "yes" ] && [ -n "$AC_LINK_ROLES_CONF" ]; then
        rc=0
        _ac_install_preflight_file_path "$AC_LINK_ROLES_CONF" "$check_writable" "$helper_py" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    fi

    # Prepare transactional rollback snapshot for Steps 1..4 before Step 1 (real runs only).
    # Step 5 runs as a single-lock staged rebuild transaction; live state_dir/db_path are untouched on failure.
    _AC_RB_DIR=""
    _AC_RB_COUNT=0
    _AC_RB_PRESERVE=0
    trap '_ac_install_cleanup_rb' EXIT
    if [ "$AC_OPT_DRY_RUN" -eq 0 ]; then
        rc=0
        _ac_install_prepare_rollback \
            "$helper_py" \
            "$AC_SELECTED_AGENTS" \
            "$effective_home" \
            "$local_config" \
            "$venv_dir" \
            "$AC_SELECTED_HOOKS" \
            "$approved_memory_dir" \
            "$scan_root" \
            "$source_kinds_csv" || rc=$?
        if [ "$rc" -ne 0 ]; then
            printf 'Error: failed to prepare transactional rollback snapshot\n' >&2
            exit "$rc"
        fi
    fi

    # Write Step 1: sources.local.yaml and missing required source dirs/files
    local -a sources_apply_args=("${sources_args[@]}")
    if [ "$AC_OPT_DRY_RUN" -eq 1 ]; then
        sources_apply_args+=(--dry-run)
    fi
    if [ "$AC_OPT_BACKUP" -eq 1 ]; then
        sources_apply_args+=(--backup)
    fi

    local sources_result
    rc=0
    sources_result=$(PYTHONDONTWRITEBYTECODE=1 "$helper_py" -B -I "${repo_root}/lib/ac_sources_config.py" "${sources_apply_args[@]}") || rc=$?
    if [ "$rc" -ne 0 ]; then
        _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "sources" || true
        exit "$rc"
    fi
    if [ "$AC_OPT_DRY_RUN" -eq 1 ]; then
        printf '[DRY-RUN] sources.local.yaml: %s %s\n' "$sources_result" "$local_config"
    else
        printf '[OK] sources.local.yaml: %s %s\n' "$sources_result" "$local_config"
    fi

    rc=0
    _ac_install_init_required_sources \
        "$helper_py" \
        "$effective_home" \
        "$approved_memory_dir" \
        "$scan_root" \
        "$source_kinds_csv" \
        "$AC_OPT_DRY_RUN" || rc=$?
    if [ "$rc" -ne 0 ]; then
        _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "required-sources" || true
        exit "$rc"
    fi

    # Write Step 2: venv and package installation
    rc=0
    ac_step_setup_venv "$ac_root" "$venv_dir" "$base_python" "$AC_OPT_DRY_RUN" || rc=$?
    if [ "$rc" -ne 0 ]; then
        _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "venv" || true
        exit "$rc"
    fi

    # Write Step 3: MCP registration for all selected agents
    rc=0
    ac_mcp_apply_agents \
        "$AC_SELECTED_AGENTS" \
        "$effective_home" \
        "$ac_root" \
        "$ac_python" \
        "$config_dir" \
        "$local_config" \
        "$AC_OPT_DRY_RUN" \
        "$AC_OPT_BACKUP" || rc=$?
    if [ "$rc" -ne 0 ]; then
        _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "mcp" || true
        exit "$rc"
    fi

    # Write Step 4: Capability-gated hooks application
    local hooks_enabled_flag=0
    if [ "$AC_SELECTED_HOOKS" = "yes" ]; then
        hooks_enabled_flag=1
    fi
    rc=0
    ac_step_apply_hooks \
        "$AC_SELECTED_AGENTS" \
        "$effective_home" \
        "$ac_python" \
        "$ac_root" \
        "$config_dir" \
        "$local_config" \
        "$hooks_enabled_flag" \
        "$AC_OPT_DRY_RUN" \
        "$AC_OPT_BACKUP" || rc=$?
    if [ "$rc" -ne 0 ]; then
        _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "hooks" || true
        exit "$rc"
    fi

    # Write Step 5: Initial index rebuild (continuous single-lock staged rebuild on real runs)
    if [ "$AC_OPT_DRY_RUN" -eq 1 ] || [ "${AC_INSTALL_SKIP_REBUILD:-0}" = "1" ]; then
        rc=0
        ac_step_rebuild_index \
            "$ac_python" \
            "$ac_root" \
            "$config_dir" \
            "$local_config" \
            "$AC_OPT_DRY_RUN" || rc=$?
        if [ "$rc" -ne 0 ]; then
            _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$rc" "rebuild" || true
            exit "$rc"
        fi
    else
        local step5_rc=0
        _ac_install_run_step5_staged_rebuild \
            "$helper_py" \
            "$_AC_RB_DIR" \
            "$state_dir" \
            "$db_path" \
            "$local_config" \
            "$ac_python" \
            "$ac_root" \
            "$config_dir" || step5_rc=$?
        if [ "$step5_rc" -eq 91 ]; then
            _AC_RB_PRESERVE=1
            step5_rc=1
        fi
        if [ "$step5_rc" -ne 0 ]; then
            _ac_install_rollback_all "$_AC_RB_DIR" "$_AC_RB_COUNT" "$helper_py" "$step5_rc" "rebuild" || true
            exit "$step5_rc"
        fi
    fi

    # Write Step 6: Sync cross-tool link fields to workflow roles.conf (only when linking is enabled)
    if [ "$AC_SELECTED_LINK" = "yes" ] && [ -n "$AC_LINK_ROLES_CONF" ]; then
        rc=0
        ac_cli_sync_roles_conf \
            "$AC_LINK_ROLES_CONF" \
            "$ac_root" \
            "$ac_python" \
            "$config_dir" \
            "$local_config" \
            "$AC_OPT_DRY_RUN" || rc=$?
        if [ "$rc" -ne 0 ]; then
            exit "$rc"
        fi
    fi

    _ac_install_cleanup_rb "$_AC_RB_DIR"
}

main "$@"
