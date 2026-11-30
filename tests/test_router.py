"""M-04 router battery: rule matrix, precedence, logging, classifier.

Unit battery uses a deterministic stand-in classifier client; the
slice proof (run separately on the device) uses the real light model
for the classifier cases.
"""

import pytest

from minni.client import ClientError
from minni.config import (Config, EmbeddingsConfig, RouterConfig,
                          StoreConfig, TierConfig)
from minni.router import (Router, RouterError, cognitive_load_score,
                          recognised_pin)
from minni.store import Store

GREY_MESSAGE = ("Can you explain how the memory tiers fit together "
                "and what trade-offs there are?")
BUILD_MESSAGE = "write a Python function that parses TOML files"


def make_config(tmp_path, **router_kw):
    defaults = dict(light_context_budget_tokens=1000,
                    grey_zone_low=0.35, grey_zone_high=0.65,
                    classifier_enabled=True, grey_zone_default="light")
    defaults.update(router_kw)
    return Config(
        light=TierConfig("http://127.0.0.1:9/v1", "gemma4viking4b"),
        heavy=TierConfig("http://127.0.0.1:9/v1", "heavy-model"),
        embeddings=EmbeddingsConfig("http://127.0.0.1:9/v1",
                                    "nomic-embed-text"),
        store=StoreConfig(str(tmp_path / "t.db")),
        router=RouterConfig(**defaults))


class VerdictClient:
    def __init__(self, verdict="HEAVY"):
        self.verdict = verdict
        self.calls = []

    def chat(self, messages, temperature=None):
        self.calls.append(messages)
        return self.verdict


class DownClient:
    def chat(self, messages, temperature=None):
        raise ClientError("endpoint call failed: connection refused")


@pytest.fixture()
def store(tmp_path):
    with Store(str(tmp_path / "t.db")) as s:
        yield s


def router_for(store, tmp_path, client=None, **kw):
    return Router(store, make_config(tmp_path, **kw),
                  classifier_client=client or VerdictClient())


def conv(store):
    return store.open_conversation("hermes", "vedis")


# -- signal scoring ------------------------------------------------------

def test_scores_documented_signals():
    assert cognitive_load_score("Hello there!")[0] == 0.0
    score, signals = cognitive_load_score(BUILD_MESSAGE)
    assert score > 0.65 and "build_ask" in signals
    score, signals = cognitive_load_score(GREY_MESSAGE)
    assert 0.35 <= score <= 0.65 and "analysis_ask" in signals
    _, signals = cognitive_load_score("```python\nx = 1\n```")
    assert "code_fence" in signals
    _, signals = cognitive_load_score(
        'Traceback (most recent call last):\n'
        '  File "a.py", line 3\nValueError: boom')
    assert "stack_trace" in signals
    _, signals = cognitive_load_score(
        "1. first\n2. second\n3. third\n4. fourth")
    assert "multi_step" in signals


def test_recognised_pin_phrases():
    assert recognised_pin("please use the heavy model") == "heavy"
    assert recognised_pin("keep it light today") == "light"
    assert recognised_pin("hello") is None


# -- each rule in isolation ----------------------------------------------

def test_default_light_for_greeting(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(c.id, "Hello, how are you?")
    assert (d.tier, d.rule_fired) == ("light", "default")


def test_cognitive_load_heavy_for_build_ask(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(c.id, BUILD_MESSAGE)
    assert (d.tier, d.rule_fired) == ("heavy", "cognitive_load")


def test_tools_go_heavy(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(c.id, "hi", tool_turn=True)
    assert (d.tier, d.rule_fired) == ("heavy", "tools")


def test_pin_flag_and_phrase(store, tmp_path):
    c = conv(store)
    r = router_for(store, tmp_path)
    d = r.route(c.id, "hi", pinned_tier="heavy")
    assert (d.tier, d.rule_fired) == ("heavy", "user_pin")
    d = r.route(c.id, "use the light model please", tool_turn=True)
    assert (d.tier, d.rule_fired) == ("light", "user_pin")


def test_bad_pin_is_an_error(store, tmp_path):
    c = conv(store)
    with pytest.raises(RouterError, match="pinned tier"):
        router_for(store, tmp_path).route(c.id, "hi", pinned_tier="huge")


def test_sticky_task_holds_heavy(store, tmp_path):
    c = conv(store)
    task = store.open_task(str(c.id), "build the thing", tier="heavy")
    d = router_for(store, tmp_path).route(c.id, "and the tests?")
    assert (d.tier, d.rule_fired) == ("heavy", "sticky_task")
    assert d.task_id == task.id
    store.close_task(task.id)
    d = router_for(store, tmp_path).route(c.id, "and the tests?")
    assert d.tier == "light"


def test_light_task_is_not_sticky(store, tmp_path):
    c = conv(store)
    store.open_task(str(c.id), "chat", tier="light")
    d = router_for(store, tmp_path).route(c.id, "hello")
    assert (d.tier, d.rule_fired) == ("light", "default")


def test_history_guard(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(c.id, "hi",
                                          assembled_tokens=5000)
    assert (d.tier, d.rule_fired) == ("heavy", "history_guard")
    assert d.assembled_tokens == 5000


# -- precedence under conflicts -------------------------------------------

def test_pin_beats_tools(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(
        c.id, "hi", pinned_tier="light", tool_turn=True)
    assert (d.tier, d.rule_fired) == ("light", "user_pin")


def test_tools_beat_stickiness(store, tmp_path):
    c = conv(store)
    store.open_task(str(c.id), "build", tier="heavy")
    d = router_for(store, tmp_path).route(c.id, "hi", tool_turn=True)
    assert (d.tier, d.rule_fired) == ("heavy", "tools")


def test_stickiness_beats_light_cognitive_signal(store, tmp_path):
    c = conv(store)
    store.open_task(str(c.id), "build", tier="heavy")
    d = router_for(store, tmp_path).route(c.id, "ok thanks")
    assert (d.tier, d.rule_fired) == ("heavy", "sticky_task")


def test_history_guard_beats_cognitive(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path).route(
        c.id, BUILD_MESSAGE, assembled_tokens=99999)
    assert d.rule_fired == "history_guard"


# -- the grey zone ----------------------------------------------------------

def test_classifier_verdicts_logged_distinctly(store, tmp_path):
    c = conv(store)
    client = VerdictClient("HEAVY")
    d = router_for(store, tmp_path, client).route(c.id, GREY_MESSAGE)
    assert (d.tier, d.rule_fired) == ("heavy", "classifier")
    assert d.classifier_latency_ms is not None
    assert len(client.calls) == 1
    client2 = VerdictClient("LIGHT")
    d = router_for(store, tmp_path, client2).route(c.id, GREY_MESSAGE)
    assert (d.tier, d.rule_fired) == ("light", "classifier")


def test_classifier_disabled_resolves_to_default_and_says_so(
        store, tmp_path):
    c = conv(store)
    r = router_for(store, tmp_path, classifier_enabled=False,
                   grey_zone_default="heavy")
    d = r.route(c.id, GREY_MESSAGE)
    assert (d.tier, d.rule_fired) == ("heavy", "grey_zone_default")
    assert "classifier disabled" in d.reason
    row = store.list_routing(c.id)[-1]
    assert row.rule_fired == "grey_zone_default"
    assert "classifier disabled" in row.reason


def test_classifier_failure_falls_back_and_says_so(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path, DownClient()).route(c.id, GREY_MESSAGE)
    assert (d.tier, d.rule_fired) == ("light", "classifier")
    assert "classifier call failed" in d.reason
    assert "grey-zone default" in d.reason


def test_classifier_garbage_verdict_falls_back(store, tmp_path):
    c = conv(store)
    d = router_for(store, tmp_path,
                   VerdictClient("banana")).route(c.id, GREY_MESSAGE)
    assert d.tier == "light" and "unparseable" in d.reason


# -- logging ------------------------------------------------------------------

def test_every_decision_writes_a_matching_log_row(store, tmp_path):
    c = conv(store)
    r = router_for(store, tmp_path)
    decisions = [
        r.route(c.id, "Hello!"),
        r.route(c.id, BUILD_MESSAGE),
        r.route(c.id, "hi", tool_turn=True),
        r.route(c.id, "hi", assembled_tokens=10 ** 9),
    ]
    rows = store.list_routing(c.id)
    assert len(rows) == len(decisions) == 4
    for decision, row in zip(decisions, rows):
        assert row.tier == decision.tier
        assert row.rule_fired == decision.rule_fired
        assert row.reason == decision.reason
        assert row.assembled_tokens == decision.assembled_tokens
    assert [row.turn_seq for row in rows] == [1, 1, 1, 1]
