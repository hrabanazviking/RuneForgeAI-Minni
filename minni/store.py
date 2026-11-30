"""The Minni store: one SQLite database per instance (WAL mode).

The full log is append-only truth: messages are only ever inserted,
never updated or deleted, and ``seq`` is gapless per conversation.
Summaries are navigation — every summary row carries the exact log
span it digests. Tier S working state is a scoped blackboard:
``conversation`` scope and ``instance`` scope never leak into each
other; the only bridge is the explicit promotion path.

Every write is transactional (BEGIN IMMEDIATE), so a writer killed
mid-stream leaves the store readable and consistent: each committed
message is present and verbatim, and no partial message exists.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional, Sequence

logger = logging.getLogger("minni.store")

SCHEMA_VERSION = 1

SCOPES = ("conversation", "instance")
SUMMARY_KINDS = ("living", "final")

_MIGRATIONS: dict[int, list[str]] = {
    1: [
        """CREATE TABLE conversations (
            id INTEGER PRIMARY KEY,
            host TEXT NOT NULL,
            instance TEXT NOT NULL,
            title TEXT,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed'))
        )""",
        """CREATE TABLE messages (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL
                REFERENCES conversations(id),
            seq INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            tier_served TEXT,
            meta_json TEXT,
            UNIQUE (conversation_id, seq)
        )""",
        """CREATE TABLE summaries (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL
                REFERENCES conversations(id),
            kind TEXT NOT NULL CHECK (kind IN ('living', 'final')),
            text TEXT NOT NULL,
            span_start_msg_id INTEGER NOT NULL
                REFERENCES messages(id),
            span_end_msg_id INTEGER NOT NULL
                REFERENCES messages(id),
            created_at TEXT NOT NULL,
            model_name TEXT
        )""",
        """CREATE TABLE working_state (
            id INTEGER PRIMARY KEY,
            scope TEXT NOT NULL
                CHECK (scope IN ('conversation', 'instance')),
            scope_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (scope, scope_id, key)
        )""",
        """CREATE TABLE tasks (
            id INTEGER PRIMARY KEY,
            scope_id TEXT NOT NULL,
            title TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'open'
                CHECK (state IN ('open', 'closed')),
            tier TEXT,
            created_at TEXT NOT NULL,
            closed_at TEXT
        )""",
        """CREATE TABLE routing_log (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL
                REFERENCES conversations(id),
            turn_seq INTEGER NOT NULL,
            tier TEXT NOT NULL,
            rule_fired TEXT NOT NULL,
            reason TEXT NOT NULL,
            assembled_tokens INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE chunks (
            id INTEGER PRIMARY KEY,
            source_kind TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            conversation_id INTEGER,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        """CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, content='chunks', content_rowid='id'
        )""",
        """CREATE TABLE embeddings (
            chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id),
            model_name TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vector_blob BLOB NOT NULL
        )""",
    ],
}


class StoreError(Exception):
    """Raised on store misuse: unknown ids, closed logs, bad scope."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Conversation:
    """One conversation record."""

    id: int
    host: str
    instance: str
    title: Optional[str]
    started_at: str
    ended_at: Optional[str]
    status: str


@dataclass(frozen=True)
class Message:
    """One message in the full log. Append-only; never mutated."""

    id: int
    conversation_id: int
    seq: int
    role: str
    content: str
    created_at: str
    tier_served: Optional[str] = None
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Summary:
    """A summary digesting exactly the log span it names."""

    id: int
    conversation_id: int
    kind: str
    text: str
    span_start_msg_id: int
    span_end_msg_id: int
    created_at: str
    model_name: Optional[str] = None


@dataclass(frozen=True)
class WorkingItem:
    """One Tier S blackboard entry."""

    id: int
    scope: str
    scope_id: str
    key: str
    value: object
    updated_at: str


@dataclass(frozen=True)
class Task:
    """One task record; the router's stickiness reads these."""

    id: int
    scope_id: str
    title: str
    state: str
    tier: Optional[str]
    created_at: str
    closed_at: Optional[str] = None


@dataclass(frozen=True)
class RoutingEntry:
    """One routing_log row: a routed turn and the rule that fired."""

    id: int
    conversation_id: int
    turn_seq: int
    tier: str
    rule_fired: str
    reason: str
    assembled_tokens: int
    created_at: str


class Store:
    """A connection to one instance's SQLite store (WAL mode)."""

    def __init__(self, path: str) -> None:
        self.path = str(path)
        parent = Path(self.path).expanduser().parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._migrate()
        logger.debug("store opened at %s (WAL, schema v%d)",
                     self.path, self.schema_version)

    # -- schema -----------------------------------------------------

    def _migrate(self) -> None:
        row = self._conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
        current = int(row["value"]) if row else 0
        for version in range(current + 1, SCHEMA_VERSION + 1):
            with self._write_txn():
                for statement in _MIGRATIONS[version]:
                    self._conn.execute(statement)
                self._conn.execute(
                    "INSERT OR REPLACE INTO schema_meta(key, value) "
                    "VALUES ('schema_version', ?)", (str(version),))
            logger.info("store schema migrated to v%d", version)

    @property
    def schema_version(self) -> int:
        row = self._conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
        return int(row["value"]) if row else 0

    def journal_mode(self) -> str:
        row = self._conn.execute("PRAGMA journal_mode").fetchone()
        return str(row[0])

    def integrity_check(self) -> str:
        """Return the PRAGMA integrity_check verdict ('ok' if sound)."""
        row = self._conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0])

    def integrity_verdicts(self) -> list[str]:
        """Every row of PRAGMA integrity_check (a sound store: ['ok']).

        integrity_check returns one row per problem found, so the
        single-row read in :meth:`integrity_check` can under-report
        a multiply-damaged store; the M-07 self-check reads them
        all.
        """
        rows = self._conn.execute("PRAGMA integrity_check").fetchall()
        return [str(row[0]) for row in rows]

    def foreign_key_violations(self) -> list[str]:
        """PRAGMA foreign_key_check rows as strings ([] when clean)."""
        rows = self._conn.execute("PRAGMA foreign_key_check").fetchall()
        return [", ".join(str(col) for col in tuple(row))
                for row in rows]

    @contextmanager
    def _write_txn(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- conversations ----------------------------------------------

    @staticmethod
    def _to_conversation(row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=row["id"], host=row["host"], instance=row["instance"],
            title=row["title"], started_at=row["started_at"],
            ended_at=row["ended_at"], status=row["status"])

    def open_conversation(self, host: str, instance: str,
                          title: Optional[str] = None) -> Conversation:
        """Open a new conversation and return its record."""
        with self._write_txn():
            cursor = self._conn.execute(
                "INSERT INTO conversations"
                "(host, instance, title, started_at, status) "
                "VALUES (?, ?, ?, ?, 'open')",
                (host, instance, title, _now()))
            conv_id = int(cursor.lastrowid)
        return self.get_conversation(conv_id)

    def get_conversation(self, conversation_id: int) -> Conversation:
        row = self._conn.execute(
            "SELECT * FROM conversations WHERE id = ?",
            (conversation_id,)).fetchone()
        if row is None:
            raise StoreError(f"no conversation with id {conversation_id}")
        return self._to_conversation(row)

    def close_conversation(self, conversation_id: int) -> Conversation:
        """Close an open conversation; closing twice is an error."""
        with self._write_txn():
            conv = self.get_conversation(conversation_id)
            if conv.status != "open":
                raise StoreError(
                    f"conversation {conversation_id} is already closed")
            self._conn.execute(
                "UPDATE conversations SET status='closed', ended_at=? "
                "WHERE id = ?", (_now(), conversation_id))
        return self.get_conversation(conversation_id)

    def list_conversations(
            self, status: Optional[str] = None) -> list[Conversation]:
        if status is None:
            rows = self._conn.execute(
                "SELECT * FROM conversations ORDER BY id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM conversations WHERE status = ? "
                "ORDER BY id", (status,)).fetchall()
        return [self._to_conversation(row) for row in rows]

    # -- the full log (append-only) -----------------------------------

    @staticmethod
    def _to_message(row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"], conversation_id=row["conversation_id"],
            seq=row["seq"], role=row["role"], content=row["content"],
            created_at=row["created_at"],
            tier_served=row["tier_served"],
            meta=json.loads(row["meta_json"]) if row["meta_json"]
            else {})

    def append_message(self, conversation_id: int, role: str,
                       content: str,
                       tier_served: Optional[str] = None,
                       meta: Optional[dict] = None) -> Message:
        """Append one message; seq is the next gapless integer.

        The whole append is one IMMEDIATE transaction, so concurrent
        or interleaved writers can never produce a gap or a duplicate
        seq, and a killed writer never leaves a partial message.
        """
        with self._write_txn():
            conv = self.get_conversation(conversation_id)
            if conv.status != "open":
                raise StoreError(
                    f"conversation {conversation_id} is closed; "
                    f"the full log of a closed conversation is sealed")
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages "
                "WHERE conversation_id = ?",
                (conversation_id,)).fetchone()
            seq = int(row["max_seq"]) + 1
            cursor = self._conn.execute(
                "INSERT INTO messages"
                "(conversation_id, seq, role, content, created_at, "
                "tier_served, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, seq, role, content, _now(),
                 tier_served,
                 json.dumps(meta) if meta is not None else None))
            message_id = int(cursor.lastrowid)
        return self.get_message(message_id)

    def get_message(self, message_id: int) -> Message:
        row = self._conn.execute(
            "SELECT * FROM messages WHERE id = ?",
            (message_id,)).fetchone()
        if row is None:
            raise StoreError(f"no message with id {message_id}")
        return self._to_message(row)

    def get_messages(self, conversation_id: int,
                     after_seq: int = 0,
                     limit: Optional[int] = None) -> list[Message]:
        """Messages of a conversation in seq order (the truth, whole)."""
        sql = ("SELECT * FROM messages WHERE conversation_id = ? "
               "AND seq > ? ORDER BY seq")
        params: list = [conversation_id, after_seq]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [self._to_message(row) for row in rows]

    def message_count(self, conversation_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM messages "
            "WHERE conversation_id = ?", (conversation_id,)).fetchone()
        return int(row["n"])

    # -- summaries (navigation over the log) ---------------------------

    def add_summary(self, conversation_id: int, kind: str, text: str,
                    span_start_msg_id: int, span_end_msg_id: int,
                    model_name: Optional[str] = None) -> Summary:
        """Record a summary over an exact log span (ids, not seqs)."""
        if kind not in SUMMARY_KINDS:
            raise StoreError(
                f"summary kind must be one of {SUMMARY_KINDS}, "
                f"got {kind!r}")
        with self._write_txn():
            self.get_conversation(conversation_id)
            for msg_id in (span_start_msg_id, span_end_msg_id):
                msg = self.get_message(msg_id)
                if msg.conversation_id != conversation_id:
                    raise StoreError(
                        f"summary span message {msg_id} belongs to "
                        f"conversation {msg.conversation_id}, not "
                        f"{conversation_id}")
            cursor = self._conn.execute(
                "INSERT INTO summaries"
                "(conversation_id, kind, text, span_start_msg_id, "
                "span_end_msg_id, created_at, model_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, kind, text, span_start_msg_id,
                 span_end_msg_id, _now(), model_name))
            summary_id = int(cursor.lastrowid)
        row = self._conn.execute(
            "SELECT * FROM summaries WHERE id = ?",
            (summary_id,)).fetchone()
        return Summary(
            id=row["id"], conversation_id=row["conversation_id"],
            kind=row["kind"], text=row["text"],
            span_start_msg_id=row["span_start_msg_id"],
            span_end_msg_id=row["span_end_msg_id"],
            created_at=row["created_at"], model_name=row["model_name"])

    def list_summaries(self, conversation_id: Optional[int] = None,
                       kind: Optional[str] = None) -> list[Summary]:
        sql = "SELECT * FROM summaries"
        clauses, params = [], []
        if conversation_id is not None:
            clauses.append("conversation_id = ?")
            params.append(conversation_id)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        rows = self._conn.execute(sql, params).fetchall()
        return [Summary(
            id=r["id"], conversation_id=r["conversation_id"],
            kind=r["kind"], text=r["text"],
            span_start_msg_id=r["span_start_msg_id"],
            span_end_msg_id=r["span_end_msg_id"],
            created_at=r["created_at"], model_name=r["model_name"])
            for r in rows]

    # -- Tier S blackboard ---------------------------------------------

    @staticmethod
    def _check_scope(scope: str) -> None:
        if scope not in SCOPES:
            raise StoreError(
                f"working_state scope must be one of {SCOPES}, "
                f"got {scope!r}")

    @staticmethod
    def _to_working(row: sqlite3.Row) -> WorkingItem:
        return WorkingItem(
            id=row["id"], scope=row["scope"], scope_id=row["scope_id"],
            key=row["key"], value=json.loads(row["value_json"]),
            updated_at=row["updated_at"])

    def set_working(self, scope: str, scope_id: str, key: str,
                    value: object) -> WorkingItem:
        """Set one blackboard entry (JSON-serializable value)."""
        self._check_scope(scope)
        try:
            value_json = json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise StoreError(
                f"working_state value for key {key!r} is not "
                f"JSON-serializable: {exc}") from exc
        with self._write_txn():
            self._conn.execute(
                "INSERT INTO working_state"
                "(scope, scope_id, key, value_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, scope_id, key) DO UPDATE SET "
                "value_json = excluded.value_json, "
                "updated_at = excluded.updated_at",
                (scope, str(scope_id), key, value_json, _now()))
        item = self.get_working(scope, scope_id, key)
        assert item is not None  # just written in this transaction
        return item

    def get_working(self, scope: str, scope_id: str,
                    key: str) -> Optional[WorkingItem]:
        """Read one entry from exactly one scope — never across scopes."""
        self._check_scope(scope)
        row = self._conn.execute(
            "SELECT * FROM working_state WHERE scope = ? "
            "AND scope_id = ? AND key = ?",
            (scope, str(scope_id), key)).fetchone()
        return self._to_working(row) if row else None

    def list_working(self, scope: str,
                     scope_id: str) -> list[WorkingItem]:
        """All entries of exactly one (scope, scope_id), key-ordered."""
        self._check_scope(scope)
        rows = self._conn.execute(
            "SELECT * FROM working_state WHERE scope = ? "
            "AND scope_id = ? ORDER BY key",
            (scope, str(scope_id))).fetchall()
        return [self._to_working(row) for row in rows]

    def list_all_working(self) -> list[WorkingItem]:
        """Every blackboard entry in the store (indexing reads this)."""
        rows = self._conn.execute(
            "SELECT * FROM working_state ORDER BY id").fetchall()
        return [self._to_working(row) for row in rows]

    def promote_working(self, key: str, conversation_id: int,
                        instance_id: str) -> WorkingItem:
        """The defined promotion path: copy a conversation-scope entry
        into instance scope. This is the ONLY way a conversation item
        becomes visible at instance scope — reads never cross scopes.
        """
        source = self.get_working("conversation", str(conversation_id),
                                  key)
        if source is None:
            raise StoreError(
                f"no conversation-scope working item {key!r} in "
                f"conversation {conversation_id} to promote")
        return self.set_working("instance", instance_id, key,
                                source.value)

    # -- tasks ----------------------------------------------------------

    @staticmethod
    def _to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"], scope_id=row["scope_id"], title=row["title"],
            state=row["state"], tier=row["tier"],
            created_at=row["created_at"], closed_at=row["closed_at"])

    def open_task(self, scope_id: str, title: str,
                  tier: Optional[str] = None) -> Task:
        """Open a task, stamped with the tier that owns it (if any)."""
        with self._write_txn():
            cursor = self._conn.execute(
                "INSERT INTO tasks"
                "(scope_id, title, state, tier, created_at) "
                "VALUES (?, ?, 'open', ?, ?)",
                (str(scope_id), title, tier, _now()))
            task_id = int(cursor.lastrowid)
        return self.get_task(task_id)

    def get_task(self, task_id: int) -> Task:
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise StoreError(f"no task with id {task_id}")
        return self._to_task(row)

    def set_task_tier(self, task_id: int, tier: str) -> Task:
        """(Re)stamp an open task's tier."""
        with self._write_txn():
            task = self.get_task(task_id)
            if task.state != "open":
                raise StoreError(f"task {task_id} is closed")
            self._conn.execute(
                "UPDATE tasks SET tier = ? WHERE id = ?",
                (tier, task_id))
        return self.get_task(task_id)

    def close_task(self, task_id: int) -> Task:
        """Close an open task; closing twice is an error."""
        with self._write_txn():
            task = self.get_task(task_id)
            if task.state != "open":
                raise StoreError(f"task {task_id} is already closed")
            self._conn.execute(
                "UPDATE tasks SET state='closed', closed_at = ? "
                "WHERE id = ?", (_now(), task_id))
        return self.get_task(task_id)

    def list_tasks(self, scope_id: Optional[str] = None,
                   state: Optional[str] = None) -> list[Task]:
        sql = "SELECT * FROM tasks"
        clauses, params = [], []
        if scope_id is not None:
            clauses.append("scope_id = ?")
            params.append(str(scope_id))
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._to_task(row) for row in rows]

    # -- routing log ------------------------------------------------------

    def log_routing(self, conversation_id: int, turn_seq: int,
                    tier: str, rule_fired: str, reason: str,
                    assembled_tokens: int = 0) -> RoutingEntry:
        """Write one routing_log row for a routed turn."""
        with self._write_txn():
            self.get_conversation(conversation_id)
            cursor = self._conn.execute(
                "INSERT INTO routing_log"
                "(conversation_id, turn_seq, tier, rule_fired, reason, "
                "assembled_tokens, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, turn_seq, tier, rule_fired, reason,
                 assembled_tokens, _now()))
            entry_id = int(cursor.lastrowid)
        row = self._conn.execute(
            "SELECT * FROM routing_log WHERE id = ?",
            (entry_id,)).fetchone()
        return RoutingEntry(
            id=row["id"], conversation_id=row["conversation_id"],
            turn_seq=row["turn_seq"], tier=row["tier"],
            rule_fired=row["rule_fired"], reason=row["reason"],
            assembled_tokens=row["assembled_tokens"],
            created_at=row["created_at"])

    def list_routing(self, conversation_id: int) -> list[RoutingEntry]:
        rows = self._conn.execute(
            "SELECT * FROM routing_log WHERE conversation_id = ? "
            "ORDER BY id", (conversation_id,)).fetchall()
        return [RoutingEntry(
            id=r["id"], conversation_id=r["conversation_id"],
            turn_seq=r["turn_seq"], tier=r["tier"],
            rule_fired=r["rule_fired"], reason=r["reason"],
            assembled_tokens=r["assembled_tokens"],
            created_at=r["created_at"]) for r in rows]

    # -- retrieval index (chunks / FTS5 / embeddings; built by M-03) ---

    def add_chunk(self, source_kind: str, source_id: int,
                  conversation_id: Optional[int],
                  text: str) -> "Chunk":
        """Add one index chunk and its FTS5 entry (one transaction)."""
        with self._write_txn():
            cursor = self._conn.execute(
                "INSERT INTO chunks"
                "(source_kind, source_id, conversation_id, text, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (source_kind, source_id, conversation_id, text,
                 _now()))
            chunk_id = int(cursor.lastrowid)
            self._conn.execute(
                "INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)",
                (chunk_id, text))
        return self.get_chunk(chunk_id)

    def get_chunk(self, chunk_id: int) -> "Chunk":
        row = self._conn.execute(
            "SELECT * FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if row is None:
            raise StoreError(f"no chunk with id {chunk_id}")
        return Chunk(id=row["id"], source_kind=row["source_kind"],
                     source_id=row["source_id"],
                     conversation_id=row["conversation_id"],
                     text=row["text"], created_at=row["created_at"])

    def list_chunks(self, conversation_id: Optional[int] = None,
                    source_kind: Optional[str] = None) -> list["Chunk"]:
        sql = "SELECT * FROM chunks"
        clauses, params = [], []
        if conversation_id is not None:
            clauses.append("conversation_id = ?")
            params.append(conversation_id)
        if source_kind is not None:
            clauses.append("source_kind = ?")
            params.append(source_kind)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        rows = self._conn.execute(sql, params).fetchall()
        return [Chunk(id=r["id"], source_kind=r["source_kind"],
                      source_id=r["source_id"],
                      conversation_id=r["conversation_id"],
                      text=r["text"], created_at=r["created_at"])
                for r in rows]

    def delete_chunks_for(self, source_kind: str,
                          source_id: int) -> int:
        """Remove a source's chunks (+FTS entries, +embeddings).

        Used by the indexer so re-indexing a source is idempotent.
        The full log itself is never touched — only the index.
        """
        rows = self._conn.execute(
            "SELECT id, text FROM chunks WHERE source_kind = ? "
            "AND source_id = ?", (source_kind, source_id)).fetchall()
        with self._write_txn():
            for row in rows:
                self._conn.execute(
                    "INSERT INTO chunks_fts(chunks_fts, rowid, text) "
                    "VALUES ('delete', ?, ?)",
                    (row["id"], row["text"]))
                self._conn.execute(
                    "DELETE FROM embeddings WHERE chunk_id = ?",
                    (row["id"],))
                self._conn.execute(
                    "DELETE FROM chunks WHERE id = ?", (row["id"],))
        return len(rows)

    def fts_search(self, match_query: str,
                   depth: int) -> list[tuple[int, float]]:
        """FTS5 search: [(chunk_id, bm25_rank)] best-first."""
        rows = self._conn.execute(
            "SELECT rowid AS cid, rank FROM chunks_fts "
            "WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
            (match_query, depth)).fetchall()
        return [(int(r["cid"]), float(r["rank"])) for r in rows]

    def set_embedding(self, chunk_id: int, model_name: str,
                      vector: Sequence[float]) -> None:
        """Store one chunk's embedding vector (float32 blob)."""
        import struct as _struct
        blob = _struct.pack(f"<{len(vector)}f", *vector)
        with self._write_txn():
            self._conn.execute(
                "INSERT OR REPLACE INTO embeddings"
                "(chunk_id, model_name, dim, vector_blob) "
                "VALUES (?, ?, ?, ?)",
                (chunk_id, model_name, len(vector), blob))

    def get_embeddings(self, model_name: Optional[str] = None
                       ) -> dict[int, list[float]]:
        """All stored vectors: {chunk_id: [floats]}."""
        import struct as _struct
        if model_name is None:
            rows = self._conn.execute(
                "SELECT chunk_id, dim, vector_blob FROM embeddings"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT chunk_id, dim, vector_blob FROM embeddings "
                "WHERE model_name = ?", (model_name,)).fetchall()
        out: dict[int, list[float]] = {}
        for row in rows:
            out[int(row["chunk_id"])] = list(_struct.unpack(
                f"<{int(row['dim'])}f", row["vector_blob"]))
        return out

    def embeddings_stamp(self, model_name: str) -> tuple[int, int, int]:
        """A cheap change stamp over one model's embedding rows.

        (row count, max chunk id, total vector-blob bytes): any
        insert, delete, or replace of a stored vector moves at
        least one component, so caches keyed on this stamp never
        serve a stale vector set. One aggregate query; the M-07
        performance pass measured the naive per-query unpack it
        replaces at ~280 ms on a 10,000-chunk store.
        """
        row = self._conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(MAX(chunk_id), 0) AS mx, "
            "COALESCE(SUM(dim), 0) AS bytes "
            "FROM embeddings WHERE model_name = ?",
            (model_name,)).fetchone()
        return (int(row["n"]), int(row["mx"]), int(row["bytes"]))

    def chunks_without_embeddings(self, model_name: str) -> list["Chunk"]:
        rows = self._conn.execute(
            "SELECT c.* FROM chunks c LEFT JOIN embeddings e "
            "ON e.chunk_id = c.id AND e.model_name = ? "
            "WHERE e.chunk_id IS NULL ORDER BY c.id",
            (model_name,)).fetchall()
        return [Chunk(id=r["id"], source_kind=r["source_kind"],
                      source_id=r["source_id"],
                      conversation_id=r["conversation_id"],
                      text=r["text"], created_at=r["created_at"])
                for r in rows]


@dataclass(frozen=True)
class Chunk:
    """One retrieval-index chunk over a log span or a summary."""

    id: int
    source_kind: str
    source_id: int
    conversation_id: Optional[int]
    text: str
    created_at: str
