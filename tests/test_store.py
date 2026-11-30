"""M-01 store battery: CRUD, gapless seq, scope isolation, tasks."""

import hashlib

import pytest

from minni.store import Store, StoreError


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture()
def store(tmp_path):
    with Store(str(tmp_path / "test.db")) as s:
        yield s


def test_schema_v1_and_wal(store):
    assert store.schema_version == 1
    assert store.journal_mode() == "wal"
    assert store.integrity_check() == "ok"


def test_conversation_lifecycle(store):
    conv = store.open_conversation("hermes", "vedis", title="loom")
    assert conv.status == "open" and conv.ended_at is None
    closed = store.close_conversation(conv.id)
    assert closed.status == "closed" and closed.ended_at is not None
    with pytest.raises(StoreError, match="already closed"):
        store.close_conversation(conv.id)
    with pytest.raises(StoreError, match="no conversation"):
        store.get_conversation(9999)


def test_message_crud_round_trip(store):
    conv = store.open_conversation("hermes", "vedis")
    m1 = store.append_message(conv.id, "user", "hello", tier_served="light")
    m2 = store.append_message(conv.id, "assistant", "hi", meta={"k": 1})
    assert (m1.seq, m2.seq) == (1, 2)
    assert m1.tier_served == "light" and m2.meta == {"k": 1}
    msgs = store.get_messages(conv.id)
    assert [m.content for m in msgs] == ["hello", "hi"]
    assert store.message_count(conv.id) == 2
    tail = store.get_messages(conv.id, after_seq=1)
    assert [m.seq for m in tail] == [2]


def test_closed_conversation_log_is_sealed(store):
    conv = store.open_conversation("hermes", "vedis")
    store.append_message(conv.id, "user", "one")
    store.close_conversation(conv.id)
    with pytest.raises(StoreError, match="sealed"):
        store.append_message(conv.id, "user", "two")
    assert store.message_count(conv.id) == 1


def test_seq_gapless_under_interleaved_conversations(store):
    a = store.open_conversation("hermes", "vedis")
    b = store.open_conversation("hermes", "vedis")
    for i in range(30):
        store.append_message(a.id, "user", f"a-{i}")
        store.append_message(b.id, "user", f"b-{i}")
    for conv, tag in ((a, "a"), (b, "b")):
        msgs = store.get_messages(conv.id)
        assert [m.seq for m in msgs] == list(range(1, 31))
        assert [m.content for m in msgs] == [f"{tag}-{i}" for i in range(30)]


def test_seq_gapless_across_two_store_instances(tmp_path):
    path = str(tmp_path / "shared.db")
    with Store(path) as s1, Store(path) as s2:
        conv = s1.open_conversation("hermes", "vedis")
        for i in range(40):
            writer = s1 if i % 2 == 0 else s2
            writer.append_message(conv.id, "user", f"m-{i}")
        msgs = s1.get_messages(conv.id)
        assert [m.seq for m in msgs] == list(range(1, 41))
        assert [m.content for m in msgs] == [f"m-{i}" for i in range(40)]


def test_working_state_round_trip_and_overwrite(store):
    item = store.set_working("conversation", "7", "decision",
                             {"audit": "next week"})
    assert item.value == {"audit": "next week"}
    store.set_working("conversation", "7", "decision",
                      {"audit": "saturday"})
    again = store.get_working("conversation", "7", "decision")
    assert again.value == {"audit": "saturday"}
    assert store.get_working("conversation", "7", "missing") is None


def test_working_state_scope_isolation(store):
    store.set_working("conversation", "7", "fact", "conv-only")
    store.set_working("instance", "vedis", "fact", "instance-wide")
    # Same key, different scopes: reads never cross.
    assert store.get_working("conversation", "7", "fact").value == "conv-only"
    assert store.get_working("instance", "vedis", "fact").value == "instance-wide"
    # A conversation item is invisible at instance scope, and to
    # other conversations.
    store.set_working("conversation", "7", "secret", 42)
    assert store.get_working("instance", "vedis", "secret") is None
    assert store.get_working("conversation", "8", "secret") is None
    assert [i.key for i in store.list_working("conversation", "7")] == ["fact", "secret"]
    with pytest.raises(StoreError, match="scope"):
        store.set_working("global", "x", "k", 1)


def test_working_state_promotion_path(store):
    store.set_working("conversation", "7", "decision", "porch camera saturday")
    assert store.get_working("instance", "vedis", "decision") is None
    promoted = store.promote_working("decision", 7, "vedis")
    assert promoted.scope == "instance"
    assert store.get_working("instance", "vedis", "decision").value == "porch camera saturday"
    # The original stays in its own scope.
    assert store.get_working("conversation", "7", "decision") is not None
    with pytest.raises(StoreError, match="to promote"):
        store.promote_working("nope", 7, "vedis")


def test_task_lifecycle_and_tier_stamp(store):
    task = store.open_task("conv-7", "audit the chat window")
    assert task.state == "open" and task.tier is None
    stamped = store.set_task_tier(task.id, "heavy")
    assert stamped.tier == "heavy"
    opened = store.open_task("conv-7", "second", tier="light")
    assert opened.tier == "light"
    closed = store.close_task(task.id)
    assert closed.state == "closed" and closed.closed_at is not None
    with pytest.raises(StoreError, match="already closed"):
        store.close_task(task.id)
    assert [t.id for t in store.list_tasks(state="open")] == [opened.id]
    assert [t.id for t in store.list_tasks(scope_id="conv-7")] == [task.id, opened.id]


def test_summary_span_linking(store):
    conv = store.open_conversation("hermes", "vedis")
    msgs = [store.append_message(conv.id, "user", f"line {i}")
            for i in range(5)]
    summary = store.add_summary(conv.id, "living", "digest of 1-5",
                                msgs[0].id, msgs[4].id,
                                model_name="gemma4viking4b")
    assert summary.span_start_msg_id == msgs[0].id
    assert summary.span_end_msg_id == msgs[4].id
    other = store.open_conversation("hermes", "vedis")
    alien = store.append_message(other.id, "user", "alien")
    with pytest.raises(StoreError, match="belongs to"):
        store.add_summary(conv.id, "final", "bad span",
                          msgs[0].id, alien.id)
    with pytest.raises(StoreError, match="kind"):
        store.add_summary(conv.id, "weekly", "bad kind",
                          msgs[0].id, msgs[4].id)


def test_routing_log_round_trip(store):
    conv = store.open_conversation("hermes", "vedis")
    entry = store.log_routing(conv.id, 1, "heavy", "tools",
                              "host declared a tool turn", 1234)
    assert entry.tier == "heavy" and entry.assembled_tokens == 1234
    rows = store.list_routing(conv.id)
    assert len(rows) == 1 and rows[0].rule_fired == "tools"


def test_reopen_preserves_everything_verbatim(tmp_path):
    path = str(tmp_path / "persist.db")
    expected = {}
    with Store(path) as s:
        conv = s.open_conversation("hermes", "vedis")
        for i in range(50):
            content = f"verbatim message {i} — þýðing {i}"
            expected[i + 1] = digest(content)
            s.append_message(conv.id, "user", content)
        conv_id = conv.id
    with Store(path) as s2:
        msgs = s2.get_messages(conv_id)
        assert len(msgs) == 50
        for m in msgs:
            assert digest(m.content) == expected[m.seq]
        assert s2.integrity_check() == "ok"
