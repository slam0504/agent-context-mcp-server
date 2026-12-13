# M2 Handoff — `feat/agent-neutral-installer-p2-mcp-config`

## Summary
Implemented Python 3.9+ stdlib-only MCP config helper `lib/ac_mcp_config.py` for JSON and TOML agent configs (`--check`, `--apply`, `--remove`, `--dry-run`, `--backup`) with strict fail-closed parsing, conflict protection, atomic writes (`0600` for new files / mode preservation for existing files), and full BDD/unit test coverage.

## Branch & Commits
- Branch: `feat/agent-neutral-installer-p2-mcp-config` (pushed to `origin`)
- Base: `agent-neutral-installer-base-v2`
- RED commit: `7847c84231b201baf22de53e52cddea8d963e399` (`test: add failing BDD tests for M2 MCP config helper`)
- Round 1 GREEN: `426c96b130f355bc6fb9d1e7b789f01d8905b9d9` (`feat(installer): add stdlib JSON/TOML MCP config helper`)
- Round 2 HEAD: `ca046d1a6a49bcc36d1a54376b6f73265a77fe0a` (`fix(installer): align exit codes, require --ac-local-config, harden JSON/TOML parsing (audit r1)`)
- Round 3 HEAD: `bae8a82d09b7a385584ee49c8a46a20abc3582e0` (`fix(installer): enforce TOML 1.0 inline-table and comment strictness in fallback parser (audit r2)`)
- Round 4 HEAD: `2f4786e336ff96a0a0eb325fc903144ea6c29b63` (`fix(installer): enforce ASCII-only TOML 1.0 lexical rules in fallback parser (audit r3)`)
- Round 5 HEAD: `e4d6000703068db863993bf34360d48dad23f988` (`fix(installer): preserve exact JSON numeric literals and serialize before backup (audit r4)`)
- Round 6 HEAD: `afe6aa5b627162a9b81763ed69d292d8668130c6` (`fix(installer): stage write before backup and roll back backup on replace failure (audit r5)`)

## Modified / Created Files (Allowed Scope Only)
- `lib/ac_mcp_config.py` (executable, Python 3.9+ stdlib only, `-B -I` compatible)
- `tests/test_installer_mcp_config.py` (19 tests: `ACINS_S02_1`, `ACINS_S02_2`, `ACINS_S02_3` + 16 unit/regression/compat tests)
- `docs/acceptance/agent-neutral-installer.tests.md` (added `ACINS_S02_1`, `ACINS_S02_2`, `ACINS_S02_3` under `## ACINS_S02`; left `ACINS_S02_4` for M3; unchanged in Round 2)

## Verified Contracts
- **Entrypoint verification**: Checked `pyproject.toml`, `src/agent_context/cli.py` (`mcp --config-dir ... --local-config ...`), and `src/agent_context/mcp_server.py`. Emits `command=<ac_python>`, `args=["-B", "-m", "agent_context.cli", "mcp", "--config-dir", "<config_dir>", "--local-config", "<ac_local_config>"]`, `env={"PYTHONPATH": "<ac_root>/src"}`. `--ac-local-config` is strictly required for `--check` and `--apply` (missing -> exit `2` with zero writes; `build_expected_entry()` raises `ValueError` on missing/empty/relative `ac_local_config`); only `--remove` may omit `--ac-python`/`--ac-root`/`--ac-local-config`. Never emits `cwd`, `--trust-process-cwd-for`, or writable subcommands (`rebuild`, `reconcile`, `index`, `worker`).
- **Exit codes (aligned with shared contract `milestones.md:52`)**:
  - `0` (`EXIT_OK`): success
  - `1` (`EXIT_ERROR`): unexpected runtime / I/O error
  - `2` (`EXIT_USAGE`): CLI usage errors (unknown flag, missing required option, conflicting mode flags, unsupported `--format`)
  - `3` (`EXIT_PREFLIGHT`): preflight failure — parse/validation errors (corrupt JSON/TOML, non-object JSON root, duplicate JSON keys at any depth, `NaN`/`Infinity`/`-Infinity`, invalid Unicode scalar escapes in TOML fallback parser, non-UTF-8 bytes, directory `--config-path`) AND unsafe values (relative paths, control/shell chars, forbidden keywords, system python `/usr/bin/python*` & `/bin/python*`, invalid `--server-name`)
  - `4` (`EXIT_CONFLICT`): conflict without `--backup` (fail-closed, zero writes)
- **Strict JSON & TOML parsing**:
  - `_parse_strict_json` shared across `--check`, `--apply`, and `--remove` preserves exact RFC 8259 numeric literals via immutable `_JsonRawNumber` (`parse_float=_JsonRawNumber`, `parse_int=_JsonRawNumber`), rejects `NaN`/`Infinity`/`-Infinity` via `parse_constant` and duplicate keys at any nesting level via `object_pairs_hook`; `_dumps_strict_json` + `_serialize_and_verify_json` serialize, verify UTF-8 encodability, re-parse strictly, and assert non-target entries are unchanged BEFORE `--check`/`conflict`/`--dry-run`/`create_backup_file`/`atomic_write_text`.
  - `_TomlParser` enforces ASCII-only (`re.ASCII` + explicit `[0-9]` / `BARE_KEY_CHARS`) TOML 1.0 lexical rules, rejects surrogate (`0xD800..0xDFFF`) and out-of-range (`> 0x10FFFF`) `\u`/`\U` escapes, DEL (`0x7F`) in comments, newlines/comments/trailing commas inside inline tables, leap-second `60` (`0..59` matching `tomllib`), non-ASCII/bare-CR blank files, and reopening explicit `[table]` headers via dotted keys with `ConfigParseError` (`EXIT_PREFLIGHT = 3`) in the fallback no-`tomllib` path.
- **Modes & stdout tokens**:
  - `--check`: `unchanged` | `config-absent` | `missing` | `conflict`
  - `--apply` (default): `created` | `updated` | `unchanged` (atomic temp+`fsync`+`os.replace`, `0600` on create, mode-preserving on update, `.bak.<epoch>[.<n>]` when `--backup` modifies an existing file)
  - `--remove`: `removed` | `absent` (idempotent; `--ac-python`/`--ac-root`/`--ac-local-config` optional; removes only `<server_name>` across JSON `mcpServers` and TOML sections/subtables/dotted-KVs/inline-table while preserving all other entries, comments, and formatting; self-validates generated TOML against original parsed root before replacing)

## Round 2 Audit Fixes (R1 -> R2)
- **B1**: Aligned exit codes to `0`/`1`/`2`/`3`/`4` (`EXIT_OK`/`EXIT_ERROR`/`EXIT_USAGE`/`EXIT_PREFLIGHT`/`EXIT_CONFLICT`) across `lib/ac_mcp_config.py` and `tests/test_installer_mcp_config.py`, plus added `test_io_error_exits_1`.
- **B2**: Required explicit `--ac-local-config` for `--check`/`--apply` in `parse_args`, `validate_inputs`, and `build_expected_entry`; updated tests to assert exit `2` and zero writes when omitted.
- **B3**: Added shared `_parse_strict_json` rejecting `NaN`/`Infinity`/`-Infinity` and duplicate keys at any depth, `allow_nan=False` on `json.dumps`, and `test_strict_json_rejects_nan_infinity_and_duplicate_keys` covering `--check`, `--apply`, `--apply --backup`, and `--remove`.
- **B4**: Added Unicode scalar range validation in `_TomlParser._parse_basic_string` for `\u`/`\U` escapes and `test_toml_fallback_parser_rejects_invalid_unicode_escapes` covering both `monkeypatch(tomllib=None)` and real `/usr/bin/python3` (3.9.6) subprocesses.
- **Hygiene**: Removed trailing blank line at EOF in `tests/test_installer_mcp_config.py`; `git diff --check` exits `0`.

## Round 3 Audit Fixes (R2 -> R3)
- **B1 (TOML 1.0 fallback strictness in `_TomlParser`)**:
  - `_skip_comment_to_eol`: rejects DEL (`0x7F`) in addition to C0 control chars (except `\t`).
  - `_parse_inline_table`: replaced `_skip_ws_nl_comments()` with `_skip_hws()` so inline tables stay strictly single-line (no newlines, no comments), and disallowed trailing commas (`x={a=1,}`) while keeping valid empty `{}` / `{ \t }` and single-line `{ a = 1, b = "ok" }`.
  - `_insert_dotted`: rejects reopening an explicitly defined `[table]` header via dotted keys (`[a.b]\nc = 1\n[a]\nb.d = 2\n`).
  - Added `test_toml_fallback_parser_enforces_inline_table_and_comment_strictness` covering `tomllib=None` and real `/usr/bin/python3` (3.9.6) across `--check`, `--apply`, `--apply --backup`, and `--remove` (asserting exit `3`, zero byte changes, zero `.bak.*` files) plus valid single-line `{}` / `{ a = 1, b = "ok" }`.
- **Suggestion 1 (`test_io_error_exits_1`)**: Removed `if os.geteuid() == 0: return`; now always tests deterministic parent-is-regular-file I/O error (`exit 1`) regardless of UID, plus read-only dir when non-root.

## Round 4 Audit Fixes (R3 -> R4)
- **B1 (TOML 1.0 ASCII-only lexical strictness in `_TomlParser`)**:
  - Replaced all `\d` with explicit `[0-9]` in `DATE_OR_TIME_RE`, `DATETIME_PARTS_RE`, and compiled `LOCAL_DATE_RE` (replacing inline `re.fullmatch(r"^\d{4}-\d{2}-\d{2}$", token)`), and added `re.ASCII` to all compiled regexes.
  - Replaced `.isalnum()` in `_parse_single_key` with explicit ASCII `BARE_KEY_CHARS` (`[A-Za-z0-9_-]`) scanning.
  - Tightened `_validate_toml_datetime` second range to `0..59` (matching stdlib `tomllib.loads`), and restricted blank-file detection to strict TOML/JSON ASCII whitespace (`_is_blank_toml` rejecting bare `\r`, `\x0c`, `\u00a0`; `raw.strip(" \t\r\n") == ""` for JSON).
  - Added `test_toml_fallback_parser_enforces_ascii_lexical_strictness` covering `tomllib=None` and real `/usr/bin/python3` (3.9.6) across `--check`, `--apply`, `--apply --backup`, and `--remove` for fullwidth/non-ASCII dates, times, datetimes, ints, floats, bare keys, `second=60`, and bare-CR/NBSP files (asserting exit `3`, original bytes unchanged, zero `.bak.*` files), plus in-suite `tomllib.loads` differential parity checks.
- **Suggestion I1 (`test_stdlib_isolated_python_compatibility`)**: Added `_probe_python_interpreter` to explicitly probe, assert (`>= 3.9.0`, `has_tomllib == (ver >= 3.11.0)`), and print the exact tested interpreter path, version, and `tomllib` availability rather than silently masking it under a hardcoded "py39" test name.

## Round 5 Audit Fixes (R4 -> R5)
- **B1 (Exact JSON numeric literal preservation)**:
  - Added immutable `_JsonRawNumber` (validating RFC 8259 syntax via `JSON_NUMBER_RE`) and passed `parse_float=_JsonRawNumber` and `parse_int=_JsonRawNumber` in `_parse_strict_json` so unrelated JSON numbers (`9007199254740993.0`, `0.1234567890123456789`, `1e400`, `-0.0`, `-0`, `1e-400`, and arbitrary-length integers) are preserved verbatim with zero IEEE-754 precision loss or overflow.
  - Added pure-stdlib recursive `_dumps_strict_json(value, indent=2)` emitting `_JsonRawNumber.raw` verbatim, rejecting non-finite floats, non-string keys, circular references, and unsupported types with `ConfigParseError`.
- **B2 (Preflight JSON serialization & verification BEFORE backup/write)**:
  - Added `_serialize_and_verify_json` and `_verify_other_json_entries_preserved` in `handle_json` (created & updated paths) and `handle_json_remove` to serialize, verify UTF-8 encodability, re-parse strictly, and verify non-target entries BEFORE `--check`, `conflict`, `--dry-run`, `create_backup_file`, and `atomic_write_text`, wrapping unexpected `TypeError`/`ValueError`/`UnicodeEncodeError`/`RecursionError` into `ConfigParseError` (`EXIT_PREFLIGHT = 3`).
  - Hardened `handle_toml` / `_validate_generated_toml` / `_validate_removed_toml` to also validate UTF-8 encodability and preflight generated output before returning `conflict` or creating any backup.
- **Regression tests**: Added `test_json_preserves_exact_numeric_literals_across_apply_and_remove` and `test_json_serialization_failure_preflights_before_backup_and_write` (covering forced `ConfigParseError`/`ValueError` and lone UTF-16 surrogate `\uD800` across `--check`, `--dry-run`, `--apply --backup`, and `--remove --backup`).

## Round 6 Audit Fixes (R5 -> R6)
- **B1 (Stage write before backup & roll back backup on replace failure)**:
  - Hardened `create_backup_file()` to copy via a same-directory temp file (`.ac-mcp-bak.*.tmp`) with `os.fsync`, `shutil.copystat`, and atomic `os.replace`, unlinking the temp file on any error so failed backups never leave partial `.bak.*` files.
  - Added `_commit_text_with_optional_backup(real_path, content, backup)` which stages `content` to a same-directory temp file (write + flush + `os.fsync` + `os.chmod`) BEFORE creating any backup, creates the backup only after staging succeeds, and on any failure (staging, backup creation, or final `os.replace`) unlinks any newly created `.bak.*` file, unlinks the staged temp file, and removes any newly created empty parent directories.
  - Updated all 6 write sites (`handle_json` created/updated, `handle_json_remove`, `handle_toml` created/updated, `handle_toml_remove`) to call `_commit_text_with_optional_backup()`, and delegated `atomic_write_text()` to `_commit_text_with_optional_backup(..., backup=False)`.
  - Added `test_write_staging_failure_skips_backup_and_cleans_artifacts` and `test_backup_and_replace_failure_rolls_back_all_written_files` covering JSON and TOML across `--apply --backup` (existing & blank files) and `--remove --backup` for staging `ENOSPC`, mid-backup-copy `ENOSPC`, final `os.replace` failure after backup creation, and new-file nested-directory rollback.

## Verification Evidence
- Diff hygiene: `git diff --check` -> exit `0`.
- Pytest: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_mcp_config.py` -> `19 passed in 11.54s` (0 warnings, 0 skips; also verified with `--junitxml`).
- Stdlib isolated compatibility: verified `/usr/bin/python3 -B -I lib/ac_mcp_config.py --help` (Python 3.9.6, exit `0`), isolated Python 3.9.6 `_commit_text_with_optional_backup(..., backup=True)` smoke test, and subprocess tests under both `/usr/bin/python3 -B -I` (Python 3.9.6, no `tomllib`) and `/Users/eason/.cache/agent-context-py314-venv/bin/python -B -I` (Python 3.14.10).
- Differential check against `tomllib.loads`: 270 TOML 1.0 lexical & structural edge cases checked, 0 mismatches.
- BDD RED evidence: `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m2.md` (exit `0`, all 3 cases failed at `7847c84`).
- BDD partial GREEN verification (Round 6 at `afe6aa5`): `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/bdd-m2.md` (exit `3`, 3/3 specified cases passed, 0 failed).

## Notes for Downstream Milestones (M3–M6)
- `lib/ac_mcp_config.py` enforces `FORBIDDEN_KEYWORDS` (`--trust-process-cwd-for`, `rebuild`, `reconcile`, `index`, `worker`) as substring checks on path/name arguments (aligned with `workflow/lib/ac_mcp_config.py`). Downstream pytest tests passing `tmp_path` into `ac_mcp_config.py` should avoid those literal substrings in the pytest function name (e.g., use `sync` instead of `rebuild` in `test_ACINS_S05_2_...`) so pytest's `tmp_path` directory name does not trip exit code `3`.
- `ACINS_S02_4` was intentionally left unregistered in `docs/acceptance/agent-neutral-installer.tests.md` for M3 integration tests.
