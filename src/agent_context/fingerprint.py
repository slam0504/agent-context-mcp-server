"""ingest_fingerprint: combined fingerprint of every input that can change what ingesting
a document produces (spec 3.7). A document is re-parsed when its content hash OR this
fingerprint changes; Plan 2b's reconcile is the actual consumer (Part B), this module only
defines the pure computation.

fingerprint_for()'s type hints for `plan`/`run` are PlannedRun/SourcePlan from
agent_context.pipeline. That import is TYPE_CHECKING-only (see below) deliberately: this
module has no runtime dependency on pipeline.py, while pipeline.py calls fingerprint_for()
at runtime -- making this module safe to import first and avoiding a circular import.

Item 5 (ownership resolver fingerprint) and item 7 (source root canonical setting) are
spec 3.7 additions beyond the original six-item skeleton contract (code review round 3):
item 5's slug-index-topology component lives inside
agent_context.ownership.resolver.ownership_resolver_fingerprint() (ProjectResolver.fingerprint
already returns it), not here -- this module just forwards whatever that property reports.
Item 7 (root_is_canonical) is new as of this fix: it decides a document's trust ceiling
(spec 2.4), so flipping a source root's `canonical` setting without changing the
fingerprint would leave an already-ingested document's authority stale.
"""
from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from agent_context.adapters.base import SourceFile
from agent_context.adapters.chunker import CHUNKER_VERSION, DEFAULT_CHUNK_MAX_CHARS
from agent_context.config.models import AppConfig

if TYPE_CHECKING:
    from agent_context.pipeline import PlannedRun, SourcePlan

# spec 3.7 item 6 ("schema parser version"): the frontmatter/YAML parsing rules in
# agent_context.metadata.frontmatter. Bump when those rules change in a way that could
# change a document's parsed metadata for the same bytes.
FRONTMATTER_PARSER_VERSION = "v1"


def ingest_fingerprint(
    *,
    adapter_version: str,
    chunker_version: str,
    chunk_max_chars: int,
    policy_hash: str,
    override_hash: str,
    ownership_fingerprint: str,
    parser_version: str,
    root_is_canonical: bool,
) -> str:
    """sha256 of the canonical JSON of all seven spec 3.7 components. Each is an
    independent axis: changing any ONE of them must change the result (verified by this
    task's tests)."""
    payload = json.dumps(
        {
            "adapter_version": adapter_version,
            "chunker_version": chunker_version,
            "chunk_max_chars": chunk_max_chars,
            "policy_hash": policy_hash,
            "override_hash": override_hash,
            "ownership_fingerprint": ownership_fingerprint,
            "parser_version": parser_version,
            "root_is_canonical": root_is_canonical,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def fingerprint_for(plan: "SourcePlan", f: SourceFile, run: "PlannedRun", config: AppConfig) -> str:
    """Convenience wrapper: gathers all seven spec 3.7 components for one document from the
    pipeline's own already-built objects, so callers never have to assemble them by hand."""
    return ingest_fingerprint(
        adapter_version=plan.adapter.version,
        chunker_version=CHUNKER_VERSION,
        chunk_max_chars=DEFAULT_CHUNK_MAX_CHARS,
        policy_hash=config.policy_hash(plan.kind),
        override_hash=config.override_hash(plan.source_root_id, f.relative_path),
        ownership_fingerprint=run.project_resolver.fingerprint,
        parser_version=FRONTMATTER_PARSER_VERSION,
        root_is_canonical=plan.root_is_canonical,
    )
