#!/usr/bin/env python3
"""Safe idempotent agent-context MCP server configuration helper for JSON and TOML files.

Compatible with Python 3.9+ stdlib (`python3 -B -I`).
"""

import datetime
import json
import math
import os
import posixpath
import re
import shutil
import stat
import sys
import tempfile
import time

try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:
    tomllib = None

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PREFLIGHT = 3
EXIT_CONFLICT = 4

DEFAULT_SERVER_NAME = "agent-context"

SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$", re.ASCII)
BARE_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$", re.ASCII)
WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[/\\].*", re.ASCII)
SYSTEM_PYTHON_RE = re.compile(r"^/(?:usr/)?bin/python[^/]*$", re.ASCII)
HEX_4_RE = re.compile(r"^[0-9A-Fa-f]{4}$", re.ASCII)
HEX_8_RE = re.compile(r"^[0-9A-Fa-f]{8}$", re.ASCII)
INT_DEC_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$", re.ASCII)
INT_BASE_RE = re.compile(
    r"^0(?:x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*|o[0-7](?:_?[0-7])*|b[01](?:_?[01])*)$",
    re.ASCII,
)
FLOAT_RE = re.compile(
    r"^[+-]?(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)$",
    re.ASCII,
)
LOCAL_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)
JSON_NUMBER_RE = re.compile(
    r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$",
    re.ASCII,
)
DATE_OR_TIME_RE = re.compile(
    r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})?)?|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?)$",
    re.ASCII,
)
DATETIME_PARTS_RE = re.compile(
    r"^(?:"
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"(?:[Tt ](?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})(?:\.(?P<frac>[0-9]+))?"
    r"(?P<tz>[Zz]|(?P<tz_sign>[+-])(?P<tz_hour>[0-9]{2}):(?P<tz_min>[0-9]{2}))?)?"
    r"|"
    r"(?P<lhour>[0-9]{2}):(?P<lminute>[0-9]{2}):(?P<lsecond>[0-9]{2})(?:\.(?P<lfrac>[0-9]+))?"
    r")$",
    re.ASCII,
)

FORBIDDEN_KEYWORDS = (
    "--trust-process-cwd-for",
    "rebuild",
    "reconcile",
    "index",
    "worker",
)


class ConfigParseError(Exception):
    """Raised when an existing config file cannot be safely parsed."""


class ConfigConflictError(Exception):
    """Raised when an existing server entry differs from expected configuration."""


def _validate_toml_datetime(token: str, line_num: int) -> None:
    """Validate TOML date/time/datetime component ranges using datetime."""
    m = DATETIME_PARTS_RE.fullmatch(token)
    if not m:
        raise ConfigParseError(f"invalid date/time '{token}' at line {line_num}")
    try:
        if m.group("year") is not None:
            d = datetime.date(int(m.group("year")), int(m.group("month")), int(m.group("day")))
            if m.group("hour") is not None:
                hour = int(m.group("hour"))
                minute = int(m.group("minute"))
                second = int(m.group("second"))
                if not (0 <= second <= 59):
                    raise ValueError("second must be in 0..59")
                frac = m.group("frac") or ""
                micro = int((frac + "000000")[:6])
                tz_str = m.group("tz")
                tzinfo = None
                if tz_str is not None:
                    if tz_str in ("Z", "z"):
                        tzinfo = datetime.timezone.utc
                    else:
                        tz_hour = int(m.group("tz_hour"))
                        tz_min = int(m.group("tz_min"))
                        if not (0 <= tz_hour <= 23 and 0 <= tz_min <= 59):
                            raise ValueError("timezone offset out of range")
                        delta = datetime.timedelta(hours=tz_hour, minutes=tz_min)
                        if m.group("tz_sign") == "-":
                            delta = -delta
                        tzinfo = datetime.timezone(delta)
                datetime.datetime(
                    d.year,
                    d.month,
                    d.day,
                    hour,
                    minute,
                    second,
                    micro,
                    tzinfo=tzinfo,
                )
        else:
            hour = int(m.group("lhour"))
            minute = int(m.group("lminute"))
            second = int(m.group("lsecond"))
            if not (0 <= second <= 59):
                raise ValueError("second must be in 0..59")
            frac = m.group("lfrac") or ""
            micro = int((frac + "000000")[:6])
            datetime.time(hour, minute, second, micro)
    except ValueError as exc:
        raise ConfigParseError(f"invalid date/time '{token}' at line {line_num}: {exc}") from exc


def _has_disallowed_chars(val: str) -> bool:
    if any(ch in val for ch in ('"', "\\", "'", "$", "`")):
        return True
    for ch in val:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            return True
    return False


def _is_abs_path(val: str) -> bool:
    return os.path.isabs(val) or val.startswith("/") or bool(WIN_ABS_PATH_RE.fullmatch(val))


def _strip_trailing_slash(val: str) -> str:
    while len(val) > 1 and val.endswith("/"):
        val = val[:-1]
    return val


def _norm_lexical_path(val: str) -> str:
    """Normalize a path lexically (normpath + strip trailing slash) without resolving symlinks."""
    stripped = _strip_trailing_slash(val)
    if stripped.startswith("/"):
        norm = os.path.normpath(stripped)
        if norm.startswith("//") and not norm.startswith("///"):
            norm = "/" + norm.lstrip("/")
        return _strip_trailing_slash(norm)
    return stripped


def _norm_general_path(val: str) -> str:
    """Normalize a non-interpreter path using realpath + trailing slash removal."""
    lexical = _norm_lexical_path(val)
    if lexical.startswith("/"):
        try:
            return _strip_trailing_slash(os.path.realpath(lexical))
        except OSError:
            return lexical
    return lexical


def _entries_equivalent(existing, expected: dict) -> bool:
    """Compare MCP server entries per docs/link-contract.md Section 6.1.

    - command (ac_python): lexical normpath ONLY (never realpath, to preserve venv identity).
    - --config-dir, --local-config, env.PYTHONPATH: realpath + trailing slash normalization.
    - All other fields, keys, and arg positions: exact equality.
    """
    if not isinstance(existing, dict) or not isinstance(expected, dict):
        return False
    if set(existing.keys()) != set(expected.keys()):
        return False

    ex_cmd = existing.get("command")
    exp_cmd = expected.get("command")
    if not isinstance(ex_cmd, str) or not isinstance(exp_cmd, str):
        return False
    if _norm_lexical_path(ex_cmd) != _norm_lexical_path(exp_cmd):
        return False

    ex_args = existing.get("args")
    exp_args = expected.get("args")
    if not isinstance(ex_args, list) or not isinstance(exp_args, list):
        return False
    if len(ex_args) != len(exp_args):
        return False
    for idx, (ex_tok, exp_tok) in enumerate(zip(ex_args, exp_args)):
        if not isinstance(ex_tok, str) or not isinstance(exp_tok, str):
            return False
        if idx > 0 and exp_args[idx - 1] in ("--config-dir", "--local-config"):
            if _norm_general_path(ex_tok) != _norm_general_path(exp_tok):
                return False
        elif ex_tok != exp_tok:
            return False

    ex_env = existing.get("env")
    exp_env = expected.get("env")
    if not isinstance(ex_env, dict) or not isinstance(exp_env, dict):
        return False
    if set(ex_env.keys()) != set(exp_env.keys()):
        return False
    for key, exp_val in exp_env.items():
        ex_val = ex_env[key]
        if not isinstance(ex_val, str) or not isinstance(exp_val, str):
            return False
        if key == "PYTHONPATH":
            if _norm_general_path(ex_val) != _norm_general_path(exp_val):
                return False
        elif ex_val != exp_val:
            return False

    for key in expected:
        if key not in ("command", "args", "env"):
            if existing[key] != expected[key]:
                return False

    return True


def _is_disallowed_system_python(val: str) -> bool:
    stripped = _strip_trailing_slash(val)
    normalized = posixpath.normpath(stripped)
    return bool(SYSTEM_PYTHON_RE.fullmatch(stripped) or SYSTEM_PYTHON_RE.fullmatch(normalized))


def _validate_path_arg(label: str, val: str, allow_trailing_slash: bool = True) -> int:
    if not val or val.strip() == "":
        sys.stderr.write(f"Error: {label} must be non-empty\n")
        return EXIT_PREFLIGHT
    if "\x00" in val:
        sys.stderr.write(f"Error: NUL byte is not allowed in {label}\n")
        return EXIT_PREFLIGHT
    if val.startswith("-"):
        sys.stderr.write(f"Error: {label} must not start with '-'\n")
        return EXIT_PREFLIGHT
    if not _is_abs_path(val):
        sys.stderr.write(f"Error: {label} must be a non-empty absolute path\n")
        return EXIT_PREFLIGHT
    if _has_disallowed_chars(val):
        sys.stderr.write(
            f"Error: {label} contains disallowed character (quote, backslash, $, backtick, or control char)\n"
        )
        return EXIT_PREFLIGHT
    for kw in FORBIDDEN_KEYWORDS:
        if kw in val:
            sys.stderr.write(f"Error: {label} contains forbidden keyword '{kw}'\n")
            return EXIT_PREFLIGHT
    if not allow_trailing_slash and len(val) > 1 and val.endswith(("/", "\\")):
        sys.stderr.write(f"Error: {label} must not end with a directory separator\n")
        return EXIT_PREFLIGHT
    return EXIT_OK


def validate_inputs(
    fmt: str,
    mode: str,
    config_path: str,
    server_name: str,
    ac_python,
    ac_root,
    ac_config_dir,
    ac_local_config,
) -> int:
    if fmt not in ("json", "toml"):
        sys.stderr.write(f"Error: unsupported format '{fmt}' (expected json or toml)\n")
        return EXIT_USAGE

    if not server_name or server_name.startswith("-") or not SERVER_NAME_RE.fullmatch(server_name):
        sys.stderr.write(
            f"Error: invalid server_name '{server_name}' (allowed: [A-Za-z0-9._-]+, cannot start with '-')\n"
        )
        return EXIT_PREFLIGHT
    for kw in FORBIDDEN_KEYWORDS:
        if kw in server_name:
            sys.stderr.write(f"Error: server_name contains forbidden keyword '{kw}'\n")
            return EXIT_PREFLIGHT

    checks = [("config_path", config_path, False)]
    if mode != "remove" or ac_python is not None:
        checks.append(("ac_python", ac_python, False))
    if mode != "remove" or ac_root is not None:
        checks.append(("ac_root", ac_root, True))
    if ac_config_dir is not None:
        checks.append(("ac_config_dir", ac_config_dir, True))
    if mode != "remove" or ac_local_config is not None:
        checks.append(("ac_local_config", ac_local_config, False))

    for label, path_val, allow_slash in checks:
        rc = _validate_path_arg(label, path_val, allow_trailing_slash=allow_slash)
        if rc != EXIT_OK:
            return rc

    if ac_python is not None and _is_disallowed_system_python(ac_python):
        sys.stderr.write(
            f"Error: ac_python must not point to system Python ('{ac_python}')\n"
        )
        return EXIT_PREFLIGHT

    return EXIT_OK


def build_expected_entry(
    ac_python: str,
    ac_root: str,
    ac_config_dir,
    ac_local_config: str,
) -> dict:
    if not isinstance(ac_local_config, str) or not ac_local_config.strip():
        raise ValueError("ac_local_config must be a non-empty absolute path")
    if not _is_abs_path(ac_local_config):
        raise ValueError("ac_local_config must be a non-empty absolute path")

    # Lexical normpath only for ac_python (never realpath, to keep venv symlinks distinct).
    python_norm = _norm_lexical_path(ac_python)
    root_norm = _norm_lexical_path(ac_root)
    if ac_config_dir is not None:
        config_dir = _norm_lexical_path(ac_config_dir)
    else:
        config_dir = "/config" if root_norm == "/" else f"{root_norm}/config"
    local_config_norm = _norm_lexical_path(ac_local_config)
    pythonpath = "/src" if root_norm == "/" else f"{root_norm}/src"

    args = [
        "-B",
        "-m",
        "agent_context.cli",
        "mcp",
        "--config-dir",
        config_dir,
        "--local-config",
        local_config_norm,
    ]

    for token in [python_norm, *args, pythonpath]:
        for kw in FORBIDDEN_KEYWORDS:
            if kw in str(token):
                raise ValueError(f"forbidden keyword '{kw}' is not allowed in MCP entry")

    return {
        "command": python_norm,
        "args": args,
        "env": {"PYTHONPATH": pythonpath},
    }


def resolve_target_path(config_path: str) -> str:
    if os.path.islink(config_path):
        try:
            os.stat(config_path)
        except FileNotFoundError:
            pass
    real_path = os.path.realpath(config_path)

    if os.path.isdir(real_path):
        raise ConfigParseError(f"config path '{real_path}' is a directory")
    return real_path


def read_target_text(real_path: str):
    if not os.path.exists(real_path):
        return None
    try:
        with open(real_path, "r", encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError as exc:
        raise ConfigParseError(f"cannot decode config file '{real_path}' as UTF-8: {exc}") from exc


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
            prefix=".ac-mcp-bak.",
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
    parent_dir = os.path.dirname(real_path)
    created_dirs = []
    if parent_dir and not os.path.exists(parent_dir):
        cur = parent_dir
        while cur and not os.path.exists(cur):
            created_dirs.append(cur)
            nxt = os.path.dirname(cur)
            if nxt == cur:
                break
            cur = nxt

    existing_mode = None
    try:
        st = os.stat(real_path)
        existing_mode = stat.S_IMODE(st.st_mode)
    except FileNotFoundError:
        existing_mode = None

    tmp_path = None
    bak_path = None
    try:
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(
            prefix=".ac-mcp-cfg.",
            suffix=".tmp",
            dir=parent_dir or ".",
        )
        try:
            f = os.fdopen(fd, "w", encoding="utf-8", newline="")
        except BaseException:
            os.close(fd)
            raise
        with f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, existing_mode if existing_mode is not None else 0o600)

        if backup and os.path.exists(real_path):
            bak_path = create_backup_file(real_path)

        os.replace(tmp_path, real_path)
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
        for d in created_dirs:
            try:
                os.rmdir(d)
            except OSError:
                pass
        raise


def atomic_write_text(real_path: str, content: str) -> None:
    _commit_text_with_optional_backup(real_path, content, backup=False)


class _JsonRawNumber:
    """Immutable wrapper preserving an exact RFC 8259 JSON numeric literal."""

    __slots__ = ("raw",)

    def __init__(self, raw: str):
        if not isinstance(raw, str) or not JSON_NUMBER_RE.fullmatch(raw):
            raise ConfigParseError(f"invalid JSON number literal {raw!r}")
        object.__setattr__(self, "raw", raw)

    def __setattr__(self, name, value):
        raise AttributeError("_JsonRawNumber is immutable")

    def __delattr__(self, name):
        raise AttributeError("_JsonRawNumber is immutable")

    def __eq__(self, other) -> bool:
        return isinstance(other, _JsonRawNumber) and self.raw == other.raw

    def __repr__(self) -> str:
        return f"_JsonRawNumber({self.raw!r})"


def _parse_strict_json(raw: str, real_path: str) -> dict:
    def _reject_constant(val: str):
        raise ConfigParseError(
            f"invalid JSON constant '{val}' in '{real_path}' (NaN/Infinity not allowed)"
        )

    def _reject_duplicate_keys(pairs: list) -> dict:
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ConfigParseError(f"duplicate JSON key '{k}' in '{real_path}'")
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
    except ConfigParseError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ConfigParseError(f"invalid JSON in '{real_path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigParseError(f"JSON root in '{real_path}' must be an object")

    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        raise ConfigParseError(f"'mcpServers' in '{real_path}' must be an object")

    return data


def _dumps_strict_json(value, indent: int = 2) -> str:
    """Serialize JSON with exact numeric literal preservation and strict validation."""
    if not isinstance(indent, int) or isinstance(indent, bool) or indent < 0:
        raise ConfigParseError(f"invalid JSON indent: {indent!r}")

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
                raise ConfigParseError(f"failed to serialize JSON integer: {exc}") from exc
        if isinstance(val, float):
            if math.isnan(val) or math.isinf(val):
                raise ConfigParseError(f"non-finite float is not valid JSON: {val!r}")
            try:
                return json.dumps(val, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ConfigParseError(f"failed to serialize JSON float: {exc}") from exc
        if isinstance(val, str):
            return json.dumps(val, ensure_ascii=False, allow_nan=False)
        if isinstance(val, list):
            if not val:
                return "[]"
            obj_id = id(val)
            if obj_id in active_ids:
                raise ConfigParseError("circular reference in JSON array")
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
                raise ConfigParseError("circular reference in JSON object")
            active_ids.add(obj_id)
            try:
                child_indent = " " * (indent * (level + 1))
                close_indent = " " * (indent * level)
                parts = []
                for k, v in val.items():
                    if not isinstance(k, str):
                        raise ConfigParseError(
                            f"JSON object key must be a string, got {type(k).__name__}"
                        )
                    key_json = json.dumps(k, ensure_ascii=False, allow_nan=False)
                    parts.append(f"{child_indent}{key_json}: {_encode(v, level + 1)}")
                return "{\n" + ",\n".join(parts) + f"\n{close_indent}" + "}"
            finally:
                active_ids.remove(obj_id)
        raise ConfigParseError(
            f"unsupported value type for JSON serialization: {type(val).__name__}"
        )

    try:
        return _encode(value, 0)
    except ConfigParseError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise ConfigParseError(f"failed to serialize JSON: {exc}") from exc


def _verify_other_json_entries_preserved(
    original_data: dict,
    new_data: dict,
    server_name: str,
) -> None:
    for key, val in original_data.items():
        if key == "mcpServers":
            continue
        if key not in new_data or new_data[key] != val:
            raise ConfigParseError(f"JSON update unexpectedly altered top-level key '{key}'")
    for key in new_data:
        if key != "mcpServers" and key not in original_data:
            raise ConfigParseError(f"JSON update introduced unexpected top-level key '{key}'")

    orig_servers = original_data.get("mcpServers")
    new_servers = new_data.get("mcpServers")
    if isinstance(orig_servers, dict):
        other_orig = {k: v for k, v in orig_servers.items() if k != server_name}
        if other_orig:
            if not isinstance(new_servers, dict):
                raise ConfigParseError("JSON update unexpectedly dropped other mcpServers entries")
            other_new = {k: v for k, v in new_servers.items() if k != server_name}
            if other_orig != other_new:
                raise ConfigParseError("JSON update unexpectedly altered other mcpServers entries")


def _serialize_and_verify_json(
    payload: dict,
    real_path: str,
    original_data=None,
    server_name=None,
    expected_entry=None,
    removed: bool = False,
) -> str:
    try:
        text = _dumps_strict_json(payload, indent=2) + "\n"
        text.encode("utf-8")
    except ConfigParseError:
        raise
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ConfigParseError(f"failed to serialize JSON for '{real_path}': {exc}") from exc

    verified = _parse_strict_json(text, real_path)
    if server_name is not None:
        verified_servers = verified.get("mcpServers")
        if removed:
            if isinstance(verified_servers, dict) and server_name in verified_servers:
                raise ConfigParseError(f"generated JSON still contains mcpServers.{server_name}")
        elif expected_entry is not None:
            if not isinstance(verified_servers, dict) or verified_servers.get(server_name) != expected_entry:
                raise ConfigParseError("generated JSON did not produce expected mcpServers entry")
    if original_data is not None and server_name is not None:
        _verify_other_json_entries_preserved(original_data, verified, server_name)
    return text


def handle_json(
    real_path: str,
    server_name: str,
    expected_entry: dict,
    check: bool,
    dry_run: bool,
    backup: bool,
) -> str:
    raw = read_target_text(real_path)
    if raw is None or raw.strip(" \t\r\n") == "":
        payload = {"mcpServers": {server_name: expected_entry}}
        new_text = _serialize_and_verify_json(
            payload,
            real_path,
            server_name=server_name,
            expected_entry=expected_entry,
        )
        if check:
            return "config-absent"
        if not dry_run:
            _commit_text_with_optional_backup(real_path, new_text, backup=backup)
        return "created"

    data = _parse_strict_json(raw, real_path)

    mcp_servers = data.get("mcpServers")
    has_conflict = isinstance(mcp_servers, dict) and server_name in mcp_servers
    if has_conflict and _entries_equivalent(mcp_servers[server_name], expected_entry):
        return "unchanged"

    updated_data = dict(data)
    updated_servers = dict(mcp_servers) if isinstance(mcp_servers, dict) else {}
    updated_servers[server_name] = expected_entry
    updated_data["mcpServers"] = updated_servers
    new_text = _serialize_and_verify_json(
        updated_data,
        real_path,
        original_data=data,
        server_name=server_name,
        expected_entry=expected_entry,
    )

    if has_conflict:
        if check:
            return "conflict"
        if not backup:
            raise ConfigConflictError(
                f"existing '{server_name}' entry in '{real_path}' differs from expected configuration"
            )

    if check:
        return "missing"

    if not dry_run:
        _commit_text_with_optional_backup(real_path, new_text, backup=backup)
    return "updated"


def handle_json_remove(
    real_path: str,
    server_name: str,
    dry_run: bool,
    backup: bool,
) -> str:
    raw = read_target_text(real_path)
    if raw is None or raw.strip(" \t\r\n") == "":
        return "absent"

    data = _parse_strict_json(raw, real_path)

    mcp_servers = data.get("mcpServers")
    if not isinstance(mcp_servers, dict) or server_name not in mcp_servers:
        return "absent"

    updated_data = dict(data)
    updated_servers = dict(mcp_servers)
    del updated_servers[server_name]
    updated_data["mcpServers"] = updated_servers
    new_text = _serialize_and_verify_json(
        updated_data,
        real_path,
        original_data=data,
        server_name=server_name,
        removed=True,
    )

    if not dry_run:
        _commit_text_with_optional_backup(real_path, new_text, backup=backup)
    return "removed"


class _TomlSection:
    def __init__(self, kind: str, path: tuple, header_line: int, header_end_line: int):
        self.kind = kind  # "table" or "array_table"
        self.path = path
        self.header_line = header_line
        self.last_content_end_line = header_end_line
        self.end_line = None


class _TomlKVStatement:
    def __init__(self, path: tuple, start_line: int, end_line: int):
        self.path = path
        self.start_line = start_line
        self.end_line = end_line


class _InlineTableEntry:
    def __init__(self, key_path: tuple, start_pos: int, val_start_pos: int, val_end_pos: int, comma_pos):
        self.key_path = key_path
        self.start_pos = start_pos
        self.val_start_pos = val_start_pos
        self.val_end_pos = val_end_pos
        self.comma_pos = comma_pos


class _InlineTableSpan:
    def __init__(self, path: tuple, open_pos: int, close_pos: int, entries: list):
        self.path = path
        self.open_pos = open_pos
        self.close_pos = close_pos
        self.entries = entries


def _split_lf_lines(text: str) -> list:
    """Split text strictly on LF ('\\n'), preserving line endings (ignores U+2028/U+2029)."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        return [p + "\n" for p in parts[:-1]]
    return [p + "\n" for p in parts[:-1]] + [parts[-1]]


class _TomlParser:
    """Minimal strict TOML 1.0 scanner/parser with line-span tracking."""

    def __init__(self, text: str):
        self.text = text
        self.n = len(text)
        self.pos = 0
        self.line = 0
        self.sections = []
        self.kv_statements = []
        self.root = {}
        self._explicit_tables = set()
        self._dotted_tables = set()
        self._array_tables = set()
        self._sealed_inline = set()
        self.mcp_servers_inline = None

    def _eof(self) -> bool:
        return self.pos >= self.n

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        if idx >= self.n:
            return ""
        return self.text[idx]

    def _advance(self, count: int = 1) -> str:
        out = self.text[self.pos : self.pos + count]
        self.line += out.count("\n")
        self.pos += count
        return out

    def _skip_hws(self) -> None:
        while self.pos < self.n and self.text[self.pos] in (" ", "\t"):
            self.pos += 1

    def _skip_comment_to_eol(self) -> None:
        if self._peek() == "#":
            while self.pos < self.n and self.text[self.pos] not in ("\r", "\n"):
                ch = self.text[self.pos]
                if (ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F:
                    raise ConfigParseError(f"invalid control char in comment at line {self.line + 1}")
                self.pos += 1

    def _consume_eol_or_eof(self) -> bool:
        if self._eof():
            return True
        if self.text[self.pos : self.pos + 2] == "\r\n":
            self._advance(2)
            return True
        if self.text[self.pos] == "\n":
            self._advance(1)
            return True
        return False

    def _stmt_end_line(self) -> int:
        if self.pos == self.n and (self.n == 0 or self.text.endswith("\n")):
            return self.line
        return self.line + 1 if self._eof() else self.line

    def _skip_ws_nl_comments(self) -> None:
        while not self._eof():
            ch = self._peek()
            if ch in (" ", "\t"):
                self.pos += 1
            elif ch == "#":
                self._skip_comment_to_eol()
            elif ch == "\r":
                if self._peek(1) == "\n":
                    self._advance(2)
                else:
                    raise ConfigParseError(f"bare CR at line {self.line + 1}")
            elif ch == "\n":
                self._advance(1)
            else:
                break

    def _parse_basic_string(self, multiline: bool) -> str:
        start_line = self.line + 1
        quote_len = 3 if multiline else 1
        self._advance(quote_len)
        if multiline:
            if self.text[self.pos : self.pos + 2] == "\r\n":
                self._advance(2)
            elif self._peek() == "\n":
                self._advance(1)

        chars = []
        while not self._eof():
            ch = self._peek()
            if multiline and self.text[self.pos : self.pos + 3] == '"""':
                qcount = 0
                while self._peek(qcount) == '"' and qcount < 5:
                    qcount += 1
                if qcount > 5:
                    raise ConfigParseError(f"too many quotes in multiline string at line {self.line + 1}")
                if qcount == 3:
                    self._advance(3)
                    return "".join(chars)
                if qcount in (4, 5):
                    if self._peek(qcount) == '"':
                        raise ConfigParseError(f"too many quotes in multiline string at line {self.line + 1}")
                    chars.append('"' * (qcount - 3))
                    self._advance(qcount)
                    return "".join(chars)
            if not multiline and ch == '"':
                self._advance(1)
                return "".join(chars)
            if not multiline and ch in ("\r", "\n"):
                raise ConfigParseError(f"unterminated string at line {start_line}")
            if ch == "\\":
                self._advance(1)
                if self._eof():
                    raise ConfigParseError(f"unterminated escape at line {self.line + 1}")
                esc = self._peek()
                if multiline and esc in (" ", "\t", "\r", "\n"):
                    seen_nl = False
                    while not self._eof() and self._peek() in (" ", "\t", "\r", "\n"):
                        if self._peek() == "\r":
                            if self._peek(1) != "\n":
                                raise ConfigParseError(f"bare CR in string at line {self.line + 1}")
                            self._advance(2)
                            seen_nl = True
                        elif self._peek() == "\n":
                            self._advance(1)
                            seen_nl = True
                        else:
                            self._advance(1)
                    if not seen_nl:
                        raise ConfigParseError(f"invalid backslash escape at line {self.line + 1}")
                    continue
                self._advance(1)
                simple = {
                    '"': '"',
                    "\\": "\\",
                    "b": "\b",
                    "f": "\f",
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                }
                if esc in simple:
                    chars.append(simple[esc])
                elif esc == "u":
                    hx = self._advance(4)
                    if not HEX_4_RE.fullmatch(hx):
                        raise ConfigParseError(f"invalid \\u escape at line {self.line + 1}")
                    cp = int(hx, 16)
                    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                        raise ConfigParseError(
                            f"invalid Unicode scalar value '\\u{hx}' at line {self.line + 1}"
                        )
                    chars.append(chr(cp))
                elif esc == "U":
                    hx = self._advance(8)
                    if not HEX_8_RE.fullmatch(hx):
                        raise ConfigParseError(f"invalid \\U escape at line {self.line + 1}")
                    cp = int(hx, 16)
                    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                        raise ConfigParseError(
                            f"invalid Unicode scalar value '\\U{hx}' at line {self.line + 1}"
                        )
                    chars.append(chr(cp))
                else:
                    raise ConfigParseError(f"invalid escape '\\{esc}' at line {self.line + 1}")
                continue

            if ch == "\r":
                if self._peek(1) == "\n":
                    self._advance(2)
                    chars.append("\n")
                    continue
                raise ConfigParseError(f"bare CR in string at line {self.line + 1}")
            if ch == "\n":
                self._advance(1)
                chars.append("\n")
                continue
            code = ord(ch)
            if (code < 0x20 and ch != "\t") or code == 0x7F:
                raise ConfigParseError(f"invalid control char in string at line {self.line + 1}")
            chars.append(self._advance(1))

        raise ConfigParseError(f"unterminated string starting at line {start_line}")

    def _parse_literal_string(self, multiline: bool) -> str:
        start_line = self.line + 1
        quote_len = 3 if multiline else 1
        self._advance(quote_len)
        if multiline:
            if self.text[self.pos : self.pos + 2] == "\r\n":
                self._advance(2)
            elif self._peek() == "\n":
                self._advance(1)

        chars = []
        while not self._eof():
            ch = self._peek()
            if multiline and self.text[self.pos : self.pos + 3] == "'''":
                qcount = 0
                while self._peek(qcount) == "'" and qcount < 5:
                    qcount += 1
                if qcount in (3, 4, 5) and self._peek(qcount) != "'":
                    chars.append("'" * (qcount - 3))
                    self._advance(qcount)
                    return "".join(chars)
                if qcount >= 5 and self._peek(qcount) == "'":
                    raise ConfigParseError(f"too many quotes in multiline literal string at line {self.line + 1}")
            if not multiline and ch == "'":
                self._advance(1)
                return "".join(chars)
            if not multiline and ch in ("\r", "\n"):
                raise ConfigParseError(f"unterminated literal string at line {start_line}")
            if ch == "\r":
                if self._peek(1) == "\n":
                    self._advance(2)
                    chars.append("\n")
                    continue
                raise ConfigParseError(f"bare CR in literal string at line {self.line + 1}")
            if ch == "\n":
                self._advance(1)
                chars.append("\n")
                continue
            code = ord(ch)
            if (code < 0x20 and ch != "\t") or code == 0x7F:
                raise ConfigParseError(f"invalid control char in literal string at line {self.line + 1}")
            chars.append(self._advance(1))

        raise ConfigParseError(f"unterminated literal string starting at line {start_line}")

    def _parse_single_key(self) -> str:
        self._skip_hws()
        ch = self._peek()
        if ch == '"':
            if self.text[self.pos : self.pos + 3] == '"""':
                raise ConfigParseError(f"multiline string cannot be a key at line {self.line + 1}")
            return self._parse_basic_string(multiline=False)
        if ch == "'":
            if self.text[self.pos : self.pos + 3] == "'''":
                raise ConfigParseError(f"multiline string cannot be a key at line {self.line + 1}")
            return self._parse_literal_string(multiline=False)
        start = self.pos
        while self.pos < self.n and self.text[self.pos] in BARE_KEY_CHARS:
            self.pos += 1
        key = self.text[start : self.pos]
        if not key or not BARE_KEY_RE.fullmatch(key):
            raise ConfigParseError(f"expected key at line {self.line + 1}")
        return key

    def _parse_key_path(self) -> tuple:
        parts = [self._parse_single_key()]
        while True:
            self._skip_hws()
            if self._peek() == ".":
                self._advance(1)
                parts.append(self._parse_single_key())
            else:
                break
        return tuple(parts)

    def _parse_scalar(self):
        start = self.pos
        while self.pos < self.n and self.text[self.pos] not in (" ", "\t", "#", ",", "]", "}", "\r", "\n"):
            self.pos += 1
        token = self.text[start : self.pos]
        if not token:
            raise ConfigParseError(f"missing value at line {self.line + 1}")

        if LOCAL_DATE_RE.fullmatch(token):
            save_pos = self.pos
            if self._peek() == " ":
                self.pos += 1
                t_start = self.pos
                while self.pos < self.n and self.text[self.pos] not in (" ", "\t", "#", ",", "]", "}", "\r", "\n"):
                    self.pos += 1
                cand = token + " " + self.text[t_start : self.pos]
                if DATE_OR_TIME_RE.fullmatch(cand):
                    _validate_toml_datetime(cand, self.line + 1)
                    return cand
                self.pos = save_pos

        if token == "true":
            return True
        if token == "false":
            return False
        if token in ("inf", "+inf", "-inf", "nan", "+nan", "-nan"):
            return float(token)
        if INT_DEC_RE.fullmatch(token):
            return int(token.replace("_", ""), 10)
        if INT_BASE_RE.fullmatch(token):
            return int(token.replace("_", ""), 0)
        if FLOAT_RE.fullmatch(token):
            return float(token.replace("_", ""))
        if DATE_OR_TIME_RE.fullmatch(token):
            _validate_toml_datetime(token, self.line + 1)
            return token

        raise ConfigParseError(f"invalid value '{token}' at line {self.line + 1}")

    def _parse_array(self) -> list:
        start_line = self.line + 1
        self._advance(1)
        items = []
        while True:
            self._skip_ws_nl_comments()
            if self._eof():
                raise ConfigParseError(f"unterminated array starting at line {start_line}")
            if self._peek() == "]":
                self._advance(1)
                return items
            items.append(self._parse_value(None))
            self._skip_ws_nl_comments()
            if self._peek() == ",":
                self._advance(1)
                continue
            if self._peek() == "]":
                self._advance(1)
                return items
            raise ConfigParseError(f"expected ',' or ']' in array at line {self.line + 1}")

    def _parse_inline_table(self, inline_path=None, scoped_path=None) -> dict:
        start_line = self.line + 1
        open_pos = self.pos
        self._advance(1)
        tbl = {}
        entries = []
        local_sealed = set()
        self._skip_hws()
        if self._peek() == "}":
            close_pos = self.pos
            self._advance(1)
            if inline_path == ("mcp_servers",):
                self.mcp_servers_inline = _InlineTableSpan(inline_path, open_pos, close_pos, entries)
            return tbl
        while True:
            self._skip_hws()
            if self._eof():
                raise ConfigParseError(f"unterminated inline table starting at line {start_line}")
            if self._peek() == "}":
                raise ConfigParseError(f"trailing comma in inline table at line {self.line + 1}")
            entry_start = self.pos
            key_path = self._parse_key_path()
            self._skip_hws()
            if self._peek() != "=":
                raise ConfigParseError(f"expected '=' in inline table at line {self.line + 1}")
            self._advance(1)
            self._skip_hws()
            val_start = self.pos
            sub_path = (inline_path + key_path) if inline_path is not None else None
            sub_scoped = (
                (scoped_path + tuple((p, None) for p in key_path))
                if scoped_path is not None
                else None
            )
            val = self._parse_value(sub_path, sub_scoped)
            val_end = self.pos
            self._insert_dotted(
                tbl,
                key_path,
                val,
                inline_path,
                local_sealed=local_sealed,
                scoped_base=scoped_path,
            )
            self._skip_hws()
            if self._peek() == ",":
                comma_pos = self.pos
                self._advance(1)
                entries.append(_InlineTableEntry(key_path, entry_start, val_start, val_end, comma_pos))
                continue
            if self._peek() == "}":
                close_pos = self.pos
                self._advance(1)
                entries.append(_InlineTableEntry(key_path, entry_start, val_start, val_end, None))
                if inline_path == ("mcp_servers",):
                    self.mcp_servers_inline = _InlineTableSpan(inline_path, open_pos, close_pos, entries)
                return tbl
            raise ConfigParseError(f"expected ',' or '}}' in inline table at line {self.line + 1}")

    def _parse_value(self, value_path=None, scoped_path=None):
        if self._eof():
            raise ConfigParseError(f"unexpected EOF expecting value at line {self.line + 1}")
        ch = self._peek()
        if ch == '"':
            if self.text[self.pos : self.pos + 3] == '"""':
                return self._parse_basic_string(multiline=True)
            return self._parse_basic_string(multiline=False)
        if ch == "'":
            if self.text[self.pos : self.pos + 3] == "'''":
                return self._parse_literal_string(multiline=True)
            return self._parse_literal_string(multiline=False)
        if ch == "[":
            return self._parse_array()
        if ch == "{":
            return self._parse_inline_table(value_path, scoped_path)
        return self._parse_scalar()

    def _resolve_table_container(self, path: tuple, for_header: bool, is_array_table: bool = False):
        cur = self.root
        scoped = ()
        for i, part in enumerate(path):
            prefix = path[: i + 1]
            list_key = scoped + (part,)
            table_key = scoped + ((part, None),)
            is_last = i == len(path) - 1
            if table_key in self._sealed_inline:
                raise ConfigParseError(f"cannot extend inline table '{'.'.join(prefix)}'")
            if part not in cur:
                if is_last and is_array_table:
                    cur[part] = []
                    self._array_tables.add(list_key)
                else:
                    cur[part] = {}
            node = cur[part]
            if is_last:
                if for_header:
                    if is_array_table:
                        if not isinstance(node, list) or list_key not in self._array_tables:
                            raise ConfigParseError(f"cannot redefine '{'.'.join(path)}' as array of tables")
                        idx = len(node)
                        new_tbl = {}
                        node.append(new_tbl)
                        return new_tbl, scoped + ((part, idx),)
                    if (
                        not isinstance(node, dict)
                        or table_key in self._explicit_tables
                        or table_key in self._dotted_tables
                        or list_key in self._array_tables
                    ):
                        raise ConfigParseError(f"duplicate or conflicting table '{'.'.join(path)}'")
                    self._explicit_tables.add(table_key)
                    return node, table_key
                if isinstance(node, list):
                    if list_key not in self._array_tables or not node:
                        raise ConfigParseError(f"invalid table path '{'.'.join(path)}'")
                    return node[-1], scoped + ((part, len(node) - 1),)
                return node, table_key
            else:
                if isinstance(node, list):
                    if list_key not in self._array_tables or not node:
                        raise ConfigParseError(f"invalid table path '{'.'.join(path)}'")
                    scoped = scoped + ((part, len(node) - 1),)
                    cur = node[-1]
                elif isinstance(node, dict):
                    scoped = table_key
                    cur = node
                else:
                    raise ConfigParseError(f"key '{'.'.join(prefix)}' is not a table")
        return cur, scoped

    def _insert_dotted(
        self,
        target: dict,
        key_path: tuple,
        val,
        base_path,
        local_sealed=None,
        scoped_base=None,
    ) -> None:
        cur = target
        for i, part in enumerate(key_path[:-1]):
            prefix = key_path[: i + 1]
            full = (base_path + prefix) if base_path is not None else prefix
            scoped_prefix = (
                (scoped_base + tuple((p, None) for p in prefix))
                if scoped_base is not None
                else None
            )
            if (scoped_prefix is not None and scoped_prefix in self._sealed_inline) or (
                local_sealed is not None and prefix in local_sealed
            ):
                raise ConfigParseError(f"cannot extend inline table '{'.'.join(full)}'")
            if scoped_prefix is not None and scoped_prefix in self._explicit_tables:
                raise ConfigParseError(f"cannot add keys to explicitly defined table '{'.'.join(full)}'")
            if part not in cur:
                cur[part] = {}
                if scoped_prefix is not None:
                    self._dotted_tables.add(scoped_prefix)
            elif not isinstance(cur[part], dict):
                raise ConfigParseError(f"key '{'.'.join(full)}' is not a table")
            cur = cur[part]
        leaf = key_path[-1]
        full_leaf = (base_path + key_path) if base_path is not None else key_path
        if leaf in cur:
            raise ConfigParseError(f"duplicate key '{'.'.join(full_leaf)}'")
        if isinstance(val, dict):
            if scoped_base is not None:
                self._sealed_inline.add(scoped_base + tuple((p, None) for p in key_path))
            if local_sealed is not None:
                local_sealed.add(key_path)
        cur[leaf] = val

    def parse(self) -> None:
        current_table = self.root
        current_path = ()
        current_scoped = ()
        while not self._eof():
            self._skip_ws_nl_comments()
            if self._eof():
                break
            stmt_line = self.line
            if self._peek() == "[":
                if self.sections and self.sections[-1].end_line is None:
                    self.sections[-1].end_line = stmt_line
                is_array = self.text[self.pos : self.pos + 2] == "[["
                self._advance(2 if is_array else 1)
                path = self._parse_key_path()
                self._skip_hws()
                if is_array:
                    if self.text[self.pos : self.pos + 2] != "]]":
                        raise ConfigParseError(f"expected ']]' at line {stmt_line + 1}")
                    self._advance(2)
                else:
                    if self._peek() != "]":
                        raise ConfigParseError(f"expected ']' at line {stmt_line + 1}")
                    self._advance(1)
                self._skip_hws()
                self._skip_comment_to_eol()
                if not self._consume_eol_or_eof():
                    raise ConfigParseError(f"unexpected trailing characters after table header at line {stmt_line + 1}")
                current_table, current_scoped = self._resolve_table_container(
                    path, for_header=True, is_array_table=is_array
                )
                current_path = path
                sec = _TomlSection(
                    "array_table" if is_array else "table",
                    path,
                    stmt_line,
                    self._stmt_end_line(),
                )
                self.sections.append(sec)
            else:
                key_path = self._parse_key_path()
                self._skip_hws()
                if self._peek() != "=":
                    raise ConfigParseError(f"expected '=' after key at line {stmt_line + 1}")
                self._advance(1)
                self._skip_hws()
                val = self._parse_value(
                    current_path + key_path,
                    current_scoped + tuple((p, None) for p in key_path),
                )
                self._skip_hws()
                self._skip_comment_to_eol()
                if not self._consume_eol_or_eof():
                    raise ConfigParseError(f"unexpected trailing characters after value at line {self.line + 1}")
                self._insert_dotted(
                    current_table,
                    key_path,
                    val,
                    current_path,
                    scoped_base=current_scoped,
                )
                end_line = self._stmt_end_line()
                if self.sections and self.sections[-1].end_line is None:
                    self.sections[-1].last_content_end_line = end_line
                self.kv_statements.append(_TomlKVStatement(current_path + key_path, stmt_line, end_line))

        total_lines = len(_split_lf_lines(self.text))
        if self.sections and self.sections[-1].end_line is None:
            self.sections[-1].end_line = total_lines


def _toml_values_equal(a, b) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return a == b
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(_toml_values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_toml_values_equal(x, y) for x, y in zip(a, b))
    return a == b


def _section_effective_end(lines: list, sec: _TomlSection) -> int:
    """Stop section span before any trailing comment lines belonging to a following section."""
    end = sec.end_line if sec.end_line is not None else len(lines)
    for idx in range(sec.last_content_end_line, min(end, len(lines))):
        if lines[idx].lstrip(" \t").startswith("#"):
            return idx
    return end


def _toml_escape_basic_string(val: str) -> str:
    out = []
    for ch in val:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_format_key(key: str) -> str:
    if BARE_KEY_RE.fullmatch(key):
        return key
    return _toml_escape_basic_string(key)


def _toml_header_for_server(server_name: str, subtable: str = "") -> str:
    key_part = _toml_format_key(server_name)
    if subtable:
        return f"[mcp_servers.{key_part}.{subtable}]"
    return f"[mcp_servers.{key_part}]"


def _format_toml_section(server_name: str, expected_entry: dict, eol: str) -> str:
    header = _toml_header_for_server(server_name)
    env_header = _toml_header_for_server(server_name, "env")
    cmd_q = _toml_escape_basic_string(expected_entry["command"])
    args_q = ", ".join(_toml_escape_basic_string(a) for a in expected_entry["args"])
    pypath_q = _toml_escape_basic_string(expected_entry["env"]["PYTHONPATH"])
    return (
        f"{header}{eol}"
        f"command = {cmd_q}{eol}"
        f"args = [{args_q}]{eol}"
        f"{eol}"
        f"{env_header}{eol}"
        f"PYTHONPATH = {pypath_q}{eol}"
    )


def _format_toml_inline_value(expected_entry: dict) -> str:
    cmd_q = _toml_escape_basic_string(expected_entry["command"])
    args_q = ", ".join(_toml_escape_basic_string(a) for a in expected_entry["args"])
    pypath_q = _toml_escape_basic_string(expected_entry["env"]["PYTHONPATH"])
    return f"{{ command = {cmd_q}, args = [{args_q}], env = {{ PYTHONPATH = {pypath_q} }} }}"


def _format_toml_inline_entry(server_name: str, expected_entry: dict) -> str:
    return f"{_toml_escape_basic_string(server_name)} = {_format_toml_inline_value(expected_entry)}"


def _apply_pos_edits(text: str, edits: list) -> str:
    ordered = sorted(edits, key=lambda e: (e[0], e[1]), reverse=True)
    prev_start = None
    for start, end, repl in ordered:
        if start > end or (prev_start is not None and end > prev_start):
            raise ConfigParseError(f"overlapping text edits in inline table: {(start, end)}")
        text = text[:start] + repl + text[end:]
        prev_start = start
    return text


def _edit_inline_mcp_servers(
    raw: str,
    span: _InlineTableSpan,
    server_name: str,
    expected_entry: dict,
    eol: str,
) -> str:
    entries = span.entries
    matching_indices = [i for i, e in enumerate(entries) if e.key_path[0] == server_name]
    formatted_val = _format_toml_inline_value(expected_entry)
    formatted_entry = _format_toml_inline_entry(server_name, expected_entry)

    if len(matching_indices) == 1 and len(entries[matching_indices[0]].key_path) == 1:
        entry = entries[matching_indices[0]]
        return _apply_pos_edits(raw, [(entry.val_start_pos, entry.val_end_pos, formatted_val)])

    if len(matching_indices) == 0:
        if not entries:
            between = raw[span.open_pos + 1 : span.close_pos]
            if "\n" not in between:
                return _apply_pos_edits(raw, [(span.open_pos + 1, span.close_pos, f" {formatted_entry} ")])
            last_nl = raw.rfind("\n", 0, span.close_pos)
            close_indent = raw[last_nl + 1 : span.close_pos]
            entry_indent = close_indent + "  " if close_indent.strip() == "" else "  "
            return _apply_pos_edits(raw, [(last_nl + 1, last_nl + 1, f"{entry_indent}{formatted_entry}{eol}")])

        last = entries[-1]
        is_multiline_entries = (
            "\n" in raw[span.open_pos : last.start_pos]
            or "\n" in raw[last.val_end_pos : span.close_pos]
        )
        if is_multiline_entries:
            prev_nl = raw.rfind("\n", 0, last.start_pos)
            if prev_nl != -1 and raw[prev_nl + 1 : last.start_pos].strip() == "":
                indent = raw[prev_nl + 1 : last.start_pos]
            else:
                indent = "  "
            anchor = (last.comma_pos + 1) if last.comma_pos is not None else last.val_end_pos
            next_nl = raw.find("\n", anchor, span.close_pos)
            if next_nl != -1:
                edits = [(next_nl + 1, next_nl + 1, f"{indent}{formatted_entry}{eol}")]
                if last.comma_pos is None:
                    edits.append((last.val_end_pos, last.val_end_pos, ","))
                return _apply_pos_edits(raw, edits)
            if last.comma_pos is not None:
                return _apply_pos_edits(raw, [(last.comma_pos + 1, last.comma_pos + 1, f" {formatted_entry}")])
            return _apply_pos_edits(raw, [(last.val_end_pos, span.close_pos, f", {formatted_entry} ")])

        if last.comma_pos is not None:
            return _apply_pos_edits(raw, [(last.val_end_pos, last.val_end_pos, f", {formatted_entry}")])
        return _apply_pos_edits(raw, [(last.val_end_pos, span.close_pos, f", {formatted_entry} ")])

    first_idx = matching_indices[0]
    first_entry = entries[first_idx]
    edits = [(first_entry.start_pos, first_entry.val_end_pos, formatted_entry)]
    remove_set = set(matching_indices[1:])
    surviving_indices = [i for i in range(len(entries)) if i not in remove_set]
    last_surviving_idx = surviving_indices[-1]

    if any(idx > last_surviving_idx for idx in remove_set):
        prev_e = entries[last_surviving_idx]
        if prev_e.comma_pos is not None:
            edits.append((prev_e.comma_pos, prev_e.comma_pos + 1, ""))

    for idx in sorted(remove_set, reverse=True):
        m = entries[idx]
        end_del = (m.comma_pos + 1) if m.comma_pos is not None else m.val_end_pos
        prev_nl = raw.rfind("\n", 0, m.start_pos)
        next_nl = raw.find("\n", end_del, span.close_pos)
        if (
            prev_nl != -1
            and raw[prev_nl + 1 : m.start_pos].strip() == ""
            and next_nl != -1
            and raw[end_del:next_nl].strip() == ""
        ):
            edits.append((prev_nl + 1, next_nl + 1, ""))
        elif idx > last_surviving_idx:
            del_start = m.start_pos
            while del_start > 0 and raw[del_start - 1] in (" ", "\t"):
                del_start -= 1
            edits.append((del_start, end_del, ""))
        else:
            while end_del < span.close_pos and raw[end_del] in (" ", "\t"):
                end_del += 1
            edits.append((m.start_pos, end_del, ""))

    return _apply_pos_edits(raw, edits)


def _remove_inline_mcp_servers(raw: str, span: _InlineTableSpan, server_name: str) -> str:
    entries = span.entries
    remove_set = {i for i, e in enumerate(entries) if e.key_path[0] == server_name}
    if not remove_set:
        return raw

    surviving_indices = [i for i in range(len(entries)) if i not in remove_set]
    if not surviving_indices:
        return _apply_pos_edits(raw, [(span.open_pos + 1, span.close_pos, "")])

    last_surviving_idx = surviving_indices[-1]
    edits = []
    if any(idx > last_surviving_idx for idx in remove_set):
        prev_e = entries[last_surviving_idx]
        if prev_e.comma_pos is not None:
            edits.append((prev_e.comma_pos, prev_e.comma_pos + 1, ""))

    for idx in sorted(remove_set, reverse=True):
        m = entries[idx]
        end_del = (m.comma_pos + 1) if m.comma_pos is not None else m.val_end_pos
        prev_nl = raw.rfind("\n", 0, m.start_pos)
        next_nl = raw.find("\n", end_del, span.close_pos)
        if (
            prev_nl != -1
            and raw[prev_nl + 1 : m.start_pos].strip() == ""
            and next_nl != -1
            and raw[end_del:next_nl].strip() == ""
        ):
            edits.append((prev_nl + 1, next_nl + 1, ""))
        elif idx > last_surviving_idx:
            del_start = m.start_pos
            while del_start > 0 and raw[del_start - 1] in (" ", "\t"):
                del_start -= 1
            edits.append((del_start, end_del, ""))
        else:
            while end_del < span.close_pos and raw[end_del] in (" ", "\t"):
                end_del += 1
            edits.append((m.start_pos, end_del, ""))

    return _apply_pos_edits(raw, edits)


def _validate_toml_with_tomllib(text: str, label: str) -> None:
    if tomllib is not None:
        try:
            tomllib.loads(text)
        except Exception as exc:
            raise ConfigParseError(f"invalid TOML in {label}: {exc}") from exc


def _verify_other_toml_entries_preserved(original_root: dict, new_root: dict, server_name: str) -> None:
    for key, val in original_root.items():
        if key == "mcp_servers":
            continue
        if key not in new_root or not _toml_values_equal(new_root[key], val):
            raise ConfigParseError(f"TOML update unexpectedly altered top-level key '{key}'")
    for key in new_root:
        if key != "mcp_servers" and key not in original_root:
            raise ConfigParseError(f"TOML update introduced unexpected top-level key '{key}'")

    orig_servers = original_root.get("mcp_servers")
    new_servers = new_root.get("mcp_servers")
    if isinstance(orig_servers, dict):
        other_orig = {k: v for k, v in orig_servers.items() if k != server_name}
        if other_orig:
            if not isinstance(new_servers, dict):
                raise ConfigParseError("TOML update unexpectedly dropped other mcp_servers entries")
            other_new = {k: v for k, v in new_servers.items() if k != server_name}
            if not _toml_values_equal(other_orig, other_new):
                raise ConfigParseError("TOML update unexpectedly altered other mcp_servers entries")


def _validate_generated_toml(text: str, server_name: str, expected_entry: dict, original_root=None) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigParseError(f"generated TOML is not valid UTF-8: {exc}") from exc
    _validate_toml_with_tomllib(text, "generated output")
    out_parser = _TomlParser(text)
    out_parser.parse()
    mcp_servers = out_parser.root.get("mcp_servers")
    if not isinstance(mcp_servers, dict) or mcp_servers.get(server_name) != expected_entry:
        raise ConfigParseError("generated TOML did not produce expected mcp_servers entry")
    target_path = ("mcp_servers", server_name)
    env_path = ("mcp_servers", server_name, "env")
    has_unexpected = any(
        len(sec.path) > 2 and sec.path[:2] == target_path and sec.path != env_path
        for sec in out_parser.sections
    )
    if has_unexpected:
        raise ConfigParseError("generated TOML left unexpected subtables")
    if original_root is not None:
        _verify_other_toml_entries_preserved(original_root, out_parser.root, server_name)


def _validate_removed_toml(text: str, server_name: str, original_root: dict) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigParseError(f"generated TOML is not valid UTF-8: {exc}") from exc
    _validate_toml_with_tomllib(text, "generated output")
    out_parser = _TomlParser(text)
    out_parser.parse()
    mcp_servers = out_parser.root.get("mcp_servers")
    if isinstance(mcp_servers, dict) and server_name in mcp_servers:
        raise ConfigParseError(f"generated TOML still contains mcp_servers.{server_name}")
    target_path = ("mcp_servers", server_name)
    if any(sec.path[:2] == target_path for sec in out_parser.sections):
        raise ConfigParseError(f"generated TOML still contains table for mcp_servers.{server_name}")
    _verify_other_toml_entries_preserved(original_root, out_parser.root, server_name)


def _is_blank_toml(raw: str) -> bool:
    """Return True only when raw consists solely of valid TOML ASCII whitespace/newlines."""
    norm = raw.replace("\r\n", "\n")
    return "\r" not in norm and norm.strip(" \t\n") == ""


def handle_toml(
    real_path: str,
    server_name: str,
    expected_entry: dict,
    check: bool,
    dry_run: bool,
    backup: bool,
) -> str:
    raw = read_target_text(real_path)
    if raw is None or _is_blank_toml(raw):
        new_text = _format_toml_section(server_name, expected_entry, "\n")
        _validate_generated_toml(new_text, server_name, expected_entry)
        if check:
            return "config-absent"
        if not dry_run:
            _commit_text_with_optional_backup(real_path, new_text, backup=backup)
        return "created"

    _validate_toml_with_tomllib(raw, f"'{real_path}'")
    parser = _TomlParser(raw)
    parser.parse()

    if "mcp_servers" in parser.root and not isinstance(parser.root["mcp_servers"], dict):
        raise ConfigParseError(f"'mcp_servers' in '{real_path}' must be a table")

    target_path = ("mcp_servers", server_name)
    env_path = ("mcp_servers", server_name, "env")
    mcp_servers = parser.root.get("mcp_servers")
    has_entry = isinstance(mcp_servers, dict) and server_name in mcp_servers
    current_val = mcp_servers.get(server_name) if has_entry else None
    unexpected_subtables = any(
        len(sec.path) > 2 and sec.path[:2] == target_path and sec.path != env_path
        for sec in parser.sections
    )
    has_target_section = any(sec.path[:2] == target_path for sec in parser.sections)

    if has_entry and _entries_equivalent(current_val, expected_entry) and not unexpected_subtables:
        return "unchanged"

    has_conflict = has_entry or has_target_section or unexpected_subtables

    eol = "\r\n" if "\r\n" in raw else "\n"
    if parser.mcp_servers_inline is not None:
        new_text = _edit_inline_mcp_servers(
            raw, parser.mcp_servers_inline, server_name, expected_entry, eol
        )
    else:
        block = _format_toml_section(server_name, expected_entry, eol)
        lines = _split_lf_lines(raw)
        main_sections = [
            sec for sec in parser.sections if sec.kind == "table" and sec.path == target_path
        ]
        remove_spans = []
        for sec in parser.sections:
            if sec.path[:2] == target_path and sec not in main_sections:
                remove_spans.append((sec.header_line, _section_effective_end(lines, sec)))
        for kv in parser.kv_statements:
            if kv.path[:2] == target_path:
                in_targeted_sec = any(
                    sec.path[:2] == target_path and sec.header_line <= kv.start_line < sec.end_line
                    for sec in parser.sections
                )
                if not in_targeted_sec:
                    remove_spans.append((kv.start_line, kv.end_line))

        if main_sections:
            main_sec = main_sections[0]
            main_end = _section_effective_end(lines, main_sec)
            ops = [(main_sec.header_line, main_end, True)] + [
                (s, e, False) for (s, e) in remove_spans
            ]
            ops.sort(key=lambda item: item[0], reverse=True)
            for start, end, is_replace in ops:
                if is_replace:
                    has_after = end < len(lines)
                    replacement = [block]
                    if has_after:
                        replacement.append(eol)
                    lines[start:end] = replacement
                else:
                    lines[start:end] = []
            new_text = "".join(lines)
        else:
            for start, end in sorted(remove_spans, key=lambda item: item[0], reverse=True):
                lines[start:end] = []
            prefix = "".join(lines)
            if prefix and not prefix.endswith("\n"):
                prefix += eol
            if prefix and not (prefix.endswith("\n\n") or prefix.endswith("\r\n\r\n")):
                prefix += eol
            new_text = prefix + block

    _validate_generated_toml(new_text, server_name, expected_entry, parser.root)

    if has_conflict:
        if check:
            return "conflict"
        if not backup:
            raise ConfigConflictError(
                f"existing '{server_name}' entry in '{real_path}' differs from expected configuration"
            )

    if check:
        return "missing"

    if not dry_run:
        _commit_text_with_optional_backup(real_path, new_text, backup=backup)
    return "updated"


def handle_toml_remove(
    real_path: str,
    server_name: str,
    dry_run: bool,
    backup: bool,
) -> str:
    raw = read_target_text(real_path)
    if raw is None or _is_blank_toml(raw):
        return "absent"

    _validate_toml_with_tomllib(raw, f"'{real_path}'")
    parser = _TomlParser(raw)
    parser.parse()

    if "mcp_servers" in parser.root and not isinstance(parser.root["mcp_servers"], dict):
        raise ConfigParseError(f"'mcp_servers' in '{real_path}' must be a table")

    target_path = ("mcp_servers", server_name)
    mcp_servers = parser.root.get("mcp_servers")
    has_entry = isinstance(mcp_servers, dict) and server_name in mcp_servers
    has_target_section = any(sec.path[:2] == target_path for sec in parser.sections)
    has_target_kv = any(kv.path[:2] == target_path for kv in parser.kv_statements)

    if not has_entry and not has_target_section and not has_target_kv:
        return "absent"

    if parser.mcp_servers_inline is not None:
        new_text = _remove_inline_mcp_servers(raw, parser.mcp_servers_inline, server_name)
    else:
        lines = _split_lf_lines(raw)
        remove_spans = []
        for sec in parser.sections:
            if sec.path[:2] == target_path:
                remove_spans.append((sec.header_line, _section_effective_end(lines, sec)))
        for kv in parser.kv_statements:
            if kv.path[:2] == target_path:
                in_targeted_sec = any(
                    sec.path[:2] == target_path and sec.header_line <= kv.start_line < sec.end_line
                    for sec in parser.sections
                )
                if not in_targeted_sec:
                    remove_spans.append((kv.start_line, kv.end_line))

        removed_at_eof = False
        for start, end in sorted(remove_spans, key=lambda item: item[0], reverse=True):
            if end == len(lines):
                removed_at_eof = True
            lines[start:end] = []

        if removed_at_eof:
            while lines and lines[-1].strip(" \t\r\n") == "":
                lines.pop()

        new_text = "".join(lines)

    _validate_removed_toml(new_text, server_name, parser.root)

    if not dry_run:
        _commit_text_with_optional_backup(real_path, new_text, backup=backup)
    return "removed"


def _usage() -> str:
    return (
        "Usage: ac_mcp_config.py --format <json|toml> --config-path <PATH> "
        "[--ac-python <PATH> --ac-root <PATH> --ac-local-config <PATH>] "
        "[--server-name <NAME>] [--ac-config-dir <PATH>] "
        "[--check | --apply | --remove] [--dry-run] [--backup]\n"
    )


def parse_args(argv: list):
    opts = {
        "format": None,
        "config_path": None,
        "server_name": DEFAULT_SERVER_NAME,
        "ac_python": None,
        "ac_root": None,
        "ac_config_dir": None,
        "ac_local_config": None,
        "dry_run": False,
        "backup": False,
        "check": False,
        "apply": False,
        "remove": False,
        "mode": "apply",
    }
    value_flags = {
        "--format": "format",
        "--config-path": "config_path",
        "--server-name": "server_name",
        "--ac-python": "ac_python",
        "--ac-root": "ac_root",
        "--ac-config-dir": "ac_config_dir",
        "--ac-local-config": "ac_local_config",
    }
    bool_flags = {
        "--dry-run": "dry_run",
        "--backup": "backup",
        "--check": "check",
        "--apply": "apply",
        "--remove": "remove",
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
        elif "=" in tok:
            flag, val = tok.split("=", 1)
            if flag in value_flags:
                opts[value_flags[flag]] = val
                i += 1
            else:
                sys.stderr.write(f"Error: unknown option '{flag}'\n")
                return None
        elif tok in ("-h", "--help"):
            sys.stdout.write(_usage())
            return "HELP"
        else:
            sys.stderr.write(f"Error: unexpected argument '{tok}'\n")
            return None

    selected_modes = [m for m in ("check", "apply", "remove") if opts[m]]
    if len(selected_modes) > 1:
        flags_str = ", ".join(f"--{m}" for m in selected_modes)
        sys.stderr.write(f"Error: modes are mutually exclusive: {flags_str}\n")
        return None
    opts["mode"] = selected_modes[0] if selected_modes else "apply"

    required = [("--format", "format"), ("--config-path", "config_path")]
    if opts["mode"] != "remove":
        required.extend(
            [
                ("--ac-python", "ac_python"),
                ("--ac-root", "ac_root"),
                ("--ac-local-config", "ac_local_config"),
            ]
        )

    missing = [flag for flag, key in required if opts[key] is None]
    if missing:
        sys.stderr.write(f"Error: missing required option(s): {', '.join(missing)}\n")
        return None
    return opts


def main(argv: list) -> int:
    opts = parse_args(argv)
    if opts == "HELP":
        return EXIT_OK
    if opts is None:
        sys.stderr.write(_usage())
        return EXIT_USAGE

    mode = opts["mode"]
    rc = validate_inputs(
        opts["format"],
        mode,
        opts["config_path"],
        opts["server_name"],
        opts["ac_python"],
        opts["ac_root"],
        opts["ac_config_dir"],
        opts["ac_local_config"],
    )
    if rc != EXIT_OK:
        return rc

    expected_entry = None
    if mode != "remove":
        try:
            expected_entry = build_expected_entry(
                opts["ac_python"],
                opts["ac_root"],
                opts["ac_config_dir"],
                opts["ac_local_config"],
            )
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return EXIT_PREFLIGHT

    try:
        real_path = resolve_target_path(opts["config_path"])
        if mode == "remove":
            if opts["format"] == "json":
                status = handle_json_remove(
                    real_path,
                    opts["server_name"],
                    opts["dry_run"],
                    opts["backup"],
                )
            else:
                status = handle_toml_remove(
                    real_path,
                    opts["server_name"],
                    opts["dry_run"],
                    opts["backup"],
                )
        elif opts["format"] == "json":
            status = handle_json(
                real_path,
                opts["server_name"],
                expected_entry,
                mode == "check",
                opts["dry_run"],
                opts["backup"],
            )
        else:
            status = handle_toml(
                real_path,
                opts["server_name"],
                expected_entry,
                mode == "check",
                opts["dry_run"],
                opts["backup"],
            )
    except ConfigConflictError as exc:
        sys.stdout.write("conflict\n")
        sys.stderr.write(f"Error: {exc}\n")
        return EXIT_CONFLICT
    except ConfigParseError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return EXIT_PREFLIGHT
    except OSError as exc:
        sys.stderr.write(f"Error: I/O failure on '{opts['config_path']}': {exc}\n")
        return EXIT_ERROR

    sys.stdout.write(f"{status}\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv))
