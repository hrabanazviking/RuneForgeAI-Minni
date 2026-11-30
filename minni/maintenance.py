"""Store maintenance: conversation export + integrity self-check.

M-07 hardening. Two small, honest tools over the store:

- :func:`conversation_jsonl` renders one conversation's FULL log as
  JSON Lines — the truth, portable. The first line is the
  conversation record; every following line is one message in seq
  order, verbatim, with its id, timestamps, tier stamp, and meta.
  Nothing is summarised, trimmed, or reworded: an export can be
  diffed against the store and must match exactly.
- :func:`check_store` is the integrity self-check: SQLite's own
  ``PRAGMA integrity_check`` (every row of its verdict, not just
  the first), ``PRAGMA foreign_key_check``, plus Minni-level
  invariants SQLite cannot know — per-conversation ``seq``
  gaplessness (the full log's append-only contract) and summary
  span validity (both span endpoints are messages of the summary's
  own conversation, start not after end). The report names every
  problem it finds; ``ok`` is True only when there are none.

Both are library functions; the thin CLI lives in
:mod:`minni.__main__` (``python -m minni export|check``).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Optional

from minni.store import Store, StoreError

logger = logging.getLogger("minni.maintenance")


def conversation_jsonl(store: Store, conversation_id: int) -> str:
    """The full log of one conversation as JSON Lines text.

    Line 1 is ``{"type": "conversation", ...}``; each following
    line is ``{"type": "message", ...}`` in gapless seq order.
    Raises StoreError for an unknown conversation id.
    """
    conv = store.get_conversation(conversation_id)
    lines = [json.dumps({
        "type": "conversation",
        "id": conv.id,
        "host": conv.host,
        "instance": conv.instance,
        "title": conv.title,
        "started_at": conv.started_at,
        "ended_at": conv.ended_at,
        "status": conv.status,
    }, ensure_ascii=False)]
    for msg in store.get_messages(conversation_id):
        lines.append(json.dumps({
            "type": "message",
            "id": msg.id,
            "conversation_id": msg.conversation_id,
            "seq": msg.seq,
            "role": msg.role,
            "content": msg.content,
            "created_at": msg.created_at,
            "tier_served": msg.tier_served,
            "meta": msg.meta,
        }, ensure_ascii=False))
    return "\n".join(lines) + "\n"


@dataclass
class StoreCheck:
    """The self-check verdict: ok only when ``problems`` is empty."""

    ok: bool
    journal_mode: str
    schema_version: int
    conversations: int
    messages: int
    summaries: int
    problems: list[str] = field(default_factory=list)

    def summary_line(self) -> str:
        state = "OK" if self.ok else "PROBLEMS"
        return (f"store check {state}: journal={self.journal_mode} "
                f"schema=v{self.schema_version} "
                f"conversations={self.conversations} "
                f"messages={self.messages} summaries={self.summaries} "
                f"problems={len(self.problems)}")


def check_store(store: Store) -> StoreCheck:
    """Run the full integrity self-check over one open store."""
    problems: list[str] = []
    verdicts = store.integrity_verdicts()
    for verdict in verdicts:
        if verdict != "ok":
            problems.append(f"integrity_check: {verdict}")
    for violation in store.foreign_key_violations():
        problems.append(f"foreign_key_check: {violation}")
    conversations = store.list_conversations()
    total_messages = 0
    for conv in conversations:
        messages = store.get_messages(conv.id)
        total_messages += len(messages)
        seqs = [m.seq for m in messages]
        if seqs != list(range(1, len(seqs) + 1)):
            problems.append(
                f"conversation {conv.id}: message seq is not a "
                f"gapless 1..{len(seqs)} (first seqs: {seqs[:5]})")
    summaries = store.list_summaries()
    for summary in summaries:
        try:
            start = store.get_message(summary.span_start_msg_id)
            end = store.get_message(summary.span_end_msg_id)
        except StoreError as exc:
            problems.append(f"summary {summary.id}: {exc}")
            continue
        if (start.conversation_id != summary.conversation_id
                or end.conversation_id != summary.conversation_id):
            problems.append(
                f"summary {summary.id}: span reaches outside its "
                f"own conversation {summary.conversation_id}")
        elif start.seq > end.seq:
            problems.append(
                f"summary {summary.id}: span start seq {start.seq} "
                f"is after span end seq {end.seq}")
    check = StoreCheck(
        ok=not problems,
        journal_mode=store.journal_mode(),
        schema_version=store.schema_version,
        conversations=len(conversations),
        messages=total_messages,
        summaries=len(summaries),
        problems=problems)
    if check.ok:
        logger.info("store check OK at %s (%s)", store.path,
                    check.summary_line())
    else:
        logger.warning("store check found problems at %s: %s",
                       store.path, problems)
    return check
