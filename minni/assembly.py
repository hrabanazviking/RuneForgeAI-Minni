"""Context assembly: the exact view a serving model sees.

M-00 skeleton: the documented token-estimation heuristic
(chars / 4). The full assembly lands in M-05.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("minni.assembly")

CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate tokens for text (chars/4 heuristic, charter M-05)."""
    if not text:
        return 0
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN)
