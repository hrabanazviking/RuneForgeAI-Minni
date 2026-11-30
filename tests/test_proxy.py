"""M-08 proxy battery: the OpenAI-compatible front door.

Fake tier backends are real loopback HTTP servers speaking the
OpenAI chat/embeddings shapes; the proxy, the host API, the
router, the chores and the store all run for real against them.
Covered: light routing + write-back, heavy escalation by the
cognitive-load rule, tools stripped on light / forwarded on
heavy, streaming relay + recording, auxiliary passthrough, and
the cross-conversation proof in miniature (a planted decision is
closed into a final Tier M summary and served back through the
wake-up digest on the next conversation's first turn).
"""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from minni.config import load_config
from minni.proxy import ProxyCore, serve
from minni.store import Store

CAPTURED: list[dict] = []
BIG_SYSTEM = "You are Vedis, interface witch. " + ("Speak truly. " * 120)
PLANTED = "the interface audit cadence is weekly, starting " \
          "Monday 2026-12-07"


def _embed(text: str) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [b / 255.0 for b in digest[:8]]


def _reply(model: str, messages: list[dict]) -> str:
    system = ""
    for msg in messages:
        if msg.get("role") == "system":
            system = msg.get("content") or ""
            break
    last_user = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            last_user = msg.get("content") or ""
            break
    if "memory clerk" in system:
        return "Summary of the excerpt: " + last_user[-500:]
    if "routing classifier" in system:
        return "LIGHT"
    if model == "fake-light":
        return "Light reply to: " + last_user[:60]
    return "Heavy reply to: " + last_user[:60]


class _FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _json(self, status: int, obj: dict) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.path.endswith("/embeddings"):
            texts = body.get("input") or []
            if isinstance(texts, str):
                texts = [texts]
            self._json(200, {"data": [
                {"index": i, "embedding": _embed(t)}
                for i, t in enumerate(texts)]})
            return
        CAPTURED.append(body)
        model = body.get("model") or ""
        text = _reply(model, body.get("messages") or [])
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunks = [text[:10], text[10:]]
            for piece in chunks:
                chunk = {"id": "c1", "object": "chat.completion.chunk",
                         "model": model, "choices": [{
                             "index": 0, "delta": {"content": piece},
                             "finish_reason": None}]}
                data = ("data: " + json.dumps(chunk) + "\n\n"
                        ).encode("utf-8")
                self.wfile.write(f"{len(data):x}\r\n".encode("ascii"))
                self.wfile.write(data + b"\r\n")
            tail = b"data: [DONE]\n\n"
            self.wfile.write(f"{len(tail):x}\r\n".encode("ascii"))
            self.wfile.write(tail + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        self._json(200, {
            "id": "c1", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": text}}]})


@pytest.fixture()
def backend():
    CAPTURED.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture()
def core(tmp_path, backend):
    config_path = tmp_path / "minni.toml"
    config_path.write_text(
        f'[tiers.light]\nendpoint = "http://127.0.0.1:{backend}/v1"\n'
        f'model = "fake-light"\n'
        f'[tiers.heavy]\nendpoint = "http://127.0.0.1:{backend}/v1"\n'
        f'model = "fake-heavy"\n'
        f'[embeddings]\nendpoint = "http://127.0.0.1:{backend}/v1"\n'
        f'model = "fake-embed"\n'
        f'[store]\npath = "{tmp_path}/minni.db"\n',
        encoding="utf-8")
    proxy = ProxyCore(load_config(str(config_path)), instance="test")
    yield proxy
    proxy.host.close()


def _chat(core, user_text, system=BIG_SYSTEM, **extra):
    body = {"model": "fake-heavy",
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user_text}]}
    body.update(extra)
    return core.handle_chat(body)


def test_light_turn_routes_default_and_records(core):
    result = _chat(core, "hello, how are you today?")
    text = result["choices"][0]["message"]["content"]
    assert text.startswith("Light reply")
    rows = core.host.store.list_routing(core.conversation_id)
    assert len(rows) == 1
    assert rows[0].tier == "light" and rows[0].rule_fired == "default"
    messages = core.host.store.get_messages(core.conversation_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[0].tier_served == "light"


def test_build_ask_escalates_heavy_by_cognitive_load(core):
    result = _chat(core, "Please write a Python script that audits "
                         "a chat window, and implement the parser "
                         "module for it.")
    text = result["choices"][0]["message"]["content"]
    assert text.startswith("Heavy reply")
    rows = core.host.store.list_routing(core.conversation_id)
    assert rows[0].tier == "heavy"
    assert rows[0].rule_fired == "cognitive_load"


def test_tools_stripped_on_light_forwarded_on_heavy(core):
    tools = [{"type": "function", "function": {"name": "noop"}}]
    _chat(core, "hello, how are you today?", tools=tools)
    assert "tools" not in CAPTURED[-1]
    _chat(core, "Please write a Python script that audits a chat "
                "window, and implement the parser module for it.",
          tools=tools)
    assert CAPTURED[-1].get("tools") == tools


def test_streaming_relay_records_turn(core):
    emitted: list[bytes] = []
    body = {"model": "fake-heavy", "stream": True,
            "messages": [{"role": "system", "content": BIG_SYSTEM},
                         {"role": "user",
                          "content": "hello, how are you today?"}]}
    result = core.handle_chat(body, emit=emitted.append)
    assert result is None
    blob = b"".join(emitted)
    assert b"Light repl" in blob and b"[DONE]" in blob
    assert core.turns_recorded == 1


def test_auxiliary_passthrough_not_recorded(core):
    body = {"model": "fake-heavy",
            "messages": [{"role": "system",
                          "content": "You generate short titles."},
                         {"role": "user", "content": "title please"}]}
    result = core.handle_chat(body)
    text = result["choices"][0]["message"]["content"]
    assert text.startswith("Heavy reply")
    assert core.conversation_id is None and core.turns_recorded == 0


def test_cross_conversation_digest_carries_planted_decision(core):
    _chat(core, f"We decided: {PLANTED}.")
    first_id = core.conversation_id
    _chat(core, "What did we decide about the interface audit "
                "cadence?")
    assert core.conversation_id != first_id
    finals = core.host.store.list_summaries(first_id, kind="final")
    assert finals and PLANTED in finals[0].text
    served_system = ""
    for msg in CAPTURED[-1]["messages"]:
        if msg.get("role") == "system":
            served_system = msg.get("content") or ""
    assert "wakeup_digest" in served_system
    assert PLANTED in served_system


def test_http_surface(tmp_path, backend, core):
    server = serve(core.config, "127.0.0.1", 0, instance="test")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/v1/models",
                timeout=10) as resp:
            models = json.loads(resp.read().decode("utf-8"))
        ids = {entry["id"] for entry in models["data"]}
        assert ids == {"fake-light", "fake-heavy"}
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/minni/status",
                timeout=10) as resp:
            status = json.loads(resp.read().decode("utf-8"))
        assert status["tiers"]["light"]["model"] == "fake-light"
        # A full chat through the threaded HTTP server: the store
        # is used from a worker thread (regression: sqlite thread
        # affinity must not bite a threaded host).
        payload = json.dumps({
            "model": "fake-heavy",
            "messages": [{"role": "system", "content": BIG_SYSTEM},
                         {"role": "user",
                          "content": "hello, how are you today?"}]
        }).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=payload, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as resp:
            chat = json.loads(resp.read().decode("utf-8"))
        assert chat["choices"][0]["message"]["content"].startswith(
            "Light reply")
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/minni/status",
                timeout=10) as resp:
            status = json.loads(resp.read().decode("utf-8"))
        assert status["turns_recorded"] == 1
    finally:
        server.shutdown()
