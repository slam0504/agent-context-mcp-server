"""UserPromptSubmit flow (Plan 4 Task 7): wake, then `off` / `shadow` / `on` behind one output gate.

Every path ends in exactly one of gate.commit / gate.abort. Only a successful commit keeps the
markers claimed on the way (D7, D21). `shadow` never prints and never touches state/sessions/.
Hook path: the query stack is imported lazily (R9), after the mode is known and before the
search checkpoint; nothing here may import the sync core, writer, pipeline, adapters,
coordinator or inventory.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timezone
from functools import partial
from pathlib import Path
from typing import Any

from agent_context.config.models import AppConfig
from agent_context.hooks.budget import Budget, DeadlineAbandoned, OutputGate
from agent_context.hooks.inject import (
    assemble_context, context_length, eligible_hints, render_hint, render_inject_json, render_notice_json,
)
from agent_context.hooks.payload import UserPromptSubmit
from agent_context.hooks.sessions import Claim, claim_hint, claim_notice, hint_key, notice_marker_key, touch_session
from agent_context.hooks.settings import HintConfig, Mode, effective_mode, load_hint_config
from agent_context.hooks.shadowlog import append_shadow_record
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.observe import notice_key, observe
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.runtime.wake import Spawner
from agent_context.runtime.worklog import log_event

# Uncalibrated (Plan 5 adjusts them from measured latency).
WAKE_MIN_MS = 40
OBSERVE_MIN_MS = 40
SEARCH_MIN_MS = 60
EMIT_RESERVE_MS = 30

# A slash command (R7): one segment after the slash. `/Users/x/y` has more segments and is not one.
_SLASH_COMMAND = re.compile(r"^/[A-Za-z0-9_.:-]+(\s|$)")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _normalized_length(prompt: str) -> int:
    text = unicodedata.normalize("NFKC", prompt)
    return sum(1 for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith("C"))


def _prompt_skip_reason(prompt: str, cfg: HintConfig) -> str | None:
    if _SLASH_COMMAND.match(prompt.lstrip()):
        return "skip:slash_command"
    if _normalized_length(prompt) < cfg.min_prompt_chars:
        return "skip:short_prompt"
    return None


@dataclass
class _Call:
    """What one invocation knows: used to write its shadow records and to log."""

    layout: StateLayout
    clock: Clock
    budget: Budget
    mode: Mode
    prompt: str
    log_prompt_text: bool
    session_hash: str
    invocation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    hint_version: str | None = None
    shadow_day: date = field(init=False)
    observed_state: str | None = None
    reason: str | None = None
    ranker_version: str | None = None
    index_generation: int | None = None

    def __post_init__(self) -> None:
        self.shadow_day = self.clock.now().astimezone(timezone.utc).date()

    def shadow(self, record: dict[str, Any]) -> None:
        if self.mode == "shadow":
            append_shadow_record(self.layout, record, day=self.shadow_day, clock=self.clock)

    def begin(self) -> None:
        self.shadow({
            "ts": self.clock.now().isoformat(), "record_type": "begin", "invocation_id": self.invocation_id,
            "session_hash": self.session_hash, "mode": self.mode,
        })

    def decision(
        self, *, skip_reason: str | None = None, would_notify: bool = False, candidates: list[dict[str, Any]] | None = None,
        dedup_applied: bool = False,
    ) -> None:
        cands = candidates or []
        accepted_sources: list[str] = []
        rejection_reasons: dict[str, int] = {}
        for c in cands:
            if c.get("accepted"):
                accepted_sources.append(f"{c['source_root_id']}/{c['relative_path']}")
            else:
                reason = c.get("reject_reason") or "unknown"
                rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
        record: dict[str, Any] = {
            "ts": self.clock.now().isoformat(), "record_type": "decision", "invocation_id": self.invocation_id,
            "session_hash": self.session_hash, "prompt_sha256": _sha256(self.prompt), "prompt_chars": len(self.prompt),
            "mode": self.mode, "observed_state": self.observed_state, "reason": self.reason,
            "would_notify": would_notify, "would_inject": bool(accepted_sources),
            "candidates": cands, "candidate_total": len(cands), "accepted_sources": accepted_sources,
            "rejection_reasons": rejection_reasons, "dedup_applied": dedup_applied, "skip_reason": skip_reason,
            "elapsed_ms": round(self.budget.elapsed_ms(), 1), "ranker_version": self.ranker_version,
            "hint_version": self.hint_version, "index_generation": self.index_generation, "truncated": False,
        }
        if self.log_prompt_text:
            record["prompt_text"] = self.prompt
        self.shadow(record)


class _Skip(Exception):
    """A planned end without output; the message is the gate's abort reason."""


def _adopt_or_abandon(gate: OutputGate, claim: Claim) -> None:
    if not gate.adopt(claim):
        claim.release()  # the caller still owns a claim the gate refused
        raise DeadlineAbandoned("deadline passed before the marker was adopted")


def _checkpoint(budget: Budget, stage: str, need_ms: float) -> None:
    reason = budget.checkpoint(stage, need_ms)
    if reason is not None:
        raise _Skip(reason)


def _notify(call: _Call, gate: OutputGate, session_id: str, obs_key: tuple[Any, ...]) -> None:
    if call.mode == "shadow":
        call.decision(would_notify=True)
        raise _Skip("shadow")
    claim = claim_notice(call.layout, session_id, notice_marker_key(obs_key))  # type: ignore[arg-type]
    if claim is None:
        raise _Skip("notice_seen")
    _adopt_or_abandon(gate, claim)
    _commit(call, gate, render_notice_json())


def _commit(call: _Call, gate: OutputGate, text: str) -> None:
    if not gate.commit(text):
        # The gate already revoked the markers and logged why (deadline or a write error).
        log_event(call.layout, call.clock, "hook: commit did not reach stdout")


def _search(config: AppConfig, repo_config_dir: Path, cwd: Path | None, prompt: str, cfg: HintConfig, call: _Call, budget: Budget):
    from agent_context.query.context import resolve_project_context
    from agent_context.query.engine import SearchFilters, search
    from agent_context.query.ranker import load_ranker_config

    _checkpoint(budget, "search", SEARCH_MIN_MS)
    ranker = load_ranker_config(repo_config_dir)
    ctx = resolve_project_context(cwd=str(cwd) if cwd is not None else None, project=None, overrides=config.overrides)
    response = search(
        prompt, ctx, "default", SearchFilters(), limit=cfg.search_limit, mode="auto", config=config, layout=call.layout,
        ranker=ranker, clock=call.clock, deadline_at=budget.deadline_at(reserve_ms=EMIT_RESERVE_MS),
    )
    call.ranker_version = response.ranker_version
    call.index_generation = response.freshness.index_generation
    return response


def _choose(call: _Call, gate: OutputGate, session_id: str, results: list[Any], cfg: HintConfig) -> tuple[list[str], list[dict[str, Any]]]:
    """Eligibility first (all candidates), then dedup and the max_hints cap in rank order."""
    eligible, rejected = eligible_hints(results, cfg)
    reasons = {(r.source_root_id, r.relative_path): r.reason for r in rejected}
    sections: list[str] = []
    outcome: dict[tuple[str, str], tuple[bool, str | None]] = {}
    for r in eligible:
        ident = (r.source_root_id, r.relative_path)
        if len(sections) >= cfg.max_hints:
            outcome[ident] = (False, "max_hints")
            continue
        text = render_hint(r, cfg)
        if context_length([*sections, text]) > cfg.max_total_chars:
            outcome[ident] = (False, "too_long")
            continue
        if call.mode == "on":
            claim = claim_hint(call.layout, session_id, hint_key(r.source_root_id, r.relative_path, r.content_hash))
            if claim is None:
                outcome[ident] = (False, "seen")
                continue
            _adopt_or_abandon(gate, claim)
        sections.append(text)
        outcome[ident] = (True, None)
    candidates = []
    for r in results:
        ident = (r.source_root_id, r.relative_path)
        accepted, reason = outcome.get(ident, (False, reasons.get(ident)))
        if accepted:
            candidates.append({
                "source_root_id": r.source_root_id,
                "relative_path": r.relative_path,
                "score_breakdown": r.score_breakdown,
                "accepted": True,
                "reject_reason": reason,
            })
        else:
            coverage = (r.score_breakdown.get("coverage") or {}).get("normalized", 0.0)
            candidates.append({
                "source_root_id": r.source_root_id,
                "relative_path": r.relative_path,
                "accepted": False,
                "reject_reason": reason,
                "score": round(float(r.score), 4),
                "coverage": round(float(coverage), 4),
            })
    return sections, candidates


def _flow(
    event: UserPromptSubmit, config: AppConfig, repo_config_dir: Path, cwd: Path | None, call: _Call, cfg: HintConfig,
    gate: OutputGate,
) -> None:
    budget, session_id = call.budget, event.common.session_id
    skip = _prompt_skip_reason(event.prompt, cfg)
    if skip is not None:
        raise _Skip(skip)
    if call.mode == "on" and not session_id:
        # Payload parsing already rejects an empty session_id, so this is a defensive guard.
        raise _Skip("no_session_id")  # never invent an id for a marker
    _checkpoint(budget, "observe", OBSERVE_MIN_MS)
    obs = observe(config, call.layout, clock=call.clock)
    call.observed_state, call.reason = obs.state, obs.reason
    if obs.state != "clean":
        _notify(call, gate, session_id, notice_key(obs))
        return
    if call.mode == "on":
        touch_session(call.layout, session_id, now=call.clock.now())  # D12
    response = _search(config, repo_config_dir, cwd, event.prompt, cfg, call, budget)
    sections, candidates = _choose(call, gate, session_id, response.results, cfg)
    if call.mode == "shadow":
        call.decision(candidates=candidates)
        raise _Skip("shadow")
    if not sections:
        raise _Skip("no_hint")
    _commit(call, gate, render_inject_json(assemble_context(sections)))


def handle_user_prompt_submit(
    event: UserPromptSubmit, config: AppConfig, repo_config_dir: Path, cwd: Path | None, env: Mapping[str, str],
    clock: Clock, spawner: Spawner, budget: Budget, gate: OutputGate,
) -> None:
    layout = StateLayout.for_config(config)
    log = partial(log_event, layout, clock)
    skipped = budget.checkpoint("wake", WAKE_MIN_MS)
    if skipped is None:
        wake_if_pending(config, spawner=spawner, clock=clock)  # D17: every mode, first
    else:
        log(skipped)
    mode, note = effective_mode(config.local.auto_hint, env)
    if note is not None:
        log(note)
    if mode == "off":
        gate.abort("off")
        return
    call = _Call(
        layout, clock, budget, mode, event.prompt, config.local.auto_hint.log_prompt_text,
        _sha256(event.common.session_id),
    )
    reason = "no_output"
    try:
        call.begin()
        cfg = load_hint_config(repo_config_dir)
        call.hint_version = cfg.hint_version
        _flow(event, config, repo_config_dir, cwd, call, cfg, gate)
    except _Skip as skip_:
        reason = str(skip_)
    except DeadlineAbandoned:
        reason = "deadline:adopt"
    except Exception as exc:  # incl. QueryError (deadline_exceeded, index_unavailable), config errors
        code = getattr(exc, "code", None)
        reason = f"query:{code}" if code else f"error:{type(exc).__name__}"
        log(f"hook: user-prompt-submit stopped ({reason}): {exc!r}")
    finally:
        if reason != "shadow":
            call.decision(skip_reason=reason)  # a no-op outside shadow mode
        gate.abort(reason)  # a no-op after commit; otherwise releases every marker claimed so far
