# Handoff: Milestone M3 (`feat/agent-neutral-installer-p3-mcp-wrapper`)

## Branch & Commits
- Branch: `feat/agent-neutral-installer-p3-mcp-wrapper` (branched from `agent-neutral-installer-base-v3`)
- Red commit: `cb92ebd7ecf83712239378bc486a7593c28acc4f` (`test: add failing BDD tests for M3 MCP shell wrapper`)
- Green HEAD (Round 1): `f96a45fa57fcc9be89e194fa72a9ecc05839c73c` (`feat(installer): add multi-agent MCP config shell wrapper with full preflight`)
- Round 2 HEAD: `7a528ffc71b78bd55a17c80253bd2bdbc0d1b54a` (`fix(installer): preflight target ancestor directories before multi-agent MCP writes (audit r1)`)
- Round 3 HEAD: `1d02579eb34562d50ee7947da003e593e33fc494` (`fix(installer): preflight resolved symlink targets and add multi-agent rollback (audit r2)`)
- Round 4 HEAD: `625ef54ee4af02556f3e472eab9dcfd770409559` (`fix(installer): preserve rescue snapshots and backups when rollback fails (audit r3)`)

## Files Created / Modified
- `lib/ac-mcp-config.sh` (created/updated): Bash 3.2 compatible multi-agent MCP config shell wrapper (`ac_mcp_config_path`, `ac_mcp_check_agent`, `ac_mcp_status_agents`, `ac_mcp_preflight_agents`, `ac_mcp_apply_agents`, `ac_mcp_remove_agents`), with `_ac_mcp_preflight_target_path` checking both surface and `os.path.realpath` resolved target ancestors/writability, pre-mutation snapshot & mid-loop multi-agent rollback (`_ac_mcp_prepare_snapshots`, `_ac_mcp_record_snapshot`, `_ac_mcp_restore_snapshot` restoring original file/dirs before removing newly created `.bak.*`, `_ac_mcp_finish_rollback` preserving `rollback_dir` and reporting rescue path on any restore failure, and `_ac_mcp_rollback_on_error` surfacing rollback errors while preserving original exit codes), and `_ac_mcp_split_csv` (no here-strings `<<<`)
- `tests/test_installer_mcp_wrapper.py` (created/updated): 13 tests covering `ACINS_S02_4`, Bash 3.2 compat, path resolution, JSON/TOML apply & idempotency, dry-run (verifying both file hashes and directory list), `--backup`, read-only `--status`, `--remove` preflight/dry-run/apply, `AC_AGENTS_DIR` custom adapter, invalid/empty CSV handling, `test_multi_agent_apply_preflights_non_directory_ancestor_zero_writes`, `test_multi_agent_apply_preflights_dangling_symlink_into_readonly_dir_zero_writes`, `test_multi_agent_apply_rolls_back_earlier_agent_if_later_write_fails`, and `test_rollback_failure_preserves_snapshot_and_backup`
- `docs/acceptance/agent-neutral-installer.tests.md` (modified in Round 1): added `ACINS_S02_4` mapping under `## ACINS_S02`

## Verification Evidence
- Syntax & Bash 3.2 check: `for f in agents.d/*.sh lib/*.sh; do bash -n "$f" || exit 1; done`, `! grep -nE 'declare -A|mapfile|readarray' agents.d/*.sh lib/*.sh`, and `! grep -n '<<<' lib/ac-mcp-config.sh` -> exit `0`
- Pytest: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_mcp_wrapper.py` -> `13 passed in 25.57s` (0 warnings, 0 skips)
- BDD red evidence (`ACINS_S02_4` at `cb92ebd`): `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m3.md` -> exit `0`
- BDD partial run (`ACINS_S02_4` at `625ef54ee4af02556f3e472eab9dcfd770409559`): `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/bdd-m3.md` -> exit `3` (`結論：通過`, `通過 1 個、未通過 0 個`)
