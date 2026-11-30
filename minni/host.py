"""The host-facing session API.

Every conversational host (Hermes first) integrates against this
surface. M-00 skeleton: a Host bound to a validated Config. The
session lifecycle lands with the store (M-01) and assembly (M-05).
"""

from __future__ import annotations

import logging
from typing import Optional

from minni.config import Config, load_config

logger = logging.getLogger("minni.host")


class Host:
    """One Minni instance as seen by a conversational host."""

    def __init__(self, config: Config) -> None:
        self.config = config

    @classmethod
    def from_config_file(cls, path: Optional[str] = None) -> "Host":
        """Build a Host from a config file (honest errors propagate)."""
        return cls(load_config(path))

    def tier_table(self) -> dict[str, dict[str, str]]:
        """The resolved tier table for this instance."""
        return self.config.tier_table()
