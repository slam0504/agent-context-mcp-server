#!/usr/bin/env python3
"""Safely remove installer-added agent-context hooks from Claude Code settings.json.

Compatible with Python 3.9+ stdlib (`python3 -B -I`).
"""

import json
import math
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PREFLIGHT = 3

POST_TOOL_USE_MATCHER = "Write|Edit|NotebookEdit"

JSON_NUMBER_RE = re.compile(
    r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$",
    re.ASCII,
)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*", re.ASCII)
NON_PYTHON_EXECUTABLES = frozenset(
    ("echo", "printf", "true", "false", "sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "tcsh")
)
SHELL_OPERATORS = frozenset((";", "&", "&&", "|", "||", ">", ">>", "<", "<<", "(", ")"))
TARGET_EVENT_SPECS = (
    ("PostToolUse", POST_TOOL_USE_MATCHER, "post-tool-use"),
    ("SessionStart", None, "session-start"),
)


class HooksParseError(Exception):
    """Raised when settings.json cannot be safely read, parsed, or validated."""


class _JsonRawNumber:
    """Immutable wrapper preserving an exact RFC 8259 JSON numeric literal."""

    __slots__ = ("raw",)

    def __init__(self, raw: str):
        if not isinstance(raw, str) or not JSON_NUMBER_RE.fullmatch(raw):
            raise HooksParseError(f"invalid JSON number literal {raw!r}")
        object.__setattr__(self, "raw", raw)

    def __setattr__(self, name, value):
        raise AttributeError("_JsonRawNumber is immutable")

    def __delattr__(self, name):
        raise AttributeError("_JsonRawNumber is immutable")

    def __eq__(self, other) -> bool:
        return isinstance(other, _JsonRawNumber) and self.raw == other.raw

    def __repr__(self) -> str:
        return f"_JsonRawNumber({self.raw!r})"


def _parse_strict_settings_json(raw: str, real_path: str) -> dict:
    def _reject_constant(val: str):
        raise HooksParseError(
            f"invalid JSON constant '{val}' in '{real_path}' (NaN/Infinity not allowed)"
        )

    def _reject_duplicate_keys(pairs: list) -> dict:
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise HooksParseError(f"duplicate JSON key '{k}' in '{real_path}'")
            obj[k] = v
        return obj

    try:
        data = json.loads(
            raw,
            parse_float=_JsonRawNumber,
            parse_int=_JsonRawNumber,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except HooksParseError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise HooksParseError(f"invalid JSON in '{real_path}': {exc}") from exc

    if not isinstance(data, dict):
        raise HooksParseError(f"JSON root in '{real_path}' must be an object")

    if "hooks" in data:
        hooks = data["hooks"]
        if not isinstance(hooks, dict):
            raise HooksParseError(f"'hooks' in '{real_path}' must be an object")
        for event_key, _matcher, _event_name in TARGET_EVENT_SPECS:
            if event_key in hooks and not isinstance(hooks[event_key], list):
                raise HooksParseError(
                    f"'hooks.{event_key}' in '{real_path}' must be an array"
                )

    return data


def _dumps_strict_json(value, indent: int = 2) -> str:
    """Serialize JSON with exact numeric literal preservation and strict validation."""
    if not isinstance(indent, int) or isinstance(indent, bool) or indent < 0:
        raise HooksParseError(f"invalid JSON indent: {indent!r}")

    active_ids = set()

    def _encode(val, level: int) -> str:
        if isinstance(val, _JsonRawNumber):
            return val.raw
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, int):
            try:
                return json.dumps(val, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise HooksParseError(f"failed to serialize JSON integer: {exc}") from exc
        if isinstance(val, float):
            if math.isnan(val) or math.isinf(val):
                raise HooksParseError(f"non-finite float is not valid JSON: {val!r}")
            try:
                return json.dumps(val, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise HooksParseError(f"failed to serialize JSON float: {exc}") from exc
        if isinstance(val, str):
            return json.dumps(val, ensure_ascii=False, allow_nan=False)
        if isinstance(val, list):
            if not val:
                return "[]"
            obj_id = id(val)
            if obj_id in active_ids:
                raise HooksParseError("circular reference in JSON array")
            active_ids.add(obj_id)
            try:
                child_indent = " " * (indent * (level + 1))
                close_indent = " " * (indent * level)
                parts = [f"{child_indent}{_encode(item, level + 1)}" for item in val]
                return "[\n" + ",\n".join(parts) + f"\n{close_indent}]"
            finally:
                active_ids.remove(obj_id)
        if isinstance(val, dict):
            if not val:
                return "{}"
            obj_id = id(val)
            if obj_id in active_ids:
                raise HooksParseError("circular reference in JSON object")
            active_ids.add(obj_id)
            try:
                child_indent = " " * (indent * (level + 1))
                close_indent = " " * (indent * level)
                parts = []
                for k, v in val.items():
                    if not isinstance(k, str):
                        raise HooksParseError(
                            f"JSON object key must be a string, got {type(k).__name__}"
                        )
                    key_json = json.dumps(k, ensure_ascii=False, allow_nan=False)
                    parts.append(f"{child_indent}{key_json}: {_encode(v, level + 1)}")
                return "{\n" + ",\n".join(parts) + f"\n{close_indent}" + "}"
            finally:
                active_ids.remove(obj_id)
        raise HooksParseError(
            f"unsupported value type for JSON serialization: {type(val).__name__}"
        )

    try:
        return _encode(value, 0)
    except HooksParseError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise HooksParseError(f"failed to serialize JSON: {exc}") from exc


def _validate_expected_path(label: str, path_str, *, allow_trailing_slash: bool = True) -> str:
    if not isinstance(path_str, str) or not path_str.strip():
        raise ValueError(f"{label} must be a non-empty absolute path")
    if "\x00" in path_str or "\r" in path_str or "\n" in path_str:
        raise ValueError(f"control character is not allowed in {label}")
    if path_str.startswith("-") or not path_str.startswith("/"):
        raise ValueError(f"{label} must be a non-empty absolute path")
    stripped = path_str.rstrip("/")
    if not stripped:
        raise ValueError(f"{label} must not be root directory (/)")
    if not allow_trailing_slash and path_str.endswith("/"):
        raise ValueError(f"{label} must not end with a directory separator")
    try:
        real_check = os.path.realpath(path_str)
    except OSError as exc:
        raise ValueError(f"{label} could not be resolved: {exc}") from exc
    if real_check == "/":
        raise ValueError(f"{label} must not be root directory (/)")
    if not allow_trailing_slash:
        parent, base = os.path.split(path_str)
        if not parent or base in ("", ".", ".."):
            raise ValueError(f"{label} must reference an executable file path")
        return path_str
    return stripped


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


def _split_command_tokens(cmd: str):
    """Tokenize a POSIX shell command, keeping shell punctuation separate when unquoted."""
    if "\n" in cmd or "\r" in cmd or "\x00" in cmd:
        return None
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    for tok in tokens:
        if tok in SHELL_OPERATORS:
            return None
    return tokens


def _is_installer_hook_command(
    command: str,
    *,
    expected_event: str,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
) -> bool:
    """Return True iff command matches the exact hook command generated for this installation."""
    if not isinstance(command, str) or not command.strip():
        return False

    tokens = _split_command_tokens(command)
    if not tokens or len(tokens) != 11:
        return False

    env_tok = tokens[0]
    if not ENV_ASSIGN_RE.match(env_tok) or not env_tok.startswith("PYTHONPATH="):
        return False
    actual_pypath = env_tok[len("PYTHONPATH=") :]
    expected_src_dir = os.path.join(expected_ac_root, "src")
    if not _paths_match(actual_pypath, expected_src_dir):
        return False

    exe = tokens[1]
    if not exe or exe.startswith("-") or not os.path.isabs(exe):
        return False
    exe_base = os.path.basename(exe)
    if not exe_base or exe_base.lower() in NON_PYTHON_EXECUTABLES:
        return False
    if not _exec_paths_match(exe, expected_ac_python):
        return False

    if tokens[2:7] != ["-B", "-m", "agent_context.cli", "hook", expected_event]:
        return False
    if tokens[7] != "--config-dir" or tokens[9] != "--local-config":
        return False
    if not _paths_match(tokens[8], expected_config_dir):
        return False
    if not _paths_match(tokens[10], expected_local_config):
        return False

    return True


def is_installer_hook_item(
    item,
    expected_event: str,
    *,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
) -> bool:
    """Return True iff item is an installer-managed agent-context command hook for this installation."""
    if not isinstance(item, dict):
        return False
    if set(item.keys()) != {"type", "command"}:
        return False
    if item.get("type") != "command":
        return False
    cmd = item.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    return _is_installer_hook_command(
        cmd,
        expected_event=expected_event,
        expected_ac_python=expected_ac_python,
        expected_config_dir=expected_config_dir,
        expected_local_config=expected_local_config,
        expected_ac_root=expected_ac_root,
    )


def _entry_matches_spec(entry, expected_matcher) -> bool:
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("hooks"), list):
        return False
    if expected_matcher is None:
        return "matcher" not in entry or entry["matcher"] is None
    return entry.get("matcher") == expected_matcher


def remove_installer_hooks(
    data: dict,
    *,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
):
    """Return (updated_data, changed) with only installer-added agent-context hooks for this installation removed."""
    norm_ac_python = _validate_expected_path(
        "--ac-python", expected_ac_python, allow_trailing_slash=False
    )
    norm_config_dir = _validate_expected_path("--config-dir", expected_config_dir)
    norm_local_config = _validate_expected_path("--local-config", expected_local_config)
    norm_ac_root = _validate_expected_path("--ac-root", expected_ac_root)

    if "hooks" not in data:
        return data, False

    hooks = data["hooks"]
    new_hooks = dict(hooks)
    changed = False

    for event_key, expected_matcher, expected_event in TARGET_EVENT_SPECS:
        if event_key not in hooks:
            continue
        entries = hooks[event_key]
        new_entries = []
        event_changed = False

        for entry in entries:
            if not _entry_matches_spec(entry, expected_matcher):
                new_entries.append(entry)
                continue

            inner = entry["hooks"]
            kept = [
                item
                for item in inner
                if not is_installer_hook_item(
                    item,
                    expected_event,
                    expected_ac_python=norm_ac_python,
                    expected_config_dir=norm_config_dir,
                    expected_local_config=norm_local_config,
                    expected_ac_root=norm_ac_root,
                )
            ]
            if len(kept) < len(inner):
                event_changed = True
                changed = True
                if kept:
                    new_entry = dict(entry)
                    new_entry["hooks"] = kept
                    new_entries.append(new_entry)
                # Else: entry became empty due to our removal -> drop wrapper entry.
            else:
                # Untouched entry (including any pre-existing empty entry): keep as-is.
                new_entries.append(entry)

        if event_changed:
            if new_entries:
                new_hooks[event_key] = new_entries
            else:
                del new_hooks[event_key]

    if not changed:
        return data, False

    updated_data = dict(data)
    if new_hooks:
        updated_data["hooks"] = new_hooks
    else:
        del updated_data["hooks"]
    return updated_data, True


def _verify_removed_payload(
    original_data: dict,
    verified_data: dict,
    real_path: str,
    *,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
) -> None:
    for key, val in original_data.items():
        if key == "hooks":
            continue
        if key not in verified_data or verified_data[key] != val:
            raise HooksParseError(
                f"settings update for '{real_path}' unexpectedly altered top-level key '{key}'"
            )
    for key in verified_data:
        if key != "hooks" and key not in original_data:
            raise HooksParseError(
                f"settings update for '{real_path}' introduced unexpected top-level key '{key}'"
            )

    target_keys = frozenset(spec[0] for spec in TARGET_EVENT_SPECS)
    orig_hooks = original_data.get("hooks", {})
    new_hooks = verified_data.get("hooks", {})
    for key, val in orig_hooks.items():
        if key in target_keys:
            continue
        if key not in new_hooks or new_hooks[key] != val:
            raise HooksParseError(
                f"settings update for '{real_path}' unexpectedly altered hooks.{key}"
            )
    for key in new_hooks:
        if key not in target_keys and key not in orig_hooks:
            raise HooksParseError(
                f"settings update for '{real_path}' introduced unexpected hooks.{key}"
            )

    for event_key, expected_matcher, expected_event in TARGET_EVENT_SPECS:
        for entry in new_hooks.get(event_key, []):
            if not _entry_matches_spec(entry, expected_matcher):
                continue
            for item in entry["hooks"]:
                if is_installer_hook_item(
                    item,
                    expected_event,
                    expected_ac_python=expected_ac_python,
                    expected_config_dir=expected_config_dir,
                    expected_local_config=expected_local_config,
                    expected_ac_root=expected_ac_root,
                ):
                    raise HooksParseError(
                        f"generated JSON for '{real_path}' still contains installer hook in hooks.{event_key}"
                    )


def _serialize_and_verify(
    updated_data: dict,
    original_data: dict,
    real_path: str,
    *,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
) -> str:
    try:
        text = _dumps_strict_json(updated_data, indent=2) + "\n"
        text.encode("utf-8")
    except HooksParseError:
        raise
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise HooksParseError(f"failed to serialize JSON for '{real_path}': {exc}") from exc

    verified = _parse_strict_settings_json(text, real_path)
    _verify_removed_payload(
        original_data,
        verified,
        real_path,
        expected_ac_python=expected_ac_python,
        expected_config_dir=expected_config_dir,
        expected_local_config=expected_local_config,
        expected_ac_root=expected_ac_root,
    )
    return text


def create_backup_file(real_path: str) -> str:
    parent_dir = os.path.dirname(real_path) or "."
    epoch = int(time.time())
    base = f"{real_path}.bak.{epoch}"
    cand = base
    n = 1
    while os.path.exists(cand) or os.path.islink(cand):
        cand = f"{base}.{n}"
        n += 1

    with open(real_path, "rb") as src:
        fd, tmp_bak = tempfile.mkstemp(
            prefix=".ac-hooks-bak.",
            suffix=".tmp",
            dir=parent_dir,
        )
        try:
            try:
                dst = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            shutil.copystat(real_path, tmp_bak)
            os.replace(tmp_bak, cand)
        except BaseException:
            try:
                os.unlink(tmp_bak)
            except OSError:
                pass
            raise
    return cand


def _commit_text_with_optional_backup(real_path: str, content: str, backup: bool) -> None:
    parent_dir = os.path.dirname(real_path) or "."
    st = os.stat(real_path)
    existing_mode = stat.S_IMODE(st.st_mode)

    tmp_path = None
    bak_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=".ac-hooks-cfg.",
            suffix=".tmp",
            dir=parent_dir,
        )
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, existing_mode)

        if backup:
            bak_path = create_backup_file(real_path)

        os.replace(tmp_path, real_path)
        tmp_path = None
    except BaseException:
        if bak_path is not None:
            try:
                os.unlink(bak_path)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def resolve_settings_path(settings_path: str):
    """Validate and resolve settings_path; return (real_path, exists)."""
    if not settings_path or settings_path.strip() == "":
        raise HooksParseError("settings path must be non-empty")
    if "\x00" in settings_path:
        raise HooksParseError("NUL byte is not allowed in settings path")

    try:
        lstat_res = os.lstat(settings_path)
    except FileNotFoundError:
        return os.path.realpath(settings_path), False
    except OSError as exc:
        raise HooksParseError(f"cannot inspect settings path '{settings_path}': {exc}") from exc

    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            st = os.stat(settings_path)
        except FileNotFoundError:
            real_path = os.path.realpath(settings_path)
            if os.path.isdir(real_path):
                raise HooksParseError(
                    f"settings path '{settings_path}' resolves to a directory '{real_path}'"
                )
            return real_path, False
        except OSError as exc:
            raise HooksParseError(f"cannot resolve settings symlink '{settings_path}': {exc}") from exc
        real_path = os.path.realpath(settings_path)
        if stat.S_ISDIR(st.st_mode) or os.path.isdir(real_path):
            raise HooksParseError(f"settings path '{settings_path}' resolves to a directory '{real_path}'")
        return real_path, True

    if stat.S_ISDIR(lstat_res.st_mode):
        raise HooksParseError(f"settings path '{settings_path}' is a directory")

    real_path = os.path.realpath(settings_path)
    if os.path.isdir(real_path):
        raise HooksParseError(f"settings path '{real_path}' is a directory")
    return real_path, True


def read_settings_text(real_path: str) -> str:
    try:
        st = os.stat(real_path)
    except OSError as exc:
        raise HooksParseError(f"cannot stat settings file '{real_path}': {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise HooksParseError(f"settings path '{real_path}' is not a regular file")
    try:
        with open(real_path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError as exc:
        raise HooksParseError(f"cannot decode settings file '{real_path}' as UTF-8: {exc}") from exc
    except OSError as exc:
        raise HooksParseError(f"cannot read settings file '{real_path}': {exc}") from exc


def handle_settings(
    settings_path: str,
    *,
    expected_ac_python: str,
    expected_config_dir: str,
    expected_local_config: str,
    expected_ac_root: str,
    check: bool,
    dry_run: bool,
    backup: bool,
) -> str:
    norm_ac_python = _validate_expected_path(
        "--ac-python", expected_ac_python, allow_trailing_slash=False
    )
    norm_config_dir = _validate_expected_path("--config-dir", expected_config_dir)
    norm_local_config = _validate_expected_path("--local-config", expected_local_config)
    norm_ac_root = _validate_expected_path("--ac-root", expected_ac_root)

    real_path, exists = resolve_settings_path(settings_path)
    if not exists:
        return "absent"

    raw = read_settings_text(real_path)
    data = _parse_strict_settings_json(raw, real_path)
    updated_data, changed = remove_installer_hooks(
        data,
        expected_ac_python=norm_ac_python,
        expected_config_dir=norm_config_dir,
        expected_local_config=norm_local_config,
        expected_ac_root=norm_ac_root,
    )
    if not changed:
        return "unchanged"

    new_text = _serialize_and_verify(
        updated_data,
        data,
        real_path,
        expected_ac_python=norm_ac_python,
        expected_config_dir=norm_config_dir,
        expected_local_config=norm_local_config,
        expected_ac_root=norm_ac_root,
    )
    if check or dry_run:
        return "would-remove"

    _commit_text_with_optional_backup(real_path, new_text, backup=backup)
    return "removed"


def _usage() -> str:
    return (
        "Usage: ac_hooks_remove.py --settings <PATH> "
        "--ac-python <PATH> --ac-root <PATH> --config-dir <PATH> --local-config <PATH> "
        "[--check | --apply] [--dry-run] [--backup]\n"
    )


def parse_args(argv: list):
    opts = {
        "settings": None,
        "ac_python": None,
        "ac_root": None,
        "config_dir": None,
        "local_config": None,
        "check": False,
        "apply": False,
        "dry_run": False,
        "backup": False,
    }
    value_flags = {
        "--settings": "settings",
        "--ac-python": "ac_python",
        "--ac-root": "ac_root",
        "--config-dir": "config_dir",
        "--local-config": "local_config",
    }
    bool_flags = {
        "--check": "check",
        "--apply": "apply",
        "--dry-run": "dry_run",
        "--backup": "backup",
    }

    i = 1
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok in bool_flags:
            opts[bool_flags[tok]] = True
            i += 1
        elif tok in value_flags:
            if i + 1 >= n:
                sys.stderr.write(f"Error: option '{tok}' requires an argument\n")
                return None
            opts[value_flags[tok]] = argv[i + 1]
            i += 2
        elif tok in ("-h", "--help"):
            sys.stdout.write(_usage())
            return "HELP"
        elif "=" in tok:
            flag, val = tok.split("=", 1)
            if flag in value_flags:
                opts[value_flags[flag]] = val
                i += 1
            elif flag in bool_flags or flag == "--help":
                sys.stderr.write(f"Error: option '{flag}' does not accept a value\n")
                return None
            else:
                sys.stderr.write(f"Error: unknown option '{flag}'\n")
                return None
        else:
            sys.stderr.write(f"Error: unexpected argument '{tok}'\n")
            return None

    if opts["check"] and opts["apply"]:
        sys.stderr.write("Error: modes are mutually exclusive: --check, --apply\n")
        return None
    missing = [flag for flag, key in value_flags.items() if opts[key] is None]
    if missing:
        sys.stderr.write(f"Error: missing required option(s): {', '.join(missing)}\n")
        return None

    for flag, key, allow_slash in (
        ("--ac-python", "ac_python", False),
        ("--ac-root", "ac_root", True),
        ("--config-dir", "config_dir", True),
        ("--local-config", "local_config", True),
    ):
        try:
            opts[key] = _validate_expected_path(
                flag, opts[key], allow_trailing_slash=allow_slash
            )
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return None
    return opts


def main(argv: list) -> int:
    opts = parse_args(argv)
    if opts == "HELP":
        return EXIT_OK
    if opts is None:
        sys.stderr.write(_usage())
        return EXIT_USAGE

    try:
        status = handle_settings(
            opts["settings"],
            expected_ac_python=opts["ac_python"],
            expected_config_dir=opts["config_dir"],
            expected_local_config=opts["local_config"],
            expected_ac_root=opts["ac_root"],
            check=opts["check"],
            dry_run=opts["dry_run"],
            backup=opts["backup"],
        )
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return EXIT_USAGE
    except HooksParseError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return EXIT_PREFLIGHT
    except OSError as exc:
        sys.stderr.write(f"Error: I/O failure on '{opts['settings']}': {exc}\n")
        return EXIT_ERROR

    sys.stdout.write(f"{status}\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv))
