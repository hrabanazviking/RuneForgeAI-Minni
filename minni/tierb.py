"""Tier B: the read-only door to Bifröst, the second brain.

The Jarl's ruling: Tier B is READ-ONLY. Retrieval flows out; nothing
ever flows in. The adapter interface therefore exposes no write
method at all — read-only by construction. The door lands in M-06;
this M-00 skeleton fixes the interface vocabulary.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol, Sequence

logger = logging.getLogger("minni.tierb")


@dataclass(frozen=True)
class TierBHit:
    """One Tier B hit, labelled with its source reference."""

    source_ref: str
    text: str
    score: float


class TierBAdapter(Protocol):
    """The read-only Tier B adapter interface (search only)."""

    def search(self, query: str, depth: int) -> Sequence[TierBHit]:
        """Return up to ``depth`` hits for ``query``."""
        ...
