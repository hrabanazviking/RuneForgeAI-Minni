"""M-00 config battery: load, override, and honest failure."""

import pytest

from minni.config import ConfigError, load_config

VALID = """
[tiers.light]
endpoint = "http://127.0.0.1:11435/v1"
model = "gemma4viking4b"

[tiers.heavy]
endpoint = "http://100.77.167.10:11445/v1"
model = "gemma-4-26B-A4B-it-heretic.Q8_0"

[embeddings]
endpoint = "http://100.67.240.22:11434/v1"
model = "nomic-embed-text"

[store]
path = "instance.db"
"""


def write(tmp_path, text):
    path = tmp_path / "minni.toml"
    path.write_text(text)
    return str(path)


def test_loads_valid_config_with_roadmap_defaults(tmp_path):
    cfg = load_config(write(tmp_path, VALID), env={})
    table = cfg.tier_table()
    assert table["light"]["model"] == "gemma4viking4b"
    assert table["heavy"]["endpoint"].endswith(":11445/v1")
    assert table["embeddings"]["model"] == "nomic-embed-text"
    assert cfg.chores.refresh_every_messages == 12
    assert cfg.chores.refresh_tail_tokens == 6000
    assert cfg.chores.wakeup_digest_count == 5
    assert cfg.retrieval.per_signal_depth == 50
    assert cfg.retrieval.rrf_k == 60
    assert cfg.retrieval.fused_chunks == 8
    assert cfg.retrieval.fused_summaries == 3


def test_env_overrides_beat_file(tmp_path):
    env = {"MINNI_LIGHT_MODEL": "phi3:mini",
           "MINNI_STORE_PATH": "/tmp/elsewhere.db",
           "MINNI_CHORES_REFRESH_EVERY_MESSAGES": "20"}
    cfg = load_config(write(tmp_path, VALID), env=env)
    assert cfg.light.model == "phi3:mini"
    assert cfg.store.path == "/tmp/elsewhere.db"
    assert cfg.chores.refresh_every_messages == 20


def test_missing_file_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="no configuration file"):
        load_config(str(tmp_path / "nope.toml"), env={})


def test_malformed_toml_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(write(tmp_path, "[tiers.light\nendpoint = "), env={})


def test_missing_endpoint_never_invented(tmp_path):
    broken = VALID.replace('endpoint = "http://127.0.0.1:11435/v1"\n', "")
    with pytest.raises(ConfigError, match="tiers.light.endpoint"):
        load_config(write(tmp_path, broken), env={})


def test_bad_endpoint_url_rejected(tmp_path):
    broken = VALID.replace("http://127.0.0.1:11435/v1", "localhost:11435")
    with pytest.raises(ConfigError, match="http"):
        load_config(write(tmp_path, broken), env={})


def test_bad_env_int_rejected(tmp_path):
    env = {"MINNI_RETRIEVAL_RRF_K": "sixty"}
    with pytest.raises(ConfigError, match="MINNI_RETRIEVAL_RRF_K"):
        load_config(write(tmp_path, VALID), env=env)
