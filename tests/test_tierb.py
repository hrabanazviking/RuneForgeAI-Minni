"""M-06 Tier B battery: contract, read-only, fusion, honest absence.

The fixture is a real local HTTP server speaking the live Bifrost
wire format (search hits carry ids/scores only; chunk fetches carry
title/source/text). The adapter under test talks to it over real
HTTP with its real GET-only transport — nothing mocks the adapter.
The server records every request method, so the read-only battery
can prove zero non-GET requests crossed the wire.
"""

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from minni.config import Config, EmbeddingsConfig, RetrievalConfig
from minni.config import StoreConfig, TierBConfig, TierConfig
from minni.config import ConfigError, load_config
from minni.retrieval import Retriever
from minni.store import Store
from minni.tierb import BifrostTierBAdapter, build_tierb_adapter

FAKE_TOKEN = "fixture-token-not-a-real-secret"

CHUNKS = {
    101: {"id": 101, "doc_id": 11, "doc_title": "vault-anvil.md",
          "source": "/vault/notes/vault-anvil.md",
          "content_type": "md", "chunk_index": 0,
          "text": "The blue anvil is stored in the east shed "
                  "of the vault, beside the spare rope."},
    102: {"id": 102, "doc_id": 12, "doc_title": "vault-sails.md",
          "source": "/vault/notes/vault-sails.md",
          "content_type": "md", "chunk_index": 3,
          "text": "Vault note: the sail needs mending before spring."},
}


class FixtureHandler(BaseHTTPRequestHandler):
    recorded: list = []

    def log_message(self, *args):  # keep the battery quiet
        pass

    def _record(self):
        type(self).recorded.append(self.command)

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._record()
        parsed = urlparse(self.path)
        if parsed.path == "/api/overview":
            self._json({"documents": 2, "chunks": len(CHUNKS)})
            return
        if parsed.path == "/api/search":
            q = parse_qs(parsed.query).get("q", [""])[0].lower()
            k = int(parse_qs(parsed.query).get("k", ["5"])[0])
            hits = []
            for cid, chunk in CHUNKS.items():
                if any(tok in chunk["text"].lower()
                       for tok in q.split() if len(tok) > 2):
                    hits.append({"id": cid, "doc_id": chunk["doc_id"],
                                 "score": 0.0325 / (len(hits) + 1),
                                 "sim": 0.8})
            self._json({"query": q, "search_mode": "hybrid",
                        "degraded": False, "hyde_used": False,
                        "hits": hits[:k]})
            return
        if parsed.path.startswith("/api/chunk/"):
            cid = int(parsed.path.rsplit("/", 1)[1])
            if cid in CHUNKS:
                self._json(CHUNKS[cid])
            else:
                self._json({"error": "no such chunk"}, code=404)
            return
        self._json({"error": "not found"}, code=404)

    def _refuse_write(self):
        self._record()
        self._json({"error": "read-only"}, code=405)

    do_POST = _refuse_write
    do_PUT = _refuse_write
    do_PATCH = _refuse_write
    do_DELETE = _refuse_write


@pytest.fixture()
def fixture_server():
    FixtureHandler.recorded = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def env_file(tmp_path, fixture_server):
    path = tmp_path / "second-brain.env"
    path.write_text(
        f"SECOND_BRAIN_URL={fixture_server}\n"
        f"SECOND_BRAIN_READ_TOKEN={FAKE_TOKEN}\n"
        "SECOND_BRAIN_RAG_MIN_SCORE=0.01\n")
    return str(path)


def make_config(tmp_path, tierb=None):
    return Config(
        light=TierConfig("http://127.0.0.1:9/v1", "light"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1",
                                    "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        retrieval=RetrievalConfig(per_signal_depth=50, rrf_k=60,
                                  fused_chunks=8, fused_summaries=3),
        tierb=tierb or TierBConfig())


def bow_embed(texts):
    vectors = []
    for text in texts:
        vec = [0.0] * 512
        for tok in text.lower().split():
            bucket = int(hashlib.sha256(
                tok.strip('.,:').encode()).hexdigest(), 16) % 512
            vec[bucket] += 1.0
        vectors.append(vec)
    return vectors


class BowClient:
    def embed(self, texts):
        return bow_embed(texts)


# -- contract battery ---------------------------------------------------

def test_live_adapter_hits_carry_source_refs(env_file):
    adapter = BifrostTierBAdapter.from_env_file(env_file)
    assert adapter.available is True
    hits = adapter.search("blue anvil east shed", 5)
    assert hits, "fixture search returned no hits"
    top = hits[0]
    assert top.chunk_id == 101
    assert top.source_ref == "bifrost:chunk:101"
    assert top.title == "vault-anvil.md"
    assert top.source_path == "/vault/notes/vault-anvil.md"
    assert top.tier == "tierb"
    assert 0.0 < top.score <= 0.033  # upstream rank score, not cosine
    assert "blue anvil" in top.text
    # Tier B spans are chunk ids, honestly: no log message span.
    assert top.span_start_msg_id is None and top.span_end_msg_id is None


def test_empty_result_is_honest(env_file):
    adapter = BifrostTierBAdapter.from_env_file(env_file)
    hits = adapter.search("zzzzqqqq nonexistentterm", 5)
    assert hits == []
    assert adapter.available is True  # reachable; simply no hits
    assert "wired" in adapter.status


def test_overview_is_a_read(env_file):
    adapter = BifrostTierBAdapter.from_env_file(env_file)
    assert adapter.overview() == {"documents": 2, "chunks": 2}


# -- read-only battery ----------------------------------------------------

def test_adapter_surface_exposes_no_write_path():
    names = [n for n in dir(BifrostTierBAdapter) if not n.startswith("__")]
    banned = ("write", "create", "update", "delete", "insert",
              "post", "put", "patch", "upload", "ingest", "add")
    offenders = [n for n in names
                 if any(b in n.lower() for b in banned)]
    assert offenders == [], f"write-shaped methods on adapter: {offenders}"


def test_whole_battery_sends_only_get_requests(env_file):
    adapter = BifrostTierBAdapter.from_env_file(env_file)
    adapter.search("blue anvil", 5)
    adapter.search("sail mending", 5)
    adapter.overview()
    assert FixtureHandler.recorded, "fixture saw no requests"
    assert set(FixtureHandler.recorded) == {"GET"}


# -- honest absence ---------------------------------------------------------

def test_missing_env_file_is_unavailable_not_an_exception(tmp_path):
    adapter = BifrostTierBAdapter.from_env_file(
        str(tmp_path / "nope.env"))
    assert adapter.available is False
    assert adapter.status.startswith("unavailable")
    assert adapter.search("anything", 5) == []
    assert adapter.overview() is None


def test_stopped_port_is_unavailable_not_an_exception(tmp_path):
    path = tmp_path / "dead.env"
    path.write_text("SECOND_BRAIN_URL=http://127.0.0.1:9\n"
                    f"SECOND_BRAIN_READ_TOKEN={FAKE_TOKEN}\n")
    adapter = BifrostTierBAdapter.from_env_file(str(path), timeout=2.0)
    assert adapter.search("anything", 5) == []
    assert adapter.available is False
    assert adapter.status.startswith("unavailable")


def test_token_never_leaks_into_repr_status_or_hits(env_file):
    adapter = BifrostTierBAdapter.from_env_file(env_file)
    hits = adapter.search("blue anvil", 5)
    assert FAKE_TOKEN not in repr(adapter)
    assert FAKE_TOKEN not in adapter.status
    assert all(FAKE_TOKEN not in repr(h) for h in hits)


# -- config law --------------------------------------------------------------

VALID = """
[tiers.light]
endpoint = "http://127.0.0.1:11435/v1"
model = "gemma4viking4b"
[tiers.heavy]
endpoint = "http://127.0.0.1:11445/v1"
model = "heavy-model"
[embeddings]
endpoint = "http://127.0.0.1:11434/v1"
model = "nomic-embed-text"
[store]
path = "instance.db"
"""


def test_tierb_config_loads_and_defaults_closed(tmp_path):
    path = tmp_path / "minni.toml"
    path.write_text(VALID)
    cfg = load_config(str(path), env={})
    assert cfg.tierb.enabled is False
    enabled = VALID + ('\n[tierb]\nenabled = true\n'
                       'env_file = "/somewhere/second-brain.env"\n'
                       "result_depth = 7\n")
    path.write_text(enabled)
    cfg = load_config(str(path), env={})
    assert cfg.tierb.enabled is True
    assert cfg.tierb.env_file == "/somewhere/second-brain.env"
    assert cfg.tierb.result_depth == 7
    cfg = load_config(str(path), env={"MINNI_TIERB_RESULT_DEPTH": "9"})
    assert cfg.tierb.result_depth == 9


def test_tierb_enabled_without_env_file_is_a_config_error(tmp_path):
    path = tmp_path / "minni.toml"
    path.write_text(VALID + "\n[tierb]\nenabled = true\n")
    with pytest.raises(ConfigError, match="tierb.env_file"):
        load_config(str(path), env={})


def test_build_adapter_from_disabled_config():
    adapter = build_tierb_adapter(make_config_no_tierb())
    assert adapter.available is False
    assert adapter.search("x", 5) == []


def make_config_no_tierb():
    return Config(
        light=TierConfig("http://127.0.0.1:9/v1", "light"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1", "emb"),
        store=StoreConfig("x.db"))


# -- fusion battery ------------------------------------------------------------

def test_fusion_returns_fused_source_labelled_tierb_set(
        tmp_path, env_file):
    cfg = make_config(tmp_path, tierb=TierBConfig(
        enabled=True, env_file=env_file, result_depth=50))
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("h", "i", title="local")
        store.append_message(conv.id, "user",
                             "Local note: the blue anvil discussion "
                             "started here.")
        store.append_message(conv.id, "user",
                             "Unrelated local note about baking bread.")
        retriever = Retriever(store, cfg, embed_client=BowClient())
        retriever.index_all()
        result = retriever.search("blue anvil east shed")
    assert "tierb" in result.signals
    assert result.tierb_status.startswith("wired")
    assert result.chunks, "local hits must survive fusion"
    assert result.tierb_hits, "Tier B hits missing from fused result"
    top_b = result.tierb_hits[0]
    assert top_b.chunk_id == 101
    assert top_b.tier == "tierb"
    assert top_b.source_path == "/vault/notes/vault-anvil.md"
    assert top_b.rrf_score is not None and top_b.rrf_score > 0.0
    assert result.metadata()["tierb_hits"] == len(result.tierb_hits)
    assert set(FixtureHandler.recorded) == {"GET"}


def test_retriever_honest_absence_keeps_local_results(tmp_path):
    cfg = make_config(tmp_path, tierb=TierBConfig(
        enabled=True, env_file=str(tmp_path / "missing.env")))
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("h", "i", title="local")
        planted = store.append_message(
            conv.id, "user", "the blue anvil is stored in the east shed")
        retriever = Retriever(store, cfg, embed_client=BowClient())
        retriever.index_all()
        result = retriever.search("the blue anvil is stored in the east shed")
    assert result.tierb_hits == []
    assert result.tierb_status.startswith("unavailable")
    assert result.chunks, "local results must stay intact"
    assert result.chunks[0].span_start_msg_id == planted.id
