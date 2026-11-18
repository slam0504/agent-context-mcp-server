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

    # No process-cwd fallback until spec 8.4 item 8 is verified: "no input" is NONE.
    NONE: ClassVar["ProjectContext"]


ProjectContext.NONE = ProjectContext("none", frozenset(), False)

_UNTRUSTED_CWD = ProjectContext("cwd", frozenset(), False)


def resolve_project_context(*, cwd: str | None, project: str | None, overrides: Overrides) -> ProjectContext:
    if cwd is not None and project is not None:
        raise QueryError(
            CONFLICTING_PROJECT_ARGUMENTS, "cwd and project are mutually exclusive; pass only one"
        )
    if project is not None:
        if project == "":
            raise QueryError(INVALID_ARGUMENTS, "project must not be empty")
        return ProjectContext("project", frozenset({project}), True)
    if cwd is None:
        return ProjectContext.NONE
    if not Path(cwd).is_absolute():
        return _UNTRUSTED_CWD
    try:
        session = ProjectResolver(overrides).session_context(Path(cwd))
    except ValueError:
        # Not a valid path (e.g. embedded NUL): session_context only catches OSError.
        return _UNTRUSTED_CWD
    if not session.trusted:
        return _UNTRUSTED_CWD
    return ProjectContext("cwd", session.project_ids, True)
