"""Memory chores: living summaries, final summaries, tidying.

M-00 skeleton: the cadence decision of ROADMAP section 2.2 as a pure
function. The chore engine itself lands in M-02.
"""

from __future__ import annotations

import logging

from minni.config import ChoresConfig

logger = logging.getLogger("minni.chores")


def should_refresh(messages_since_refresh: int,
                   unsummarized_tail_tokens: int,
                   config: ChoresConfig) -> bool:
    """True when either cadence trigger of section 2.2 has fired."""
    return (
        messages_since_refresh >= config.refresh_every_messages
        or unsummarized_tail_tokens >= config.refresh_tail_tokens
    )
