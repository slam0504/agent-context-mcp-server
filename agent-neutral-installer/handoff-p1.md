# M1 Handoff: Adapter Registry & Shared Shell Library

- **Branch**: `feat/agent-neutral-installer-p1-registry` (pushed to `origin`)
- **HEAD SHA**: `ae404bfcc666638d2008a9830764f8e194d88235` (Round 2 fix for Audit B1; Round 1 was `d6c02d8628be9e77fc42e36783ec7d037a37ea34`)
- **RED Commit SHA**: `27760be1390fda446ddfa24cf715594b9b3af471`

## Files Created / Modified

1. `agents.d/agy.sh` — built-in Antigravity (AGY) adapter (`json`, hooks=`no`, empty `source_kinds`).
2. `agents.d/claude.sh` — built-in Claude Code adapter (`json`, hooks=`yes`, `claude_auto_memory`).
3. `agents.d/codex.sh` — built-in Codex adapter (`toml`, hooks=`no`, `codex_rollout_summaries codex_raw_memories`).
4. `lib/installer-lib.sh` — Bash 3.2 compatible registry & utility library (`ac_repo_root`, `ac_agents_dir`, `ac_valid_agent_id`, `ac_agent_list`, `ac_agent_exists`, `ac_load_agent`, 6 `ac_agent_*` accessors, `ac_trim_ws`, `ac_csv_has`, `ac_strip_trailing_slash`, `ac_python_bin`, `ac_resolve_cli_bin`, `ac_normalize_agents_csv`).
5. `tests/installer_support.py` — shared test helpers (`REPO_ROOT`, `run_bash`, `make_isolated_home`, `tree_hashes`, `record_data_source`).
6. `tests/test_installer_registry.py` — BDD (`ACINS_S01_1`..`ACINS_S01_3`) + helper unit tests.
7. `docs/acceptance/agent-neutral-installer.tests.md` — registered `ACINS_S01_1`, `ACINS_S01_2`, `ACINS_S01_3` under `## ACINS_S01`.

## Verification Commands & Outputs

- **RED (`ac_trace.py --red`)**:
  - Command: `PYTHONDONTWRITEBYTECODE=1 python3 /Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py --red ACINS_S01_1 ACINS_S01_2 ACINS_S01_3 --spec docs/acceptance/agent-neutral-installer.md --approval /Users/eason/playground/project/agent-context-mcp-server-records/agent-neutral-installer/acceptance-approval-v1.md --manifest docs/acceptance/agent-neutral-installer.tests.md --tests tests --cmd "PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_registry.py --junitxml={junit_dir}/junit.xml" --report /Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m1.md`
  - Result: exit `0` (`結論：通過`; pytest exited `1` with real `AssertionError` on all 3 cases at `27760be1390fda446ddfa24cf715594b9b3af471`).
- **Bash 3.2 Syntax & Forbidden Construct Check**:
  - `bash -n agents.d/*.sh lib/installer-lib.sh` -> exit `0`
  - `! grep -nE 'declare -A|mapfile|readarray' agents.d/*.sh lib/*.sh` -> exit `0`
- **Pytest (GREEN)**:
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_registry.py`
  - Output: `5 passed in 8.62s` (0 skipped, 0 warnings).
- **Partial BDD Run (`ac_trace.py --run`)**:
  - Command: `PYTHONDONTWRITEBYTECODE=1 python3 /Users/eason/playground/workflow/bdd-acceptance/tools/ac_trace.py --run --cases ACINS_S01_1 ACINS_S01_2 ACINS_S01_3 --spec docs/acceptance/agent-neutral-installer.md --approval /Users/eason/playground/project/agent-context-mcp-server-records/agent-neutral-installer/acceptance-approval-v1.md --manifest docs/acceptance/agent-neutral-installer.tests.md --tests tests --cmd "PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_registry.py --junitxml={junit_dir}/junit.xml" --red-evidence /Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m1.md --report /Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/run-m1.md`
  - Result: exit `3` (expected partial acceptance code; `結論：通過`, `通過 3 個、未通過 0 個` at `d6c02d8628be9e77fc42e36783ec7d037a37ea34`).
- **Working Tree**: `git status --porcelain --untracked-files=all` empty.

## Round 2 Fix (Audit B1)

- **Commit**: `ae404bfcc666638d2008a9830764f8e194d88235` — `fix: clear stale agent adapter functions on reload and failure (audit r1)`
- **Changes**:
  - `lib/installer-lib.sh`: Added `_ac_unset_agent_funcs`, invoked at the start of `ac_load_agent` before sourcing and before every `return 1` path; updated `_ac_agent_call` to always validate/reload via `ac_load_agent "$id" || return 1` before calling `agent_${id}_${field}`.
  - `tests/test_installer_registry.py`: Added `test_reload_incomplete_adapter_does_not_reuse_stale_functions` and `test_getter_fails_after_partial_adapter_load_failure` (no case IDs in names; existing `test_ACINS_S01_*` tests unchanged).
- **Round 2 Verification**:
  - `bash -n agents.d/*.sh lib/installer-lib.sh` -> exit `0`
  - `! grep -nE 'declare -A|mapfile|readarray' agents.d/*.sh lib/*.sh` -> exit `0`
  - `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_registry.py` -> `7 passed in 0.86s`
  - `ac_trace.py --run --cases ACINS_S01_1 ACINS_S01_2 ACINS_S01_3 ...` -> exit `3` (`結論：通過`, `通過 3 個、未通過 0 個` at `ae404bfcc666638d2008a9830764f8e194d88235`)
  - `git status --porcelain --untracked-files=all` empty; pushed to `origin/feat/agent-neutral-installer-p1-registry`.
