"""Permission, structure, case-coverage, integrity, and git-isolation checks for frozen local datasets."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from agent_context.evalkit.cases import MODES, PARTITIONS, load_cases

REQUIRED_FILES = ("manifest.yaml", "cases.yaml", "index.sqlite3")
REQUIRED_DIRS = ("config",)
ALLOWED_UNREGISTERED_TOP_DIRS = frozenset({"raw", "results"})
FORBIDDEN_SIDECAR_SUFFIXES = ("-wal", "-shm")
DIR_MODE = 0o700
FILE_MODE = 0o600


@dataclass(frozen=True)
class CheckItem:
    """Result of one validation group in a local dataset check."""

    name: str
    passed: bool
    detail: str
    errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LocalCheckReport:
    """Full validation report for a frozen local evaluation dataset."""

    dataset: str
    passed: bool
    checks: list[CheckItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset,
            "passed": self.passed,
            "checks": [c.to_dict() for c in self.checks],
            "errors": list(self.errors),
            "stats": dict(self.stats),
        }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rel_label(path: Path, root: Path) -> str:
    rel = path.relative_to(root).as_posix()
    return "." if rel == "" else rel


def _walk_nodes(dataset_dir: Path) -> tuple[list[Path], list[str]]:
    nodes: list[Path] = [dataset_dir]
    walk_errors: list[str] = []

    def _on_error(exc: OSError) -> None:
        walk_errors.append(f"unable to traverse {exc.filename or dataset_dir}: {exc.strerror or exc}")

    for dirpath, dirnames, filenames in os.walk(dataset_dir, topdown=True, onerror=_on_error, followlinks=False):
        current = Path(dirpath)
        for name in sorted(dirnames):
            nodes.append(current / name)
        for name in sorted(filenames):
            nodes.append(current / name)
    return nodes, walk_errors


def _check_permissions(dataset_dir: Path) -> CheckItem:
    nodes, errors = _walk_nodes(dataset_dir)
    checked = 0
    for node in nodes:
        label = _rel_label(node, dataset_dir)
        try:
            st = os.lstat(node)
        except OSError as exc:
            errors.append(f"cannot stat {label}: {exc}")
            continue
        checked += 1
        mode = stat.S_IMODE(st.st_mode)
        if stat.S_ISLNK(st.st_mode):
            errors.append(f"symlink not allowed in frozen dataset: {label}")
        elif stat.S_ISDIR(st.st_mode):
            if mode != DIR_MODE:
                errors.append(f"directory {label} has mode {mode:04o}, expected {DIR_MODE:04o}")
        elif stat.S_ISREG(st.st_mode):
            if mode != FILE_MODE:
                errors.append(f"file {label} has mode {mode:04o}, expected {FILE_MODE:04o}")
        else:
            errors.append(f"unsupported file type at {label}")

    passed = not errors
    detail = f"checked {checked} entries (dirs=0700, files=0600)" if passed else f"{len(errors)} permission issue(s)"
    return CheckItem(name="permissions", passed=passed, detail=detail, errors=tuple(errors))


def _check_structure(dataset_dir: Path) -> CheckItem:
    errors: list[str] = []
    for name in REQUIRED_FILES:
        if not (dataset_dir / name).is_file():
            errors.append(f"missing required file: {name}")
    for name in REQUIRED_DIRS:
        if not (dataset_dir / name).is_dir():
            errors.append(f"missing required directory: {name}/")
    passed = not errors
    detail = "all required entries present" if passed else f"{len(errors)} missing entry(ies)"
    return CheckItem(name="structure", passed=passed, detail=detail, errors=tuple(errors))


def _check_cases(
    dataset_dir: Path,
    *,
    min_positive: int,
    min_auto_negative: int,
    min_rank_constraints: int,
) -> tuple[CheckItem, dict[str, Any]]:
    cases_path = dataset_dir / "cases.yaml"
    stats: dict[str, Any] = {
        "total_cases": 0,
        "positive_cases": 0,
        "auto_negative_cases": 0,
        "rank_constraints": 0,
        "partition_mode_counts": {p: {m: 0 for m in MODES} for p in PARTITIONS},
    }
    if not cases_path.is_file():
        err = "missing cases.yaml; cannot compute case statistics"
        return CheckItem(name="cases", passed=False, detail=err, errors=(err,)), stats

    try:
        cases = load_cases(cases_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        err = f"failed to load cases.yaml: {exc}"
        return CheckItem(name="cases", passed=False, detail=err, errors=(err,)), stats

    counts: dict[str, dict[str, int]] = {p: {m: 0 for m in MODES} for p in PARTITIONS}
    positives = 0
    auto_negatives = 0
    rank_constraints = 0
    for case in cases:
        counts[case.partition][case.mode] += 1
        if case.expected_content_groups:
            positives += 1
        elif case.mode == "auto":
            auto_negatives += 1
        rank_constraints += len(case.rank_constraints)

    stats = {
        "total_cases": len(cases),
        "positive_cases": positives,
        "auto_negative_cases": auto_negatives,
        "rank_constraints": rank_constraints,
        "partition_mode_counts": counts,
    }

    errors: list[str] = []
    if positives < min_positive:
        errors.append(f"positive cases {positives} < required {min_positive}")
    if auto_negatives < min_auto_negative:
        errors.append(f"auto negative cases {auto_negatives} < required {min_auto_negative}")
    for partition in PARTITIONS:
        for mode in MODES:
            if counts[partition][mode] < 1:
                errors.append(f"partition {partition!r} is missing {mode!r} cases")
    if rank_constraints < min_rank_constraints:
        errors.append(f"rank_constraints count {rank_constraints} < required {min_rank_constraints}")

    passed = not errors
    detail = (
        f"total={len(cases)}, positive={positives}, auto_negative={auto_negatives}, rank_constraints={rank_constraints}"
    )
    return CheckItem(name="cases", passed=passed, detail=detail, errors=tuple(errors)), stats


def _check_sidecars(dataset_dir: Path) -> CheckItem:
    nodes, errors = _walk_nodes(dataset_dir)
    for node in nodes:
        if node == dataset_dir:
            continue
        if node.name.endswith(FORBIDDEN_SIDECAR_SUFFIXES):
            errors.append(f"forbidden sqlite sidecar file present: {_rel_label(node, dataset_dir)}")
    passed = not errors
    detail = "no -wal/-shm sidecars found" if passed else f"{len(errors)} sidecar issue(s)"
    return CheckItem(name="sidecars", passed=passed, detail=detail, errors=tuple(errors))


def _is_safe_relative_posix(name: str) -> bool:
    if not isinstance(name, str) or not name or name == ".":
        return False
    pure = PurePosixPath(name)
    return bool(pure.parts) and not pure.is_absolute() and ".." not in pure.parts


def _check_manifest_integrity(dataset_dir: Path) -> tuple[CheckItem, int]:
    manifest_path = dataset_dir / "manifest.yaml"
    if not manifest_path.is_file():
        err = "missing manifest.yaml; cannot verify file SHA-256 digests"
        return CheckItem(name="manifest_integrity", passed=False, detail=err, errors=(err,)), 0

    try:
        manifest = yaml.safe_load(manifest_path.read_bytes())
    except (OSError, yaml.YAMLError) as exc:
        err = f"failed to parse manifest.yaml: {exc}"
        return CheckItem(name="manifest_integrity", passed=False, detail=err, errors=(err,)), 0

    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        err = "manifest.yaml must be a mapping containing a 'files' mapping"
        return CheckItem(name="manifest_integrity", passed=False, detail=err, errors=(err,)), 0

    files_map: dict[str, Any] = manifest["files"]
    errors: list[str] = []
    verified = 0
    for rel_name, expected_sha in files_map.items():
        if not _is_safe_relative_posix(rel_name) or not isinstance(expected_sha, str):
            errors.append(f"invalid manifest.files entry: {rel_name!r}")
            continue
        target = dataset_dir / rel_name
        if not target.is_file():
            errors.append(f"manifest file missing: {rel_name}")
            continue
        try:
            actual_sha = _sha256_file(target)
        except OSError as exc:
            errors.append(f"cannot read manifest file {rel_name}: {exc}")
            continue
        if actual_sha != expected_sha:
            errors.append(f"SHA-256 mismatch for {rel_name}: expected {expected_sha}, got {actual_sha}")
            continue
        verified += 1

    nodes, walk_errors = _walk_nodes(dataset_dir)
    errors.extend(walk_errors)
    for node in nodes:
        if node == dataset_dir or not node.is_file():
            continue
        rel = node.relative_to(dataset_dir)
        if rel.parts[0] in ALLOWED_UNREGISTERED_TOP_DIRS or rel == Path("manifest.yaml"):
            continue
        rel_posix = rel.as_posix()
        if rel_posix not in files_map:
            errors.append(f"unregistered file not listed in manifest.files: {rel_posix}")

    passed = not errors
    detail = (
        f"verified {verified} manifest file(s) with no unregistered extras"
        if passed
        else f"{len(errors)} integrity issue(s)"
    )
    return CheckItem(name="manifest_integrity", passed=passed, detail=detail, errors=tuple(errors)), verified


def _resolve_git_root(dataset_dir: Path, repo_root: Path | None) -> tuple[Path | None, str | None]:
    if repo_root is not None:
        try:
            resolved = repo_root.resolve()
        except OSError as exc:
            return None, f"cannot resolve specified repo_root {repo_root}: {exc}"
        if not resolved.exists() or not resolved.is_dir():
            return None, f"specified repo_root does not exist or is not a directory: {repo_root}"
        if not (resolved / ".git").exists():
            return None, f"specified repo_root is not a git repository (missing .git): {repo_root}"
        return resolved, None

    ds_resolved = dataset_dir.resolve()
    for candidate in (ds_resolved, *ds_resolved.parents):
        if (candidate / ".git").exists():
            return candidate, None
    return None, f"no git repository found for dataset (searched upward from {ds_resolved})"


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def _check_git_isolation(dataset_dir: Path, repo_root: Path | None) -> tuple[CheckItem, bool, str | None]:
    git_root, resolve_err = _resolve_git_root(dataset_dir, repo_root)
    if resolve_err is not None or git_root is None:
        err = resolve_err or "no git repository found for dataset"
        return CheckItem(name="git_isolation", passed=False, detail=err, errors=(err,)), False, None

    ds_resolved = dataset_dir.resolve()
    if not ds_resolved.is_relative_to(git_root):
        err = f"dataset path {ds_resolved} is outside repo_root {git_root}"
        return (
            CheckItem(name="git_isolation", passed=False, detail=err, errors=(err,)),
            False,
            str(git_root),
        )

    rel_target = ds_resolved.relative_to(git_root).as_posix()
    target = "." if not rel_target else rel_target
    errors: list[str] = []
    try:
        ls_proc = _run_git(git_root, "ls-files", "--", target)
        if ls_proc.returncode != 0:
            errors.append(f"git ls-files failed (exit {ls_proc.returncode}): {ls_proc.stderr.strip()}")
        else:
            tracked = [line for line in ls_proc.stdout.splitlines() if line.strip()]
            if tracked:
                errors.append(f"dataset files are tracked by git (ls-files): {', '.join(tracked)}")

        st_proc = _run_git(git_root, "status", "--porcelain", "--", target)
        if st_proc.returncode != 0:
            errors.append(f"git status failed (exit {st_proc.returncode}): {st_proc.stderr.strip()}")
        else:
            dirty = [line for line in st_proc.stdout.splitlines() if line.strip()]
            if dirty:
                errors.append(f"dataset path is exposed in git status: {', '.join(dirty)}")
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append(f"git isolation check failed: {exc}")

    passed = not errors
    detail = (
        f"clean git isolation for {target} (ls-files and status empty)"
        if passed
        else f"{len(errors)} git isolation issue(s)"
    )
    return CheckItem(name="git_isolation", passed=passed, detail=detail, errors=tuple(errors)), True, str(git_root)


def check_local_dataset(
    dataset_dir: Path,
    *,
    min_positive: int = 20,
    min_auto_negative: int = 10,
    min_rank_constraints: int = 1,
    repo_root: Path | None = None,
) -> LocalCheckReport:
    """Validate permissions, structure, case coverage, SHA-256 integrity, sidecars, and git isolation."""
    if min_positive < 0 or min_auto_negative < 0 or min_rank_constraints < 0:
        raise ValueError("threshold arguments must be non-negative")

    dataset = Path(dataset_dir)
    if not dataset.exists() or not dataset.is_dir():
        err = f"dataset directory does not exist or is not a directory: {dataset}"
        item = CheckItem(name="structure", passed=False, detail=err, errors=(err,))
        return LocalCheckReport(dataset=str(dataset), passed=False, checks=[item], errors=[err], stats={})

    perm_item = _check_permissions(dataset)
    struct_item = _check_structure(dataset)
    cases_item, case_stats = _check_cases(
        dataset,
        min_positive=min_positive,
        min_auto_negative=min_auto_negative,
        min_rank_constraints=min_rank_constraints,
    )
    sidecar_item = _check_sidecars(dataset)
    integrity_item, manifest_verified = _check_manifest_integrity(dataset)
    git_item, git_checked, git_root_str = _check_git_isolation(dataset, repo_root)

    checks = [perm_item, struct_item, cases_item, sidecar_item, integrity_item, git_item]
    errors = [err for item in checks for err in item.errors]
    stats = {
        **case_stats,
        "manifest_files_verified": manifest_verified,
        "git_checked": git_checked,
        "git_repo_root": git_root_str,
    }
    return LocalCheckReport(
        dataset=str(dataset),
        passed=all(item.passed for item in checks) and not errors,
        checks=checks,
        errors=errors,
        stats=stats,
    )
