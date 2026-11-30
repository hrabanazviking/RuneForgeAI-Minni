"""Fused retrieval over Tiers S, M, and B (M-03).

One fused ranking (ROADMAP section 2.3): each signal — FTS5,
embeddings, and Tier B through its adapter — contributes its top
``per_signal_depth`` candidates; reciprocal-rank fusion (k =
``rrf_k``, the Rúnmál RAG pattern) merges them; the caller receives
the top ``fused_chunks`` chunks plus up to ``fused_summaries``
Tier M (final) summaries, every hit carrying its log-span reference
so the raw log behind any hit is one lookup away.

Chunking is span-preserving: a message becomes one or more chunks
that all name that message as their span; a summary becomes chunks
that inherit the summary's own span. Indexing is a chore — it runs
between turns via :meth:`Retriever.index_pending` /
:meth:`Retriever.index_all`, never inside the query path beyond the
query embedding itself.

Degraded mode is explicit: if the embedding endpoint is down (or no
vectors are stored), retrieval falls back to FTS-only and the result
metadata says ``degraded: True`` with the reason. Tier B (M-06) is
the third signal: when config enables it, the live read-only
Bifrost adapter is built from config and its hits enter the same
RRF fusion, labelled ``tierb`` with their source refs; when it is
not wired — or the vault is unreachable — the
:class:`NullTierBAdapter` / the live adapter's own status reports
that honestly in the metadata and the local signals answer alone.
"""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from typing import Hashable, Mapping, Optional, Protocol, Sequence

from minni.client import ClientError, OpenAIClient
from minni.config import Config
from minni.store import Chunk, Message, Store, Summary
from minni.tierb import TierBHit, build_tierb_adapter

logger = logging.getLogger("minni.retrieval")

MAX_CHUNK_CHARS = 1000
EMBED_BATCH = 32


class RetrievalError(Exception):
    """Raised on retrieval misuse (e.g. an empty query)."""


# -- fusion (M-00 pure function, kept as the fusion core) -------------

@dataclass(frozen=True)
class FusedHit:
    """One fused result: the item, its fused score, its best rank."""

    item: Hashable
    score: float
    best_rank: int


def rrf_fuse(rankings: Mapping[str, Sequence[Hashable]],
             k: int = 60) -> list[FusedHit]:
    """Fuse per-signal rankings with reciprocal-rank fusion.

    Each signal contributes 1 / (k + rank) per item (rank from 1).
    Results are ordered by fused score, best rank breaking ties.
    """
    scores: dict[Hashable, float] = {}
    best: dict[Hashable, int] = {}
    for items in rankings.values():
        for index, item in enumerate(items):
            rank = index + 1
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            if item not in best or rank < best[item]:
                best[item] = rank
    hits = [FusedHit(item=item, score=score, best_rank=best[item])
            for item, score in scores.items()]
    hits.sort(key=lambda h: (-h.score, h.best_rank, str(h.item)))
    return hits


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors (0.0 for empty/zero norms)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


# -- chunking -----------------------------------------------------------

def split_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split text into <=max_chars pieces on paragraph/sentence seams."""
    if len(text) <= max_chars:
        return [text] if text.strip() else []
    pieces: list[str] = []
    current = ""
    for part in re.split(r"(?<=[.!?])\s+", text):
        if len(part) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            for i in range(0, len(part), max_chars):
                pieces.append(part[i:i + max_chars])
        elif len(current) + len(part) + 1 <= max_chars:
            current = f"{current} {part}" if current else part
        else:
            pieces.append(current)
            current = part
    if current:
        pieces.append(current)
    return [p for p in pieces if p.strip()]


def chunk_message_text(message: Message) -> list[str]:
    """Chunk one message; every piece names this message as its span."""
    return split_text(f"{message.role}: {message.content}")


# -- Tier B seam ---------------------------------------------------------

class TierBSearchAdapter(Protocol):
    """What retrieval needs from a Tier B adapter (full door: M-06)."""

    available: bool
    name: str
    status: str

    def search(self, query: str, depth: int) -> Sequence[TierBHit]:
        ...


@dataclass
class NullTierBAdapter:
    """The honest no-op: no Tier B adapter is wired in this instance.

    Reports itself absent (``available`` is False) and returns no
    hits. Retrieval records ``tierb: absent (null adapter)`` in its
    metadata whenever this adapter is in place.
    """

    available: bool = False
    name: str = "null"
    status: str = "absent (null adapter)"

    def search(self, query: str, depth: int) -> list[TierBHit]:
        return []


# -- results --------------------------------------------------------------

@dataclass(frozen=True)
class RetrievalHit:
    """One fused chunk hit, with its log-span reference."""

    chunk_id: int
    source_kind: str
    source_id: int
    conversation_id: Optional[int]
    text: str
    score: float
    best_rank: int
    span_start_msg_id: Optional[int]
    span_end_msg_id: Optional[int]
    span_start_seq: Optional[int]
    span_end_seq: Optional[int]


@dataclass(frozen=True)
class SummaryHit:
    """One Tier M (final summary) hit, with its log-span reference."""

    summary_id: int
    conversation_id: int
    text: str
    score: float
    span_start_msg_id: int
    span_end_msg_id: int
    span_start_seq: int
    span_end_seq: int


@dataclass
class RetrievalResult:
    """A fused answer: hits plus honest metadata about the search."""

    query: str
    chunks: list[RetrievalHit] = field(default_factory=list)
    summaries: list[SummaryHit] = field(default_factory=list)
    tierb_hits: list[TierBHit] = field(default_factory=list)
    degraded: bool = False
    degraded_reason: str = ""
    signals: list[str] = field(default_factory=list)
    tierb_status: str = "absent (null adapter)"
    latency_ms: float = 0.0

    def metadata(self) -> dict:
        return {
            "degraded": self.degraded,
            "degraded_reason": self.degraded_reason,
            "signals": list(self.signals),
            "tierb": self.tierb_status,
            "latency_ms": round(self.latency_ms, 3),
            "chunk_hits": len(self.chunks),
            "summary_hits": len(self.summaries),
            "tierb_hits": len(self.tierb_hits),
        }


@dataclass
class IndexReport:
    """What an indexing chore did, honestly counted."""

    chunks_written: int = 0
    embeddings_written: int = 0
    embedding_errors: list[str] = field(default_factory=list)


class EmbedClient(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        ...


# -- the retriever ---------------------------------------------------------

_TOKEN_RE = re.compile(r"[^\W_]+(?:['-][^\W_]+)*", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _fts_match(query: str) -> str:
    """An FTS5 phrase query for the query's tokens."""
    toks = _tokens(query)
    if not toks:
        raise RetrievalError("query has no searchable tokens")
    phrase = " ".join(toks)
    return f'"{phrase}"'


def _fts_match_or(query: str) -> str:
    toks = _tokens(query)
    return " OR ".join(f'"{t}"' for t in toks)


class Retriever:
    """Indexing chores + the fused query over one store."""

    def __init__(self, store: Store, config: Config,
                 embed_client: Optional[EmbedClient] = None,
                 tierb_adapter: Optional[TierBSearchAdapter] = None
                 ) -> None:
        self.store = store
        self.config = config
        self.embed_client: EmbedClient = embed_client or OpenAIClient(
            config.embeddings.endpoint, config.embeddings.model)
        if tierb_adapter is not None:
            self.tierb: TierBSearchAdapter = tierb_adapter
        elif getattr(config, "tierb", None) is not None and config.tierb.enabled:
            # M-06: a live door opens only through config.
            self.tierb = build_tierb_adapter(config)  # type: ignore[assignment]
        else:
            self.tierb = NullTierBAdapter()
        self._summary_cache: dict[int, Summary] = {}
        self._vector_cache: Optional[
            tuple[tuple[int, int, int], dict[int, list[float]],
                  dict[int, float]]] = None

    # -- indexing (a chore: between turns, never in the query path) --

    def _index_source(self, source_kind: str, source_id: int,
                      conversation_id: Optional[int],
                      texts: list[str], report: IndexReport) -> None:
        self.store.delete_chunks_for(source_kind, source_id)
        for text in texts:
            self.store.add_chunk(source_kind, source_id,
                                 conversation_id, text)
            report.chunks_written += 1

    def index_conversation(self, conversation_id: int,
                           report: Optional[IndexReport] = None
                           ) -> IndexReport:
        report = report or IndexReport()
        for msg in self.store.get_messages(conversation_id):
            self._index_source("message", msg.id, conversation_id,
                               chunk_message_text(msg), report)
        return report

    def index_messages(self, conversation_id: int,
                       messages: Sequence[Message],
                       report: Optional[IndexReport] = None
                       ) -> IndexReport:
        """Index only the given messages and embed only their chunks.

        The per-turn indexing chore (M-05 write-back): re-indexing
        the whole store on every turn would make indexing quadratic
        in conversation length, so a turn indexes exactly the
        exchange it wrote. Embedding failures are reported, never
        raised — indexing is a chore, not the turn.
        """
        report = report or IndexReport()
        new_chunks = []
        for msg in messages:
            before = {c.id for c in self.store.list_chunks(
                conversation_id)}
            self._index_source("message", msg.id, conversation_id,
                               chunk_message_text(msg), report)
            new_chunks.extend(
                c for c in self.store.list_chunks(conversation_id)
                if c.id not in before)
        model = self.config.embeddings.model
        for i in range(0, len(new_chunks), EMBED_BATCH):
            batch = new_chunks[i:i + EMBED_BATCH]
            try:
                vectors = self.embed_client.embed(
                    [c.text for c in batch])
            except ClientError as exc:
                report.embedding_errors.append(str(exc))
                logger.warning("per-turn embedding chore failed: %s",
                               exc)
                break
            for chunk, vector in zip(batch, vectors):
                self.store.set_embedding(chunk.id, model, vector)
                report.embeddings_written += 1
        if report.embeddings_written:
            self._invalidate_vectors()
        return report

    def index_summaries(self, conversation_id: Optional[int] = None,
                        report: Optional[IndexReport] = None
                        ) -> IndexReport:
        report = report or IndexReport()
        for summary in self.store.list_summaries(conversation_id):
            self._index_source("summary", summary.id,
                               summary.conversation_id,
                               split_text(summary.text), report)
            self._summary_cache[summary.id] = summary
        return report

    def index_working_state(self, report: Optional[IndexReport] = None
                            ) -> IndexReport:
        """Tier S material: index every blackboard entry as a chunk."""
        report = report or IndexReport()
        import json as _json
        for item in self.store.list_all_working():
            conv_id = (int(item.scope_id)
                       if item.scope == "conversation"
                       and str(item.scope_id).isdigit() else None)
            text = f"{item.key}: {_json.dumps(item.value)}"
            self._index_source("working", item.id, conv_id,
                               [text], report)
        return report

    def _invalidate_vectors(self) -> None:
        self._vector_cache = None

    def embed_pending(self, report: Optional[IndexReport] = None
                      ) -> IndexReport:
        """Embed every chunk that lacks a vector for the config model."""
        report = report or IndexReport()
        model = self.config.embeddings.model
        pending = self.store.chunks_without_embeddings(model)
        for i in range(0, len(pending), EMBED_BATCH):
            batch = pending[i:i + EMBED_BATCH]
            try:
                vectors = self.embed_client.embed(
                    [c.text for c in batch])
            except ClientError as exc:
                report.embedding_errors.append(str(exc))
                logger.warning("embedding chore failed: %s", exc)
                break
            for chunk, vector in zip(batch, vectors):
                self.store.set_embedding(chunk.id, model, vector)
                report.embeddings_written += 1
        if report.embeddings_written:
            self._invalidate_vectors()
        return report

    def index_all(self) -> IndexReport:
        """Full indexing chore: chunks for everything, then embeddings."""
        report = IndexReport()
        for conv in self.store.list_conversations():
            self.index_conversation(conv.id, report)
        self.index_summaries(report=report)
        self.index_working_state(report)
        self.embed_pending(report)
        return report

    def index_pending(self) -> IndexReport:
        """Incremental chore: (re)index all sources, embed what's new.

        Re-indexing a source replaces its chunks, so this stays
        correct as the log grows; Minni stores are small by design.
        """
        return self.index_all()

    def _vectors(self) -> tuple[dict[int, list[float]], dict[int, float]]:
        """Stored vectors + their norms, cached by the store stamp.

        M-07 performance fix: unpacking every float32 blob and
        recomputing every norm on EVERY query cost ~890 ms of a
        ~895 ms fused search on a 10,000-chunk store — Minni was
        the slow part of the turn. The stamp check is one aggregate
        query; while it is unchanged the unpacked vectors and norms
        are reused, and any embedding write moves the stamp and
        forces a refill.
        """
        model = self.config.embeddings.model
        stamp = self.store.embeddings_stamp(model)
        if self._vector_cache is not None and                 self._vector_cache[0] == stamp:
            return self._vector_cache[1], self._vector_cache[2]
        vectors = self.store.get_embeddings(model)
        norms = {}
        for cid, vec in vectors.items():
            nrm = math.sqrt(sum(x * x for x in vec))
            norms[cid] = 1.0 / nrm if nrm > 0.0 else 0.0
        self._vector_cache = (stamp, vectors, norms)
        return vectors, norms

    # -- span resolution ------------------------------------------------

    def _summary(self, summary_id: int) -> Optional[Summary]:
        if summary_id not in self._summary_cache:
            for summary in self.store.list_summaries():
                self._summary_cache[summary.id] = summary
        return self._summary_cache.get(summary_id)

    def _span_of(self, chunk: Chunk
                 ) -> tuple[Optional[int], Optional[int],
                            Optional[int], Optional[int]]:
        if chunk.source_kind == "message":
            msg = self.store.get_message(chunk.source_id)
            return msg.id, msg.id, msg.seq, msg.seq
        if chunk.source_kind == "summary":
            summary = self._summary(chunk.source_id)
            if summary is None:
                return None, None, None, None
            start = self.store.get_message(summary.span_start_msg_id)
            end = self.store.get_message(summary.span_end_msg_id)
            return summary.span_start_msg_id, summary.span_end_msg_id, start.seq, end.seq
        return None, None, None, None

    # -- the fused query ---------------------------------------------------

    def search(self, query: str) -> RetrievalResult:
        started = time.perf_counter()
        cfg = self.config.retrieval
        depth = cfg.per_signal_depth
        result = RetrievalResult(query=query)
        rankings: dict[str, list[int]] = {}

        # Signal 1: FTS5 (phrase first, then any-token fallback).
        fts_ids: list[int] = []
        try:
            fts_ids = [cid for cid, _ in
                       self.store.fts_search(_fts_match(query), depth)]
            if not fts_ids:
                fts_ids = [cid for cid, _ in self.store.fts_search(
                    _fts_match_or(query), depth)]
        except Exception as exc:  # malformed MATCH etc. — honest empty
            logger.warning("FTS signal failed for %r: %s", query, exc)
        if fts_ids:
            rankings["fts"] = fts_ids
            result.signals.append("fts")

        # Signal 2: embeddings (cosine in-process). Down = degraded.
        degraded_reason = ""
        vectors, norms = self._vectors()
        if not vectors:
            degraded_reason = "no embeddings stored for the config model"
        else:
            try:
                query_vec = self.embed_client.embed([query])[0]
            except ClientError as exc:
                degraded_reason = f"embedding endpoint down: {exc}"
            else:
                from operator import mul as _mul
                q_norm = math.sqrt(sum(map(_mul, query_vec, query_vec)))
                q_recip = 1.0 / q_norm if q_norm > 0.0 else 0.0
                scored = sorted(
                    ((sum(map(_mul, query_vec, vec))
                      * q_recip * norms[cid], cid)
                     for cid, vec in vectors.items()),
                    key=lambda p: (-p[0], p[1]))
                emb_ids = [cid for score, cid in scored[:depth]
                           if score > 0.0]
                if emb_ids:
                    rankings["embeddings"] = emb_ids
                    result.signals.append("embeddings")
        if "embeddings" not in result.signals:
            result.degraded = True
            result.degraded_reason = (
                degraded_reason or "embedding signal unavailable")

        # Signal 3: Tier B through its adapter (M-06: live door).
        # Rank-based only: upstream scores top out near 0.033, so no
        # cosine-style cutoff is ever applied to this signal. A dead
        # or absent Tier B never escapes into the turn: the search
        # is wrapped, the status is reported honestly, and the local
        # signals answer alone.
        tierb_ranked: list[TierBHit] = []
        tierb_depth = depth
        tierb_cfg = getattr(self.config, "tierb", None)
        if tierb_cfg is not None and getattr(tierb_cfg, "enabled", False):
            tierb_depth = min(depth, tierb_cfg.result_depth)
        if getattr(self.tierb, "available", False):
            try:
                tierb_ranked = list(self.tierb.search(query, tierb_depth))
            except Exception as exc:  # an adapter fault is metadata, not a turn failure
                logger.warning("Tier B search failed for %r: %s", query, exc)
                tierb_ranked = []
                result.tierb_status = f"unavailable: {exc}"
            else:
                result.tierb_status = str(
                    getattr(self.tierb, "status", "wired") or "wired")
            result.signals.append("tierb")
        else:
            result.tierb_status = str(
                getattr(self.tierb, "status", "")
                or "absent (null adapter)")

        # Tier B participates in the same RRF fusion as a third
        # signal, keyed by its chunk citation so it can never
        # collide with a local chunk id. Its fused order (and the
        # rrf_score recorded on each hit) comes from this fusion;
        # the hits themselves stay in tierb_hits, labelled tierb.
        tierb_keys: list[tuple[str, int]] = [
            ("tierb", h.chunk_id if h.chunk_id is not None else -i)
            for i, h in enumerate(tierb_ranked)]
        tierb_by_key: dict[tuple[str, int], TierBHit] = dict(
            zip(tierb_keys, tierb_ranked))
        all_rankings: dict[str, list] = {
            name: list(ids) for name, ids in rankings.items()}
        if tierb_keys:
            all_rankings["tierb"] = list(tierb_keys)
        fused = rrf_fuse(all_rankings, k=cfg.rrf_k)
        fused_tierb: list[TierBHit] = []
        chunk_hits: list[RetrievalHit] = []
        summary_hits: list[SummaryHit] = []
        for hit in fused:
            if isinstance(hit.item, tuple):
                base = tierb_by_key.get(hit.item)  # type: ignore[arg-type]
                if base is not None and len(fused_tierb) < cfg.fused_chunks:
                    import dataclasses as _dc
                    fused_tierb.append(_dc.replace(base, rrf_score=hit.score))
                continue
            chunk = self.store.get_chunk(int(hit.item))
            s_start, s_end, seq_start, seq_end = self._span_of(chunk)
            summary = (self._summary(chunk.source_id)
                       if chunk.source_kind == "summary" else None)
            if summary is not None and summary.kind == "final":
                if len(summary_hits) < cfg.fused_summaries:
                    summary_hits.append(SummaryHit(
                        summary_id=summary.id,
                        conversation_id=summary.conversation_id,
                        text=chunk.text, score=hit.score,
                        span_start_msg_id=summary.span_start_msg_id,
                        span_end_msg_id=summary.span_end_msg_id,
                        span_start_seq=seq_start or 0,
                        span_end_seq=seq_end or 0))
                continue
            if len(chunk_hits) < cfg.fused_chunks:
                chunk_hits.append(RetrievalHit(
                    chunk_id=chunk.id, source_kind=chunk.source_kind,
                    source_id=chunk.source_id,
                    conversation_id=chunk.conversation_id,
                    text=chunk.text, score=hit.score,
                    best_rank=hit.best_rank,
                    span_start_msg_id=s_start, span_end_msg_id=s_end,
                    span_start_seq=seq_start, span_end_seq=seq_end))
            if (len(chunk_hits) >= cfg.fused_chunks
                    and len(summary_hits) >= cfg.fused_summaries):
                break
        result.chunks = chunk_hits
        result.summaries = summary_hits
        result.tierb_hits = fused_tierb
        result.latency_ms = (time.perf_counter() - started) * 1000.0
        return result
