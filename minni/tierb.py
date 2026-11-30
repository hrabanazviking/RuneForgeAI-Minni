"""Tier B: the read-only door to Bifrost, the second brain (M-06).

The Jarl's ruling: Tier B is READ-ONLY. Retrieval flows out; nothing
ever flows in. Read-only is enforced by construction at three levels:

1. The adapter surface exposes no write method at all — only
   ``search`` (plus read-only status properties and a read-only
   ``overview`` probe). There is nothing to call that could write.
2. The transport issues HTTP GET requests only. No other method
   exists in this module.
3. The credential is the vault's scoped READ-ONLY key: the upstream
   service itself refuses writes with it (403/405, proven live
   2026-11-19). Minni sources that key at runtime, in-process, from
   the machine-local env file named by ``[tierb] env_file`` in the
   instance config. The token value is never printed, logged,
   stored on the adapter's repr, or written anywhere by Minni.

The live wire format (verified live 2026-11-29 against
``bifrost.service``, the ingest viewer on port 8731):

- ``GET /api/search?q=&k=&hyde=0`` returns ``{query, search_mode,
  degraded, hyde_used, hits: [{id, doc_id, score, sim}]}`` — the
  hits carry ids and rank scores only (the upstream fused score
  tops out near 0.033; it is a rank signal, never a cosine).
- ``GET /api/chunk/{id}`` returns ``{id, doc_id, doc_title, source,
  content_type, chunk_index, text}`` — title, source path, and the
  chunk text live here, so each search hit is followed by one chunk
  fetch.
- ``GET /api/overview`` returns ``{documents, chunks}`` counts.

Honesty law: when the env file is absent or malformed, when the
service is unreachable, or when upstream answers nonsense, the
adapter reports itself unavailable with the reason in ``status``
and ``search`` returns no hits. No exception escapes ``search`` —
a dead Tier B degrades a turn's retrieval, it never breaks it —
and no hit is ever fabricated.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol, Sequence

logger = logging.getLogger("minni.tierb")

ENV_URL_KEY = "SECOND_BRAIN_URL"
ENV_TOKEN_KEY = "SECOND_BRAIN_READ_TOKEN"


class TierBError(Exception):
    """Raised inside the adapter on transport/upstream failure.

    Never escapes :meth:`BifrostTierBAdapter.search`; callers that
    use the lower-level GET helper directly may catch it.
    """


@dataclass(frozen=True)
class TierBHit:
    """One Tier B hit, labelled with its source reference.

    ``source_ref`` is the stable citation (``bifrost:chunk:<id>``).
    ``chunk_id`` is the hit's span: Tier B chunks have no message
    span in Minni's log, so the chunk id IS the span, honestly —
    ``span_start_msg_id``/``span_end_msg_id`` stay None. ``score``
    is the upstream rank score (small, RRF-style; never a cosine).
    ``rrf_score`` is the fused score retrieval assigns when this
    hit participates in reciprocal-rank fusion, else None.
    """

    source_ref: str
    text: str
    score: float
    chunk_id: Optional[int] = None
    doc_id: Optional[int] = None
    title: str = ""
    source_path: str = ""
    tier: str = "tierb"
    rrf_score: Optional[float] = None

    @property
    def span_start_msg_id(self) -> None:
        """Tier B hits have no log message span; the chunk id is it."""
        return None

    @property
    def span_end_msg_id(self) -> None:
        return None


class TierBAdapter(Protocol):
    """The read-only Tier B adapter interface (search only)."""

    available: bool
    name: str
    status: str

    def search(self, query: str, depth: int) -> Sequence[TierBHit]:
        """Return up to ``depth`` hits for ``query``."""
        ...


@dataclass
class DisabledTierBAdapter:
    """The door is closed in config: Tier B contributes nothing."""

    available: bool = False
    name: str = "disabled"
    status: str = "absent (tierb disabled in config)"

    def search(self, query: str, depth: int) -> list[TierBHit]:
        return []


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse a KEY=value env file (quotes stripped, comments skipped)."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


class BifrostTierBAdapter:
    """The live read-only adapter to Bifrost (GET requests only).

    Construct directly with a base URL and token, or via
    :meth:`from_env_file` / :meth:`from_config`, which source both
    from the machine-local env file the instance config names.
    The token is held in a private attribute, used only as the
    Authorization header, and never logged or repr'd.
    """

    name = "bifrost-live"

    def __init__(self, base_url: str = "", token: str = "", *,
                 timeout: float = 30.0,
                 unavailable_reason: str = "") -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self._degraded = False
        self._search_mode = ""
        if unavailable_reason:
            self._available = False
            self.status = f"unavailable: {unavailable_reason}"
        elif not self._base_url or not self._token:
            self._available = False
            self.status = ("unavailable: env file did not provide "
                           f"{ENV_URL_KEY} and {ENV_TOKEN_KEY}")
        else:
            self._available = True
            self.status = "wired (bifrost live adapter)"

    def __repr__(self) -> str:  # the token is never part of a repr
        return (f"BifrostTierBAdapter(name={self.name!r}, "
                f"available={self._available!r}, "
                f"status={self.status!r})")

    @property
    def available(self) -> bool:
        return self._available

    @property
    def degraded(self) -> bool:
        """True when the last upstream answer flagged itself degraded."""
        return self._degraded

    @property
    def search_mode(self) -> str:
        return self._search_mode

    @classmethod
    def from_env_file(cls, env_file: str, *,
                      timeout: float = 30.0) -> "BifrostTierBAdapter":
        """Build from the machine-local env file (runtime, in-process)."""
        path = Path(env_file)
        if not env_file or not path.is_file():
            return cls(unavailable_reason=f"env file not found: {env_file}")
        try:
            values = _parse_env_file(path)
        except OSError as exc:
            return cls(unavailable_reason=f"env file unreadable: {exc}")
        return cls(values.get(ENV_URL_KEY, ""),
                   values.get(ENV_TOKEN_KEY, ""), timeout=timeout)

    @classmethod
    def from_config(cls, config: object) -> TierBAdapter:
        """Build the adapter an instance config asks for.

        Disabled config yields :class:`DisabledTierBAdapter`; enabled
        config yields the live adapter sourced from the named env
        file (which reports itself honestly unavailable when the
        file or the service is absent).
        """
        tierb = getattr(config, "tierb", None)
        if tierb is None or not getattr(tierb, "enabled", False):
            return DisabledTierBAdapter()
        return cls.from_env_file(getattr(tierb, "env_file", ""))

    # -- transport: GET only, by construction -------------------------

    def _get(self, path: str) -> dict:
        url = f"{self._base_url}{path}"
        request = urllib.request.Request(
            url, method="GET",
            headers={"Authorization": f"Bearer {self._token}",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(
                    request, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as exc:
            raise TierBError(f"GET {path} failed: {exc}") from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise TierBError(f"GET {path} returned non-JSON") from exc
        if not isinstance(parsed, dict):
            raise TierBError(f"GET {path} returned a non-object")
        return parsed

    def overview(self) -> Optional[dict]:
        """Read-only vault counts, or None when unavailable."""
        if not self._available:
            return None
        try:
            return self._get("/api/overview")
        except TierBError as exc:
            self._mark_unavailable(exc)
            return None

    def _mark_unavailable(self, exc: Exception) -> None:
        self._available = False
        self.status = f"unavailable: {exc}"
        logger.warning("tierb adapter unavailable: %s", exc)

    # -- the one door ---------------------------------------------------

    def search(self, query: str, depth: int) -> list[TierBHit]:
        """Search Bifrost; honest empty/unavailable, never an exception."""
        if not self._available or depth <= 0 or not query.strip():
            return []
        try:
            qs = urllib.parse.urlencode(
                {"q": query, "k": int(depth), "hyde": 0})
            payload = self._get(f"/api/search?{qs}")
        except TierBError as exc:
            self._mark_unavailable(exc)
            return []
        raw_hits = payload.get("hits")
        if not isinstance(raw_hits, list):
            self._mark_unavailable(
                TierBError("search response carried no hits list"))
            return []
        self._search_mode = str(payload.get("search_mode", ""))
        self._degraded = bool(payload.get("degraded", False))
        if self._degraded:
            self.status = "wired (bifrost live adapter, upstream degraded)"
        else:
            self.status = "wired (bifrost live adapter)"
        hits: list[TierBHit] = []
        skipped = 0
        for raw in raw_hits[:depth]:
            if not isinstance(raw, dict) or raw.get("id") is None:
                skipped += 1
                continue
            chunk_id = int(raw["id"])
            try:
                chunk = self._get(
                    f"/api/chunk/{urllib.parse.quote(str(chunk_id))}")
            except TierBError:
                skipped += 1
                continue
            text = chunk.get("text")
            if not isinstance(text, str) or not text.strip():
                skipped += 1
                continue
            try:
                score = float(raw.get("score", 0.0))
            except (TypeError, ValueError):
                score = 0.0
            doc_id = chunk.get("doc_id", raw.get("doc_id"))
            hits.append(TierBHit(
                source_ref=f"bifrost:chunk:{chunk_id}",
                text=text, score=score, chunk_id=chunk_id,
                doc_id=(int(doc_id) if doc_id is not None else None),
                title=str(chunk.get("doc_title", "")),
                source_path=str(chunk.get("source", ""))))
        if skipped:
            self._degraded = True
            self.status = ("wired (bifrost live adapter, "
                           f"{skipped} hit(s) skipped: chunk fetch "
                           "failed or empty)")
            logger.warning("tierb search skipped %d hit(s)", skipped)
        return hits


def build_tierb_adapter(config: object) -> TierBAdapter:
    """The adapter for an instance config (live when enabled)."""
    return BifrostTierBAdapter.from_config(config)
