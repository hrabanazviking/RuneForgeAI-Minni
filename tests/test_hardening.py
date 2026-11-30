"""M-07 hardening battery: failure injection, contention, export,
integrity self-check.

Failure law under test (charter section 7 + ROADMAP M-07):
- heavy endpoint unreachable mid-task: the error reaches the host
  honestly, the task stays open, and NO turn is ever silently
  dropped to light for tool work;
- light endpoint down during chores: chores queue, turns proceed,
  the queue drains when the endpoint returns;
- embedding endpoint down: retrieval degrades to FTS-only and
  labels itself degraded;
- two hosts, one store file: WAL + busy-timeout, no lost writes;
- export is the full log verbatim as JSONL; the self-check is
  clean on a sound store and names damage on a doctored one.

Unit batteries use deterministic stand-in clients and dead-port
configs in the established idiom (127.0.0.1:9); the slice proof,
run separately on the device, repeats the drain and contention
cases against real endpoints.
"""

import hashlib
import json
import sqlite3
import threading

import pytest

from minni.chores import ChoreEngine, ChoreError
from minni.client import ClientError, OpenAIClient
from minni.config import (ChoresConfig, Config, EmbeddingsConfig,
                          RetrievalConfig, RouterConfig, StoreConfig,
                          TierConfig)
from minni.host import Host
from minni.maintenance import check_store, conversation_jsonl
from minni.retrieval import Retriever
from minni.router import Router
from minni.store import Store

DEAD = "http://127.0.0.1:9/v1"


def make_config(tmp_path, **kw):
    return Config(
        light=TierConfig(kw.get("light", DEAD), "light-model"),
        heavy=TierConfig(kw.get("heavy", DEAD), "heavy-model"),
        embeddings=EmbeddingsConfig(DEAD, "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        chores=ChoresConfig(refresh_every_messages=12,
                            refresh_tail_tokens=6000,
                            wakeup_digest_count=5),
        retrieval=RetrievalConfig(per_signal_depth=50, rrf_k=60,
                                  fused_chunks=8, fused_summaries=3),
        router=RouterConfig(
            light_context_budget_tokens=24000,
            grey_zone_low=0.35, grey_zone_high=0.65,
            classifier_enabled=False, grey_zone_default="light"))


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


class DownChatClient:
    def chat(self, messages, temperature=None):
        raise ClientError("endpoint call failed: connection refused")


class DownEmbedClient:
    def embed(self, texts):
        raise ClientError("endpoint call failed: connection refused")


# -- heavy endpoint unreachable mid-task -------------------------------

def test_heavy_down_error_is_honest_and_never_falls_back(tmp_path):
    cfg = make_config(tmp_path)
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("hermes", "vedis")
        task = store.open_task(str(conv.id), "audit the chat window",
                               tier="heavy")
        router = Router(store, cfg)
        # A tool turn mid-task routes heavy even with heavy down:
        # routing is a decision, and the decision never drops to
        # light for tool work.
        decision = router.route(conv.id, "run the audit tool now",
                                tool_turn=True)
        assert (decision.tier, decision.rule_fired) == ("heavy", "tools")
        # A plain follow-up stays heavy by stickiness, task open.
        follow = router.route(conv.id, "and the tests?")
        assert (follow.tier, follow.rule_fired) == ("heavy", "sticky_task")
        # The host's heavy call itself fails honestly: ClientError,
        # no fake reply, no silent light-tier substitution anywhere.
        heavy_client = OpenAIClient(cfg.heavy.endpoint, cfg.heavy.model,
                                    timeout=2.0)
        from minni.client import ChatMessage
        with pytest.raises(ClientError):
            heavy_client.chat([ChatMessage("user", "audit this")])
        # After the failure: the task is still open, and the routing
        # log contains no light row for this conversation.
        assert store.get_task(task.id).state == "open"
        rows = store.list_routing(conv.id)
        assert rows and all(r.tier == "heavy" for r in rows)


# -- light endpoint down: chores queue, turns proceed, queue drains ----

def test_light_down_chores_queue_turns_proceed_then_drain(tmp_path):
    cfg = make_config(tmp_path)
    store = Store(cfg.store.path)
    engine = ChoreEngine(store, cfg, client=DownChatClient())
    host = Host(cfg, store=store, chores=engine,
                router=Router(store, cfg),
                retriever=Retriever(store, cfg, embed_client=BowClient()))
    conv = host.open_conversation("hermes", "vedis")
    # Six exchanges = 12 messages: the cadence fires, the chore
    # fails against the dead endpoint — and every turn still lands.
    for i in range(6):
        host.record_turn(conv.id, f"user line {i}", f"reply {i}")
    assert store.message_count(conv.id) == 12
    assert store.list_summaries(conv.id) == []  # nothing partial
    assert len(engine.pending) == 1
    assert engine.pending[0].kind == "living"
    assert "connection refused" in engine.pending[0].last_error
    # Closing also fails honestly while light is down: the final
    # chore raises and the conversation stays OPEN (never sealed
    # without its Tier M summary).
    with pytest.raises(ChoreError):
        host.close_conversation(conv.id)
    assert store.get_conversation(conv.id).status == "open"
    assert len(engine.pending) == 2  # living + final both queued
    # The endpoint returns (client swapped for a working one): the
    # queue drains, and close then succeeds.
    engine.client = BowClient()
    landed = engine.retry_pending()
    assert landed, "queue must drain when the endpoint returns"
    assert engine.pending == []
    summary = host.close_conversation(conv.id)
    assert summary.kind == "final"
    assert store.get_conversation(conv.id).status == "closed"
    store.close()


# -- embedding endpoint down: degraded and labelled ---------------------

def test_embeddings_down_degrades_to_fts_and_says_so(tmp_path):
    cfg = make_config(tmp_path)
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("hermes", "vedis")
        store.append_message(conv.id, "user",
                             "the blue anvil is stored in the east shed")
        store.append_message(conv.id, "user",
                             "we bake sourdough on Fridays")
        good = Retriever(store, cfg, embed_client=BowClient())
        report = good.index_all()
        assert report.embedding_errors == []
        assert report.embeddings_written > 0
        down = Retriever(store, cfg, embed_client=DownEmbedClient())
        result = down.search("blue anvil east shed")
        assert result.degraded is True
        assert "embedding endpoint down" in result.degraded_reason
        assert result.metadata()["degraded"] is True
        assert "embeddings" not in result.signals
        assert result.chunks, "FTS-only degraded search must answer"
        assert "blue anvil" in result.chunks[0].text


# -- store contention: two hosts, one file ------------------------------

def test_two_store_instances_interleaved_no_lost_writes(tmp_path):
    path = str(tmp_path / "shared.db")
    a, b = Store(path), Store(path)
    assert a.journal_mode() == "wal"
    conv = a.open_conversation("hermes", "vedis")
    for i in range(50):
        (a if i % 2 == 0 else b).append_message(
            conv.id, "user", f"msg {i}")
    msgs = a.get_messages(conv.id)
    assert [m.seq for m in msgs] == list(range(1, 51))
    assert {m.content for m in msgs} == {f"msg {i}" for i in range(50)}
    a.close(); b.close()


def test_threaded_hosts_one_file_no_lost_writes(tmp_path):
    path = str(tmp_path / "shared.db")
    with Store(path) as seed:
        conv_ids = [seed.open_conversation("hermes", "vedis").id
                    for _ in range(2)]
    errors = []

    def writer(conv_id, tag, n):
        try:
            with Store(path) as s:  # each host: its own connection
                for i in range(n):
                    s.append_message(conv_id, "user", f"{tag}-{i}")
        except Exception as exc:  # noqa: BLE001 - collected, asserted
            errors.append(exc)

    threads = []
    # Two hosts hammer the SAME conversation (seq contention) and
    # two more write separate conversations on the same file.
    for t in range(2):
        threads.append(threading.Thread(
            target=writer, args=(conv_ids[0], f"same-{t}", 40)))
    threads.append(threading.Thread(
        target=writer, args=(conv_ids[1], "other", 40)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with Store(path) as s:
        same = s.get_messages(conv_ids[0])
        assert len(same) == 80
        assert [m.seq for m in same] == list(range(1, 81))
        assert len({m.content for m in same}) == 80  # no lost writes
        other = s.get_messages(conv_ids[1])
        assert len(other) == 40
        assert s.integrity_check() == "ok"


# -- export: the full log as JSONL --------------------------------------

def test_export_is_full_log_verbatim_jsonl(tmp_path):
    cfg = make_config(tmp_path)
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("hermes", "vedis", title="loom")
        store.append_message(conv.id, "user",
                             "The blue anvil — þýðing — is in the shed.",
                             tier_served="light", meta={"k": 1})
        store.append_message(conv.id, "assistant", "Noted.")
        text = conversation_jsonl(store, conv.id)
    lines = text.strip().splitlines()
    assert len(lines) == 3
    head = json.loads(lines[0])
    assert head["type"] == "conversation" and head["title"] == "loom"
    first, second = (json.loads(lines[1]), json.loads(lines[2]))
    assert first["seq"] == 1 and second["seq"] == 2
    assert first["content"] == "The blue anvil — þýðing — is in the shed."
    assert first["tier_served"] == "light" and first["meta"] == {"k": 1}
    assert second["role"] == "assistant"


# -- integrity self-check -------------------------------------------------

def test_check_store_clean_on_sound_store(tmp_path):
    cfg = make_config(tmp_path)
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("hermes", "vedis")
        msgs = [store.append_message(conv.id, "user", f"line {i}")
                for i in range(5)]
        store.add_summary(conv.id, "living", "digest", msgs[0].id,
                          msgs[-1].id)
        check = check_store(store)
    assert check.ok and check.problems == []
    assert check.journal_mode == "wal"
    assert (check.conversations, check.messages, check.summaries) == (1, 5, 1)


def test_check_store_names_a_seq_gap(tmp_path):
    path = str(tmp_path / "doctored.db")
    with Store(path) as store:
        conv = store.open_conversation("hermes", "vedis")
        for i in range(5):
            store.append_message(conv.id, "user", f"line {i}")
        conv_id = conv.id
    raw = sqlite3.connect(path)  # doctor the file behind the API
    raw.execute("DELETE FROM messages WHERE seq = 3")
    raw.commit(); raw.close()
    with Store(path) as store:
        check = check_store(store)
    assert not check.ok
    assert any("gapless" in p and str(conv_id) in p
               for p in check.problems)


# -- M-07 perf regression: the vector cache must never go stale ---------

def test_vector_cache_invalidates_when_embeddings_change(tmp_path):
    cfg = make_config(tmp_path)
    with Store(cfg.store.path) as store:
        conv = store.open_conversation("hermes", "vedis")
        store.append_message(conv.id, "user", "sourdough baking notes")
        r = Retriever(store, cfg, embed_client=BowClient())
        r.index_all()
        first = r.search("sourdough baking")
        assert first.chunks and not first.degraded
        # A new message indexed AFTER the first search must be
        # findable by the second: the stamp moved, the cache refilled.
        store.append_message(conv.id, "user",
                             "the violet compass points to the west tower")
        r.index_pending()
        second = r.search("violet compass west tower")
        assert second.chunks
        assert "violet compass" in second.chunks[0].text
        stamp = store.embeddings_stamp(cfg.embeddings.model)
        assert stamp[0] == len(store.get_embeddings(cfg.embeddings.model)) > 0
