# Handoff: Milestone M4 (`feat/agent-neutral-installer-p4-sources-config`)

## Metadata
- **Branch**: `feat/agent-neutral-installer-p4-sources-config`
- **Base tag**: `agent-neutral-installer-base-v2`
- **Red commit**: `bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c`
- **Green HEAD**: `d7c4bbd7bc94e5365a4690d3df49d7a0e47d5db7` (Round 2 fix on top of Round 1 `b828a0f36391b2697cf1ec10e6d79f461d76a183`)
- **Red report**: `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/red-m4.md`
- **Partial BDD run report**: `/Users/eason/.gemini/antigravity-cli/brain/c7ec1682-8ba5-4a24-84d2-04bb308993ef/scratch/tw-agent-neutral/run-m4.md`

## Delivered Files
- `lib/ac_sources_config.py`: Python 3.9+ stdlib-only (`python3 -B -I` verified) `sources.local.yaml` generator & checker supporting `--output`, `--home`, `--source-kinds`, `--scan-root`, `--approved-memory-dir`, `--review-memory-dir`, `--state-dir`, `--db-path`, `--check`, `--apply`, `--dry-run`, `--backup`, fail-closed exit `3`/`4`, backup creation (`<output>.bak.<epoch>[.<n>]`), and atomic write (`os.fsync` + `os.replace`, `0600` for new files). Round 2 (Audit B1/B2): rejects YAML-unsafe characters (`< 0x20`, `0x7F..0x9F` incl. `U+0085`, surrogates `0xD800..0xDFFF`, `U+2028`, `U+2029`, `U+FFFE`, `U+FFFF`) at preflight with exit `3` and escapes double-quoted scalars via verified ASCII YAML escapes (`\uXXXX` / `\UXXXXXXXX`); defines and documents `DEFAULT_APPROVED_MEMORY_RELPATH` (`.config/agent-context/memories/approved`) and `DEFAULT_REVIEW_MEMORY_RELPATH` (`.config/agent-context/memories/review`) resolving Assumption 4 with `--approved-memory-dir` / `--review-memory-dir` overrides.
- `tests/test_installer_sources.py`: 22 tests covering `ACINS_S03_1`, `ACINS_S03_2`, idempotency, `--check`/`--dry-run` modes, `/usr/bin/python3 -B -I` (Python 3.9.6) execution with space/colon paths, exit `3` validation errors, YAML-unsafe Unicode/surrogate rejection, round-trip special/CJK/emoji paths through `load_config`, and default memory path + `ai-agent-config` override verification.
- `docs/acceptance/agent-neutral-installer.tests.md`: registered `ACINS_S03_1` and `ACINS_S03_2` under `## ACINS_S03`.

## Verification Results (Round 2 at `d7c4bbd7bc94e5365a4690d3df49d7a0e47d5db7`)
- `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/eason/.cache/agent-context-py314-venv/bin/python -m pytest -q -W error tests/test_installer_sources.py`: `22 passed in 1.74s` (0 warnings, 0 skips).
- `/usr/bin/python3 -B -I lib/ac_sources_config.py --help`: exited `0`.
- `ac_trace.py --run --cases ACINS_S03_1 ACINS_S03_2 --red-evidence .../red-m4.md --report .../run-m4.md`: exited `3` (partial BDD pass: `2/2` specified cases passed, `0` failed, red-evidence bound to `bcb0e21dc48e7b9f5db14e3dafc55557a0ff4f1c`).
- Working tree clean (`git status --porcelain --untracked-files=all` is empty) and pushed to `origin/feat/agent-neutral-installer-p4-sources-config`.
