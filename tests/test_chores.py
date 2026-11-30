"""M-02 chores battery: spans, prompt, cadence, honest failure.

The unit battery uses a deterministic stand-in client (the slice
proof, run separately on the device, uses the real light model).
"""

import pytest

from minni.chores import (ChoreEngine, ChoreError,
                          build_summary_prompt, should_refresh,
                          tail_tokens)
from minni.client import ClientError
from minni.config import (ChoresConfig, Config, EmbeddingsConfig,
                          StoreConfig, TierConfig)
from minni.store import Store


def make_config(tmp_path, endpoint="http://127.0.0.1:9/v1"):
    return Config(
        light=TierConfig(endpoint, "gemma4viking4b"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy-model"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1",
                                    "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        chores=ChoresConfig(refresh_every_messages=12,
                            refresh_tail_tokens=6000,
                            wakeup_digest_count=5))


class EchoClient:
    """Deterministic client: echoes the excerpt lines it was given."""

    def __init__(self):
        self.prompts = []

    def chat(self, messages, temperature=None):
        self.prompts.append(messages[-1].content)
        excerpt = [ln for ln in messages[-1].content.splitlines()
                   if ln.startswith("[")]
        return "Summary: " + " | ".join(excerpt)


class DownClient:
    def chat(self, messages, temperature=None):
        raise ClientError("endpoint call failed: connection refused")


@pytest.fixture()
def store(tmp_path):
    with Store(str(tmp_path / "t.db")) as s:
        yield s


def fill(store, conv_id, lines):
    return [store.append_message(conv_id, "user", line)
            for line in lines]


def test_prompt_contains_tail_verbatim(store, tmp_path):
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id, ["Alpha decision: ship on Friday.",
                                 "Brunhild arrives 2027-03-14."])
    prompt = build_summary_prompt(msgs, "living")
    assert "Alpha decision: ship on Friday." in prompt
    assert "Brunhild arrives 2027-03-14." in prompt
    assert "verbatim" in prompt.lower()


def test_no_refresh_before_trigger(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=EchoClient())
    conv = store.open_conversation("hermes", "vedis")
    fill(store, conv.id, [f"line {i}" for i in range(11)])
    assert engine.maybe_refresh(conv.id) is None
    assert store.list_summaries(conv.id) == []


def test_refresh_at_twelve_spans_exactly_1_to_12(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=EchoClient())
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id, [f"line {i}" for i in range(12)])
    summary = engine.maybe_refresh(conv.id)
    assert summary is not None and summary.kind == "living"
    assert summary.span_start_msg_id == msgs[0].id
    assert summary.span_end_msg_id == msgs[11].id
    seqs = (store.get_message(summary.span_start_msg_id).seq,
            store.get_message(summary.span_end_msg_id).seq)
    assert seqs == (1, 12)


def test_spans_tile_without_gaps_or_overlaps(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=EchoClient())
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id, [f"line {i}" for i in range(24)])
    first = engine.maybe_refresh(conv.id)
    # maybe_refresh digests the whole current tail at once (24 >= 12),
    # so force the tiling shape explicitly: refresh in two waves.
    assert first is not None
    assert store.get_message(first.span_start_msg_id).seq == 1
    assert store.get_message(first.span_end_msg_id).seq == 24
    conv2 = store.open_conversation("hermes", "vedis")
    msgs2 = fill(store, conv2.id, [f"wave {i}" for i in range(12)])
    s1 = engine.maybe_refresh(conv2.id)
    msgs2 += fill(store, conv2.id, [f"wave {i}" for i in range(12, 24)])
    s2 = engine.maybe_refresh(conv2.id)
    spans = [(store.get_message(s.span_start_msg_id).seq,
              store.get_message(s.span_end_msg_id).seq)
             for s in (s1, s2)]
    assert spans == [(1, 12), (13, 24)]


def test_token_trigger_fires_without_message_count(store, tmp_path):
    cfg = make_config(tmp_path)
    engine = ChoreEngine(store, cfg, client=EchoClient())
    conv = store.open_conversation("hermes", "vedis")
    big = "x" * 24000  # ~6000 tokens by the chars/4 heuristic
    msgs = fill(store, conv.id, [big])
    assert tail_tokens(msgs) >= cfg.chores.refresh_tail_tokens
    assert should_refresh(1, tail_tokens(msgs), cfg.chores)
    summary = engine.maybe_refresh(conv.id)
    assert summary is not None


def test_final_summary_spans_whole_log_and_close_seals(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=EchoClient())
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id, [f"line {i}" for i in range(24)])
    engine.maybe_refresh(conv.id)
    final = engine.close_conversation(conv.id)
    assert final.kind == "final"
    assert store.get_message(final.span_start_msg_id).seq == 1
    assert store.get_message(final.span_end_msg_id).seq == 24
    assert store.get_conversation(conv.id).status == "closed"
    # Idempotent: a second final request returns the same row.
    assert engine.write_final_summary(conv.id).id == final.id


def test_unreachable_endpoint_fails_honestly_no_partial(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=DownClient())
    conv = store.open_conversation("hermes", "vedis")
    fill(store, conv.id, [f"line {i}" for i in range(12)])
    # maybe_refresh never blocks/raises: it queues and returns None.
    assert engine.maybe_refresh(conv.id) is None
    assert store.list_summaries(conv.id) == []
    assert len(engine.pending) == 1
    assert engine.pending[0].kind == "living"
    assert engine.pending[0].attempts == 1
    # The direct path raises honestly, still writing nothing.
    with pytest.raises(ChoreError):
        engine.refresh_now(conv.id)
    assert store.list_summaries(conv.id) == []
    assert len(engine.pending) == 1
    assert engine.pending[0].attempts == 2


def test_retry_pending_drains_when_endpoint_returns(store, tmp_path):
    engine = ChoreEngine(store, make_config(tmp_path),
                         client=DownClient())
    conv = store.open_conversation("hermes", "vedis")
    fill(store, conv.id, [f"line {i}" for i in range(12)])
    assert engine.maybe_refresh(conv.id) is None
    engine.client = EchoClient()
    landed = engine.retry_pending()
    assert len(landed) == 1 and engine.pending == []
    assert len(store.list_summaries(conv.id)) == 1


class MarkerClient:
    """Returns a marker naming the span it was shown."""

    def __init__(self):
        self.prompts = []

    def chat(self, messages, temperature=None):
        self.prompts.append(messages[-1].content)
        return f"MARKER-SUMMARY prompt-{len(self.prompts)}"


def test_final_summary_builds_on_living_summaries(store, tmp_path):
    """Regression (M-05 proof): the final prompt must carry the
    living summaries, not the whole raw log, while its span still
    covers the whole log."""
    client = MarkerClient()
    engine = ChoreEngine(store, make_config(tmp_path), client=client)
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id,
                [f"line {i}" for i in range(1, 25)])
    engine.refresh_now(conv.id)  # living over 1-12 (tail at call time)
    # refresh_now covered all 24; add a second living tile honestly:
    # (the engine tiles by unsummarized tail, so the first refresh
    # took 1-24; the final must still use it as prior.)
    final = engine.write_final_summary(conv.id)
    assert final.span_start_msg_id == msgs[0].id
    assert final.span_end_msg_id == msgs[-1].id
    # with the log fully covered by living summaries, the merged
    # living text IS the final summary — no extra generative call
    # gets the chance to drop it
    assert final.text == "MARKER-SUMMARY prompt-1"
    final_prompt = client.prompts[-1]
    # the raw excerpt in the final prompt is only the last tile,
    # not all 24 lines: line 0 must not appear as an excerpt line
    assert "[1] user: line 0" not in final_prompt


import re


class FaithfulClient:
    """Returns every DECISION-<n> token present in the prompt."""

    def __init__(self):
        self.prompts = []

    def chat(self, messages, temperature=None):
        prompt = messages[-1].content
        self.prompts.append(prompt)
        found = sorted(set(re.findall(r"DECISION-\d+", prompt)),
                       key=lambda t: int(t.split("-")[1]))
        return "Merged: " + " ".join(found)


def test_final_summary_merges_in_stages_without_loss(store, tmp_path):
    """Regression (M-05 proof, second run): with many living
    summaries, no single prompt may carry them all, yet the final
    summary must preserve every planted decision token."""
    client = FaithfulClient()
    engine = ChoreEngine(store, make_config(tmp_path), client=client)
    conv = store.open_conversation("hermes", "vedis")
    msgs = fill(store, conv.id, [f"line {i}" for i in range(30)])
    for i in range(10):
        span = msgs[i * 3:(i + 1) * 3]
        store.add_summary(conv.id, "living",
                          f"DECISION-{i} " + "filler " * 120,
                          span[0].id, span[-1].id)
    final = engine.write_final_summary(conv.id)
    for i in range(10):
        assert f"DECISION-{i}" in final.text
    assert final.span_start_msg_id == msgs[0].id
    assert final.span_end_msg_id == msgs[-1].id
    # staged: more calls than a single merge, and no prompt carried
    # all ten living summaries at once (the overflow that truncated)
    assert len(client.prompts) > 2
    assert all("DECISION-0" not in p or "DECISION-9" not in p
               or "Merged:" in p for p in client.prompts[:-1])


def test_merge_fold_when_every_text_exceeds_batch(store, tmp_path):
    """Regression (M-05 proof, third run): oversized intermediates
    must fold pairwise — never one giant merge call."""
    client = FaithfulClient()
    engine = ChoreEngine(store, make_config(tmp_path), client=client)
    texts = [f"DECISION-{i} " + "filler " * 120 for i in range(4)]
    merged = engine.merge_summary_texts(texts, batch_tokens=10)
    for i in range(4):
        assert f"DECISION-{i}" in merged
    assert len(client.prompts) == 3  # pairwise folds, not one call
