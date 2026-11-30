"""Fused retrieval over Tiers S, M, and B.

M-00 skeleton: reciprocal-rank fusion (the Rúnmál RAG pattern) as a
pure function. Chunking, FTS5, and embeddings land in M-03.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Hashable, Mapping, Sequence

logger = logging.getLogger("minni.retrieval")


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
