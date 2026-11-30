"""Memory chores: living summaries, final summaries, tidying.

The chores engine (M-02) runs on the light tier. It digests the
unsummarized tail of a conversation's full log into a span-linked
summary whenever the cadence of ROADMAP section 2.2 fires (every
``refresh_every_messages`` new messages OR ~``refresh_tail_tokens``
unsummarized tail tokens), and writes a ``final`` summary over the
whole log when a conversation closes — that final summary is the
conversation's Tier M record.

Faithfulness is the design centre: the summary prompt instructs
verbatim preservation of names, dates, and decisions, and every
summary row carries the exact log span it digests, so any claim in a
summary can be checked against the raw log (summaries are
navigation; the log is truth).

Failure law: a failed chore never blocks a turn and never writes a
partial summary. The failed span is queued and retried at the next
trigger; the queue is inspectable and drains via
:meth:`ChoreEngine.retry_pending`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional, Protocol, Sequence

from minni.assembly import estimate_tokens
from minni.client import ChatMessage, ClientError, OpenAIClient
from minni.config import ChoresConfig, Config
from minni.store import Message, Store, Summary

logger = logging.getLogger("minni.chores")


class ChoreError(Exception):
    """Raised when a chore cannot complete (endpoint down, empty text)."""


class ChatClient(Protocol):
    """The chat surface the chores engine needs (OpenAIClient fits)."""

    def chat(self, messages: Sequence[ChatMessage],
             temperature: Optional[float] = None) -> str:
        ...


def should_refresh(messages_since_refresh: int,
                   unsummarized_tail_tokens: int,
                   config: ChoresConfig) -> bool:
    """True when either cadence trigger of section 2.2 has fired."""
    return (
        messages_since_refresh >= config.refresh_every_messages
        or unsummarized_tail_tokens >= config.refresh_tail_tokens
    )


def tail_tokens(messages: Sequence[Message]) -> int:
    """Estimated tokens of a message span (chars/4 heuristic)."""
    return sum(estimate_tokens(m.content) for m in messages)


SUMMARY_SYSTEM_PROMPT = (
    "You are a memory clerk. You summarise a conversation excerpt "
    "into a faithful navigation summary for future recall. Rules: "
    "(1) Preserve names, dates, times, and decisions EXACTLY as "
    "written, word for word — never paraphrase a name, a date, or a "
    "decision. (2) Record every decision that was made. (3) Record "
    "open threads: questions or tasks left unresolved. (4) Record "
    "concrete facts stated. (5) Invent nothing: if it is not in the "
    "excerpt, it does not go in the summary. (6) Be concise but "
    "complete; use plain sentences."
)


def build_summary_prompt(messages: Sequence[Message], kind: str,
                         prior_summary: Optional[str] = None) -> str:
    """Build the user prompt: the tail verbatim, framed for the chore.

    The excerpt lines are included exactly as stored (role: content),
    so the model sees the planted facts character-for-character.
    """
    label = "final" if kind == "final" else "living"
    lines = [
        f"Write the {label} summary of the conversation excerpt "
        f"below, covering messages {messages[0].seq} to "
        f"{messages[-1].seq}.",
    ]
    if prior_summary:
        lines.append(
            "An earlier summary of the preceding part of this "
            "conversation reads:\n" + prior_summary)
    lines.append("Excerpt (verbatim):")
    for msg in messages:
        lines.append(f"[{msg.seq}] {msg.role}: {msg.content}")
    lines.append(
        "Summary (decisions first, then open threads, then facts; "
        "names, dates and decisions verbatim):")
    return "\n".join(lines)


@dataclass
class PendingChore:
    """One queued chore: a span that failed and awaits retry."""

    conversation_id: int
    kind: str
    attempts: int = 0
    last_error: str = ""


@dataclass
class ChoreEngine:
    """Runs summary chores for one store against the light tier."""

    store: Store
    config: Config
    client: Optional[ChatClient] = None
    pending: list[PendingChore] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = OpenAIClient(self.config.light.endpoint,
                                       self.config.light.model)

    # -- span selection ---------------------------------------------

    def summarized_upto_seq(self, conversation_id: int) -> int:
        """Seq of the last message already covered by any summary."""
        summaries = self.store.list_summaries(conversation_id)
        upto = 0
        for summary in summaries:
            end = self.store.get_message(summary.span_end_msg_id)
            upto = max(upto, end.seq)
        return upto

    def unsummarized_tail(self, conversation_id: int) -> list[Message]:
        """The messages no summary covers yet, in seq order."""
        upto = self.summarized_upto_seq(conversation_id)
        return self.store.get_messages(conversation_id, after_seq=upto)

    def refresh_due(self, conversation_id: int) -> bool:
        tail = self.unsummarized_tail(conversation_id)
        return bool(tail) and should_refresh(
            len(tail), tail_tokens(tail), self.config.chores)

    # -- staged merging (final summaries over long logs) -------------

    def _merge_batch(self, texts: list[str]) -> str:
        """One merge call: many summary texts -> one faithful text."""
        assert self.client is not None
        joined = (chr(10) * 2).join(
            f"--- summary {i + 1} of {len(texts)} ---{chr(10)}{t}"
            for i, t in enumerate(texts))
        prompt = (
            "Merge the summaries below, which cover consecutive "
            "parts of one conversation, into a single faithful "
            "summary of the whole. Preserve every decision, name, "
            "date, and concrete fact EXACTLY as written. Compress "
            "repetition: when many entries repeat the same fact "
            "with only a counter or index changed, state the fact "
            "once and note that it recurred." + chr(10) * 2 + joined + chr(10) * 2
            + "Merged summary (decisions first, then open threads, "
            "then facts; names, dates and decisions verbatim):")
        try:
            text = self.client.chat(
                [ChatMessage("system", SUMMARY_SYSTEM_PROMPT),
                 ChatMessage("user", prompt)], temperature=0.0)
        except ClientError as exc:
            raise ChoreError(f"summary merge failed: {exc}") from exc
        text = text.strip()
        if not text:
            raise ChoreError("summary merge returned empty text")
        return text

    def merge_summary_texts(self, texts: list[str],
                            batch_tokens: int = 1000) -> str:
        """Merge summary texts in stages, batch-bounded per call.

        A final summary over a long log cannot be built by joining
        every living summary into one prompt: at 25 summaries the
        joined prompt overflowed the light model's context and the
        earliest decisions were silently truncated away (M-05
        proof, second run). Merging in batches of at most
        ``batch_tokens`` estimated tokens, then merging the merges,
        keeps every call small enough to be faithful.
        """
        level = list(texts)
        while len(level) > 1:
            batches: list[list[str]] = []
            current: list[str] = []
            current_tokens = 0
            for text in level:
                tokens = estimate_tokens(text)
                if current and current_tokens + tokens > batch_tokens:
                    batches.append(current)
                    current, current_tokens = [], 0
                current.append(text)
                current_tokens += tokens
            if current:
                batches.append(current)
            if len(batches) == len(level):
                # No batching progress (every text alone exceeds
                # the batch bound — merged intermediates can
                # balloon when a model enumerates). Fold pairwise
                # instead of merging everything in one call: that
                # one call overflowed the light model context in
                # the M-05 proof and spiralled past the timeout.
                folded = level[0]
                for nxt in level[1:]:
                    folded = self._merge_batch([folded, nxt])
                return folded
            level = [self._merge_batch(batch) if len(batch) > 1
                     else batch[0] for batch in batches]
        return level[0]

    # -- the chore itself --------------------------------------------

    def _call_summary(self, messages: list[Message], kind: str,
                      prior: Optional[str]) -> str:
        """One summary call; returns the text or raises ChoreError."""
        prompt = build_summary_prompt(messages, kind, prior)
        assert self.client is not None
        try:
            text = self.client.chat(
                [ChatMessage("system", SUMMARY_SYSTEM_PROMPT),
                 ChatMessage("user", prompt)], temperature=0.0)
        except ClientError as exc:
            raise ChoreError(f"summary chore failed: {exc}") from exc
        text = text.strip()
        if not text:
            raise ChoreError("summary chore returned empty text")
        return text

    def _run_summary(self, conversation_id: int,
                     messages: list[Message], kind: str) -> Summary:
        """Write one span-linked summary over the given span.

        Raises ChoreError on any failure; nothing is written unless
        the full text exists, so a failed chore can never leave a
        partial summary behind.

        Final summaries over a long log are built from the living
        summaries, never by re-feeding the whole log: one giant
        prompt overflows the light model's context, and a merged
        prior handed to a final generative call is treated as
        background and dropped (both proven by the M-05
        no-compaction proof). So: the living summaries are merged
        in stages (see merge_summary_texts); an unsummarized tail
        is summarised on its own and merged in; with no tail, the
        merged text IS the final summary. The written span still
        covers the whole log.
        """
        if not messages:
            raise ChoreError("cannot summarise an empty span")
        if kind == "final":
            living = self.store.list_summaries(conversation_id,
                                               kind="living")
            if living:
                covered = 0
                for item in living:
                    end = self.store.get_message(item.span_end_msg_id)
                    covered = max(covered, end.seq)
                tail = [m for m in messages if m.seq > covered]
                merged = self.merge_summary_texts(
                    [item.text for item in living])
                if tail:
                    tail_text = self._call_summary(tail, "final", None)
                    text = self._merge_batch([merged, tail_text])
                else:
                    text = merged
                return self.store.add_summary(
                    conversation_id, kind, text, messages[0].id,
                    messages[-1].id,
                    model_name=self.config.light.model)
        prior = None
        if kind == "living":
            earlier = self.store.list_summaries(conversation_id,
                                                kind="living")
            if earlier:
                prior = earlier[-1].text
        text = self._call_summary(messages, kind, prior)
        return self.store.add_summary(
            conversation_id, kind, text, messages[0].id,
            messages[-1].id, model_name=self.config.light.model)

    def _queue(self, conversation_id: int, kind: str,
               error: str) -> None:
        for item in self.pending:
            if (item.conversation_id == conversation_id
                    and item.kind == kind):
                item.attempts += 1
                item.last_error = error
                return
        self.pending.append(PendingChore(conversation_id, kind, 1,
                                         error))

    def _dequeue(self, conversation_id: int, kind: str) -> None:
        self.pending = [p for p in self.pending
                        if not (p.conversation_id == conversation_id
                                and p.kind == kind)]

    def maybe_refresh(self, conversation_id: int) -> Optional[Summary]:
        """Refresh the living summary if the cadence has fired.

        Returns the new summary, or None when no refresh was due or
        the chore failed (the failure is queued for retry and logged;
        a turn is never blocked by a chore).
        """
        tail = self.unsummarized_tail(conversation_id)
        if not tail or not should_refresh(len(tail),
                                          tail_tokens(tail),
                                          self.config.chores):
            return None
        try:
            summary = self._run_summary(conversation_id, tail,
                                        "living")
        except ChoreError as exc:
            logger.warning("living-summary chore failed for "
                           "conversation %s: %s",
                           conversation_id, exc)
            self._queue(conversation_id, "living", str(exc))
            return None
        self._dequeue(conversation_id, "living")
        return summary

    def refresh_now(self, conversation_id: int) -> Optional[Summary]:
        """Force a living-summary refresh of the current tail."""
        tail = self.unsummarized_tail(conversation_id)
        if not tail:
            return None
        try:
            summary = self._run_summary(conversation_id, tail,
                                        "living")
        except ChoreError as exc:
            self._queue(conversation_id, "living", str(exc))
            raise
        self._dequeue(conversation_id, "living")
        return summary

    def write_final_summary(self, conversation_id: int) -> Summary:
        """Write the final (Tier M) summary spanning the whole log.

        Idempotent in effect: an existing final summary is returned
        instead of writing a duplicate. Raises ChoreError on failure
        (and queues the chore) — the caller decides whether closing
        proceeds; the summary itself is never partial.
        """
        existing = self.store.list_summaries(conversation_id,
                                             kind="final")
        if existing:
            return existing[-1]
        messages = self.store.get_messages(conversation_id)
        if not messages:
            raise ChoreError(
                f"conversation {conversation_id} has no messages "
                f"to summarise")
        try:
            summary = self._run_summary(conversation_id, messages,
                                        "final")
        except ChoreError as exc:
            self._queue(conversation_id, "final", str(exc))
            raise
        self._dequeue(conversation_id, "final")
        return summary

    def close_conversation(self, conversation_id: int) -> Summary:
        """Final summary, then seal the conversation in the store."""
        summary = self.write_final_summary(conversation_id)
        self.store.close_conversation(conversation_id)
        return summary

    def retry_pending(self) -> list[Summary]:
        """Retry every queued chore once; return those that landed."""
        landed: list[Summary] = []
        for item in list(self.pending):
            try:
                if item.kind == "final":
                    landed.append(
                        self.write_final_summary(item.conversation_id))
                else:
                    result = self.refresh_now(item.conversation_id)
                    if result is not None:
                        landed.append(result)
            except ChoreError as exc:
                logger.warning("retry of %s chore for conversation "
                               "%s failed: %s", item.kind,
                               item.conversation_id, exc)
        return landed
