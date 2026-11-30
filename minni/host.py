"""The host-facing session API (M-05).

Every conversational host (Hermes first) integrates against this
surface — the integration contract of charter section 5:

- ``open_conversation``  — start a conversation in the store.
- ``take_turn``          — assemble the turn view (M-05 assembly)
                           and route it (M-04 router); returns the
                           view plus the routing decision. The host
                           calls the chosen serving model itself;
                           Minni never calls the serving model.
- ``record_turn``        — write-back: the exchange joins the full
                           log (tier-stamped), optional blackboard
                           updates land, and the chore triggers fire
                           (living-summary cadence; retrieval
                           indexing runs as a chore between turns).
- ``close_conversation`` — the final (Tier M) summary is written via
                           the ChoreEngine, then the log is sealed.
- ``wakeup_digest``      — the configured number of most recent
                           final summaries, newest first: what a new
                           conversation wakes up knowing.
- blackboard passthrough — ``set_working`` / ``get_working`` /
                           ``list_working`` for the serving model.

Routing in ``take_turn`` reads the UNTRIMMED assembled size, so the
history guard fires on genuinely long histories; a light decision
serves the view trimmed to the light budget, a heavy decision
serves the untrimmed view (the heavy tier's larger context is the
host's own configuration concern; Minni reports the token count
either way).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Sequence

from minni.assembly import AssembledView, Assembler, assemble_view
from minni.chores import ChoreEngine
from minni.client import OpenAIClient
from minni.config import Config, load_config
from minni.retrieval import Retriever
from minni.router import Router, RoutingDecision, TIER_LIGHT
from minni.store import (Conversation, Message, Store, Summary,
                         WorkingItem)

logger = logging.getLogger("minni.host")


@dataclass(frozen=True)
class TurnContext:
    """What take_turn hands the host: the view + the decision."""

    conversation_id: int
    view: AssembledView
    decision: RoutingDecision


@dataclass(frozen=True)
class DigestEntry:
    """One wake-up digest entry: a past conversation's final summary."""

    conversation_id: int
    summary_id: int
    title: Optional[str]
    text: str
    created_at: str


class Host:
    """One Minni instance as seen by a conversational host."""

    def __init__(self, config: Config, *,
                 store: Optional[Store] = None,
                 chores: Optional[ChoreEngine] = None,
                 router: Optional[Router] = None,
                 retriever: Optional[Retriever] = None,
                 identity: Optional[str] = None) -> None:
        self.config = config
        self.store = store or Store(config.store.path)
        self.identity = identity
        if retriever is None:
            retriever = Retriever(self.store, config)
        self.retriever = retriever
        self.assembler = Assembler(self.store, config,
                                   retriever=retriever)
        self.router = router or Router(self.store, config)
        self.chores = chores or ChoreEngine(self.store, config)

    @classmethod
    def from_config_file(cls, path: Optional[str] = None,
                         **kwargs) -> "Host":
        """Build a Host from a config file (honest errors propagate)."""
        return cls(load_config(path), **kwargs)

    def tier_table(self) -> dict[str, dict[str, str]]:
        """The resolved tier table for this instance."""
        return self.config.tier_table()

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> "Host":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- conversation lifecycle --------------------------------------

    def open_conversation(self, host: str, instance: str,
                          title: Optional[str] = None) -> Conversation:
        return self.store.open_conversation(host, instance, title=title)

    def close_conversation(self, conversation_id: int) -> Summary:
        """Final summary via the ChoreEngine, then seal the log."""
        return self.chores.close_conversation(conversation_id)

    # -- the turn flow -------------------------------------------------

    def take_turn(self, conversation_id: int, message: str, *,
                  identity: Optional[str] = None,
                  pinned_tier: Optional[str] = None,
                  tool_turn: bool = False,
                  budget_tokens: Optional[int] = None) -> TurnContext:
        """Assemble the view for this turn and route the turn.

        The routing decision reads the untrimmed view size; the
        served view is trimmed to the view budget on a light
        decision and left untrimmed on a heavy one. The view budget
        defaults to the light context budget from config; a host
        may pass ``budget_tokens`` to trim this turn's view tighter
        than the router's history-guard threshold — the two numbers
        are distinct: the guard asks whether the light model could
        hold the whole history, the view budget asks how much of it
        this turn's view should carry.
        """
        identity = self.identity if identity is None else identity
        probe = self.assembler.assemble(
            conversation_id, message, identity=identity,
            budget_tokens=budget_tokens)
        decision = self.router.route(
            conversation_id, message,
            assembled_tokens=probe.untrimmed_tokens,
            pinned_tier=pinned_tier, tool_turn=tool_turn)
        if decision.tier == TIER_LIGHT:
            view = probe
        else:
            view = assemble_view(
                self.store, conversation_id, message,
                identity=identity, budget_tokens=None,
                retriever=self.retriever)
        return TurnContext(conversation_id=conversation_id, view=view,
                           decision=decision)

    def record_turn(self, conversation_id: int, user_message: str,
                    assistant_message: str, *,
                    tier_served: Optional[str] = None,
                    working_updates: Optional[dict] = None
                    ) -> tuple[Message, Message]:
        """Write back one exchange, then fire the chore triggers.

        Order matters: the exchange joins the log first, blackboard
        updates land, then chores run — a living-summary refresh if
        the cadence fired, and the retrieval indexing chore. Chore
        failures never fail the turn (the chores engine queues and
        logs them; indexing errors are reported in its report and
        logged here).
        """
        user = self.store.append_message(
            conversation_id, "user", user_message,
            tier_served=tier_served)
        assistant = self.store.append_message(
            conversation_id, "assistant", assistant_message,
            tier_served=tier_served)
        if working_updates:
            for key, value in working_updates.items():
                self.store.set_working("conversation",
                                       str(conversation_id), key,
                                       value)
        summary = None
        try:
            summary = self.chores.maybe_refresh(conversation_id)
        except Exception as exc:  # a chore must never fail a turn
            logger.warning("chore trigger failed for conversation "
                           "%s: %s", conversation_id, exc)
        try:
            report = self.retriever.index_messages(
                conversation_id, [user, assistant])
            if summary is not None:
                self.retriever.index_summaries(conversation_id,
                                               report=report)
                self.retriever.embed_pending(report)
            if report.embedding_errors:
                logger.warning("indexing chore embedding errors for "
                               "conversation %s: %s", conversation_id,
                               report.embedding_errors)
        except Exception as exc:  # indexing is a chore, not the turn
            logger.warning("indexing chore failed for conversation "
                           "%s: %s", conversation_id, exc)
        return user, assistant

    # -- wake-up digest --------------------------------------------------

    def wakeup_digest(self, count: Optional[int] = None
                      ) -> list[DigestEntry]:
        """The most recent final summaries, newest first.

        ``count`` defaults to ``chores.wakeup_digest_count`` from
        config (ROADMAP section 2.2: 5).
        """
        if count is None:
            count = self.config.chores.wakeup_digest_count
        finals = self.store.list_summaries(kind="final")
        entries: list[DigestEntry] = []
        for summary in reversed(finals[-count:] if count > 0 else []):
            conv = self.store.get_conversation(summary.conversation_id)
            entries.append(DigestEntry(
                conversation_id=summary.conversation_id,
                summary_id=summary.id, title=conv.title,
                text=summary.text, created_at=summary.created_at))
        return entries

    # -- blackboard passthrough ------------------------------------------

    def set_working(self, scope: str, scope_id: str, key: str,
                    value: object) -> WorkingItem:
        return self.store.set_working(scope, scope_id, key, value)

    def get_working(self, scope: str, scope_id: str,
                    key: str) -> Optional[WorkingItem]:
        return self.store.get_working(scope, scope_id, key)

    def list_working(self, scope: str,
                     scope_id: str) -> list[WorkingItem]:
        return self.store.list_working(scope, scope_id)
