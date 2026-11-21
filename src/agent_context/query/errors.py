"""Structured query errors shared by the CLI, MCP server and hook adapters.

Messages must never contain absolute paths (spec 7.5: MCP responses carry none).
"""

CONFLICTING_PROJECT_ARGUMENTS = "conflicting_project_arguments"
INVALID_ARGUMENTS = "invalid_arguments"
NOT_FOUND = "not_found"
NOT_REPRESENTATIVE = "not_representative"
INDEX_UNAVAILABLE = "index_unavailable"
DEADLINE_EXCEEDED = "deadline_exceeded"


class QueryError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
