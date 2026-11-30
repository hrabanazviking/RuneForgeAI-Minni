"""The per-turn router: which tier serves a turn, and why.

M-00 skeleton: the tier vocabulary. The charter section 3.2 rule
chain lands in M-04.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("minni.router")

TIER_LIGHT = "light"
TIER_HEAVY = "heavy"
TIERS = (TIER_LIGHT, TIER_HEAVY)


@dataclass(frozen=True)
class RoutingDecision:
    """One routing decision, as written to the routing log."""

    tier: str
    rule_fired: str
    reason: str
    assembled_tokens: int = 0
    task_id: Optional[int] = None
