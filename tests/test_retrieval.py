"""M-03 retrieval battery: chunking, FTS, fusion, Tier M, degraded.

Unit battery uses a deterministic bag-of-words embedder stand-in;
the slice proof (run separately on the device) uses the real
nomic-embed-text endpoint end to end.
"""

import hashlib

import pytest

from minni.client import ClientError
from minni.config import (Config, EmbeddingsConfig, RetrievalConfig,
                          StoreConfig, TierConfig)
from minni.retrieval import (NullTierBAdapter, Retriever, cosine,
                             rrf_fuse, split_text)
from minni.store import Store


def bow_embed(texts):
    vectors = []
    for text in texts:
        vec = [0.0] * 512
        for tok in text.lower().split():
            bucket = int(hashlib.sha256(tok.strip('.,:').encode()).hexdigest(), 16) % 512
            vec[bucket] += 1.0
        vectors.append(vec)
    return vectors


class BowClient:
    def embed(self, texts):
        return bow_embed(texts)


class DownClient:
    def embed(self, texts):
        raise ClientError("endpoint call failed: connection refused")


def make_config(tmp_path):
    return Config(
        light=TierConfig("http://127.0.0.1:9/v1", "gemma4viking4b"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy-model"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1",
                                    "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        retrieval=RetrievalConfig(per_signal_depth=50, rrf_k=60,
                                  fused_chunks=8, fused_summaries=3))


@pytest.fixture()
def store(tmp_path):
    with Store(str(tmp_path / "t.db")) as s:
        yield s


def build_corpus(store):
    boats = store.open_conversation("h", "i", title="boats")
    for line in ["The sail needs mending before spring.",
                 "We keep spare rope in the boathouse.",
                 "The harbour freezes in deep winter."]:
        store.append_message(boats.id, "user", line)
    garden = store.open_conversation("h", "i", title="garden")
    planted = None
    for line in ["The herb beds need watering.",
                 "the blue anvil is stored in the east shed",
                 "Compost goes behind the stable."]:
        msg = store.append_message(garden.id, "user", line)
        if "anvil" in line:
            planted = msg
    return boats, garden, planted


def test_split_text_respects_limit():
    pieces = split_text("word " * 400, max_chars=100)
    assert pieces and all(len(p) <= 100 for p in pieces)
    assert split_text("") == []


def test_cosine_basics():
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine([], [1.0]) == 0.0


def test_rrf_fusion_beats_either_signal_alone():
    # Target is 2nd in both signals; two distractors are 1st in one.
    fused = rrf_fuse({"fts": ["noise-a", "target", "x"],
                      "emb": ["noise-b", "target", "y"]}, k=60)
    assert fused[0].item == "target"


def test_fts_exact_phrase_top_hit_with_span(store, tmp_path):
    _, _, planted = build_corpus(store)
    r = Retriever(store, make_config(tmp_path), embed_client=BowClient())
    report = r.index_all()
    assert report.chunks_written > 0 and report.embeddings_written > 0
    result = r.search("the blue anvil is stored in the east shed")
    assert result.chunks, "no chunk hits"
    top = result.chunks[0]
    assert top.span_start_msg_id == planted.id
    assert top.span_end_msg_id == planted.id
    assert store.get_message(top.span_start_msg_id).content == planted.content
    assert not result.degraded
    assert result.metadata()["tierb"] == "absent (null adapter)"


def test_indexing_is_idempotent(store, tmp_path):
    build_corpus(store)
    r = Retriever(store, make_config(tmp_path), embed_client=BowClient())
    r.index_all()
    first = len(store.list_chunks())
    r.index_all()
    assert len(store.list_chunks()) == first


def test_tier_m_summary_surfaces_with_working_span(store, tmp_path):
    boats, _, _ = build_corpus(store)
    msgs = store.get_messages(boats.id)
    store.add_summary(boats.id, "final",
                      "Sailing summary: the sail needs mending "
                      "before spring and rope is in the boathouse.",
                      msgs[0].id, msgs[-1].id,
                      model_name="gemma4viking4b")
    store.close_conversation(boats.id)
    r = Retriever(store, make_config(tmp_path), embed_client=BowClient())
    r.index_all()
    result = r.search("sail mending spring boathouse rope")
    assert result.summaries, "Tier M summary did not surface"
    hit = result.summaries[0]
    assert hit.span_start_seq == 1 and hit.span_end_seq == 3
    raw = store.get_messages(hit.conversation_id)
    assert raw[hit.span_start_seq - 1].id == hit.span_start_msg_id
    assert "sail" in raw[0].content


def test_degraded_mode_when_embedding_endpoint_down(store, tmp_path):
    build_corpus(store)
    cfg = make_config(tmp_path)
    ok = Retriever(store, cfg, embed_client=BowClient())
    ok.index_all()
    down = Retriever(store, cfg, embed_client=DownClient())
    result = down.search("the blue anvil is stored in the east shed")
    assert result.degraded is True
    assert "embedding endpoint down" in result.degraded_reason
    assert result.chunks, "FTS-only degraded search must still answer"
    assert result.signals == ["fts"]


def test_working_state_is_indexed(store, tmp_path):
    conv = store.open_conversation("h", "i")
    store.set_working("conversation", str(conv.id), "decision",
                      "porch camera on Saturday")
    r = Retriever(store, make_config(tmp_path), embed_client=BowClient())
    r.index_all()
    result = r.search("porch camera Saturday")
    kinds = [h.source_kind for h in result.chunks]
    assert "working" in kinds


def test_null_tierb_adapter_reports_absent():
    adapter = NullTierBAdapter()
    assert adapter.available is False
    assert adapter.search("anything", 50) == []
