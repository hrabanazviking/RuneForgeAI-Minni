"""The Minni proxy: an OpenAI-compatible front door (M-08, road 2).

ROADMAP M-08's ladder, decided from the Hermes plugin guides in
Vedis's checkout: the MemoryProvider ABC covers recall and
write-back (``prefetch`` / ``sync_turn`` / ``on_session_end``) but
no plugin surface -- memory provider, model provider, or context
engine -- can select which provider/model serves an individual
turn. Per-turn routing is the heart of Minni, so the integration
takes road 2: her instance points at this proxy as its single
"custom" provider, and the proxy does the whole Minni turn flow:

- a main conversational turn is assembled by the host API
  (``Host.take_turn``: identity passthrough, Tier S, living
  summary, log tail, fused retrieval -- plus the wake-up digest
  on a conversation's first turn), routed by the router (the
  decision lands in the store's routing log), and served by the
  chosen tier's backend;
- the light tier never sees tools: tool definitions are forwarded
  only on heavy turns, and agent-loop continuations (requests
  carrying tool results) stay on the tier that opened the turn;
- a completed exchange is written back with ``Host.record_turn``
  (chores and indexing fire there, as with any host);
- a new conversation is recognised when a fresh session's first
  user message arrives after turns were recorded: the previous
  conversation is closed (its final Tier M summary is written)
  and a new one opened. ``POST /minni/close`` closes explicitly.
- requests that are not main conversational turns (Hermes
  auxiliary calls: short system prompts, no stored fingerprint)
  pass through untouched to the heavy backend -- her existing
  provider -- and are never recorded as conversation.

The proxy is a plain process, run only while a host instance is
being served (see integrations/hermes/). It holds no state of its
own beyond the open conversation's id: the store is the truth.
Listen address and port come from --host/--port or the
MINNI_PROXY_HOST / MINNI_PROXY_PORT environment -- never from a
literal buried in logic; the defaults are the loopback bind.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from minni.config import Config, load_config
from minni.host import Host
from minni.router import TIER_HEAVY, TIER_LIGHT

logger = logging.getLogger("minni.proxy")

# A request counts as a main conversational turn when its system
# prompt is at least this long (a host's real identity/instruction
# prompt), or matches the fingerprint of one seen before. Hermes
# auxiliary calls carry short task-specific system prompts.
MAIN_SYSTEM_MIN_CHARS = 1000

# Seconds of backend silence before an SSE heartbeat comment.
HEARTBEAT_SECONDS = 20

HOST_NAME = "hermes"


def message_text(content: object) -> str:
    """Plain text of an OpenAI message content (str or parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and \
                    part.get("type") in ("text", "input_text"):
                parts.append(str(part.get("text", "")))
        return "\n".join(parts)
    return "" if content is None else str(content)


class ProxyError(Exception):
    """An honest proxy failure, surfaced to the caller as 502."""


class ProxyCore:
    """The proxy's brain: turn flow against one Minni Host."""

    def __init__(self, config: Config, *, host: Optional[Host] = None,
                 instance: str = "default") -> None:
        self.config = config
        self.host = host or Host(config)
        self.instance = instance
        self.lock = threading.RLock()
        self.conversation_id: Optional[int] = None
        self.first_user_text: Optional[str] = None
        self.pending_user: Optional[str] = None
        self.pending_tier: Optional[str] = None
        self.digest_pending = True
        self.main_system_fingerprint: Optional[str] = None
        self.turns_recorded = 0

    # -- conversation lifecycle --------------------------------------

    def _open_conversation(self) -> int:
        conv = self.host.open_conversation(
            HOST_NAME, self.instance)
        self.conversation_id = conv.id
        self.first_user_text = None
        self.pending_user = None
        self.pending_tier = None
        self.digest_pending = True
        logger.info("minni proxy: opened conversation %s", conv.id)
        return conv.id

    def close_current(self) -> Optional[str]:
        """Close the open conversation; return its final summary."""
        with self.lock:
            if self.conversation_id is None:
                return None
            conv_id = self.conversation_id
            self.conversation_id = None
            self.pending_user = None
            self.pending_tier = None
            summary = self.host.close_conversation(conv_id)
            logger.info("minni proxy: closed conversation %s "
                        "(final summary %s)", conv_id, summary.id)
            return summary.text

    def status(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "turns_recorded": self.turns_recorded,
            "pending_tier": self.pending_tier,
            "tiers": self.config.tier_table(),
        }

    # -- request classification ----------------------------------------

    def _is_main_turn(self, system_text: str) -> bool:
        if not system_text:
            return False
        fingerprint = hashlib.sha256(
            system_text.encode("utf-8")).hexdigest()
        if self.main_system_fingerprint is None:
            if len(system_text) >= MAIN_SYSTEM_MIN_CHARS:
                self.main_system_fingerprint = fingerprint
                return True
            return False
        return fingerprint == self.main_system_fingerprint

    # -- backend forwarding ----------------------------------------------

    def _backend(self, tier: str):
        return self.config.heavy if tier == TIER_HEAVY \
            else self.config.light

    def _post_backend(self, tier: str, payload: dict):
        cfg = self._backend(tier)
        url = cfg.endpoint.rstrip("/") + "/chat/completions"
        body = dict(payload)
        body["model"] = cfg.model
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(request, timeout=900)
        except (urllib.error.URLError, OSError) as exc:
            raise ProxyError(
                f"{tier} backend call failed: POST {url}: {exc}"
            ) from exc

    def _collect(self, tier: str, payload: dict) -> tuple[dict, str, bool]:
        """Non-streaming forward; (response, text, had_tool_calls)."""
        payload = dict(payload)
        payload["stream"] = False
        with self._post_backend(tier, payload) as resp:
            raw = resp.read().decode("utf-8")
        try:
            obj = json.loads(raw)
            choice = obj["choices"][0]
            message = choice.get("message") or {}
            text = message_text(message.get("content"))
            had_tools = bool(message.get("tool_calls"))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProxyError(
                f"malformed response from {tier} backend: {exc}"
            ) from exc
        return obj, text, had_tools

    def _stream(self, tier: str, payload: dict, emit,
                requested_model: Optional[str] = None) -> tuple[str, bool]:
        """Streaming forward; emit(bytes) per SSE chunk, rewritten.

        While the backend is silent (a long prompt eval on a slow
        tier), an SSE comment heartbeat is emitted every
        HEARTBEAT_SECONDS so the host's stale-stream watch sees a
        living connection; SSE comments are ignored by OpenAI
        clients. Returns (accumulated_text, had_tool_calls).
        """
        import queue as queue_module
        payload = dict(payload)
        payload["stream"] = True
        text_parts: list[str] = []
        had_tools = False
        lines: queue_module.Queue = queue_module.Queue()

        def produce() -> None:
            try:
                with self._post_backend(tier, payload) as resp:
                    for raw_line in resp:
                        lines.put(raw_line)
            except ProxyError as exc:
                lines.put(exc)
            finally:
                lines.put(None)

        worker = threading.Thread(target=produce, daemon=True,
                                  name="minni-proxy-stream")
        worker.start()
        while True:
            try:
                raw_line = lines.get(timeout=HEARTBEAT_SECONDS)
            except queue_module.Empty:
                emit(b": minni heartbeat\n\n")
                continue
            if raw_line is None:
                break
            if isinstance(raw_line, ProxyError):
                raise raw_line
            line = raw_line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                emit(b"data: [DONE]\n\n")
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if requested_model:
                chunk["model"] = requested_model
            try:
                delta = chunk["choices"][0].get("delta") or {}
            except (KeyError, IndexError, TypeError):
                delta = {}
            content = delta.get("content")
            if isinstance(content, str):
                text_parts.append(content)
            if delta.get("tool_calls"):
                had_tools = True
            emit(("data: " + json.dumps(chunk) + "\n\n"
                  ).encode("utf-8"))
        return "".join(text_parts), had_tools

    # -- the chat flow -----------------------------------------------------

    def handle_chat(self, body: dict, emit=None) -> Optional[dict]:
        """Serve one /chat/completions request.

        With ``emit`` (streaming), SSE chunks are emitted as they
        arrive and the return value is None; without it, the full
        response object is returned. Raises ProxyError on an honest
        backend failure (nothing is recorded for a failed turn)."""
        messages = body.get("messages") or []
        stream = bool(body.get("stream")) and emit is not None
        requested_model = body.get("model")
        system_text = ""
        for msg in messages:
            if msg.get("role") == "system":
                system_text = message_text(msg.get("content"))
                break
        with self.lock:
            if not self._is_main_turn(system_text):
                # Auxiliary traffic: untouched, to her existing tier.
                return self._serve(TIER_HEAVY, body, messages, stream,
                                   emit, requested_model,
                                   record=None)
            users = [m for m in messages if m.get("role") == "user"]
            last = messages[-1] if messages else {}
            last_user_text = message_text(users[-1].get("content")) \
                if users else ""
            is_continuation = (
                last.get("role") in ("tool", "function")
                or (self.pending_user is not None
                    and last_user_text == self.pending_user))
            if is_continuation and self.pending_tier is not None:
                return self._serve(self.pending_tier, body, messages,
                                   stream, emit, requested_model,
                                   record=None)
            # A fresh session's first user message, after recorded
            # turns, closes the previous conversation (final
            # summary) and opens a new one.
            if (self.conversation_id is not None
                    and self.turns_recorded > 0
                    and self.pending_user is None
                    and len(users) == 1
                    and self.first_user_text is not None
                    and last_user_text != self.first_user_text):
                self.close_current()
            if self.conversation_id is None:
                self._open_conversation()
            if self.first_user_text is None and users:
                self.first_user_text = last_user_text
            ctx = self.host.take_turn(
                self.conversation_id, last_user_text,
                identity=system_text or None)
            tier = ctx.decision.tier
            logger.info(
                "minni proxy turn: conversation=%s tier=%s rule=%s "
                "system_chars=%s view_tokens=%s untrimmed=%s",
                self.conversation_id, tier, ctx.decision.rule_fired,
                len(system_text), ctx.view.estimated_tokens,
                ctx.view.untrimmed_tokens)
            self.pending_user = last_user_text
            self.pending_tier = tier
            system_block = ctx.view.text
            if self.digest_pending:
                digest = self.host.wakeup_digest()
                self.digest_pending = False
                if digest:
                    lines = ["## wakeup_digest [tier of origin: "
                             "Tier M final summaries of recent "
                             "conversations]"]
                    for entry in digest:
                        lines.append(
                            f"- [conversation {entry.conversation_id} "
                            f"{entry.created_at}] {entry.text}")
                    system_block = system_block + "\n\n" + \
                        "\n".join(lines)
            served = [{"role": "system", "content": system_block},
                      {"role": "user", "content": last_user_text}]
            record = (last_user_text, tier)
            return self._serve(tier, body, served, stream, emit,
                               requested_model, record=record,
                               tools_ok=(tier == TIER_HEAVY))

    def _serve(self, tier: str, body: dict, messages: list,
               stream: bool, emit, requested_model,
               record: Optional[tuple[str, str]],
               tools_ok: bool = True) -> Optional[dict]:
        payload: dict = {"messages": messages}
        for key in ("temperature", "top_p", "max_tokens",
                    "max_completion_tokens", "stop", "seed",
                    "presence_penalty", "frequency_penalty"):
            if key in body:
                payload[key] = body[key]
        if tools_ok and body.get("tools"):
            payload["tools"] = body["tools"]
            if "tool_choice" in body:
                payload["tool_choice"] = body["tool_choice"]
        if stream:
            text, had_tools = self._stream(tier, payload, emit, requested_model)
            result = None
        else:
            obj, text, had_tools = self._collect(tier, payload)
            if requested_model:
                obj["model"] = requested_model
            result = obj
        if record is not None and not had_tools:
            user_text, served_tier = record
            self.host.record_turn(
                self.conversation_id, user_text, text,
                tier_served=served_tier)
            self.turns_recorded += 1
            self.pending_user = None
            self.pending_tier = None
        return result


# -- HTTP surface ------------------------------------------------------

def make_handler(core: ProxyCore):
    """Build a request-handler class bound to one ProxyCore."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet stderr logging
            logger.debug("proxy http: " + fmt, *args)

        def _send_json(self, status: int, obj: dict) -> None:
            data = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_error(self, status: int, message: str) -> None:
            self._send_json(status, {"error": {
                "message": message, "type": "minni_proxy_error"}})

        def do_GET(self) -> None:
            if self.path.rstrip("/") in ("/v1/models", "/models"):
                table = core.config.tier_table()
                data = [{"id": table[t]["model"], "object": "model",
                         "owned_by": f"minni-{t}"}
                        for t in ("light", "heavy")]
                self._send_json(200, {"object": "list", "data": data})
            elif self.path.rstrip("/") in ("/minni/status", "/health"):
                self._send_json(200, core.status())
            else:
                self._send_error(404, f"unknown path {self.path}")

        def do_POST(self) -> None:
            path = self.path.rstrip("/")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_error(400, "request body is not JSON")
                return
            if path == "/minni/close":
                summary = core.close_current()
                self._send_json(200, {
                    "closed": summary is not None,
                    "final_summary": summary})
                return
            if path not in ("/v1/chat/completions", "/chat/completions"):
                self._send_error(404, f"unknown path {self.path}")
                return
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type",
                                 "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def emit(data: bytes) -> None:
                    self.wfile.write(
                        f"{len(data):x}\r\n".encode("ascii"))
                    self.wfile.write(data)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()

                try:
                    core.handle_chat(body, emit=emit)
                except ProxyError as exc:
                    logger.warning("proxy stream error: %s", exc)
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except OSError:
                    pass
                return
            try:
                result = core.handle_chat(body)
            except ProxyError as exc:
                self._send_error(502, str(exc))
                return
            self._send_json(200, result or {})

    return Handler


def serve(config: Config, host: str, port: int,
          instance: str = "default") -> ThreadingHTTPServer:
    """Build (but do not start) the proxy HTTP server."""
    core = ProxyCore(config, instance=instance)
    server = ThreadingHTTPServer((host, port), make_handler(core))
    server.daemon_threads = True
    return server


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="minni-proxy",
        description="Minni's OpenAI-compatible proxy (M-08 road 2)")
    parser.add_argument("--config", default=None,
                        help="path to the instance's minni.toml")
    parser.add_argument("--host", default=None,
                        help="bind address (or MINNI_PROXY_HOST)")
    parser.add_argument("--port", type=int, default=None,
                        help="bind port (or MINNI_PROXY_PORT)")
    parser.add_argument("--instance", default="default",
                        help="instance name recorded in the store")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config(args.config)
    host = args.host or os.environ.get("MINNI_PROXY_HOST", "127.0.0.1")
    port = args.port or int(os.environ.get("MINNI_PROXY_PORT", "8644"))
    server = serve(config, host, port, instance=args.instance)
    logger.info("minni proxy listening on %s:%s (instance %s)",
                host, port, args.instance)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
