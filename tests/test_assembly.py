"""M-05 assembly battery: order, labelling, budget trimming."""

import hashlib

import pytest

from minni.assembly import (BLOCK_ORDER, assemble_view, estimate_tokens)
from minni.store import Store


@pytest.fixture()
def store(tmp_path):
    with Store(str(tmp_path / "t.db")) as s:
        yield s


def labels(view):
    return [b.label for b in view.blocks]


def test_composition_order_and_labelling(store):
    conv = store.open_conversation("hermes", "vedis")
    store.set_working("conversation", str(conv.id), "decision",
                      "ship on Friday")
    store.append_message(conv.id, "user", "hello")
    view = assemble_view(store, conv.id, "hello",
                         identity="You are Védís.")
    assert labels(view) == ["identity", "working_state",
                            "living_summary", "log_tail"]
    positions = [view.text.index(f"## {label}")
                 for label in labels(view)]
    assert positions == sorted(positions)
    for block in view.blocks:
        assert block.origin  # every block labelled with its origin
        assert f"tier of origin: {block.origin}" in view.text
    assert "You are Védís." in view.text
    assert "ship on Friday" in view.text
    assert "[1] user: hello" in view.text


def test_identity_block_absent_when_not_supplied(store):
    conv = store.open_conversation("hermes", "vedis")
    view = assemble_view(store, conv.id, "hi")
    assert "identity" not in labels(view)
    assert labels(view)[0] == "working_state"


def test_living_summary_block_carries_latest_summary(store):
    conv = store.open_conversation("hermes", "vedis")
    m1 = store.append_message(conv.id, "user", "one")
    m2 = store.append_message(conv.id, "assistant", "two")
    store.add_summary(conv.id, "living", "SUMMARY-TEXT", m1.id, m2.id)
    view = assemble_view(store, conv.id, "hi")
    assert "SUMMARY-TEXT" in view.block("living_summary").text


def test_budget_trims_tail_oldest_first_only(store):
    conv = store.open_conversation("hermes", "vedis")
    store.set_working("conversation", str(conv.id), "k", "KEEPME")
    for i in range(1, 41):
        store.append_message(conv.id, "user",
                             f"message number {i} " + "x" * 60)
    before = [(m.seq, hashlib.sha256(m.content.encode()).hexdigest())
              for m in store.get_messages(conv.id)]
    view = assemble_view(store, conv.id, "hi", budget_tokens=300)
    assert view.estimated_tokens <= 300
    assert not view.over_budget
    assert view.omitted_messages > 0
    # newest tail messages survive; the oldest were trimmed first
    assert "message number 40" in view.text
    assert "message number 1 " not in view.text
    # summary + working state are never trimmed
    assert "KEEPME" in view.text
    assert view.block("living_summary") is not None
    # the store is untouched by view trimming
    after = [(m.seq, hashlib.sha256(m.content.encode()).hexdigest())
             for m in store.get_messages(conv.id)]
    assert before == after and len(after) == 40


def test_ten_x_overflow_fits_and_store_untouched(store):
    conv = store.open_conversation("hermes", "vedis")
    total_chars = 0
    for i in range(100):
        content = f"overflow message {i} " + "y" * 100
        total_chars += len(content)
        store.append_message(conv.id, "user", content)
    budget = max(50, estimate_tokens("z" * total_chars) // 10)
    view = assemble_view(store, conv.id, "hi", budget_tokens=budget)
    assert view.estimated_tokens <= budget
    assert store.message_count(conv.id) == 100


def test_untrimmed_estimate_reports_full_size(store):
    conv = store.open_conversation("hermes", "vedis")
    for i in range(20):
        store.append_message(conv.id, "user", f"line {i} " + "q" * 80)
    view = assemble_view(store, conv.id, "hi", budget_tokens=200)
    assert view.untrimmed_tokens > view.estimated_tokens
    assert view.omitted_tokens > 0
