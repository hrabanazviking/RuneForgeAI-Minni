"""M-00 smoke battery: imports, trivial paths, store open."""

import minni
from minni import assembly, chores, retrieval
from minni.config import ChoresConfig
from minni.store import Store
from minni.tierb import TierBHit


def test_package_imports_with_version():
    assert minni.__version__
    assert minni.logger.name == "minni"


def test_all_modules_import():
    import minni.assembly  # noqa: F401
    import minni.chores  # noqa: F401
    import minni.client  # noqa: F401
    import minni.config  # noqa: F401
    import minni.host  # noqa: F401
    import minni.retrieval  # noqa: F401
    import minni.router  # noqa: F401
    import minni.store  # noqa: F401
    import minni.tierb  # noqa: F401


def test_estimate_tokens_heuristic():
    assert assembly.estimate_tokens("") == 0
    assert assembly.estimate_tokens("abcd") == 1
    assert assembly.estimate_tokens("a" * 41) == 11


def test_should_refresh_triggers():
    cfg = ChoresConfig(refresh_every_messages=12,
                       refresh_tail_tokens=6000)
    assert not chores.should_refresh(11, 5999, cfg)
    assert chores.should_refresh(12, 0, cfg)
    assert chores.should_refresh(0, 6000, cfg)


def test_rrf_fuse_orders_by_fused_score():
    hits = retrieval.rrf_fuse({"fts": ["a", "b", "c"],
                               "emb": ["b", "a", "d"]}, k=60)
    assert {h.item for h in hits} == {"a", "b", "c", "d"}
    assert hits[0].item in ("a", "b")
    assert hits[0].score > hits[-1].score


def test_tierb_hit_is_labelled():
    hit = TierBHit(source_ref="bifrost:doc-1", text="x", score=0.5)
    assert hit.source_ref.startswith("bifrost:")


def test_store_opens_in_wal_mode(tmp_path):
    with Store(str(tmp_path / "smoke.db")) as store:
        assert store.journal_mode() == "wal"
        assert store.schema_version == 0
