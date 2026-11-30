"""M-05 host API battery: turn flow, digest, isolation, write-back."""

import hashlib

import pytest

from minni.chores import ChoreEngine
from minni.config import (ChoresConfig, Config, EmbeddingsConfig,
                          RetrievalConfig, RouterConfig, StoreConfig,
                          TierConfig)
from minni.host import Host
from minni.retrieval import Retriever
from minni.router import Router
from minni.store import Store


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

    def chat(self, messages, temperature=None):
        excerpt = [ln for ln in messages[-1].content.splitlines()
                   if ln.startswith("[")]
        return "Summary: " + " | ".join(excerpt)


def make_config(tmp_path, **kw):
    return Config(
        light=TierConfig("http://127.0.0.1:9/v1", "light-model"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy-model"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1",
                                    "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        chores=ChoresConfig(refresh_every_messages=12,
                            refresh_tail_tokens=6000,
                            wakeup_digest_count=kw.get("digest", 5)),
        retrieval=RetrievalConfig(per_signal_depth=50, rrf_k=60,
                                  fused_chunks=8, fused_summaries=3),
        router=RouterConfig(
            light_context_budget_tokens=kw.get("budget", 1000),
            grey_zone_low=0.35, grey_zone_high=0.65,
            classifier_enabled=False, grey_zone_default="light"))


@pytest.fixture()
def host(tmp_path):
    cfg = make_config(tmp_path)
    store = Store(cfg.store.path)
    client = BowClient()
    h = Host(cfg, store=store,
             chores=ChoreEngine(store, cfg, client=client),
             router=Router(store, cfg),
             retriever=Retriever(store, cfg, embed_client=client))
    yield h
    store.close()


def test_open_take_record_close_cycle(host):
    conv = host.open_conversation("hermes", "vedis", title="loom")
    ctx = host.take_turn(conv.id, "Hello, how are you?",
                         identity="You are Védís.")
    assert ctx.decision.tier == "light"
    assert "You are Védís." in ctx.view.text
    user, assistant = host.record_turn(
        conv.id, "Hello, how are you?", "I am well.",
        tier_served=ctx.decision.tier,
        working_updates={"mood": "good"})
    assert (user.seq, assistant.seq) == (1, 2)
    assert user.tier_served == "light"
    item = host.get_working("conversation", str(conv.id), "mood")
    assert item.value == "good"
    summary = host.close_conversation(conv.id)
    assert summary.kind == "final"
    assert host.store.get_conversation(conv.id).status == "closed"


def test_take_turn_routes_and_logs(host):
    conv = host.open_conversation("hermes", "vedis")
    ctx = host.take_turn(conv.id, "write a Python function that sorts")
    assert (ctx.decision.tier, ctx.decision.rule_fired) == (
        "heavy", "cognitive_load")
    rows = host.store.list_routing(conv.id)
    assert len(rows) == 1 and rows[0].tier == "heavy"


def test_wakeup_digest_ordering_and_count(tmp_path):
    cfg = make_config(tmp_path, digest=2)
    store = Store(cfg.store.path)
    client = BowClient()
    h = Host(cfg, store=store,
             chores=ChoreEngine(store, cfg, client=client),
             router=Router(store, cfg),
             retriever=Retriever(store, cfg, embed_client=client))
    for i in range(3):
        conv = h.open_conversation("hermes", "vedis",
                                   title=f"conv-{i}")
        h.record_turn(conv.id, f"unique topic {i} alpha{i}",
                      f"reply {i}")
        h.close_conversation(conv.id)
    digest = h.wakeup_digest()
    assert len(digest) == 2  # configured count, not all three
    assert digest[0].conversation_id > digest[1].conversation_id
    assert f"alpha2" in digest[0].text  # newest first
    assert len(h.wakeup_digest(count=3)) == 3
    store.close()


def test_interleaved_conversations_are_isolated(host):
    a = host.open_conversation("hermes", "vedis", title="a")
    b = host.open_conversation("hermes", "vedis", title="b")
    host.record_turn(a.id, "apple secret of conversation A", "ok A")
    host.record_turn(b.id, "banana secret of conversation B", "ok B")
    host.set_working("conversation", str(a.id), "k", "A-ONLY")
    view_a = host.take_turn(a.id, "what is going on?").view
    view_b = host.take_turn(b.id, "what is going on?").view
    assert "apple secret" in view_a.text
    assert "banana secret" not in view_a.text
    assert "A-ONLY" in view_a.text and "A-ONLY" not in view_b.text
    assert "banana secret" in view_b.text
    assert "apple secret" not in view_b.text


def test_record_turn_indexes_for_retrieval(host):
    conv = host.open_conversation("hermes", "vedis")
    host.record_turn(conv.id, "the blue anvil is stored in the east shed",
                     "noted")
    result = host.retriever.search("blue anvil east shed")
    assert result.chunks
    assert "blue anvil" in result.chunks[0].text


def test_take_turn_budget_override_trims_view(tmp_path):
    cfg = make_config(tmp_path, budget=100000)
    store = Store(cfg.store.path)
    client = BowClient()
    h = Host(cfg, store=store,
             chores=ChoreEngine(store, cfg, client=client),
             router=Router(store, cfg),
             retriever=Retriever(store, cfg, embed_client=client))
    conv = h.open_conversation("hermes", "vedis")
    for i in range(30):
        h.record_turn(conv.id, f"filler message {i} " + "z" * 60,
                      "ok")
    ctx = h.take_turn(conv.id, "hello", budget_tokens=600)
    assert ctx.decision.tier == "light"
    assert ctx.view.estimated_tokens <= 600
    assert ctx.view.omitted_messages > 0
    assert store.message_count(conv.id) == 60
    store.close()
