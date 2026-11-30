"""A thin OpenAI-compatible chat/embedding client.

Endpoints and models always come from :mod:`minni.config` — this
module contains no endpoint of its own. Errors are honest: an
unreachable endpoint raises :class:`ClientError`, never a fake reply.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional, Sequence

logger = logging.getLogger("minni.client")


class ClientError(Exception):
    """Raised when an endpoint call fails or returns nonsense."""


@dataclass(frozen=True)
class ChatMessage:
    """One chat message for an OpenAI-compatible request."""

    role: str
    content: str


class OpenAIClient:
    """Minimal OpenAI-compatible client built on the stdlib only."""

    def __init__(self, endpoint: str, model: str,
                 timeout: float = 120.0) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.timeout = timeout

    def _post(self, path: str, payload: dict) -> dict:
        url = f"{self.endpoint}{path}"
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as exc:
            raise ClientError(
                f"endpoint call failed: POST {url}: {exc}") from exc
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ClientError(
                f"endpoint returned non-JSON from {url}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ClientError(f"endpoint returned non-object from {url}")
        return parsed

    def chat(self, messages: Sequence[ChatMessage],
             temperature: Optional[float] = None) -> str:
        """Run one chat completion; return the assistant text."""
        payload: dict = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content}
                         for m in messages],
        }
        if temperature is not None:
            payload["temperature"] = temperature
        result = self._post("/chat/completions", payload)
        try:
            content = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ClientError(
                f"malformed chat response from {self.endpoint}: "
                f"{exc}") from exc
        if not isinstance(content, str):
            raise ClientError("chat response content is not text")
        return content

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts; return one vector per input text."""
        payload = {"model": self.model, "input": list(texts)}
        result = self._post("/embeddings", payload)
        try:
            data = sorted(result["data"], key=lambda d: d["index"])
            vectors = [list(map(float, d["embedding"])) for d in data]
        except (KeyError, TypeError, ValueError) as exc:
            raise ClientError(
                f"malformed embedding response from {self.endpoint}: "
                f"{exc}") from exc
        if len(vectors) != len(texts):
            raise ClientError(
                f"embedding count mismatch from {self.endpoint}: "
                f"{len(vectors)} vectors for {len(texts)} texts")
        return vectors
