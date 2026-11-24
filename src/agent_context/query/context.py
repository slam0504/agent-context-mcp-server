"""Host adapter: turn a caller's cwd or explicit project into a ProjectContext (spec 7.5)."""
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal

from agent_context.config.models import Overrides
from agent_context.ownership.resolver import ProjectResolver
from agent_context.query.errors import CONFLICTING_PROJECT_ARGUMENTS, INVALID_ARGUMENTS, QueryError


@dataclass(frozen=True)
class ProjectContext:
    source: Literal["cwd", "project", "process_cwd", "none"]
    project_ids: frozenset[str]
    trusted: bool

    # "No input" is NONE unless the caller vouches for a process cwd (Plan 4 D20).
    NONE: ClassVar["ProjectContext"]


ProjectContext.NONE = ProjectContext("none", frozenset(), False)


def resolve_project_context(
    *, cwd: str | None, project: str | None, overrides: Overrides, process_cwd: str | None = None,
) -> ProjectContext:
    """`process_cwd` is consulted only when neither `cwd` nor `project` is given; the caller decides
    whether it may be passed at all. An explicit `cwd` that cannot be trusted stays untrusted."""
    if cwd is not None and project is not None:
        raise QueryError(
            CONFLICTING_PROJECT_ARGUMENTS, "cwd and project are mutually exclusive; pass only one"
        )
    if project is not None:
        if project == "":
            raise QueryError(INVALID_ARGUMENTS, "project must not be empty")
        return ProjectContext("project", frozenset({project}), True)
    if cwd is not None:
        return _from_directory("cwd", cwd, overrides)
    if process_cwd is not None:
        return _from_directory("process_cwd", process_cwd, overrides)
    return ProjectContext.NONE


def _from_directory(source: Literal["cwd", "process_cwd"], directory: str, overrides: Overrides) -> ProjectContext:
    untrusted = ProjectContext(source, frozenset(), False)
    if not Path(directory).is_absolute():
        return untrusted
    try:
        session = ProjectResolver(overrides).session_context(Path(directory))
    except ValueError:
        # Not a valid path (e.g. embedded NUL): session_context only catches OSError.
        return untrusted
    if not session.trusted:
        return untrusted
    return ProjectContext(source, session.project_ids, True)
