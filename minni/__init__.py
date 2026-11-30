"""Minni — conversation memory and model-routing layer.

Memory is separated from the model: one SQLite store holds the full
conversation log (the truth), span-linked summaries (navigation),
Tier S working state, tasks, and the routing log. Models are shown
assembled views of a record that is never truncated.
"""

import logging

__version__ = "0.1.0"

logger = logging.getLogger("minni")

__all__ = ["__version__", "logger"]
