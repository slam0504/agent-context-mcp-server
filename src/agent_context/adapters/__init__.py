"""Source adapters: enumerate -> read_snapshot -> parse (spec 3.1, 3.5)."""
from __future__ import annotations

from agent_context.adapters.artifacts import RememberNotesAdapter, SuperpowersDocsAdapter
from agent_context.adapters.base import Adapter
from agent_context.adapters.codex import CodexRawMemoriesAdapter, CodexRolloutSummariesAdapter
from agent_context.adapters.memory import ApprovedMemoryAdapter, ClaudeAutoMemoryAdapter, ReviewMemoryAdapter

ADAPTERS: dict[str, Adapter] = {
    "approved_memory": ApprovedMemoryAdapter(),
    "review_memory": ReviewMemoryAdapter(),
    "claude_auto_memory": ClaudeAutoMemoryAdapter(),
    "superpowers_docs": SuperpowersDocsAdapter(),
    "remember_notes": RememberNotesAdapter(),
    "codex_rollout_summaries": CodexRolloutSummariesAdapter(),
    "codex_raw_memories": CodexRawMemoriesAdapter(),
}
