"""The Minni store: one SQLite database per instance.

M-00 skeleton: opens the database, enables WAL mode, and records the
schema version. The full schema (conversations, messages, summaries,
working_state, tasks, routing_log, retrieval index) lands in M-01.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger("minni.store")

SCHEMA_VERSION = 0


class Store:
    """A connection to one instance's SQLite store (WAL mode)."""

    def __init__(self, path: str) -> None:
        self.path = str(path)
        parent = Path(self.path).expanduser().parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self._conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key, value) "
            "VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        self._conn.commit()
        logger.debug("store opened at %s (WAL)", self.path)

    @property
    def schema_version(self) -> int:
        row = self._conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
        return int(row["value"]) if row else 0

    def journal_mode(self) -> str:
        row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0])

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
