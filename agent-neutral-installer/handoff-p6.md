# Milestone M6 Handoff: `feat/agent-neutral-installer-p6-steps`

## 1. Branch & Commits
- Branch: `feat/agent-neutral-installer-p6-steps` (branched from `agent-neutral-installer-base-v2`, pushed to `origin/feat/agent-neutral-installer-p6-steps`)
- Red commit (tests + manifest): `b8ae1cacdc75e319ced141b341e963215c1d12d6` (`test: add failing BDD tests for M6 installer steps`)
- Green commit (Round 1): `c520e6992443ac8e3814bfb66f51f640be1485fa` (`feat(installer): add Python/venv, rebuild, and capability-gated hooks steps`)
- Round 2 fix commit (HEAD): `fff9d5d50d1c9c51fec0532cb0e246fe77ba8b5e` (`fix(installer): guard dry-run venv stub and validate reused venv Python 3.13+ (audit r1)`)
- Working tree: clean (`git status --porcelain --untracked-files=all` is empty)

## 2. Files Created / Modified
- Created `lib/installer-steps.sh` (254 lines, Bash 3.2 compatible, no side effects on source, sources `lib/installer-lib.sh` only when functions are absent):
  - `ac_step_check_python [explicit_python]`: resolves candidate Python 3.13+ (`explicit` > `AC_INSTALL_PYTHON` > `python3.14` > `python3.13` > `python3`), verifies `sys.version_info >= (3, 13)`, fails with exit code `3` and actionable `Python 3.13+` stderr guidance when missing or `< 3.13`.
  - `ac_step_venv_python <venv_dir> <base_python>`: resolves `<venv_dir>/bin/python` if executable else `<base_python>`.
  - `ac_step_setup_venv <repo_root> <venv_dir> <base_python> <dry_run>`: supports `AC_INSTALL_SKIP_VENV=1`, `AC_INSTALL_VENV_CMD`, `AC_INSTALL_SKIP_PIP=1`, `AC_INSTALL_PIP_CMD`, dry-run preview, `<base_python> -m venv <venv_dir>`, and `pip install -e <repo_root>[mcp]`.
  - `ac_step_rebuild_index <ac_python> <repo_root> <config_dir> <local_config> <dry_run>`: supports `AC_INSTALL_SKIP_REBUILD=1`, dry-run preview, `AC_INSTALL_REBUILD_CMD`, and `PYTHONPATH=<repo_root>/src <ac_python> -B -m agent_context.cli rebuild --config-dir <config_dir> --local-config <local_config>`.
  - `ac_step_apply_hooks <agents_csv> <home_dir> <ac_python> <repo_root> <config_dir> <local_config> <enable_hooks> <dry_run> <backup>`: skips cleanly when `enable_hooks` is `0`/`no`; checks `ac_agent_hooks_support` per selected agent, skips non-hook agents (`agy`, `codex`) without touching files, and runs `scripts/apply_claude_hooks.py` via `ac_python_bin` helper while passing `--ac-python <ac_python>` (plus `--dry-run` / `--backup`).
- Created `tests/test_installer_steps.py` (3 BDD cases: `ACINS_S05_1`, `ACINS_S05_2`, `ACINS_S05_3`).
- Updated `docs/acceptance/agent-neutral-installer.tests.md` under `## ACINS_S05`.

## 3. Verification Results
- `bash -n` across `agents.d/*.sh`, `lib/installer-lib.sh`, `lib/installer-steps.sh` and forbidden Bash 4+ syntax check (`declare -A|mapfile|readarray`): PASS (exit `0`).
- `/usr/bin/python3 -B scripts/apply_claude_hooks.py --help`: PASS (exit `0`).
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_steps.py tests/scripts/test_apply_claude_hooks.py`: `22 passed in 4.00s` (0 warnings, 0 skips; also `22 passed in 4.33s` without `PYTHONDONTWRITEBYTECODE=1`).
- Red evidence (`ac_trace.py --red ACINS_S05_1 ACINS_S05_2 ACINS_S05_3`): PASS (exit `0`), report at `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m6.md`.
- Partial BDD check (`ac_trace.py --run --cases ACINS_S05_1 ACINS_S05_2 ACINS_S05_3`): PASS (exit `3`, 3/3 passed, HEAD `fff9d5d50d1c9c51fec0532cb0e246fe77ba8b5e`), report at `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/bdd-m6.md`.

## 4. Round 2 Audit Fixes (`fff9d5d50d1c9c51fec0532cb0e246fe77ba8b5e`)
- **Blocking 1 (`lib/installer-steps.sh`)**: Moved `dry_run = "1"` check before `AC_INSTALL_VENV_CMD` in `ac_step_setup_venv` so dry-run never invokes `AC_INSTALL_VENV_CMD` or `AC_INSTALL_PIP_CMD`.
- **Blocking 2 (`lib/installer-steps.sh`)**: Validated existing `${venv_dir}/bin/python` via `ac_step_check_python "${venv_dir}/bin/python" >/dev/null || return $?` in both `ac_step_venv_python` and `ac_step_setup_venv` (prior to dry-run/reuse/pip), failing with exit `3` when `< 3.13`. Also isolated `PYTHONDONTWRITEBYTECODE=1` around internal Python checks (`_ac_python_is_313_plus`, `_ac_python_version_str`, `ac_python_bin` in `ac_step_apply_hooks`) so macOS Apple Python never writes `Library/Caches/com.apple.python` into isolated homes.
- **Tests (`tests/test_installer_steps.py`)**: Updated `default_venv/bin/python` stub in `test_ACINS_S05_2` to answer `-c` version probes cleanly without weakening any `test_ACINS_S05_*` assertions; added regression tests `test_setup_venv_dry_run_does_not_invoke_venv_cmd_stub` and `test_setup_venv_rejects_existing_venv_below_python_313`.
