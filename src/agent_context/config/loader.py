"""Strict YAML loading and cross-validation for AppConfig (spec 3.2, Task 4 validation rules)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from agent_context.config.models import (
    AutoHintSettings,
    KNOWN_KINDS,
    AppConfig,
    DiscoveredSource,
    DocumentOverride,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    StatusMapping,
    WakeSettings,
)
from agent_context.metadata.enums import AUTHORITY_TRUST, Authority, Lifecycle, RetrievalPolicy, Scope
from agent_context.ownership.identity import GIT_ERROR_TAG, is_canonical_hash_payload, reserved_tag_of


class ConfigError(Exception):
    pass


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"duplicate key: {key!r}")


class _StrictUniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping_no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise _DuplicateKeyError(str(key))
        mapping[key] = loader.construct_object(value_node, deep=True)
    return mapping


_StrictUniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


def load_yaml_strict(path: Path) -> Any:
    # M1: every config problem — including the most common first-run case, a missing
    # sources.local.yaml — must be a located ConfigError the CLI can catch and print as one
    # line, never a raw OSError/UnicodeDecodeError traceback. The bytes-for-hash-and-parse
    # constraint (read_bytes() + explicit UTF-8 strict decode) applies to DOCUMENT content,
    # not config files; read_text() here is the existing, simpler convention for config.
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{path}: failed to read config file: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: not valid UTF-8: {exc}") from exc
    try:
        return yaml.load(text, Loader=_StrictUniqueKeyLoader)
    except _DuplicateKeyError as exc:
        raise ConfigError(f"{path}: duplicate key {exc.key!r}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc


def _require_enum(value: Any, enum_cls: type, context: str) -> Any:
    if value is None:
        raise ConfigError(f"{context}: required field is missing")
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ConfigError(f"{context}: invalid {enum_cls.__name__} value {value!r}") from exc


def _optional_enum(value: Any, enum_cls: type, context: str) -> Any:
    if value is None:
        return None
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ConfigError(f"{context}: invalid {enum_cls.__name__} value {value!r}") from exc


def _require_string_list(value: Any, context: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{context}: must be a list of strings, got {value!r}")
    return tuple(value)


def _require_bool(value: Any, context: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{context}: must be a boolean, got {value!r}")
    return value


def _require_int(value: Any, context: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    # isinstance(True, int) is True in Python, so bool must be excluded explicitly or a
    # YAML "true"/"false" would silently pass as 1/0.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{context}: must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{context}: must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{context}: must be <= {maximum}, got {value}")
    return value


def _canonical_relative_posix_problem(value: str) -> str | None:
    """Why `value` is not a canonical relative POSIX path/pattern, or None if it is.
    Canonical: not absolute, every "/"-separated segment non-empty (no "a//b", no leading or
    trailing "/", not ""), no "." or ".." segment, no NUL. This is exactly the form
    enumeration itself produces for a relative_path, so a canonical config value can match
    it, and no segment can ever make the fd-based walker leave the directory it walks
    (wave 4 W3: "../outside/*.md" used to load and then enumerate the checkout's sibling)."""
    if "\x00" in value:
        return "must not contain NUL"
    if value.startswith("/"):
        return "must be relative, not absolute"
    segments = value.split("/")
    if "" in segments:
        return "must not contain an empty segment (empty value, '//', leading or trailing '/')"
    if "." in segments or ".." in segments:
        return "must not contain a '.' or '..' segment"
    return None


def _validate_relative_path(relative_path: Any, context: str) -> None:
    if not isinstance(relative_path, str):
        raise ConfigError(f"{context}: relative_path must be a string, got {relative_path!r}")
    problem = _canonical_relative_posix_problem(relative_path)
    if problem is not None:
        raise ConfigError(f"{context}: relative_path {relative_path!r} {problem}")


def _require_directory_names(value: Any, context: str) -> tuple[str, ...]:
    # exclude_dirs entries are compared against a single directory entry's NAME (discovery,
    # slug index) -- anything that is not one plain name could never match, i.e. a
    # silently ineffective exclusion. A plain name is a one-segment canonical relative path.
    names = _require_string_list(value, context)
    for name in names:
        if "/" in name or _canonical_relative_posix_problem(name) is not None:
            raise ConfigError(f"{context}: {name!r} must be a single directory name")
    return names


def _require_canonical_glob_list(value: Any, context: str) -> tuple[str, ...]:
    patterns = _require_string_list(value, context)
    for pattern in patterns:
        problem = _canonical_relative_posix_problem(pattern)
        if problem is not None:
            raise ConfigError(f"{context}: glob {pattern!r} {problem}")
    return patterns


def _require_absolute_path(value: Any, context: str) -> Path:
    if not isinstance(value, str):
        raise ConfigError(f"{context}: must be a string path, got {value!r}")
    expanded = Path(value).expanduser()
    if not expanded.is_absolute():
        raise ConfigError(f"{context}: must be absolute, got {value!r}")
    return expanded


def _require_not_filesystem_root(path: Path, context: str) -> Path:
    # pipeline.PathNormalizer's boundary regex only matches a token prefix when it is
    # followed by "/" or end-of-string -- the filesystem root "/" is (almost) never
    # immediately followed by another "/", so a source/scan root configured as "/" would
    # build a normalizer token that can never fire, while the scan itself is also never a
    # reasonable thing to do (it would walk the entire filesystem). Reject it here, at
    # load time, rather than let it silently do nothing later.
    if path.resolve() == Path(path.anchor):
        raise ConfigError(f"{context}: must not be the filesystem root, got {path!r}")
    return path


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{context}: must be a mapping, got {value!r}")
    for key in value:
        if not isinstance(key, str):
            raise ConfigError(f"{context}: keys must be strings, got {key!r}")
    return value


def _has_non_empty_literal_prefix(pattern: str) -> bool:
    """Boolean mirror of adapters/base.py's literal_glob_prefix() — "does this glob have at
    least one leading, wildcard-free directory segment?" — kept as an independent, minimal
    duplicate here (not an import) because config/loader.py must not depend on
    agent_context.adapters (see KNOWN_KINDS's own docstring in config/models.py: Task 4
    predates the adapters existing and must stay buildable without them). This is a ~4-line
    boolean check, not the full walk-bounding logic, so duplicating it is cheaper than
    restructuring that import boundary in a frozen-scope wave.
    """
    directory_segments = pattern.split("/")[:-1]
    if not directory_segments:
        return False
    first = directory_segments[0]
    return first != "**" and not any(ch in first for ch in "*?[")


def _reject_unknown_keys(mapping: Mapping[str, Any], known_keys: frozenset[str], context: str) -> None:
    # F6: a "strict" loader that rejects duplicate keys (load_yaml_strict) but silently
    # ignores a MISSPELLED key is inconsistent with its own contract — sandbox-confirmed:
    # "retreival_policy: excluded" loaded as an all-None override with no error, so the
    # document the user meant to exclude stayed on the default policy. Called at every
    # mapping this module parses (policy entries, status_map entries, roots[]/scan_roots[]/
    # discovered_sources[] entries, wake, documents entries, project_aliases, and each
    # file's top level) so a typo anywhere fails loudly instead of failing open.
    unknown = sorted(set(mapping) - known_keys)
    if unknown:
        raise ConfigError(f"{context}: unknown key(s) {unknown}")


def _require_string_mapping(value: Any, context: str) -> Mapping[str, str]:
    mapping = _require_mapping(value, context)
    for key, val in mapping.items():
        if not isinstance(val, str):
            raise ConfigError(f"{context}: value for key {key!r} must be a string, got {val!r}")
    return mapping


def _require_list(value: Any, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError(f"{context}: must be a list, got {value!r}")
    return value


# These three apply the {}/[] default ONLY when a value is genuinely absent (missing key,
# or an explicit YAML `null`) — never for a falsey-but-wrong-type value like "" or [] where
# a mapping is expected, or "" where a list is expected. A naive `value or {}` treats any
# falsey value as "not provided", which silently turns a wrong-type config value into an
# empty, "valid-looking" default instead of raising; these helpers validate the value's
# actual type whenever one was actually provided.
def _optional_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    return _require_mapping(value, context)


def _optional_string_mapping(value: Any, context: str) -> Mapping[str, str]:
    if value is None:
        return {}
    return _require_string_mapping(value, context)


def _optional_list(value: Any, context: str) -> list[Any]:
    if value is None:
        return []
    return _require_list(value, context)


def _required_field(mapping: Mapping[str, Any], key: str, location: str) -> Any:
    # `location` is the field's OWN location string (e.g. f"{context}.{key}"), already
    # including the field name — consistent with every other _require_* helper here, which
    # all take a pre-composed location/context string rather than building one internally.
    # This is the ONLY way a required scalar/mapping field should ever be read off a parsed
    # YAML mapping in this module: a raw `mapping[key]` raises a bare, location-less
    # KeyError on a missing field instead of a ConfigError that says where the problem is.
    if key not in mapping:
        raise ConfigError(f"{location}: required field is missing")
    return mapping[key]


def _require_string(value: Any, location: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{location}: must be a string, got {value!r}")
    return value


def _validate_policy_against_authority(context: str, policy_value: RetrievalPolicy, authority: Authority) -> None:
    if policy_value == RetrievalPolicy.AUTO_BODY and authority != Authority.APPROVED:
        raise ConfigError(f"{context}: auto-body is only allowed for authority=approved")
    if policy_value == RetrievalPolicy.AUTO_HINT and authority not in (Authority.APPROVED, Authority.AUTO_MEMORY):
        raise ConfigError(f"{context}: auto-hint is only allowed for authority approved or auto-memory")


_REQUIRED_POLICY_FIELDS = (
    "authority_ceiling", "default_authority", "default_scope", "default_policy",
    "include_globs", "exclude_globs", "max_file_bytes", "chunked",
)
_KNOWN_POLICY_FIELDS = frozenset({*_REQUIRED_POLICY_FIELDS, "status_map", "default_lifecycle"})
_KNOWN_STATUS_MAP_ENTRY_FIELDS = frozenset({"review_state", "lifecycle"})


def _parse_policies(data: Mapping[str, Any]) -> dict[str, SourceKindPolicy]:
    policies: dict[str, SourceKindPolicy] = {}
    for source_kind, fields in data.items():
        # Wave 2 item 4 / F6 gap: the kind NAME itself (the top-level key) was never
        # checked against KNOWN_KINDS — only the fields inside each block were validated —
        # so a typo'd kind block loaded silently into config.policies with no error.
        if source_kind not in KNOWN_KINDS:
            raise ConfigError(f"source-policies.yaml: unknown kind {source_kind!r}")
        if not isinstance(fields, Mapping):
            raise ConfigError(f"source-policies.yaml: {source_kind} must be a mapping")
        missing = [f for f in _REQUIRED_POLICY_FIELDS if f not in fields]
        if missing:
            raise ConfigError(f"source-policies.yaml: {source_kind} missing fields {missing}")
        _reject_unknown_keys(fields, _KNOWN_POLICY_FIELDS, f"source-policies.yaml: {source_kind}")

        status_map: dict[str, StatusMapping] = {}
        status_map_raw = _optional_mapping(fields.get("status_map"), f"source-policies.yaml: {source_kind}.status_map")
        for key, mapping_fields in status_map_raw.items():
            mapping_fields = _optional_mapping(mapping_fields, f"source-policies.yaml: {source_kind}.status_map.{key}")
            _reject_unknown_keys(mapping_fields, _KNOWN_STATUS_MAP_ENTRY_FIELDS, f"source-policies.yaml: {source_kind}.status_map.{key}")
            review_state = mapping_fields.get("review_state")
            if review_state is not None and not isinstance(review_state, str):
                raise ConfigError(
                    f"source-policies.yaml: {source_kind}.status_map.{key}.review_state: must be a string, got {review_state!r}"
                )
            status_map[key] = StatusMapping(
                review_state=review_state,
                lifecycle=_optional_enum(mapping_fields.get("lifecycle"), Lifecycle, f"source-policies.yaml: {source_kind}.status_map.{key}"),
            )

        policy = SourceKindPolicy(
            source_kind=source_kind,
            authority_ceiling=_require_enum(
                _required_field(fields, "authority_ceiling", f"{source_kind}.authority_ceiling"), Authority, f"{source_kind}.authority_ceiling"
            ),
            default_authority=_require_enum(
                _required_field(fields, "default_authority", f"{source_kind}.default_authority"), Authority, f"{source_kind}.default_authority"
            ),
            default_scope=_require_enum(
                _required_field(fields, "default_scope", f"{source_kind}.default_scope"), Scope, f"{source_kind}.default_scope"
            ),
            default_policy=_require_enum(
                _required_field(fields, "default_policy", f"{source_kind}.default_policy"), RetrievalPolicy, f"{source_kind}.default_policy"
            ),
            include_globs=_require_canonical_glob_list(
                _required_field(fields, "include_globs", f"{source_kind}.include_globs"), f"{source_kind}.include_globs"
            ),
            exclude_globs=_require_canonical_glob_list(
                _required_field(fields, "exclude_globs", f"{source_kind}.exclude_globs"), f"{source_kind}.exclude_globs"
            ),
            status_map=status_map,
            max_file_bytes=_require_int(
                _required_field(fields, "max_file_bytes", f"{source_kind}.max_file_bytes"), f"{source_kind}.max_file_bytes", minimum=1
            ),
            chunked=_require_bool(_required_field(fields, "chunked", f"{source_kind}.chunked"), f"{source_kind}.chunked"),
            default_lifecycle=_optional_enum(
                fields.get("default_lifecycle"), Lifecycle, f"source-policies.yaml: {source_kind}.default_lifecycle"
            ),
        )
        if AUTHORITY_TRUST[policy.default_authority] > AUTHORITY_TRUST[policy.authority_ceiling]:
            raise ConfigError(
                f"{source_kind}: default_authority {policy.default_authority} exceeds authority_ceiling {policy.authority_ceiling}"
            )
        # Validated against default_authority (the value a document actually gets when
        # nothing overrides it), not authority_ceiling (only the upper bound a frontmatter
        # or override could reach). A kind whose default_authority is artifact but whose
        # ceiling is approved must still not default to auto-body.
        _validate_policy_against_authority(f"{source_kind}.default_policy", policy.default_policy, policy.default_authority)
        policies[source_kind] = policy
    return policies


_KNOWN_OVERRIDES_TOP_LEVEL_FIELDS = frozenset({"documents", "project_aliases"})
_KNOWN_DOCUMENT_OVERRIDE_FIELDS = frozenset({"authority", "lifecycle", "scope", "retrieval_policy"})
# claude_project_slug only (spec v3.3): repo identity is local and never aliased.
_KNOWN_PROJECT_ALIASES_FIELDS = frozenset({"claude_project_slug"})


def _parse_overrides(data: Mapping[str, Any]) -> Overrides:
    _reject_unknown_keys(data, _KNOWN_OVERRIDES_TOP_LEVEL_FIELDS, "metadata-overrides.yaml")
    documents_raw = _optional_mapping(data.get("documents"), "metadata-overrides.yaml: documents")
    documents: dict[tuple[str, str], DocumentOverride] = {}
    for source_root_id, by_path in documents_raw.items():
        by_path = _require_mapping(by_path, f"metadata-overrides.yaml: documents.{source_root_id}")
        for relative_path, override_fields in by_path.items():
            _validate_relative_path(relative_path, f"metadata-overrides.yaml: documents.{source_root_id}")
            context = f"metadata-overrides.yaml: documents[{source_root_id}][{relative_path}]"
            override_fields = _optional_mapping(override_fields, context)
            _reject_unknown_keys(override_fields, _KNOWN_DOCUMENT_OVERRIDE_FIELDS, context)
            if not override_fields:
                # F6: an override entry with every field absent is a no-op that looks like
                # configuration (it silently produces an all-None DocumentOverride) — reject
                # it instead of loading it as if it meant something.
                raise ConfigError(f"{context}: override entry has no fields")
            documents[(source_root_id, relative_path)] = DocumentOverride(
                source_root_id=source_root_id,
                relative_path=relative_path,
                authority=_optional_enum(override_fields.get("authority"), Authority, f"{context}.authority"),
                lifecycle=_optional_enum(override_fields.get("lifecycle"), Lifecycle, f"{context}.lifecycle"),
                scope=_optional_enum(override_fields.get("scope"), Scope, f"{context}.scope"),
                retrieval_policy=_optional_enum(override_fields.get("retrieval_policy"), RetrievalPolicy, f"{context}.retrieval_policy"),
            )

    aliases_raw = _optional_mapping(data.get("project_aliases"), "metadata-overrides.yaml: project_aliases")
    _reject_unknown_keys(aliases_raw, _KNOWN_PROJECT_ALIASES_FIELDS, "metadata-overrides.yaml: project_aliases")
    claude_slug_aliases = _optional_string_mapping(
        aliases_raw.get("claude_project_slug"), "metadata-overrides.yaml: project_aliases.claude_project_slug"
    )
    for slug, alias_value in claude_slug_aliases.items():
        _validate_claude_slug_alias_value(
            alias_value, f"metadata-overrides.yaml: project_aliases.claude_project_slug[{slug}]"
        )
    return Overrides(
        documents=documents,
        claude_slug_aliases=dict(claude_slug_aliases),
    )


def _validate_claude_slug_alias_value(value: str, context: str) -> None:
    # codex-reviewer decision (mailroom msg 925, spec 3.4 point 5): an alias value must be a
    # non-empty string; a custom (untagged) project id like "asurada" is always allowed, but
    # a value that USES a reserved project-id tag (ownership/identity.reserved_tag_of) must
    # be exactly that tag's canonical form -- "repo-local:<16 lowercase hex>" or
    # "dir:<16 lowercase hex>" -- or it is a typo that would otherwise silently create a
    # bogus project id. "git-error:" is always rejected here even when its hash is
    # well-formed: a git-error identity names a directory git rejected, not a repo, and
    # ownership/identity.py's own docstring says it is never aliased.
    if not value:
        raise ConfigError(f"{context}: must be a non-empty string, got {value!r}")
    tag = reserved_tag_of(value)
    if tag is None:
        return
    _, _, payload = value.partition(":")
    if tag == GIT_ERROR_TAG or not is_canonical_hash_payload(payload):
        raise ConfigError(
            f"{context}: reserved tag {tag!r} value must be canonical "
            f"'repo-local:<16 lowercase hex>' or 'dir:<16 lowercase hex>', got {value!r}"
        )


def _validate_overrides(overrides: Overrides, policies: Mapping[str, SourceKindPolicy], roots: Sequence[SourceRoot]) -> None:
    roots_by_id = {r.source_root_id: r for r in roots}
    for (source_root_id, relative_path), override in overrides.documents.items():
        root = roots_by_id.get(source_root_id)
        if root is None:
            raise ConfigError(f"documents override references unknown source_root_id {source_root_id!r}")
        policy = policies[root.kind]
        context = f"documents[{source_root_id}][{relative_path}]"

        if override.authority is not None and AUTHORITY_TRUST[override.authority] > AUTHORITY_TRUST[policy.authority_ceiling]:
            raise ConfigError(f"{context}: authority override exceeds ceiling for kind {root.kind}")

        if override.scope == Scope.GLOBAL and policy.default_scope == Scope.PROJECT:
            raise ConfigError(f"{context}: cannot override a project-scoped kind to global")

        if override.retrieval_policy is not None:
            effective_authority = override.authority if override.authority is not None else policy.default_authority
            _validate_policy_against_authority(context, override.retrieval_policy, effective_authority)


def _wake_int(wake_raw: Mapping[str, Any], key: str, default: int) -> int:
    if key not in wake_raw:
        return default
    return _require_int(_required_field(wake_raw, key, f"wake.{key}"), f"wake.{key}", minimum=1)


_KNOWN_LOCAL_TOP_LEVEL_FIELDS = frozenset({"roots", "scan_roots", "discovered_sources", "wake", "state_dir", "db_path", "auto_hint"})
_KNOWN_ROOT_ENTRY_FIELDS = frozenset({"source_root_id", "kind", "path", "canonical", "required"})
_KNOWN_SCAN_ROOT_ENTRY_FIELDS = frozenset({"scan_root_id", "path", "max_depth", "exclude_dirs", "follow_symlinks"})
_KNOWN_DISCOVERED_SOURCE_ENTRY_FIELDS = frozenset({"kind", "scan_root_id"})
_KNOWN_WAKE_FIELDS = frozenset({"lock_wait_seconds", "stale_seconds", "guard_wait_ms", "spawn_timeout_seconds", "safety_margin_seconds"})


_KNOWN_AUTO_HINT_FIELDS = frozenset({"mode", "log_prompt_text"})
_AUTO_HINT_MODES = ("off", "shadow", "on")


def _parse_auto_hint_mode(value: Any, context: str) -> str:
    # D6：只有 auto_hint.mode 做布林轉換。YAML 1.1 會把未加引號的 off/no 讀成 False、on/yes 讀成 True；
    # False 明確表示關閉，True 則無法分辨使用者要 on 還是手誤，直接要求寫成 "on"。
    if value is False:
        return "off"
    if value is True:
        raise ConfigError(f'{context}: YAML 把未加引號的 on/yes/true 讀成布林；請明確寫成 mode: "on"')
    if not isinstance(value, str) or value not in _AUTO_HINT_MODES:
        raise ConfigError(f'{context}: must be one of "off", "shadow", "on" (quoted), got {value!r}')
    return value


def _parse_auto_hint(raw: Any, source_name: str) -> AutoHintSettings:
    section = _optional_mapping(raw, f"{source_name}: auto_hint")
    _reject_unknown_keys(section, _KNOWN_AUTO_HINT_FIELDS, f"{source_name}: auto_hint")
    mode = "off"
    if "mode" in section:
        mode = _parse_auto_hint_mode(section["mode"], f"{source_name}: auto_hint.mode")
    log_prompt_text = False
    if "log_prompt_text" in section:
        log_prompt_text = _require_bool(section["log_prompt_text"], f"{source_name}: auto_hint.log_prompt_text")
    return AutoHintSettings(mode=mode, log_prompt_text=log_prompt_text)  # type: ignore[arg-type]


def _parse_local_config(data: Mapping[str, Any], policies: Mapping[str, SourceKindPolicy], source_name: str) -> LocalConfig:
    _reject_unknown_keys(data, _KNOWN_LOCAL_TOP_LEVEL_FIELDS, source_name)
    roots: list[SourceRoot] = []
    seen_source_root_ids: set[str] = set()
    for i, entry in enumerate(_optional_list(data.get("roots"), f"{source_name}: roots")):
        context = f"{source_name}: roots[{i}]"
        entry = _require_mapping(entry, context)
        _reject_unknown_keys(entry, _KNOWN_ROOT_ENTRY_FIELDS, context)
        # _require_string BEFORE the `in KNOWN_KINDS`/`in policies` membership checks: both
        # are set/dict membership tests, which raise a bare TypeError ("unhashable type")
        # instead of a ConfigError if kind is e.g. a list — it must be proven to be a
        # string first.
        kind = _require_string(_required_field(entry, "kind", f"{context}.kind"), f"{context}.kind")
        # Both checks matter: KNOWN_KINDS catches a kind this codebase has never heard of
        # (e.g. a typo); the policies check catches a real kind that THIS config simply
        # didn't define a source-policies.yaml entry for. Checking only `kind in policies`
        # (the old behavior) let an unknown kind that also has no policy entry raise here
        # correctly, but gave no separate signal for "known kind, forgot the adapter is
        # even registered" — and discovered_sources.kind had no check at all, so an unknown
        # kind there loaded fine and only blew up later as a bare KeyError inside
        # run_inventory()'s ADAPTERS[kind] / config.policies[kind] lookups.
        if kind not in KNOWN_KINDS:
            raise ConfigError(f"{context}.kind: unknown kind {kind!r}")
        if kind not in policies:
            raise ConfigError(f"{context}.kind: {kind!r} has no source-policies.yaml entry")
        source_root_id = _require_string(
            _required_field(entry, "source_root_id", f"{context}.source_root_id"), f"{context}.source_root_id"
        )
        if source_root_id in seen_source_root_ids:
            raise ConfigError(f"{context}.source_root_id: duplicate source_root_id {source_root_id!r}")
        if ":" in source_root_id:
            # F3: every generated source_root_id contains ":" ("{kind}:repo:{identity}" or
            # "{kind}:scan-root-error:{scan_root_id}", see discovery.repo_source_root_id())
            # — a static id containing ":" could collide with one of those, so it is
            # rejected outright here rather than risking a silent collision at inventory time.
            raise ConfigError(f"{context}.source_root_id: must not contain ':' (reserved for generated ids), got {source_root_id!r}")
        seen_source_root_ids.add(source_root_id)
        roots.append(
            SourceRoot(
                source_root_id=source_root_id,
                kind=kind,
                path=_require_not_filesystem_root(
                    _require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
                    f"{context}.path",
                ),
                canonical=_require_bool(entry.get("canonical", False), f"{context}.canonical"),
                required=_require_bool(entry.get("required", True), f"{context}.required"),
            )
        )

    approved_roots = [r for r in roots if r.kind == "approved_memory"]
    canonical_approved_roots = [r for r in approved_roots if r.canonical]
    if approved_roots and not canonical_approved_roots:
        raise ConfigError(f"{source_name}: an approved_memory root must have canonical: true")
    if len(canonical_approved_roots) > 1:
        raise ConfigError(f"{source_name}: at most one canonical approved_memory root is allowed")

    scan_roots: list[ScanRoot] = []
    seen_scan_root_ids: set[str] = set()
    for i, entry in enumerate(_optional_list(data.get("scan_roots"), f"{source_name}: scan_roots")):
        context = f"{source_name}: scan_roots[{i}]"
        entry = _require_mapping(entry, context)
        _reject_unknown_keys(entry, _KNOWN_SCAN_ROOT_ENTRY_FIELDS, context)
        scan_root_id = _require_string(
            _required_field(entry, "scan_root_id", f"{context}.scan_root_id"), f"{context}.scan_root_id"
        )
        if scan_root_id in seen_scan_root_ids:
            raise ConfigError(f"{context}.scan_root_id: duplicate scan_root_id {scan_root_id!r}")
        seen_scan_root_ids.add(scan_root_id)
        if _require_bool(entry.get("follow_symlinks", False), f"{context}.follow_symlinks"):
            raise ConfigError(f"{context}.follow_symlinks: must be false")
        scan_roots.append(
            ScanRoot(
                scan_root_id=scan_root_id,
                path=_require_not_filesystem_root(
                    _require_absolute_path(_required_field(entry, "path", f"{context}.path"), f"{context}.path"),
                    f"{context}.path",
                ),
                max_depth=_require_int(
                    _required_field(entry, "max_depth", f"{context}.max_depth"), f"{context}.max_depth", minimum=0, maximum=32
                ),
                exclude_dirs=_require_directory_names(entry.get("exclude_dirs", []), f"{context}.exclude_dirs"),
                follow_symlinks=False,
            )
        )

    discovered_sources: list[DiscoveredSource] = []
    seen_discovered_source_keys: set[tuple[str, str]] = set()
    for i, entry in enumerate(_optional_list(data.get("discovered_sources"), f"{source_name}: discovered_sources")):
        context = f"{source_name}: discovered_sources[{i}]"
        entry = _require_mapping(entry, context)
        _reject_unknown_keys(entry, _KNOWN_DISCOVERED_SOURCE_ENTRY_FIELDS, context)
        kind = _require_string(_required_field(entry, "kind", f"{context}.kind"), f"{context}.kind")
        if kind not in KNOWN_KINDS:
            raise ConfigError(f"{context}.kind: unknown kind {kind!r}")
        if kind not in policies:
            raise ConfigError(f"{context}.kind: {kind!r} has no source-policies.yaml entry")
        # Wave 2 item 2: a discovered-source kind's policy include_glob with no non-empty
        # literal directory prefix would force the bounded repo walk (adapters/artifacts.py)
        # to fall back to walking the whole checkout, including .git/ — fail loudly here
        # instead of silently falling back to that at run time.
        if not policies[kind].include_globs:
            # Wave 4: an empty whitelist passed the prefix check below vacuously.
            raise ConfigError(f"{context}.kind: {kind!r} policy include_globs is empty; discovered sources need at least one")
        prefix_less = [g for g in policies[kind].include_globs if not _has_non_empty_literal_prefix(g)]
        if prefix_less:
            raise ConfigError(
                f"{context}.kind: {kind!r} policy include_globs {prefix_less} have no literal directory "
                "prefix, which discovered sources require to bound their walk"
            )
        scan_root_id = _require_string(
            _required_field(entry, "scan_root_id", f"{context}.scan_root_id"), f"{context}.scan_root_id"
        )
        if scan_root_id not in seen_scan_root_ids:
            raise ConfigError(f"{context}.scan_root_id: unknown scan_root_id {scan_root_id!r}")
        # F3: a duplicate (kind, scan_root_id) pair is a config mistake (the exact same
        # entry twice), not a legitimate "scan it from two angles" case — that's two
        # DISTINCT scan_root_ids, which run_inventory() already dedupes by common_dir.
        discovered_key = (kind, scan_root_id)
        if discovered_key in seen_discovered_source_keys:
            raise ConfigError(f"{context}: duplicate discovered_sources entry for kind {kind!r}, scan_root_id {scan_root_id!r}")
        seen_discovered_source_keys.add(discovered_key)
        discovered_sources.append(DiscoveredSource(kind=kind, scan_root_id=scan_root_id))

    wake_raw = _optional_mapping(data.get("wake"), f"{source_name}: wake")
    _reject_unknown_keys(wake_raw, _KNOWN_WAKE_FIELDS, f"{source_name}: wake")
    wake = WakeSettings(
        lock_wait_seconds=_wake_int(wake_raw, "lock_wait_seconds", 10),
        stale_seconds=_wake_int(wake_raw, "stale_seconds", 60),
        guard_wait_ms=_wake_int(wake_raw, "guard_wait_ms", 50),
        spawn_timeout_seconds=_wake_int(wake_raw, "spawn_timeout_seconds", 5),
        safety_margin_seconds=_wake_int(wake_raw, "safety_margin_seconds", 30),
    )
    required_minimum = wake.spawn_timeout_seconds + wake.lock_wait_seconds + wake.safety_margin_seconds
    if wake.stale_seconds <= required_minimum:
        raise ConfigError(
            f"{source_name}: wake.stale_seconds ({wake.stale_seconds}) must be strictly greater than "
            f"spawn_timeout_seconds + lock_wait_seconds + safety_margin_seconds ({required_minimum})"
        )

    return LocalConfig(
        roots=tuple(roots),
        scan_roots=tuple(scan_roots),
        discovered_sources=tuple(discovered_sources),
        wake=wake,
        state_dir=_require_absolute_path(
            _required_field(data, "state_dir", f"{source_name}: state_dir"), f"{source_name}: state_dir"
        ),
        db_path=_require_absolute_path(
            _required_field(data, "db_path", f"{source_name}: db_path"), f"{source_name}: db_path"
        ),
        auto_hint=_parse_auto_hint(data.get("auto_hint"), source_name),
    )


def load_config(repo_config_dir: Path, local_config_path: Path) -> AppConfig:
    policies_raw = _optional_mapping(load_yaml_strict(repo_config_dir / "source-policies.yaml"), "source-policies.yaml")
    overrides_raw = _optional_mapping(load_yaml_strict(repo_config_dir / "metadata-overrides.yaml"), "metadata-overrides.yaml")
    local_raw = _optional_mapping(load_yaml_strict(local_config_path), local_config_path.name)

    policies = _parse_policies(policies_raw)
    overrides = _parse_overrides(overrides_raw)
    local = _parse_local_config(local_raw, policies, local_config_path.name)
    _validate_overrides(overrides, policies, local.roots)

    return AppConfig(policies=policies, overrides=overrides, local=local)
