"""Context assembly: the exact view a serving model sees (M-05).

Assembly builds the turn view in charter order:

1. ``identity``       — host-supplied identity text (the SOUL).
                        Passthrough only: Minni never owns, edits, or
                        interprets it.
2. ``working_state``  — Tier S blackboard entries for this
                        conversation (plus instance-scope entries).
3. ``living_summary`` — the latest living summary (navigation over
                        the full log; the log itself is truth).
4. ``log_tail``       — the recent full-log tail, newest last.
5. ``retrieval``      — the fused retrieval block for the incoming
                        message (M-03), hits labelled with their
                        source and log-span references.

Every block is labelled with its tier of origin so a model can weigh
what it is reading. Budgeting: when a token budget applies, the log
TAIL portion of the view is trimmed (oldest tail messages first)
until the view fits. The summary and the working state are never
trimmed, the identity and retrieval blocks are never trimmed, and
the STORE is never touched — trimming is a property of the view
only. The result reports its estimated tokens, how many tail
messages were omitted, and whether the untrimmable blocks alone
exceed the budget (reported honestly as ``over_budget``).

Token estimation is the documented chars/4 heuristic unless the host
supplies real counts elsewhere.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Optional, Protocol, Sequence

from minni.config import Config
from minni.store import Store

logger = logging.getLogger("minni.assembly")

CHARS_PER_TOKEN = 4

LABEL_IDENTITY = "identity"
LABEL_WORKING = "working_state"
LABEL_SUMMARY = "living_summary"
LABEL_TAIL = "log_tail"
LABEL_RETRIEVAL = "retrieval"
BLOCK_ORDER = (LABEL_IDENTITY, LABEL_WORKING, LABEL_SUMMARY,
               LABEL_TAIL, LABEL_RETRIEVAL)

ORIGINS = {
    LABEL_IDENTITY: "host-supplied identity (passthrough)",
    LABEL_WORKING: "Tier S (working state)",
    LABEL_SUMMARY: "living summary (navigation over the full log)",
    LABEL_TAIL: "full log (recent tail)",
    LABEL_RETRIEVAL: "fused retrieval (Tiers S/M/B)",
}


def estimate_tokens(text: str) -> int:
    """Estimate tokens for text (chars/4 heuristic, charter M-05)."""
    if not text:
        return 0
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)


@dataclass(frozen=True)
class ViewBlock:
    """One labelled block of an assembled view."""

    label: str
    origin: str
    text: str
    tokens: int


@dataclass
class AssembledView:
    """The assembled turn view plus its honest accounting."""

    conversation_id: int
    text: str
    blocks: tuple[ViewBlock, ...]
    estimated_tokens: int
    untrimmed_tokens: int
    budget_tokens: Optional[int]
    omitted_messages: int = 0
    omitted_tokens: int = 0
    over_budget: bool = False
    retrieval_metadata: dict = field(default_factory=dict)

    def block(self, label: str) -> Optional[ViewBlock]:
        for block in self.blocks:
            if block.label == label:
                return block
        return None


class Searcher(Protocol):
    """The fused-search surface assembly needs (Retriever fits)."""

    def search(self, query: str):
        ...


def _render_block(label: str, body: str) -> str:
    return f"## {label} [tier of origin: {ORIGINS[label]}]\n{body}"


def _working_body(store: Store, conversation_id: int) -> str:
    conv = store.get_conversation(conversation_id)
    lines: list[str] = []
    for scope, scope_id in (("conversation", str(conversation_id)),
                            ("instance", conv.instance)):
        for item in store.list_working(scope, scope_id):
            lines.append(
                f"- [{scope}] {item.key}: "
                f"{json.dumps(item.value, sort_keys=True)}")
    return "\n".join(lines) if lines else "(no working state recorded)"


def _summary_body(store: Store, conversation_id: int) -> str:
    summaries = store.list_summaries(conversation_id, kind="living")
    if not summaries:
        return "(no living summary yet)"
    latest = summaries[-1]
    start = store.get_message(latest.span_start_msg_id)
    end = store.get_message(latest.span_end_msg_id)
    return (f"(summary #{latest.id}, covering log seqs "
            f"{start.seq}-{end.seq})\n{latest.text}")


def _retrieval_body(result) -> str:
    lines: list[str] = []
    for hit in result.chunks:
        lines.append(
            f"- [chunk #{hit.chunk_id} source={hit.source_kind} "
            f"span seqs {hit.span_start_seq}-{hit.span_end_seq}] "
            f"{hit.text}")
    for hit in result.summaries:
        lines.append(
            f"- [Tier M summary #{hit.summary_id} of conversation "
            f"{hit.conversation_id} span seqs {hit.span_start_seq}-"
            f"{hit.span_end_seq}] {hit.text}")
    for hit in result.tierb_hits:
        lines.append(
            f"- [tier={getattr(hit, 'tier', 'tierb')} "
            f"{hit.source_ref} chunk={hit.chunk_id} "
            f"title={hit.title!r} source={hit.source_path!r}] "
            f"{hit.text}")
    if not lines:
        lines.append("(no retrieval hits)")
    meta = result.metadata()
    lines.append(
        f"(retrieval: signals={','.join(meta['signals']) or 'none'} "
        f"degraded={meta['degraded']} tierb={meta['tierb']})")
    return "\n".join(lines)


def assemble_view(store: Store, conversation_id: int,
                  incoming_message: str = "", *,
                  identity: Optional[str] = None,
                  budget_tokens: Optional[int] = None,
                  retriever: Optional[Searcher] = None
                  ) -> AssembledView:
    """Assemble the turn view for one conversation.

    ``budget_tokens=None`` means no trimming. With a budget, only
    the log-tail block is trimmed (oldest first) until the rendered
    view fits; if the untrimmable blocks alone exceed the budget the
    view is returned whole with ``over_budget=True`` — assembly
    never silently drops the summary or working state.
    """
    fixed: list[tuple[str, str]] = []  # (label, rendered block)
    if identity is not None:
        fixed.append((LABEL_IDENTITY,
                      _render_block(LABEL_IDENTITY, identity)))
    fixed.append((LABEL_WORKING, _render_block(
        LABEL_WORKING, _working_body(store, conversation_id))))
    fixed.append((LABEL_SUMMARY, _render_block(
        LABEL_SUMMARY, _summary_body(store, conversation_id))))

    retrieval_result = None
    retrieval_meta: dict = {}
    if retriever is not None and incoming_message:
        retrieval_result = retriever.search(incoming_message)
        retrieval_meta = retrieval_result.metadata()

    messages = store.get_messages(conversation_id)
    tail_lines = [f"[{m.seq}] {m.role}: {m.content}" for m in messages]

    def render(tail: list[str]) -> tuple[str, list[ViewBlock]]:
        parts: list[tuple[str, str]] = list(fixed)
        tail_body = "\n".join(tail) if tail else "(log is empty)"
        parts.append((LABEL_TAIL, _render_block(LABEL_TAIL, tail_body)))
        if retrieval_result is not None:
            parts.append((LABEL_RETRIEVAL, _render_block(
                LABEL_RETRIEVAL, _retrieval_body(retrieval_result))))
        text = "\n\n".join(rendered for _, rendered in parts)
        blocks = tuple(
            ViewBlock(label=label, origin=ORIGINS[label], text=rendered,
                      tokens=estimate_tokens(rendered))
            for label, rendered in parts)
        return text, blocks

    full_text, _ = render(tail_lines)
    untrimmed_tokens = estimate_tokens(full_text)

    kept = list(tail_lines)
    omitted_tokens = 0
    text, blocks = render(kept)
    if budget_tokens is not None:
        while kept and estimate_tokens(text) > budget_tokens:
            dropped = kept.pop(0)  # oldest tail message first
            omitted_tokens += estimate_tokens(dropped)
            text, blocks = render(kept)
    estimated = estimate_tokens(text)
    return AssembledView(
        conversation_id=conversation_id, text=text, blocks=blocks,
        estimated_tokens=estimated, untrimmed_tokens=untrimmed_tokens,
        budget_tokens=budget_tokens,
        omitted_messages=len(tail_lines) - len(kept),
        omitted_tokens=omitted_tokens,
        over_budget=(budget_tokens is not None
                     and estimated > budget_tokens),
        retrieval_metadata=retrieval_meta)


@dataclass
class Assembler:
    """Config-bound assembler: the default budget is the light
    tier's context budget (the router's history guard reads the
    untrimmed estimate the view reports)."""

    store: Store
    config: Config
    retriever: Optional[Searcher] = None

    def assemble(self, conversation_id: int,
                 incoming_message: str = "", *,
                 identity: Optional[str] = None,
                 budget_tokens: Optional[int] = None
                 ) -> AssembledView:
        if budget_tokens is None:
            budget_tokens = self.config.router.light_context_budget_tokens
        return assemble_view(
            self.store, conversation_id, incoming_message,
            identity=identity, budget_tokens=budget_tokens,
            retriever=self.retriever)
