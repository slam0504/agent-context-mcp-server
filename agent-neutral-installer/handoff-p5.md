# Milestone M5 Handoff: CLI Parser, Interactive Prompt, and Read-Only Status

- **Branch**: `feat/agent-neutral-installer-p5-cli` (branched from `agent-neutral-installer-base-v4`, pushed to `origin/feat/agent-neutral-installer-p5-cli`)
- **HEAD SHA**: `6d803dbb510ad92ac36295515c004b814796368a`
- **Status**: Complete (Audit R1 B1 fixed), verified, committed, and pushed. Working tree clean (`git status --porcelain --untracked-files=all` empty).

## Deliverables

1. `lib/installer-cli.sh` (488 lines)
   - Bash 3.2 compatible (`no declare -A`, `no mapfile/readarray`, `no <<<`, `no <<` heredoc); zero side effects on source; guards sourcing of `lib/installer-lib.sh` and `lib/ac-mcp-config.sh` when functions are not yet defined.
   - `ac_cli_usage [prog_name]`: prints full help via `printf '%s\n'` (no temp file / heredoc needed) covering all supported options (`--agents`, `--home`, `--config-dir`, `--local-config`, `--venv`, `--python`, `--approved-memory-dir`, `--review-memory-dir`, `--scan-root`, `--state-dir`, `--db-path`, `--with-hooks`, `--no-hooks`, `--skip-venv`, `--skip-rebuild`, `--non-interactive`, `--dry-run`, `--backup`, `--status`, `-h`, `--help`).
   - `ac_cli_reset_options`: initializes all `AC_OPT_*` globals plus `AC_SELECTED_AGENTS` and `AC_SELECTED_HOOKS` to defaults.
   - `ac_cli_parse_args "$@"`: parses `--flag val` and `--flag=val`, rejects unknown flags, unexpected positional arguments, missing/empty values (including `--flag --other` and `""`/`"   "`), boolean flags with `=value`, conflicting `--with-hooks` + `--no-hooks`, and `--non-interactive` without `--agents` (unless `--status` or `--help` is set) with exit `2` and zero writes.
   - `ac_cli_resolve_effective_home`: resolves `AC_OPT_HOME` > `HOME`, rejects empty or relative paths with exit `2`, strips trailing slashes.
   - `ac_cli_prompt_agents`: lists registered agents from `ac_agent_list` (respecting `AC_AGENTS_DIR`) with 1-based index, ID, label, and `cli_bin` (`found` / `not found`); validates `--agents` or interactive stdin (1-based numbers with leading-zero stripping and digit-length guard before arithmetic to prevent 64-bit integer overflow, IDs, mixed, deduplicated via `ac_normalize_agents_csv`), sets `AC_SELECTED_AGENTS`, exits `2` on EOF/empty/out-of-range/malformed/unknown input with zero writes.
   - `ac_cli_prompt_hooks <agents_csv>`: prompts `Enable hooks for supported agents (<list>)? [y/N]: ` only when at least one selected agent has `hooks_support=yes`, `--with-hooks`/`--no-hooks` is unset, and `AC_OPT_NON_INTERACTIVE=0`; sets `AC_SELECTED_HOOKS` (`yes`/`no`) or exits `2` on invalid response.
   - `ac_cli_run_status <repo_root> <home_dir> <ac_python> <config_dir> <local_config> [agents_csv]`: strictly read-only summary (`repo_root`, `config_dir`, `local_config`, `agents`) and `ac_mcp_status_agents` report (`config-absent`, `unchanged`, `missing`, `conflict`, `invalid`), propagating exit `3` on corrupt config and exit `2` on invalid `agents_csv`.

2. `tests/test_installer_cli.py` (773 lines, 74 tests)
   - No `ACINS_S04_` case IDs used (reserved for M7 `install.sh` registration in `docs/acceptance/agent-neutral-installer.tests.md`).
   - Includes regression tests for 64-bit overflowing and zero-padded out-of-range indices (`00`, `000`, `9223372036854775808`, `18446744073709551617`, `18446744073709551618`, `99999999999999999999999`, `1,18446744073709551617`).
   - Fully isolated via `tmp_path` and `make_isolated_home`, zero real home access, zero path leaks.

## Verification Results

- `for f in agents.d/*.sh lib/*.sh; do bash -n "$f" || exit 1; done`: **PASS**
- `! grep -nE 'declare -A|mapfile|readarray' agents.d/*.sh lib/*.sh`: **PASS**
- `! grep -n '<<<' lib/installer-cli.sh`: **PASS**
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_cli.py`: **74 passed in 7.02s** (0 warnings, 0 skips)

## Notes for M7 (`install.sh`)

- Call `ac_cli_parse_args "$@"` then branch on `AC_OPT_HELP` (`ac_cli_usage`) and `AC_OPT_STATUS` (`ac_cli_resolve_effective_home`, `ac_cli_run_status`).
- For install flow: resolve home via `ac_cli_resolve_effective_home`, call `ac_cli_prompt_agents` (reads `AC_SELECTED_AGENTS`), then `ac_cli_prompt_hooks "$AC_SELECTED_AGENTS"` (reads `AC_SELECTED_HOOKS`).
- `docs/acceptance/agent-neutral-installer.tests.md` was intentionally untouched; register `ACINS_S04_1..3` in M7 when `install.sh` is implemented.
